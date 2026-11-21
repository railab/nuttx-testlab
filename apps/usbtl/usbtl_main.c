/****************************************************************************
 * apps/usbtl/usbtl_main.c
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
#include <inttypes.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifdef CONFIG_INPUT_KEYBOARD
#  include <nuttx/input/keyboard.h>
#endif

#ifdef CONFIG_INPUT_MOUSE
#  include <nuttx/input/mouse.h>
#endif

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define USBTL_TIMEOUT_DEFAULT 10

/* Pattern key of a seed: spreads the seed over all four bytes */

#define USBTL_KEY(seed) ((uint32_t)(seed) * 0x9e3779b9u)

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void usbtl_usage(FAR const char *progname)
{
  fprintf(stderr,
          "Usage: %s <check> [options] args...\n"
          "  blk   <dev> <r|w> <offset> <len>  pattern I/O at offset\n"
          "  size  <dev>                       stat() and fstat() size\n"
          "  kbd   <dev> <n>                   read n keyboard events\n"
          "  mouse <dev> <n>                   read n mouse reports\n"
          "  -s seed  pattern seed (default 0)\n"
          "  -b size  I/O buffer size (default %d)\n"
          "  -t sec   time limit (default %d)\n",
          progname, CONFIG_TESTLAB_USBTL_BUFSIZE, USBTL_TIMEOUT_DEFAULT);
}

/* The pattern: the 4-byte word at device offset w (w a multiple of 4)
 * holds w ^ USBTL_KEY(seed), little-endian.
 */

static uint8_t usbtl_byte(uint32_t offset, uint32_t seed)
{
  return (uint8_t)(((offset & ~3u) ^ USBTL_KEY(seed)) >>
                   ((offset & 3u) * 8));
}

static int usbtl_elapsed_ms(FAR const struct timespec *start)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (int)((now.tv_sec - start->tv_sec) * 1000 +
               (now.tv_nsec - start->tv_nsec) / 1000000);
}

/* Wait until fd is readable or the time limit since start has passed */

static int usbtl_wait(int fd, FAR const struct timespec *start, int timeout)
{
  struct pollfd pfd;
  int remain;

  remain = timeout * 1000 - usbtl_elapsed_ms(start);
  if (remain <= 0)
    {
      return -ETIMEDOUT;
    }

  pfd.fd      = fd;
  pfd.events  = POLLIN;
  pfd.revents = 0;

  remain = poll(&pfd, 1, remain);
  if (remain < 0)
    {
      return -errno;
    }

  return remain == 0 ? -ETIMEDOUT : OK;
}

static int usbtl_blk(FAR const char *dev, bool wr, uint32_t offset,
                     uint32_t len, uint32_t seed, size_t bufsize)
{
  FAR uint8_t *buf;
  FAR const char *step;
  uint32_t done = 0;
  ssize_t nbytes;
  size_t chunk;
  size_t i;
  int fd;

  fd = open(dev, wr ? O_WRONLY : O_RDONLY);
  if (fd < 0)
    {
      printf("usbtl: FAIL blk %c dev=%s open errno=%d\n", wr ? 'w' : 'r',
             dev, errno);
      return EXIT_FAILURE;
    }

  buf = malloc(bufsize);
  if (buf == NULL)
    {
      step = "malloc";
      errno = ENOMEM;
      goto errout;
    }

  if (lseek(fd, offset, SEEK_SET) != (off_t)offset)
    {
      step = "lseek";
      goto errout;
    }

  while (done < len)
    {
      chunk = len - done < bufsize ? len - done : bufsize;

      if (wr)
        {
          for (i = 0; i < chunk; i++)
            {
              buf[i] = usbtl_byte(offset + done + i, seed);
            }

          nbytes = write(fd, buf, chunk);
          if (nbytes != (ssize_t)chunk)
            {
              step = "write";
              goto errout;
            }
        }
      else
        {
          nbytes = read(fd, buf, chunk);
          if (nbytes != (ssize_t)chunk)
            {
              step = "read";
              goto errout;
            }

          for (i = 0; i < chunk; i++)
            {
              if (buf[i] != usbtl_byte(offset + done + i, seed))
                {
                  printf("usbtl: FAIL blk r dev=%s off=%" PRIu32
                         " len=%" PRIu32 " good=%" PRIu32 "\n",
                         dev, offset, len, done + (uint32_t)i);
                  free(buf);
                  close(fd);
                  return EXIT_FAILURE;
                }
            }
        }

      done += chunk;
    }

  if (wr && fsync(fd) < 0)
    {
      step = "fsync";
      goto errout;
    }

  free(buf);
  if (close(fd) < 0)
    {
      printf("usbtl: FAIL blk %c dev=%s close errno=%d\n", wr ? 'w' : 'r',
             dev, errno);
      return EXIT_FAILURE;
    }

  printf("usbtl: PASS blk %c dev=%s off=%" PRIu32 " len=%" PRIu32 "\n",
         wr ? 'w' : 'r', dev, offset, len);
  return EXIT_SUCCESS;

errout:
  printf("usbtl: FAIL blk %c dev=%s %s errno=%d done=%" PRIu32 "\n",
         wr ? 'w' : 'r', dev, step, errno, done);
  free(buf);
  close(fd);
  return EXIT_FAILURE;
}

