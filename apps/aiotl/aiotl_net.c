/****************************************************************************
 * apps/aiotl/aiotl_net.c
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

/* Asynchronous I/O on a TCP connection to the host */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NBUFS           4

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int tcp_connect(FAR const char *addr, FAR const char *port)
{
  struct sockaddr_in sin;
  int sd;

  memset(&sin, 0, sizeof(sin));
  sin.sin_family = AF_INET;
  sin.sin_port   = htons(atoi(port));
  inet_pton(AF_INET, addr, &sin.sin_addr);
  sd = socket(AF_INET, SOCK_STREAM, 0);
  if (sd >= 0 &&
      connect(sd, (FAR struct sockaddr *)&sin, sizeof(sin)) < 0)
    {
      close(sd);
      return -1;
    }

  return sd;
}

/* Wait for the end of a request; return its return status, else -1 */

static ssize_t finish(FAR struct aiocb *cb)
{
  if (aiotl_wait(cb, AIOTL_WAIT * 1000) != 0)
    {
      return -1;
    }

  return aio_return(cb);
}

/* Start a read of the silent connection, then send "GO" with aio_write():
 * the host answers now
 */

static int start_read(int sd)
{
  static char go[] = "GO";
  int err;

  aiotl_init(&g_cb[0], sd, g_buf[0], AIOTL_BLOCK, 0);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
  err = aiotl_wait(&g_cb[0], 300);
  CHECK(err == EINPROGRESS, "status without data %d", err);

  aiotl_init(&g_cb[NBUFS], sd, go, 2, 0);
  CHECK(aio_write(&g_cb[NBUFS]) == 0, "aio_write %d", errno);
  CHECK(finish(&g_cb[NBUFS]) == 2, "write status %d",
        aio_error(&g_cb[NBUFS]));
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Socket to file until the end of the stream, then file to socket */

int case_tcp_copy(int argc, FAR char **argv)
{
  off_t total = 0;
  off_t sent = 0;
  ssize_t n;
  ssize_t m;
  int fd;
  int i;
  int sd;

  CHECK(argc == 2, "usage: tcp_copy <address> <port>");
  sd = tcp_connect(argv[0], argv[1]);
  CHECK(sd >= 0, "connect %d", errno);
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  if (start_read(sd) != EXIT_SUCCESS)
    {
      shutdown(sd, SHUT_RDWR);
      return EXIT_FAILURE;
    }

  /* g_cb[i] reads the socket, g_cb[NBUFS + i] writes g_buf[i] */

  aiotl_init(&g_cb[NBUFS], -1, NULL, 0, 0);
  for (i = 0; ; i = (i + 1) % NBUFS)
    {
      n = finish(&g_cb[i]);
      CHECK(n >= 0, "socket read at %ld status %d", (long)total,
            aio_error(&g_cb[i]));
      if (n == 0)
        {
          break;
        }

      aiotl_init(&g_cb[NBUFS + i], fd, g_buf[i], n, total);
      CHECK(aio_write(&g_cb[NBUFS + i]) == 0, "file aio_write %d", errno);
      total += n;

      /* The next buffer is free when its last write is done */

      m = (i + 1) % NBUFS;
      if (g_cb[NBUFS + m].aio_nbytes > 0)
        {
          CHECK(finish(&g_cb[NBUFS + m]) ==
                (ssize_t)g_cb[NBUFS + m].aio_nbytes, "file write");
        }

      aiotl_init(&g_cb[m], sd, g_buf[m], AIOTL_BLOCK, 0);
      CHECK(aio_read(&g_cb[m]) == 0, "aio_read %d", errno);
    }

  for (i = 0; i < NBUFS; i++)
    {
      aiotl_wait(&g_cb[NBUFS + i], AIOTL_WAIT * 1000);
    }

  while (sent < total)
    {
      aiotl_init(&g_cb[0], fd, g_buf[0], AIOTL_BLOCK, sent);
      CHECK(aio_read(&g_cb[0]) == 0, "file aio_read %d", errno);
      n = finish(&g_cb[0]);
      CHECK(n > 0, "file read at %ld", (long)sent);
      aiotl_init(&g_cb[1], sd, g_buf[0], n, 0);
      CHECK(aio_write(&g_cb[1]) == 0, "socket aio_write %d", errno);
      m = finish(&g_cb[1]);
      CHECK(m > 0 && m <= n, "socket write at %ld of %ld status %d",
            (long)sent, (long)total, aio_error(&g_cb[1]));
      sent += m;
    }

  close(fd);
  close(sd);
  return EXIT_SUCCESS;
}

/* The host resets the connection with a read in progress */

int case_tcp_reset(int argc, FAR char **argv)
{
  ssize_t ret;
  int err;
  int sd;

  CHECK(argc == 2, "usage: tcp_reset <address> <port>");
  sd = tcp_connect(argv[0], argv[1]);
  CHECK(sd >= 0, "connect %d", errno);
  if (start_read(sd) != EXIT_SUCCESS)
    {
      shutdown(sd, SHUT_RDWR);
      return EXIT_FAILURE;
    }

  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  ret = aio_return(&g_cb[0]);
  close(sd);
  CHECK(err == ECONNRESET && ret == -1, "aio_error %d aio_return %zd", err,
        ret);
  return EXIT_SUCCESS;
}
