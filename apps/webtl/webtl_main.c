/****************************************************************************
 * apps/webtl/webtl_main.c
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you
 * may not use this file except in compliance with the License.  You
 * may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
 * WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
 * License for the specific language governing permissions and limitations
 * under the License.
 *
 ****************************************************************************/

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <sys/param.h>
#include <sys/sendfile.h>
#include <sys/socket.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "netutils/httpd.h"
#include "netutils/netlib.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* URL of the CGI function: WEBTL_URL?<bytes> */

#define WEBTL_URL     "/fn/bytes"

/* Name of the CGI function in a "%! webtl-bytes <bytes>" script line */

#define WEBTL_SCRIPT  "webtl-bytes"

#define WEBTL_CHUNK   256

/* "webtl sendfile" needs an address that sendfile() has to look up */

#if defined(CONFIG_NET_SENDFILE) && defined(CONFIG_NET_ARP_SEND) && \
    defined(CONFIG_NETUTILS_NETLIB)
#  define WEBTL_SENDFILE 1
#endif

/****************************************************************************
 * Private Function Prototypes
 ****************************************************************************/

#ifdef CONFIG_NETUTILS_HTTPD_CGIPATH
static void webtl_url(FAR struct httpd_state *pstate, FAR char *arg);
#endif

#ifndef CONFIG_NETUTILS_HTTPD_SCRIPT_DISABLE
static void webtl_script(FAR struct httpd_state *pstate, FAR char *arg);
#endif

/****************************************************************************
 * Private Data
 ****************************************************************************/

#ifdef CONFIG_NETUTILS_HTTPD_CGIPATH
static struct httpd_cgi_call g_webtl_url =
{
  NULL, WEBTL_URL, webtl_url
};
#endif

#ifndef CONFIG_NETUTILS_HTTPD_SCRIPT_DISABLE
static struct httpd_cgi_call g_webtl_script =
{
  NULL, WEBTL_SCRIPT, webtl_script
};
#endif

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

#ifdef CONFIG_NETUTILS_HTTPD_CLASSIC
void cgi_register(void);                /* apps/examples/webserver/cgi.c */
#endif

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/****************************************************************************
 * Name: webtl_send
 *
 * Description:
 *   Send bytes of the pattern (i * 31 + 7) & 0xff.
 *
 ****************************************************************************/

#if defined(CONFIG_NETUTILS_HTTPD_CGIPATH) || \
    !defined(CONFIG_NETUTILS_HTTPD_SCRIPT_DISABLE)
static void webtl_send(FAR struct httpd_state *pstate, int nbytes,
                       bool chunked)
{
  char buf[WEBTL_CHUNK];
  int offset;
  int len;
  int i;

  for (offset = 0; offset < nbytes; offset += len)
    {
      len = MIN(nbytes - offset, WEBTL_CHUNK);
      for (i = 0; i < len; i++)
        {
          buf[i] = (char)((offset + i) * 31 + 7);
        }

      if (httpd_send_datachunk(pstate->ht_sockfd, buf, len, chunked) < 0)
        {
          return;
        }
    }
}
#endif

#ifdef CONFIG_NETUTILS_HTTPD_CGIPATH
static void webtl_url(FAR struct httpd_state *pstate, FAR char *arg)
{
  FAR char *query = strchr(arg, '?');
  int nbytes = query != NULL ? atoi(query + 1) : 0;

  if (httpd_send_headers(pstate, 200, nbytes) >= 0)
    {
      webtl_send(pstate, nbytes, false);
    }
}
#endif

#ifndef CONFIG_NETUTILS_HTTPD_SCRIPT_DISABLE
static void webtl_script(FAR struct httpd_state *pstate, FAR char *arg)
{
  bool chunked = false;

#ifdef CONFIG_NETUTILS_HTTPD_ENABLE_CHUNKED_ENCODING
  chunked = pstate->ht_chunked;
#endif

  webtl_send(pstate, atoi(arg + strlen(WEBTL_SCRIPT)), chunked);
}
#endif

#ifdef WEBTL_SENDFILE
/****************************************************************************
 * Name: webtl_sendfile
 *
 * Description:
 *   Connect to a server, wait for one byte from it, forget its hardware
 *   address and send a file with sendfile().  The server resets the
 *   connection while sendfile() looks for the address: sendfile() must
 *   return the error.
 *
 ****************************************************************************/

static int webtl_sendfile(FAR const char *addr, FAR const char *port,
                          FAR const char *path)
{
  struct sockaddr_in server;
  ssize_t ret = -1;
  bool pass = false;
  char go;
  int fd;
  int sd;

  memset(&server, 0, sizeof(server));
  server.sin_family = AF_INET;
  server.sin_port   = htons(atoi(port));
  inet_pton(AF_INET, addr, &server.sin_addr);

  fd = open(path, O_RDONLY);
  sd = socket(AF_INET, SOCK_STREAM, 0);
  if (fd < 0 || sd < 0 ||
      connect(sd, (FAR struct sockaddr *)&server, sizeof(server)) < 0 ||
      recv(sd, &go, 1, 0) != 1 ||
      netlib_del_arpmapping(&server, NULL) < 0)
    {
      printf("webtl: FAIL sendfile setup errno=%d\n", errno);
    }
  else
    {
      ret  = sendfile(sd, fd, NULL, WEBTL_CHUNK);
      pass = ret < 0 && (errno == ECONNRESET || errno == EPIPE);
      printf("webtl: %s sendfile ret=%zd errno=%d\n",
             pass ? "PASS" : "FAIL", ret, ret < 0 ? errno : 0);
    }

  close(sd);
  close(fd);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}
#endif

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 *
 * Description:
 *   Serve HTTP on port 80 until the server fails, or run
 *   "webtl sendfile <address> <port> <path>".
 *
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
#ifdef WEBTL_SENDFILE
  if (argc == 5 && strcmp(argv[1], "sendfile") == 0)
    {
      return webtl_sendfile(argv[2], argv[3], argv[4]);
    }
#endif

  httpd_init();

#ifdef CONFIG_NETUTILS_HTTPD_CGIPATH
  httpd_cgi_register(&g_webtl_url);
#endif

#ifndef CONFIG_NETUTILS_HTTPD_SCRIPT_DISABLE
  httpd_cgi_register(&g_webtl_script);
#endif

#ifdef CONFIG_NETUTILS_HTTPD_CLASSIC
  cgi_register();
#endif

  httpd_listen();
  printf("webtl: FAIL server returned errno=%d\n", errno);
  return EXIT_FAILURE;
}
