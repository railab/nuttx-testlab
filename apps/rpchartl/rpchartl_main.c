/****************************************************************************
 * apps/rpchartl/rpchartl_main.c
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

#include <sys/ioctl.h>

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/rpmsg/rpmsg.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define RPCHARTL_BUFLEN    4096
#define RPCHARTL_BURST     50
#define RPCHARTL_TIMEOUT   5000
#define RPCHARTL_SETTLE    500000

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct rpchartl_reader_s
{
  pthread_t thread;
  int fd;
  ssize_t len;
  int error;
  volatile bool done;
  char buf[64];
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static char g_buf[RPCHARTL_BUFLEN];

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int rpchartl_ioctl(FAR const char *cpu, FAR const char *name,
                          int cmd)
{
  struct rpmsg_endpoint_info info;
  char path[32];
  int ret = 0;
  int fd;

  memset(&info, 0, sizeof(info));
  strlcpy(info.name, name, sizeof(info.name));
  info.src = RPMSG_ADDR_ANY;
  info.dst = RPMSG_ADDR_ANY;

  snprintf(path, sizeof(path), "/dev/rpmsg/%s", cpu);
  fd = open(path, O_RDWR);
  if (fd < 0)
    {
      return -errno;
    }

  if (ioctl(fd, cmd, &info) < 0)
    {
      ret = -errno;
    }

  close(fd);
  return ret;
}

static int rpchartl_open(FAR const char *cpu, FAR const char *name)
{
  char path[64];
  int ret;
  int fd;

  ret = rpchartl_ioctl(cpu, name, RPMSG_CREATE_DEV_IOCTL);
  if (ret < 0)
    {
      printf("rpchartl: create %d\n", ret);
      return ret;
    }

  snprintf(path, sizeof(path), "/dev/rpmsg-%s", name);
  fd = open(path, O_RDWR);
  return fd < 0 ? -errno : fd;
}

static int rpchartl_send(int fd, FAR const void *buf, size_t len)
{
  ssize_t n = write(fd, buf, len);

  if (n < 0)
    {
      return -errno;
    }

  return n == (ssize_t)len ? 0 : -EIO;
}

/* poll() for POLLIN, the events seen or a negated errno */

static int rpchartl_wait(int fd, int timeout)
{
  struct pollfd pfd;
  int ret;

  pfd.fd = fd;
  pfd.events = POLLIN;
  pfd.revents = 0;
  ret = poll(&pfd, 1, timeout);
  return ret < 0 ? -errno : (ret == 0 ? 0 : pfd.revents);
}

static ssize_t rpchartl_recv(int fd, FAR void *buf, size_t len)
{
  ssize_t n;
  int ret;

  ret = rpchartl_wait(fd, RPCHARTL_TIMEOUT);
  if (ret <= 0)
    {
      return ret == 0 ? -ETIMEDOUT : ret;
    }

  n = read(fd, buf, len);
  return n < 0 ? -errno : n;
}

/* Echo every message; "two" and "burst" ask for messages of their own */

static int rpchartl_serve(int fd)
{
  ssize_t n;
  int count = 0;
  int ret = 0;
  int i;

  printf("rpchartl: ready\n");
  for (; ; )
    {
      n = read(fd, g_buf, sizeof(g_buf));
      if (n <= 0 || (n == 4 && memcmp(g_buf, "quit", 4) == 0))
        {
          break;
        }

      count++;
      if (n == 3 && memcmp(g_buf, "two", 3) == 0)
        {
          usleep(RPCHARTL_SETTLE);
          ret = rpchartl_send(fd, "AAAA", 4);
          ret = ret < 0 ? ret : rpchartl_send(fd, "BBBBBBBB", 8);
        }
      else if (n == 5 && memcmp(g_buf, "burst", 5) == 0)
        {
          for (i = 0; ret == 0 && i < RPCHARTL_BURST; i++)
            {
              ret = rpchartl_send(fd, g_buf,
                                  snprintf(g_buf, 16, "msg%03d", i));
            }
        }
      else
        {
          ret = rpchartl_send(fd, g_buf, n);
        }

      if (ret < 0)
        {
          return ret;
        }
    }

  printf("rpchartl: served=%d\n", count);
  return 0;
}

static void rpchartl_fill(FAR char *buf, size_t len)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      buf[i] = (char)('a' + (i + len) % 26);
    }
}

/* Three messages in flight, a read buffer large enough for all of them */

