/****************************************************************************
 * apps/sertl/sertl_main.c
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

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define SERTL_COUNT_DEFAULT   256
#define SERTL_TIMEOUT_DEFAULT 10
#define SERTL_BUFSIZE         64
#define SERTL_CHUNK           256
#define SERTL_FLOOD_MAX       (1024 * 1024)
#define SERTL_IDLE_MS         500
#define SERTL_MARKER          0xff

/* Bytes per second of a 115200 baud 8N1 line */

#define SERTL_LINE_RATE       11520

/* Threads that can wait in poll() on one serial device */

#define SERTL_NPOLLERS        CONFIG_SERIAL_NPOLLWAITERS
#define SERTL_BLOCKED_MS      5000

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct sertl_args_s
{
  FAR const char *dev;
  FAR const char *check;
  FAR const char *iflags;
  FAR const char *oflags;
  FAR const char *hex;
  size_t count;
  int timeout;
  int vmin;
  int vtime;
  int waitms;
};

struct sertl_guard_s
{
  pthread_t thread;
  pthread_t target;
  pthread_mutex_t lock;
  pthread_cond_t cond;
  bool stop;
  int ms;
};

struct sertl_poller_s
{
  pthread_t thread;
  volatile pid_t tid;
  int fd;
  int timeout;
  int ret;
  int err;
  short revents;
};

struct sertl_writer_s
{
  int fd;
  size_t count;
  size_t written;
  bool paced;
  int err;
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void sertl_usage(FAR const char *progname)
{
  printf("Usage: %s [-c check] [-n bytes] [-t sec] [-M min] [-T time]\n"
         "  [-w ms] [-i iflags] [-o oflags] [-x hex] <dev>\n"
         "checks: echo vtime imap omap iflush oflush ioflush flushinval\n"
         "  nbread nbwrite tx rx duplex pollwr pollers pollover\n",
         progname);
}

static int sertl_elapsed_ms(FAR const struct timespec *start)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (int)((now.tv_sec - start->tv_sec) * 1000 +
               (now.tv_nsec - start->tv_nsec) / 1000000);
}

static void sertl_ready(FAR const char *dev)
{
  printf("sertl: ready dev=%s\n", dev);
  fflush(stdout);
}

static int sertl_set_nonblock(int fd, bool nonblock)
{
  int flags = fcntl(fd, F_GETFL);

  if (flags < 0)
    {
      return -1;
    }

  flags = nonblock ? (flags | O_NONBLOCK) : (flags & ~O_NONBLOCK);
  return fcntl(fd, F_SETFL, flags);
}

/* Echo every received byte back until count bytes were echoed */

static int sertl_echo(int fd, FAR const struct sertl_args_s *args)
{
  struct timespec start;
  struct pollfd pfd;
  char buf[SERTL_BUFSIZE];
  size_t rx = 0;
  ssize_t nbytes;
  int remain;

  sertl_ready(args->dev);
  clock_gettime(CLOCK_MONOTONIC, &start);

  while (rx < args->count)
    {
      remain = args->timeout * 1000 - sertl_elapsed_ms(&start);
      if (remain <= 0)
        {
          break;
        }

      pfd.fd      = fd;
      pfd.events  = POLLIN;
      pfd.revents = 0;
      if (poll(&pfd, 1, remain) <= 0)
        {
          continue;
        }

      nbytes = read(fd, buf, sizeof(buf));
      if (nbytes <= 0)
        {
          break;
        }

      if (write(fd, buf, nbytes) != nbytes)
        {
          printf("sertl: FAIL dev=%s write errno=%d rx=%zu\n", args->dev,
                 errno, rx);
          return EXIT_FAILURE;
        }

      rx += nbytes;
    }

  printf("sertl: %s dev=%s rx=%zu\n", rx == args->count ? "PASS" : "FAIL",
         args->dev, rx);
  return rx == args->count ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Byte patterns: node to host, node flood (below the marker) and host to
 * node.
 */

static uint8_t sertl_node_pat(size_t i)
{
  return (uint8_t)(i * 7 + 13);
}

static uint8_t sertl_flood_pat(size_t i)
{
  return (uint8_t)((i * 7 + 13) & 0x7f);
}

static uint8_t sertl_host_pat(size_t i)
{
  return (uint8_t)(i * 11 + 5);
}

static void sertl_hex(FAR const uint8_t *buf, size_t len)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      printf("%02x", buf[i]);
    }
}

static void sertl_sigusr1(int signo)
{
  /* Only interrupts a blocked read() */
}