static int usbtl_size(FAR const char *dev)
{
  struct stat st;
  struct stat fst;
  int fd;

  if (stat(dev, &st) < 0)
    {
      printf("usbtl: FAIL size dev=%s stat errno=%d\n", dev, errno);
      return EXIT_FAILURE;
    }

  fd = open(dev, O_RDONLY);
  if (fd < 0)
    {
      printf("usbtl: FAIL size dev=%s open errno=%d\n", dev, errno);
      return EXIT_FAILURE;
    }

  if (fstat(fd, &fst) < 0)
    {
      printf("usbtl: FAIL size dev=%s fstat errno=%d\n", dev, errno);
      close(fd);
      return EXIT_FAILURE;
    }

  close(fd);
  printf("usbtl: PASS size dev=%s stat=%lld fstat=%lld\n", dev,
         (long long)st.st_size, (long long)fst.st_size);
  return EXIT_SUCCESS;
}

#ifdef CONFIG_INPUT_KEYBOARD
static int usbtl_kbd(FAR const char *dev, int count, int timeout)
{
  struct keyboard_event_s ev;
  struct timespec start;
  ssize_t nbytes;
  int got = 0;
  int ret;
  int fd;

  fd = open(dev, O_RDONLY | O_NONBLOCK);
  if (fd < 0)
    {
      printf("usbtl: FAIL kbd dev=%s open errno=%d\n", dev, errno);
      return EXIT_FAILURE;
    }

  printf("usbtl: ready kbd dev=%s\n", dev);
  fflush(stdout);
  clock_gettime(CLOCK_MONOTONIC, &start);

  while (got < count)
    {
      ret = usbtl_wait(fd, &start, timeout);
      if (ret < 0)
        {
          printf("usbtl: FAIL kbd dev=%s n=%d errno=%d\n", dev, got, -ret);
          close(fd);
          return EXIT_FAILURE;
        }

      nbytes = read(fd, &ev, sizeof(ev));
      if (nbytes < 0 && errno == EAGAIN)
        {
          continue;
        }

      if (nbytes != sizeof(ev))
        {
          printf("usbtl: FAIL kbd dev=%s n=%d read=%zd errno=%d\n", dev,
                 got, nbytes, nbytes < 0 ? errno : 0);
          close(fd);
          return EXIT_FAILURE;
        }

      printf("usbtl: kbd type=%" PRIu32 " code=%" PRIu32 "\n", ev.type,
             ev.code);
      fflush(stdout);
      got++;
    }

  close(fd);
  printf("usbtl: PASS kbd dev=%s n=%d\n", dev, got);
  return EXIT_SUCCESS;
}
#endif

