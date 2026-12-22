/****************************************************************************
 * apps/gsmtl/gsmtl_main.c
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

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define GSMTL_PORTS    3
#define GSMTL_HEAD     64
#define GSMTL_CHUNK    64
#define GSMTL_LINE     32
#define GSMTL_IDLE_MS  (120 * 1000)

#define GSMTL_FNV_INIT  2166136261u
#define GSMTL_FNV_PRIME 16777619u

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct gsmtl_port_s
{
  size_t count;                 /* Bytes received */
  uint32_t sum;                 /* FNV-1a of the bytes received */
  uint8_t head[GSMTL_HEAD];     /* First bytes received */
  size_t pending;               /* Pattern bytes left to write */
  size_t offset;                /* Pattern offset of the next byte */
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static struct gsmtl_port_s g_port[GSMTL_PORTS];
static struct pollfd g_pfd[GSMTL_PORTS + 1];

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int gsmtl_open(FAR const char *path)
{
  struct termios tio;
  int fd;

  fd = open(path, O_RDWR | O_NONBLOCK);
  if (fd < 0)
    {
      return -1;
    }

  if (tcgetattr(fd, &tio) < 0)
    {
      close(fd);
      return -1;
    }

  cfmakeraw(&tio);
  if (tcsetattr(fd, TCSANOW, &tio) < 0)
    {
      close(fd);
      return -1;
    }

  return fd;
}

static void gsmtl_receive(int idx)
{
  FAR struct gsmtl_port_s *port = &g_port[idx];
  uint8_t buf[GSMTL_CHUNK];
  ssize_t nbytes;
  ssize_t i;

  nbytes = read(g_pfd[idx + 1].fd, buf, sizeof(buf));
  for (i = 0; i < nbytes; i++)
    {
      if (port->count < GSMTL_HEAD)
        {
          port->head[port->count] = buf[i];
        }

      port->sum = (port->sum ^ buf[i]) * GSMTL_FNV_PRIME;
      port->count++;
    }
}

static void gsmtl_send(int idx)
{
  FAR struct gsmtl_port_s *port = &g_port[idx];
  uint8_t buf[GSMTL_CHUNK];
  ssize_t nbytes;
  size_t len;
  size_t i;

  len = port->pending < sizeof(buf) ? port->pending : sizeof(buf);
  for (i = 0; i < len; i++)
    {
      buf[i] = (uint8_t)((port->offset + i) * 7 + 13);
    }

  nbytes = write(g_pfd[idx + 1].fd, buf, len);
  if (nbytes > 0)
    {
      port->offset  += nbytes;
      port->pending -= nbytes;
    }

  if (port->pending == 0)
    {
      g_pfd[idx + 1].events &= ~POLLOUT;
    }
}

static void gsmtl_status(FAR const char *what, int nports)
{
  size_t i;
  int idx;

  printf("gsmtl: PASS %s", what);
  for (idx = 0; idx < nports; idx++)
    {
      FAR struct gsmtl_port_s *port = &g_port[idx];
      size_t len = port->count < GSMTL_HEAD ? port->count : GSMTL_HEAD;

      printf(" p%d=%zu:%08lx:", idx + 1, port->count,
             (unsigned long)port->sum);
      for (i = 0; i < len; i++)
        {
          printf("%02x", port->head[i]);
        }
    }

  printf("\n");
  fflush(stdout);
}

/* Run one console command, return 1 to quit */

static int gsmtl_command(FAR const char *line, int nports)
{
  unsigned long len;
  int idx;

  if (strcmp(line, "q") == 0)
    {
      gsmtl_status("quit", nports);
      return 1;
    }

  if (strcmp(line, "s") == 0)
    {
      gsmtl_status("status", nports);
    }
  else if (sscanf(line, "w %d %lu", &idx, &len) == 2 &&
           idx >= 1 && idx <= nports)
    {
      g_port[idx - 1].pending += len;
      g_pfd[idx].events |= POLLOUT;
      printf("gsmtl: queued\n");
      fflush(stdout);
    }

  return 0;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  char line[GSMTL_LINE];
  size_t used = 0;
  int nports = argc - 1;
  int ret = EXIT_FAILURE;
  char c;
  int i;

  if (nports < 1 || nports > GSMTL_PORTS)
    {
      printf("gsmtl: FAIL usage: gsmtl <dev> [<dev> [<dev>]]\n");
      return EXIT_FAILURE;
    }

  memset(g_port, 0, sizeof(g_port));
  g_pfd[0].fd = STDIN_FILENO;
  g_pfd[0].events = POLLIN;

  for (i = 0; i < nports; i++)
    {
      g_port[i].sum = GSMTL_FNV_INIT;
      g_pfd[i + 1].events = POLLIN;
      g_pfd[i + 1].fd = gsmtl_open(argv[i + 1]);
      if (g_pfd[i + 1].fd < 0)
        {
          printf("gsmtl: FAIL open %s errno=%d\n", argv[i + 1], errno);
          nports = i;
          goto out;
        }
    }

  printf("gsmtl: ready\n");
  fflush(stdout);

  for (; ; )
    {
      if (poll(g_pfd, nports + 1, GSMTL_IDLE_MS) <= 0)
        {
          printf("gsmtl: FAIL idle\n");
          break;
        }

      for (i = 0; i < nports; i++)
        {
          if (g_pfd[i + 1].revents & POLLIN)
            {
              gsmtl_receive(i);
            }

          if (g_pfd[i + 1].revents & POLLOUT)
            {
              gsmtl_send(i);
            }
        }

      if ((g_pfd[0].revents & POLLIN) == 0 ||
          read(STDIN_FILENO, &c, 1) != 1)
        {
          continue;
        }

      if (c != '\n' && c != '\r')
        {
          if (used < sizeof(line) - 1)
            {
              line[used++] = c;
            }

          continue;
        }

      line[used] = '\0';
      used = 0;
      if (gsmtl_command(line, nports) != 0)
        {
          ret = EXIT_SUCCESS;
          break;
        }
    }

out:
  for (i = 0; i < nports; i++)
    {
      close(g_pfd[i + 1].fd);
    }

  return ret;
}
