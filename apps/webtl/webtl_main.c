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
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "netutils/httpd.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* URL of the CGI function: WEBTL_URL?<bytes> */

#define WEBTL_URL     "/fn/bytes"

/* Name of the CGI function in a "%! webtl-bytes <bytes>" script line */

#define WEBTL_SCRIPT  "webtl-bytes"

#define WEBTL_CHUNK   256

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

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 *
 * Description:
 *   Serve HTTP on port 80 until the server fails.
 *
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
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