static FAR void *sertl_guard_main(FAR void *arg)
{
  FAR struct sertl_guard_s *guard = arg;
  struct timespec abstime;
  int ret = 0;

  clock_gettime(CLOCK_REALTIME, &abstime);
  abstime.tv_sec  += guard->ms / 1000;
  abstime.tv_nsec += (guard->ms % 1000) * 1000000;
  if (abstime.tv_nsec >= 1000000000)
    {
      abstime.tv_sec++;
      abstime.tv_nsec -= 1000000000;
    }

  pthread_mutex_lock(&guard->lock);
  while (!guard->stop && ret != ETIMEDOUT)
    {
      ret = pthread_cond_timedwait(&guard->cond, &guard->lock, &abstime);
    }

  if (!guard->stop)
    {
      pthread_kill(guard->target, SIGUSR1);
    }

  pthread_mutex_unlock(&guard->lock);
  return NULL;
}

/* Interrupt the calling thread with SIGUSR1 after ms milliseconds, so that
 * a read() that does not return fails with EINTR.
 */

static void sertl_guard_start(FAR struct sertl_guard_s *guard, int ms)
{
  struct sigaction act;

  memset(&act, 0, sizeof(act));
  act.sa_handler = sertl_sigusr1;
  sigemptyset(&act.sa_mask);
  sigaction(SIGUSR1, &act, NULL);

  guard->target = pthread_self();
  guard->stop   = false;
  guard->ms     = ms;
  pthread_mutex_init(&guard->lock, NULL);
  pthread_cond_init(&guard->cond, NULL);
  pthread_create(&guard->thread, NULL, sertl_guard_main, guard);
}

static void sertl_guard_stop(FAR struct sertl_guard_s *guard)
{
  pthread_mutex_lock(&guard->lock);
  guard->stop = true;
  pthread_cond_signal(&guard->cond);
  pthread_mutex_unlock(&guard->lock);
  pthread_join(guard->thread, NULL);
  pthread_cond_destroy(&guard->cond);
  pthread_mutex_destroy(&guard->lock);
}

/* No input or output processing, VMIN 1, VTIME 0 */

static int sertl_raw(int fd)
{
  struct termios tio;

  if (tcgetattr(fd, &tio) < 0)
    {
      return -1;
    }

  cfmakeraw(&tio);
  tio.c_cc[VMIN]  = 1;
  tio.c_cc[VTIME] = 0;
  return tcsetattr(fd, TCSANOW, &tio);
}

static int sertl_parse_flags(FAR const char *list, FAR tcflag_t *flags)
{
  char buf[64];
  FAR char *save;
  FAR char *tok;

  *flags = 0;
  if (list == NULL || strcmp(list, "none") == 0)
    {
      return 0;
    }

  strlcpy(buf, list, sizeof(buf));
  for (tok = strtok_r(buf, ",", &save); tok != NULL;
       tok = strtok_r(NULL, ",", &save))
    {
      if (strcmp(tok, "icrnl") == 0)
        {
          *flags |= ICRNL;
        }
      else if (strcmp(tok, "inlcr") == 0)
        {
          *flags |= INLCR;
        }
      else if (strcmp(tok, "igncr") == 0)
        {
          *flags |= IGNCR;
        }
      else if (strcmp(tok, "opost") == 0)
        {
          *flags |= OPOST;
        }
      else if (strcmp(tok, "onlcr") == 0)
        {
          *flags |= ONLCR;
        }
      else
        {
          return -1;
        }
    }

  return 0;
}

/* One read() with the given VMIN and VTIME, timed from the call */