#ifdef CONFIG_INPUT_MOUSE
static int usbtl_mouse(FAR const char *dev, int count, int timeout)
{
  struct mouse_report_s rpt;
  struct timespec start;
  ssize_t nbytes;
  int got = 0;
  int ret;
  int fd;

  fd = open(dev, O_RDONLY | O_NONBLOCK);
  if (fd < 0)
    {
      printf("usbtl: FAIL mouse dev=%s open errno=%d\n", dev, errno);
      return EXIT_FAILURE;
    }

  printf("usbtl: ready mouse dev=%s\n", dev);
  fflush(stdout);
  clock_gettime(CLOCK_MONOTONIC, &start);

  while (got < count)
    {
      ret = usbtl_wait(fd, &start, timeout);
      if (ret < 0)
        {
          printf("usbtl: FAIL mouse dev=%s n=%d errno=%d\n", dev, got,
                 -ret);
          close(fd);
          return EXIT_FAILURE;
        }

      nbytes = read(fd, &rpt, sizeof(rpt));
      if (nbytes < 0 && errno == EAGAIN)
        {
          continue;
        }

      if (nbytes != sizeof(rpt))
        {
          printf("usbtl: FAIL mouse dev=%s n=%d read=%zd errno=%d\n", dev,
                 got, nbytes, nbytes < 0 ? errno : 0);
          close(fd);
          return EXIT_FAILURE;
        }

      printf("usbtl: mouse buttons=%u x=%d y=%d wheel=%d\n", rpt.buttons,
             rpt.x, rpt.y, rpt.wheel);
      fflush(stdout);
      got++;
    }

  close(fd);
  printf("usbtl: PASS mouse dev=%s n=%d\n", dev, got);
  return EXIT_SUCCESS;
}
#endif

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const char *check;
  FAR const char *args[4];
  size_t bufsize = CONFIG_TESTLAB_USBTL_BUFSIZE;
  uint32_t seed = 0;
  int timeout = USBTL_TIMEOUT_DEFAULT;
  int nargs = 0;
  int i;

  if (argc < 2)
    {
      usbtl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  check = argv[1];
  for (i = 2; i < argc; i++)
    {
      if (strcmp(argv[i], "-s") == 0 && i + 1 < argc)
        {
          seed = (uint32_t)strtoul(argv[++i], NULL, 0);
        }
      else if (strcmp(argv[i], "-b") == 0 && i + 1 < argc)
        {
          bufsize = (size_t)strtoul(argv[++i], NULL, 0);
        }
      else if (strcmp(argv[i], "-t") == 0 && i + 1 < argc)
        {
          timeout = atoi(argv[++i]);
        }
      else if (nargs < 4)
        {
          args[nargs++] = argv[i];
        }
      else
        {
          usbtl_usage(argv[0]);
          return EXIT_FAILURE;
        }
    }

  if (bufsize == 0 || timeout <= 0)
    {
      usbtl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  if (strcmp(check, "blk") == 0 && nargs == 4 &&
      (strcmp(args[1], "r") == 0 || strcmp(args[1], "w") == 0))
    {
      return usbtl_blk(args[0], args[1][0] == 'w',
                       (uint32_t)strtoul(args[2], NULL, 0),
                       (uint32_t)strtoul(args[3], NULL, 0), seed, bufsize);
    }

  if (strcmp(check, "size") == 0 && nargs == 1)
    {
      return usbtl_size(args[0]);
    }

#ifdef CONFIG_INPUT_KEYBOARD
  if (strcmp(check, "kbd") == 0 && nargs == 2)
    {
      return usbtl_kbd(args[0], atoi(args[1]), timeout);
    }
#endif

#ifdef CONFIG_INPUT_MOUSE
  if (strcmp(check, "mouse") == 0 && nargs == 2)
    {
      return usbtl_mouse(args[0], atoi(args[1]), timeout);
    }
#endif

  usbtl_usage(argv[0]);
  return EXIT_FAILURE;
}