static int rpchartl_boundaries(int fd)
{
  static const size_t sizes[] =
    {
      1, 100, 400
    };

  static char expect[400];
  ssize_t n;
  int ret;
  int i;

  for (i = 0; i < 3; i++)
    {
      rpchartl_fill(expect, sizes[i]);
      ret = rpchartl_send(fd, expect, sizes[i]);
      if (ret < 0)
        {
          return ret;
        }
    }

  usleep(RPCHARTL_SETTLE);
  for (i = 0; i < 3; i++)
    {
      n = rpchartl_recv(fd, g_buf, sizeof(g_buf));
      if (n < 0)
        {
          return n;
        }

      rpchartl_fill(expect, sizes[i]);
      printf("rpchartl: len=%zd data=%s\n", n,
             n == (ssize_t)sizes[i] && memcmp(g_buf, expect, n) == 0 ?
             "same" : "differs");
    }

  return 0;
}

static int rpchartl_truncate(int fd)
{
  ssize_t n;
  int ret;
  int i;

  ret = rpchartl_send(fd, "0123456789abcdefghij", 20);
  ret = ret < 0 ? ret : rpchartl_send(fd, "next", 4);
  if (ret < 0)
    {
      return ret;
    }

  usleep(RPCHARTL_SETTLE);
  for (i = 0; i < 2; i++)
    {
      n = rpchartl_recv(fd, g_buf, 8);
      if (n < 0)
        {
          return n;
        }

      printf("rpchartl: read=%.*s\n", (int)n, g_buf);
    }

  printf("rpchartl: left=%d\n", rpchartl_wait(fd, 200));
  return 0;
}

static int rpchartl_nonblock(int fd)
{
  ssize_t n;
  int ret;

  if (fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK) < 0)
    {
      return -errno;
    }

  n = read(fd, g_buf, sizeof(g_buf));
  printf("rpchartl: empty=%d\n", n < 0 ? errno : -(int)n);

  ret = rpchartl_send(fd, "ping", 4);
  if (ret < 0)
    {
      return ret;
    }

  n = rpchartl_recv(fd, g_buf, sizeof(g_buf));
  printf("rpchartl: len=%zd\n", n);
  return 0;
}

static int rpchartl_poll(int fd)
{
  int revents;
  int ret;

  revents = rpchartl_wait(fd, 200);
  printf("rpchartl: before=%d\n", revents);

  ret = rpchartl_send(fd, "ping", 4);
  if (ret < 0)
    {
      return ret;
    }

  revents = rpchartl_wait(fd, RPCHARTL_TIMEOUT);
  printf("rpchartl: ready=%d\n", revents > 0 && (revents & POLLIN) != 0);

  if (read(fd, g_buf, sizeof(g_buf)) != 4)
    {
      return -EIO;
    }

  revents = rpchartl_wait(fd, 200);
  printf("rpchartl: after=%d\n", revents);
  return 0;
}

static FAR void *rpchartl_reader(FAR void *arg)
{
  FAR struct rpchartl_reader_s *r = arg;

  r->len = read(r->fd, r->buf, sizeof(r->buf) - 1);
  r->error = r->len < 0 ? errno : 0;
  r->done = true;
  return NULL;
}

static void rpchartl_signal(int signo)
{
}

/* Wait for a blocked reader, interrupting it if it does not come back */

static bool rpchartl_join(FAR struct rpchartl_reader_s *r)
{
  bool woke;
  int i;

  for (i = 0; i < 30 && !r->done; i++)
    {
      usleep(100000);
    }

  woke = r->done;
  if (!woke)
    {
      pthread_kill(r->thread, SIGUSR1);
    }

  pthread_join(r->thread, NULL);
  return woke;
}

/* Two threads blocked in read() on one descriptor, two messages */

static int rpchartl_readers(int fd)
{
  static struct rpchartl_reader_s r[2];
  int ret;
  int i;

  memset(r, 0, sizeof(r));
  for (i = 0; i < 2; i++)
    {
      r[i].fd = fd;
      if (pthread_create(&r[i].thread, NULL, rpchartl_reader, &r[i]) != 0)
        {
          return -EAGAIN;
        }

      usleep(RPCHARTL_SETTLE);
    }

  ret = rpchartl_send(fd, "two", 3);
  for (i = 0; i < 2; i++)
    {
      if (!rpchartl_join(&r[i]))
        {
          printf("rpchartl: reader=blocked\n");
        }
      else if (r[i].len < 0)
        {
          printf("rpchartl: reader=errno%d\n", r[i].error);
        }
      else
        {
          printf("rpchartl: reader=%d:%.*s\n", (int)r[i].len,
                 (int)r[i].len, r[i].buf);
        }
    }

  return ret;
}

static int rpchartl_burst(int fd)
{
  char expect[16];
  ssize_t n;
  int good = 0;
  int ret;
  int i;

  ret = rpchartl_send(fd, "burst", 5);
  if (ret < 0)
    {
      return ret;
    }

  usleep(RPCHARTL_SETTLE);
  for (i = 0; i < RPCHARTL_BURST; i++)
    {
      n = rpchartl_recv(fd, g_buf, sizeof(g_buf));
      if (n < 0)
        {
          break;
        }

      if (n == snprintf(expect, sizeof(expect), "msg%03d", i) &&
          memcmp(g_buf, expect, n) == 0)
        {
          good++;
        }
    }

  printf("rpchartl: inorder=%d\n", good);
  return 0;
}