static int sertl_vtime(int fd, FAR const struct sertl_args_s *args)
{
  struct sertl_guard_s guard;
  struct timespec start;
  struct termios tio;
  uint8_t buf[SERTL_BUFSIZE];
  ssize_t nbytes;
  int err;
  int ms;

  if (tcgetattr(fd, &tio) < 0)
    {
      printf("sertl: FAIL vtime tcgetattr errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  tio.c_cc[VMIN]  = args->vmin;
  tio.c_cc[VTIME] = args->vtime;
  if (tcsetattr(fd, TCSANOW, &tio) < 0 || tcflush(fd, TCIFLUSH) < 0)
    {
      printf("sertl: FAIL vtime tcsetattr errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  if (args->waitms > 0)
    {
      usleep(args->waitms * 1000);
    }

  sertl_guard_start(&guard, args->timeout * 1000);
  clock_gettime(CLOCK_MONOTONIC, &start);
  nbytes = read(fd, buf, sizeof(buf));
  err    = errno;
  ms     = sertl_elapsed_ms(&start);
  sertl_guard_stop(&guard);

  if (nbytes < 0)
    {
      printf("sertl: FAIL vtime errno=%d ms=%d\n", err, ms);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS vtime n=%zd ms=%d data=", nbytes, ms);
  sertl_hex(buf, nbytes);
  printf("\n");
  return EXIT_SUCCESS;
}

/* Read with the given input modes until the line is idle */

static int sertl_imap(int fd, FAR const struct sertl_args_s *args)
{
  struct termios tio;
  struct pollfd pfd;
  uint8_t buf[SERTL_BUFSIZE];
  tcflag_t flags;
  size_t len = 0;
  ssize_t nbytes;
  int wait = args->timeout * 1000;

  if (sertl_parse_flags(args->iflags, &flags) < 0 ||
      tcgetattr(fd, &tio) < 0)
    {
      printf("sertl: FAIL imap flags=%s\n", args->iflags);
      return EXIT_FAILURE;
    }

  tio.c_iflag |= flags;
  if (tcsetattr(fd, TCSANOW, &tio) < 0)
    {
      printf("sertl: FAIL imap tcsetattr errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  while (len < sizeof(buf))
    {
      pfd.fd      = fd;
      pfd.events  = POLLIN;
      pfd.revents = 0;
      if (poll(&pfd, 1, wait) <= 0)
        {
          break;
        }

      nbytes = read(fd, buf + len, sizeof(buf) - len);
      if (nbytes <= 0)
        {
          break;
        }

      len += nbytes;
      wait = SERTL_IDLE_MS;
    }

  printf("sertl: PASS imap n=%zu data=", len);
  sertl_hex(buf, len);
  printf("\n");
  return EXIT_SUCCESS;
}

/* Write the -x bytes with the given output modes */

static int sertl_omap(int fd, FAR const struct sertl_args_s *args)
{
  struct termios tio;
  uint8_t buf[SERTL_BUFSIZE];
  tcflag_t flags;
  size_t len = 0;
  ssize_t nbytes;
  unsigned int byte;

  if (sertl_parse_flags(args->oflags, &flags) < 0 || args->hex == NULL ||
      tcgetattr(fd, &tio) < 0)
    {
      printf("sertl: FAIL omap flags=%s\n", args->oflags);
      return EXIT_FAILURE;
    }

  while (len < sizeof(buf) && args->hex[2 * len] != '\0' &&
         sscanf(args->hex + 2 * len, "%2x", &byte) == 1)
    {
      buf[len++] = (uint8_t)byte;
    }

  tio.c_oflag = flags;
  if (tcsetattr(fd, TCSANOW, &tio) < 0)
    {
      printf("sertl: FAIL omap tcsetattr errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  nbytes = write(fd, buf, len);
  if (nbytes < 0 || tcdrain(fd) < 0)
    {
      printf("sertl: FAIL omap errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS omap n=%zd\n", nbytes);
  return EXIT_SUCCESS;
}

/* Read one byte, giving up after the timeout */

static int sertl_read_byte(int fd, int timeout, FAR uint8_t *byte)
{
  struct sertl_guard_s guard;
  ssize_t nbytes;

  sertl_guard_start(&guard, timeout * 1000);
  nbytes = read(fd, byte, 1);
  sertl_guard_stop(&guard);
  return nbytes == 1 ? 0 : -1;
}

/* Discard the bytes the host sent, then read the next one */

static int sertl_iflush(int fd, FAR const struct sertl_args_s *args)
{
  uint8_t byte;

  sertl_ready(args->dev);
  usleep(args->waitms * 1000);
  if (tcflush(fd, TCIFLUSH) < 0)
    {
      printf("sertl: FAIL iflush errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  printf("sertl: flushed\n");
  fflush(stdout);
  if (sertl_read_byte(fd, args->timeout, &byte) < 0)
    {
      printf("sertl: FAIL iflush read errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS iflush byte=%02x\n", byte);
  return EXIT_SUCCESS;
}

/* Fill the output queue with O_NONBLOCK writes until EAGAIN.  Returns the
 * number of bytes written, or -1 on any other error or if the queue does
 * not fill.  maxms is the longest write() call, partial the number of
 * short writes.
 */

static ssize_t sertl_flood(int fd, int timeout, FAR int *maxms,
                           FAR int *partial)
{
  struct timespec start;
  struct timespec call;
  uint8_t buf[SERTL_CHUNK];
  size_t written = 0;
  ssize_t nbytes;
  size_t i;
  int ms;

  *maxms   = 0;
  *partial = 0;
  clock_gettime(CLOCK_MONOTONIC, &start);
  while (written < SERTL_FLOOD_MAX &&
         sertl_elapsed_ms(&start) < timeout * 1000)
    {
      for (i = 0; i < sizeof(buf); i++)
        {
          buf[i] = sertl_flood_pat(written + i);
        }

      clock_gettime(CLOCK_MONOTONIC, &call);
      nbytes = write(fd, buf, sizeof(buf));
      ms     = sertl_elapsed_ms(&call);
      *maxms = ms > *maxms ? ms : *maxms;
      if (nbytes < 0)
        {
          return errno == EAGAIN ? (ssize_t)written : -1;
        }

      if (nbytes < (ssize_t)sizeof(buf))
        {
          (*partial)++;
        }

      written += nbytes;
    }

  printf("sertl: flood no EAGAIN written=%zu partial=%d maxms=%d ms=%d\n",
         written, *partial, *maxms, sertl_elapsed_ms(&start));
  errno = ENOSPC;
  return -1;
}

/* Fill the output queue, flush it (and the input queue for TCIOFLUSH),
 * then write the marker.
 */

static int sertl_oflush(int fd, FAR const struct sertl_args_s *args,
                        int selector)
{
  FAR const char *name = selector == TCIOFLUSH ? "ioflush" : "oflush";
  uint8_t marker = SERTL_MARKER;
  uint8_t byte;
  ssize_t written;
  int partial;
  int maxms;

  if (sertl_set_nonblock(fd, true) < 0)
    {
      printf("sertl: FAIL %s fcntl errno=%d\n", name, errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  if (args->waitms > 0)
    {
      usleep(args->waitms * 1000);
    }

  written = sertl_flood(fd, args->timeout, &maxms, &partial);
  if (written < 0)
    {
      printf("sertl: FAIL %s flood errno=%d\n", name, errno);
      return EXIT_FAILURE;
    }

  if (tcflush(fd, selector) < 0)
    {
      printf("sertl: FAIL %s errno=%d\n", name, errno);
      return EXIT_FAILURE;
    }

  sertl_set_nonblock(fd, false);
  printf("sertl: flushed written=%zd\n", written);
  fflush(stdout);

  /* Wait for the host to start reading */

  if (sertl_read_byte(fd, args->timeout, &byte) < 0)
    {
      printf("sertl: FAIL %s go errno=%d\n", name, errno);
      return EXIT_FAILURE;
    }

  if (write(fd, &marker, 1) != 1 || tcdrain(fd) < 0)
    {
      printf("sertl: FAIL %s marker errno=%d\n", name, errno);
      return EXIT_FAILURE;
    }

  if (selector != TCIOFLUSH)
    {
      printf("sertl: PASS oflush written=%zd\n", written);
      return EXIT_SUCCESS;
    }

  if (sertl_read_byte(fd, args->timeout, &byte) < 0)
    {
      printf("sertl: FAIL ioflush read errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS ioflush written=%zd byte=%02x\n", written, byte);
  return EXIT_SUCCESS;
}

/* tcflush() with a selector that is none of TCIFLUSH, TCOFLUSH and
 * TCIOFLUSH must fail with EINVAL.
 */

static int sertl_flushinval(int fd)
{
  int selector = TCIFLUSH + TCOFLUSH + TCIOFLUSH + 100;
  int ret;
  int err;

  ret = tcflush(fd, selector);
  err = errno;
  if (ret == -1 && err == EINVAL)
    {
      printf("sertl: PASS flushinval\n");
      return EXIT_SUCCESS;
    }

  printf("sertl: FAIL flushinval ret=%d errno=%d\n", ret,
         ret < 0 ? err : 0);
  return EXIT_FAILURE;
}

/* O_NONBLOCK read() of an empty queue, then of the bytes the host sent */

static int sertl_nbread(int fd, FAR const struct sertl_args_s *args)
{
  uint8_t buf[SERTL_BUFSIZE];
  struct pollfd pfd;
  ssize_t empty;
  ssize_t nbytes;
  int err = 0;

  if (sertl_set_nonblock(fd, true) < 0 || tcflush(fd, TCIFLUSH) < 0)
    {
      printf("sertl: FAIL nbread setup errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  empty = read(fd, buf, sizeof(buf));
  if (empty < 0)
    {
      err = errno;
    }

  sertl_ready(args->dev);
  pfd.fd      = fd;
  pfd.events  = POLLIN;
  pfd.revents = 0;
  poll(&pfd, 1, args->timeout * 1000);
  usleep(args->waitms * 1000);
  nbytes = read(fd, buf, sizeof(buf));
  if (nbytes < 0)
    {
      printf("sertl: FAIL nbread empty=%zd errno=%d read errno=%d\n",
             empty, err, errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS nbread empty=%zd errno=%d n=%zd data=", empty, err,
         nbytes);
  sertl_hex(buf, nbytes);
  printf("\n");
  return EXIT_SUCCESS;
}

/* O_NONBLOCK writes until the output queue is full */

static int sertl_nbwrite(int fd, FAR const struct sertl_args_s *args)
{
  ssize_t written;
  int partial;
  int maxms;

  if (sertl_set_nonblock(fd, true) < 0)
    {
      printf("sertl: FAIL nbwrite fcntl errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  written = sertl_flood(fd, args->timeout, &maxms, &partial);
  if (written < 0)
    {
      printf("sertl: FAIL nbwrite errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS nbwrite written=%zd partial=%d maxms=%d\n", written,
         partial, maxms);
  fflush(stdout);

  /* Keep the device open until the host has read everything */

  sertl_set_nonblock(fd, false);
  tcdrain(fd);
  return EXIT_SUCCESS;
}

/* Blocking write of count node pattern bytes, optionally no faster than
 * SERTL_LINE_RATE.
 */

static int sertl_write_pat(int fd, size_t count, bool paced,
                           FAR size_t *written)
{
  struct timespec start;
  uint8_t buf[SERTL_CHUNK];
  ssize_t nbytes;
  size_t len;
  size_t i;
  int ahead;

  *written = 0;
  clock_gettime(CLOCK_MONOTONIC, &start);
  while (*written < count)
    {
      len = count - *written;
      len = len < sizeof(buf) ? len : sizeof(buf);
      for (i = 0; i < len; i++)
        {
          buf[i] = sertl_node_pat(*written + i);
        }

      nbytes = write(fd, buf, len);
      if (nbytes <= 0)
        {
          return -1;
        }

      *written += nbytes;
      if (paced)
        {
          ahead = (int)(*written * 1000 / SERTL_LINE_RATE) -
                  sertl_elapsed_ms(&start);
          if (ahead > 0)
            {
              usleep(ahead * 1000);
            }
        }
    }

  return 0;
}

static FAR void *sertl_writer_main(FAR void *arg)
{
  FAR struct sertl_writer_s *writer = arg;

  if (sertl_write_pat(writer->fd, writer->count, writer->paced,
                      &writer->written) < 0)
    {
      writer->err = errno;
    }

  return NULL;
}

/* Read count host pattern bytes; bad is the offset of the first wrong
 * byte, or -1.
 */

static int sertl_read_pat(int fd, size_t count, int timeout,
                          FAR size_t *rx, FAR ssize_t *bad)
{
  struct timespec start;
  struct pollfd pfd;
  uint8_t buf[SERTL_BUFSIZE];
  ssize_t nbytes;
  ssize_t i;
  int remain;

  *rx  = 0;
  *bad = -1;
  clock_gettime(CLOCK_MONOTONIC, &start);
  while (*rx < count)
    {
      remain = timeout * 1000 - sertl_elapsed_ms(&start);
      if (remain <= 0)
        {
          return -1;
        }

      pfd.fd      = fd;
      pfd.events  = POLLIN;
      pfd.revents = 0;
      if (poll(&pfd, 1, remain) <= 0)
        {
          continue;
        }

      nbytes = read(fd, buf, sizeof(buf));
      if (nbytes <= 0)
        {
          return -1;
        }

      for (i = 0; i < nbytes && *bad < 0; i++)
        {
          if (buf[i] != sertl_host_pat(*rx + i))
            {
              *bad = *rx + i;
            }
        }

      *rx += nbytes;
    }

  return *bad < 0 ? 0 : -1;
}

static int sertl_tx(int fd, FAR const struct sertl_args_s *args)
{
  struct timespec start;
  size_t written;

  sertl_ready(args->dev);
  clock_gettime(CLOCK_MONOTONIC, &start);
  if (sertl_write_pat(fd, args->count, false, &written) < 0 ||
      tcdrain(fd) < 0)
    {
      printf("sertl: FAIL tx n=%zu errno=%d\n", written, errno);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS tx n=%zu ms=%d\n", written,
         sertl_elapsed_ms(&start));
  return EXIT_SUCCESS;
}

static int sertl_rx(int fd, FAR const struct sertl_args_s *args)
{
  struct timespec start;
  ssize_t bad;
  size_t rx;

  sertl_ready(args->dev);
  clock_gettime(CLOCK_MONOTONIC, &start);
  if (sertl_read_pat(fd, args->count, args->timeout, &rx, &bad) < 0)
    {
      printf("sertl: FAIL rx n=%zu bad=%zd\n", rx, bad);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS rx n=%zu ms=%d\n", rx, sertl_elapsed_ms(&start));
  return EXIT_SUCCESS;
}

/* Write the node pattern at line rate from a second thread while reading
 * the host pattern.
 */

static int sertl_duplex(int fd, FAR const struct sertl_args_s *args)
{
  struct sertl_writer_s writer;
  struct timespec start;
  pthread_t thread;
  ssize_t bad;
  size_t rx;
  int ret;

  memset(&writer, 0, sizeof(writer));
  writer.fd    = fd;
  writer.count = args->count;

  sertl_ready(args->dev);
  clock_gettime(CLOCK_MONOTONIC, &start);
  writer.paced = true;
  ret = pthread_create(&thread, NULL, sertl_writer_main, &writer);
  if (ret != 0)
    {
      printf("sertl: FAIL duplex pthread_create=%d\n", ret);
      return EXIT_FAILURE;
    }

  ret = sertl_read_pat(fd, args->count, args->timeout, &rx, &bad);
  pthread_join(thread, NULL);
  if (ret < 0 || writer.err != 0 || tcdrain(fd) < 0)
    {
      printf("sertl: FAIL duplex tx=%zu rx=%zu bad=%zd errno=%d\n",
             writer.written, rx, bad, writer.err);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS duplex tx=%zu rx=%zu ms=%d\n", writer.written, rx,
         sertl_elapsed_ms(&start));
  return EXIT_SUCCESS;
}

/* Fill the output queue while the host does not read, block a second
 * thread in write() and poll() for input with a zero timeout.
 */

static int sertl_pollwr(int fd, FAR const struct sertl_args_s *args)
{
  struct sertl_writer_s writer;
  struct timespec start;
  struct pollfd pfd;
  pthread_t thread;
  ssize_t written;
  ssize_t more;
  int fills = 0;
  int partial;
  int maxms;
  int ret;
  int ms;

  if (sertl_set_nonblock(fd, true) < 0)
    {
      printf("sertl: FAIL pollwr fcntl errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sertl_ready(args->dev);
  written = sertl_flood(fd, args->timeout, &maxms, &partial);

  /* The other end may still take data after the first EAGAIN.  The line is
   * full when nothing more fits after the idle time.
   */

  for (more = written; more > 0; written += more)
    {
      usleep(SERTL_IDLE_MS * 1000);
      more = sertl_flood(fd, args->timeout, &maxms, &partial);
      if (more < 0)
        {
          written = -1;
          break;
        }

      fills++;
    }

  if (written < 0 || sertl_set_nonblock(fd, false) < 0)
    {
      printf("sertl: FAIL pollwr flood errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  memset(&writer, 0, sizeof(writer));
  writer.fd    = fd;
  writer.count = 1;
  ret = pthread_create(&thread, NULL, sertl_writer_main, &writer);
  if (ret != 0)
    {
      printf("sertl: FAIL pollwr pthread_create=%d\n", ret);
      return EXIT_FAILURE;
    }

  /* Let the writer block on the full output queue */

  usleep(SERTL_IDLE_MS * 1000);

  pfd.fd      = fd;
  pfd.events  = POLLIN | POLLOUT;
  pfd.revents = 0;
  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = poll(&pfd, 1, 0);
  ms  = sertl_elapsed_ms(&start);

  pthread_join(thread, NULL);
  if (ret != 0 || writer.err != 0 || writer.written != 1)
    {
      printf("sertl: FAIL pollwr ret=%d revents=%x writer=%zu errno=%d\n",
             ret, pfd.revents, writer.written, writer.err);
      return EXIT_FAILURE;
    }

  /* The host drained the line: there is room for output again */

  pfd.events  = POLLOUT;
  pfd.revents = 0;
  ret = poll(&pfd, 1, 0);
  if (ret != 1 || (pfd.revents & POLLOUT) == 0)
    {
      printf("sertl: FAIL pollwr pollout ret=%d revents=%x\n", ret,
             pfd.revents);
      return EXIT_FAILURE;
    }

  printf("sertl: PASS pollwr written=%zd fills=%d ms=%d\n", written, fills,
         ms);
  return EXIT_SUCCESS;
}

static FAR void *sertl_poller_main(FAR void *arg)
{
  FAR struct sertl_poller_s *p = arg;
  struct pollfd pfd;

  pfd.fd      = p->fd;
  pfd.events  = POLLIN;
  pfd.revents = 0;
  p->tid      = gettid();
  p->ret      = poll(&pfd, 1, p->timeout);
  p->err      = errno;
  p->revents  = pfd.revents;
  return NULL;
}

static void sertl_pollers_join(FAR struct sertl_poller_s *p, int n)
{
  int i;

  for (i = 0; i < n; i++)
    {
      pthread_join(p[i].thread, NULL);
    }
}

/* Start SERTL_NPOLLERS threads that poll() the device for POLLIN */

static int sertl_pollers_start(FAR struct sertl_poller_s *p, int fd,
                               int timeout)
{
  int ret;
  int i;

  memset(p, 0, SERTL_NPOLLERS * sizeof(*p));
  for (i = 0; i < SERTL_NPOLLERS; i++)
    {
      p[i].fd      = fd;
      p[i].timeout = timeout;
      ret = pthread_create(&p[i].thread, NULL, sertl_poller_main, &p[i]);
      if (ret != 0)
        {
          sertl_pollers_join(p, i);
          errno = ret;
          return -1;
        }
    }

  return 0;
}

/* True if /proc/<tid>/status gives a waiting state */

static bool sertl_waiting(pid_t tid)
{
  FAR char *state;
  char path[32];
  char buf[256];
  ssize_t nbytes;
  int fd;

  snprintf(path, sizeof(path), "/proc/%d/status", (int)tid);
  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return false;
    }

  nbytes = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  buf[nbytes > 0 ? nbytes : 0] = '\0';
  state = strstr(buf, "State:");
  return state != NULL && strstr(state, "Waiting,Semaphore") != NULL;
}

/* Wait until all pollers are blocked in poll() */

static bool sertl_pollers_blocked(FAR struct sertl_poller_s *p)
{
  struct timespec start;
  int i = 0;

  clock_gettime(CLOCK_MONOTONIC, &start);
  while (i < SERTL_NPOLLERS)
    {
      if (p[i].tid != 0 && sertl_waiting(p[i].tid))
        {
          i++;
        }
      else if (sertl_elapsed_ms(&start) > SERTL_BLOCKED_MS)
        {
          return false;
        }
      else
        {
          usleep(10000);
        }
    }

  return true;
}

/* True if every poller returned ret with exactly revents */

static bool sertl_pollers_result(FAR const struct sertl_poller_s *p,
                                 FAR const char *check, int ret,
                                 short revents)
{
  int i;

  for (i = 0; i < SERTL_NPOLLERS; i++)
    {
      if (p[i].ret != ret || p[i].revents != revents)
        {
          printf("sertl: FAIL %s poller=%d ret=%d errno=%d revents=%x "
                 "want=%d,%x\n", check, i, p[i].ret, p[i].err,
                 p[i].revents, ret, revents);
          return false;
        }
    }

  return true;
}

/* One poll() more than the device has waiters for.  It cannot wait, so it
 * must fail with an errno of poll() for a failed allocation (EAGAIN in
 * POSIX, ENOMEM in the NuttX documentation) or report POLLERR; "timed out"
 * and "ready" are both wrong.
 */

static bool sertl_poll_refused(int fd, FAR const char *check)
{
  struct pollfd pfd;
  int ret;

  pfd.fd      = fd;
  pfd.events  = POLLIN;
  pfd.revents = 0;
  ret = poll(&pfd, 1, SERTL_IDLE_MS);
  if ((ret == -1 && (errno == EAGAIN || errno == ENOMEM)) ||
      (ret == 1 && pfd.revents == POLLERR))
    {
      return true;
    }

  printf("sertl: FAIL %s extra ret=%d errno=%d revents=%x\n", check, ret,
         errno, pfd.revents);
  return false;
}

/* SERTL_NPOLLERS threads wait in poll() for POLLIN and the host sends one
 * byte: all of them return 1 with POLLIN.  With over set, one more poll()
 * is refused while they wait, and after they returned the device has room
 * for SERTL_NPOLLERS waiters again, which time out with 0.
 */

static int sertl_pollers(int fd, FAR const struct sertl_args_s *args,
                         bool over)
{
  struct sertl_poller_s p[SERTL_NPOLLERS];
  FAR const char *check = args->check;
  uint8_t byte;
  bool ok;

  if (tcflush(fd, TCIFLUSH) < 0 ||
      sertl_pollers_start(p, fd, args->timeout * 1000) < 0)
    {
      printf("sertl: FAIL %s start errno=%d\n", check, errno);
      return EXIT_FAILURE;
    }

  ok = sertl_pollers_blocked(p);
  if (!ok)
    {
      printf("sertl: FAIL %s pollers do not wait\n", check);
    }
  else if (over)
    {
      ok = sertl_poll_refused(fd, check);
    }

  if (ok)
    {
      sertl_ready(args->dev);
    }

  sertl_pollers_join(p, SERTL_NPOLLERS);
  if (!ok || !sertl_pollers_result(p, check, 1, POLLIN))
    {
      return EXIT_FAILURE;
    }

  if (read(fd, &byte, 1) != 1)
    {
      printf("sertl: FAIL %s read errno=%d\n", check, errno);
      return EXIT_FAILURE;
    }

  if (over)
    {
      if (sertl_pollers_start(p, fd, SERTL_IDLE_MS) < 0)
        {
          printf("sertl: FAIL %s restart errno=%d\n", check, errno);
          return EXIT_FAILURE;
        }

      sertl_pollers_join(p, SERTL_NPOLLERS);
      if (!sertl_pollers_result(p, check, 0, 0))
        {
          return EXIT_FAILURE;
        }
    }

  printf("sertl: PASS %s waiters=%d byte=%02x\n", check, SERTL_NPOLLERS,
         byte);
  return EXIT_SUCCESS;
}

static int sertl_check(int fd, FAR const struct sertl_args_s *args)
{
  FAR const char *check = args->check;

  if (sertl_raw(fd) < 0)
    {
      printf("sertl: FAIL %s raw errno=%d\n", check, errno);
      return EXIT_FAILURE;
    }

  if (strcmp(check, "vtime") == 0)
    {
      return sertl_vtime(fd, args);
    }
  else if (strcmp(check, "imap") == 0)
    {
      return sertl_imap(fd, args);
    }
  else if (strcmp(check, "omap") == 0)
    {
      return sertl_omap(fd, args);
    }
  else if (strcmp(check, "iflush") == 0)
    {
      return sertl_iflush(fd, args);
    }
  else if (strcmp(check, "oflush") == 0)
    {
      return sertl_oflush(fd, args, TCOFLUSH);
    }
  else if (strcmp(check, "ioflush") == 0)
    {
      return sertl_oflush(fd, args, TCIOFLUSH);
    }
  else if (strcmp(check, "flushinval") == 0)
    {
      return sertl_flushinval(fd);
    }
  else if (strcmp(check, "nbread") == 0)
    {
      return sertl_nbread(fd, args);
    }
  else if (strcmp(check, "nbwrite") == 0)
    {
      return sertl_nbwrite(fd, args);
    }
  else if (strcmp(check, "tx") == 0)
    {
      return sertl_tx(fd, args);
    }
  else if (strcmp(check, "rx") == 0)
    {
      return sertl_rx(fd, args);
    }
  else if (strcmp(check, "duplex") == 0)
    {
      return sertl_duplex(fd, args);
    }
  else if (strcmp(check, "pollwr") == 0)
    {
      return sertl_pollwr(fd, args);
    }
  else if (strcmp(check, "pollers") == 0)
    {
      return sertl_pollers(fd, args, false);
    }
  else if (strcmp(check, "pollover") == 0)
    {
      return sertl_pollers(fd, args, true);
    }

  printf("sertl: FAIL unknown check %s\n", check);
  return EXIT_FAILURE;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  struct sertl_args_s args;
  int ret;
  int opt;
  int fd;

  memset(&args, 0, sizeof(args));
  args.check   = "echo";
  args.count   = SERTL_COUNT_DEFAULT;
  args.timeout = SERTL_TIMEOUT_DEFAULT;
  args.vmin    = 1;

  while ((opt = getopt(argc, argv, "c:n:t:M:T:w:i:o:x:")) != -1)
    {
      switch (opt)
        {
          case 'c':
            args.check = optarg;
            break;
          case 'n':
            args.count = (size_t)strtoul(optarg, NULL, 10);
            break;
          case 't':
            args.timeout = atoi(optarg);
            break;
          case 'M':
            args.vmin = atoi(optarg);
            break;
          case 'T':
            args.vtime = atoi(optarg);
            break;
          case 'w':
            args.waitms = atoi(optarg);
            break;
          case 'i':
            args.iflags = optarg;
            break;
          case 'o':
            args.oflags = optarg;
            break;
          case 'x':
            args.hex = optarg;
            break;
          default:
            sertl_usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

  if (optind != argc - 1 || args.count == 0 || args.timeout <= 0)
    {
      sertl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  args.dev = argv[optind];
  fd = open(args.dev, O_RDWR | O_NOCTTY);
  if (fd < 0)
    {
      printf("sertl: FAIL dev=%s open errno=%d\n", args.dev, errno);
      return EXIT_FAILURE;
    }

  if (strcmp(args.check, "echo") == 0)
    {
      struct termios tio;

      if (tcgetattr(fd, &tio) == 0)
        {
          cfmakeraw(&tio);
          ret = tcsetattr(fd, TCSANOW, &tio);
        }
      else
        {
          ret = -1;
        }

      if (ret < 0)
        {
          printf("sertl: FAIL dev=%s termios errno=%d\n", args.dev, errno);
          close(fd);
          return EXIT_FAILURE;
        }

      ret = sertl_echo(fd, &args);
    }
  else
    {
      ret = sertl_check(fd, &args);
    }

  close(fd);
  return ret;
}
