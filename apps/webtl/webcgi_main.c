/****************************************************************************
 * apps/webtl/webcgi_main.c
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
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define WEBCGI_CHUNK  256

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* Meta-variables of RFC 3875 that the "env" command reports */

static FAR const char * const g_vars[] =
{
  "CONTENT_LENGTH",
  "CONTENT_TYPE",
  "GATEWAY_INTERFACE",
  "HTTP_ACCEPT",
  "HTTP_COOKIE",
  "HTTP_USER_AGENT",
  "PATH_INFO",
  "QUERY_STRING",
  "REMOTE_ADDR",
  "REQUEST_METHOD",
  "SCRIPT_NAME",
  "SERVER_NAME",
  "SERVER_PORT",
  "SERVER_PROTOCOL",
  "SERVER_SOFTWARE"
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int webcgi_write(FAR const char *buf, size_t len)
{
  ssize_t ret;

  while (len > 0)
    {
      ret = write(STDOUT_FILENO, buf, len);
      if (ret < 0)
        {
          return EXIT_FAILURE;
        }

      buf += ret;
      len -= ret;
    }

  return EXIT_SUCCESS;
}

static int webcgi_puts(FAR const char *str)
{
  return webcgi_write(str, strlen(str));
}

/* Report the arguments and the meta-variables */

static int webcgi_env(int argc, FAR char *argv[])
{
  FAR const char *value;
  char line[320];
  int i;

  webcgi_puts("Content-Type: text/plain\r\n\r\n");
  for (i = 1; i < argc; i++)
    {
      snprintf(line, sizeof(line), "arg %s\n", argv[i]);
      webcgi_puts(line);
    }

  for (i = 0; i < nitems(g_vars); i++)
    {
      value = getenv(g_vars[i]);
      if (value != NULL)
        {
          snprintf(line, sizeof(line), "%s=%s\n", g_vars[i], value);
          webcgi_puts(line);
        }
    }

  return EXIT_SUCCESS;
}

/* Send the CONTENT_LENGTH bytes of the request body back */

static int webcgi_echo(void)
{
  FAR const char *value = getenv("CONTENT_LENGTH");
  char buf[WEBCGI_CHUNK];
  ssize_t ret;
  long left;

  left = value != NULL ? atol(value) : 0;
  webcgi_puts("Content-Type: application/octet-stream\r\n\r\n");
  while (left > 0)
    {
      ret = read(STDIN_FILENO, buf, MIN(left, WEBCGI_CHUNK));
      if (ret <= 0 || webcgi_write(buf, ret) != EXIT_SUCCESS)
        {
          return EXIT_FAILURE;
        }

      left -= ret;
    }

  return EXIT_SUCCESS;
}

/* Send bytes of the pattern (i * 31 + 7) & 0xff */

static int webcgi_bytes(long nbytes)
{
  char buf[WEBCGI_CHUNK];
  long offset;
  int len;
  int i;

  webcgi_puts("Content-Type: application/octet-stream\r\n\r\n");
  for (offset = 0; offset < nbytes; offset += len)
    {
      len = MIN(nbytes - offset, WEBCGI_CHUNK);
      for (i = 0; i < len; i++)
        {
          buf[i] = (char)((offset + i) * 31 + 7);
        }

      if (webcgi_write(buf, len) != EXIT_SUCCESS)
        {
          return EXIT_FAILURE;
        }
    }

  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 *
 * Description:
 *   CGI program: the search words of the query select the command.
 *
 *     ?env[+arg]...    report arguments and meta-variables (default)
 *     ?echo            send the request body back
 *     ?bytes+<n>       send n pattern bytes
 *     ?status+<code>   document response with a Status field
 *     ?location+<uri>  client redirect response
 *     ?lf              document response with LF line ends
 *
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const char *cmd = argc > 1 ? argv[1] : "env";
  char line[128];

  if (strcmp(cmd, "echo") == 0)
    {
      return webcgi_echo();
    }
  else if (strcmp(cmd, "bytes") == 0 && argc > 2)
    {
      return webcgi_bytes(atol(argv[2]));
    }
  else if (strcmp(cmd, "status") == 0 && argc > 2)
    {
      snprintf(line, sizeof(line), "Content-Type: text/plain\r\n"
               "Status: %s Testlab\r\n\r\nstatus %s\n", argv[2], argv[2]);
      return webcgi_puts(line);
    }
  else if (strcmp(cmd, "location") == 0 && argc > 2)
    {
      snprintf(line, sizeof(line), "Location: %s\r\n\r\n", argv[2]);
      return webcgi_puts(line);
    }
  else if (strcmp(cmd, "lf") == 0)
    {
      return webcgi_puts("Content-Type: text/plain\nX-Testlab: lf\n\nlf\n");
    }

  return webcgi_env(argc, argv);
}