/* A message that no rpmsg buffer can hold, then a small one */

static int rpchartl_oversize(int fd)
{
  ssize_t n;
  int ret;

  rpchartl_fill(g_buf, sizeof(g_buf));
  n = write(fd, g_buf, sizeof(g_buf));
  printf("rpchartl: write=%zd errno=%d\n", n, n < 0 ? errno : 0);

  ret = rpchartl_send(fd, "ping", 4);
  if (ret < 0)
    {
      return ret;
    }

  n = rpchartl_recv(fd, g_buf, sizeof(g_buf));
  printf("rpchartl: len=%zd\n", n);
  return 0;
}

/* Destroy the endpoint while a thread is blocked in read() */

static int rpchartl_destroy(int fd, FAR const char *name)
{
  static struct rpchartl_reader_s r;
  char path[64];

  memset(&r, 0, sizeof(r));
  r.fd = fd;
  if (pthread_create(&r.thread, NULL, rpchartl_reader, &r) != 0)
    {
      return -EAGAIN;
    }

  usleep(RPCHARTL_SETTLE);
  if (ioctl(fd, RPMSG_DESTROY_EPT_IOCTL, 0) < 0)
    {
      return -errno;
    }

  if (rpchartl_join(&r))
    {
      printf("rpchartl: reader=errno%d\n", r.error);
    }
  else
    {
      printf("rpchartl: reader=blocked\n");
    }

  snprintf(path, sizeof(path), "/dev/rpmsg-%s", name);
  printf("rpchartl: node=%s\n", access(path, F_OK) == 0 ? "there" : "gone");
  return 0;
}

static void rpchartl_usage(void)
{
  fprintf(stderr,
          "usage: rpchartl <cpu> <name> serve|boundaries|truncate|nonblock|"
          "poll|readers|burst|oversize|destroy|release\n");
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  struct sigaction sa;
  FAR const char *cpu;
  FAR const char *name;
  FAR const char *mode;
  int ret = -EINVAL;
  int fd;

  if (argc != 4)
    {
      rpchartl_usage();
      return EXIT_FAILURE;
    }

  cpu = argv[1];
  name = argv[2];
  mode = argv[3];

  memset(&sa, 0, sizeof(sa));
  sa.sa_handler = rpchartl_signal;
  sigaction(SIGUSR1, &sa, NULL);

  if (strcmp(mode, "release") == 0)
    {
      char path[64];

      ret = rpchartl_ioctl(cpu, name, RPMSG_RELEASE_DEV_IOCTL);
      snprintf(path, sizeof(path), "/dev/rpmsg-%s", name);
      usleep(RPCHARTL_SETTLE);
      printf("rpchartl: node=%s\n",
             access(path, F_OK) == 0 ? "there" : "gone");
      goto out;
    }

  fd = rpchartl_open(cpu, name);
  if (fd < 0)
    {
      ret = fd;
      goto out;
    }

  if (strcmp(mode, "serve") == 0)
    {
      ret = rpchartl_serve(fd);
    }
  else
    {
      /* Let the two endpoints bind */

      usleep(RPCHARTL_SETTLE);
      if (strcmp(mode, "boundaries") == 0)
        {
          ret = rpchartl_boundaries(fd);
        }
      else if (strcmp(mode, "truncate") == 0)
        {
          ret = rpchartl_truncate(fd);
        }
      else if (strcmp(mode, "nonblock") == 0)
        {
          ret = rpchartl_nonblock(fd);
        }
      else if (strcmp(mode, "poll") == 0)
        {
          ret = rpchartl_poll(fd);
        }
      else if (strcmp(mode, "readers") == 0)
        {
          ret = rpchartl_readers(fd);
        }
      else if (strcmp(mode, "burst") == 0)
        {
          ret = rpchartl_burst(fd);
        }
      else if (strcmp(mode, "oversize") == 0)
        {
          ret = rpchartl_oversize(fd);
        }
      else if (strcmp(mode, "destroy") == 0)
        {
          ret = rpchartl_destroy(fd, name);
        }
      else
        {
          rpchartl_usage();
        }

      if (strcmp(mode, "destroy") != 0)
        {
          rpchartl_send(fd, "quit", 4);
        }
    }

  close(fd);

out:
  if (ret < 0)
    {
      printf("rpchartl: FAIL %s errno=%d\n", mode, -ret);
      return EXIT_FAILURE;
    }

  printf("rpchartl: PASS %s\n", mode);
  return EXIT_SUCCESS;
}
