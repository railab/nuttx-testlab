/****************************************************************************
 * apps/netpolltl/netpolltl_main.c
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

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <time.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NETPOLLTL_MAX 16384

/****************************************************************************
 * Private Data
 ****************************************************************************/

static const char g_alphabet[] = "0123456789abcdefghijklmnopqrstuvwxyz";

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void netpolltl_usage(FAR const char *progname)
{
  printf("Usage: %s write <path> <bytes> <seed>\n"
         "  write: one write() of <bytes> pattern bytes to <path>\n",
         progname);
}

static int netpolltl_elapsed_ms(FAR const struct timespec *start)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (int)((now.tv_sec - start->tv_sec) * 1000 +
               (now.tv_nsec - start->tv_nsec) / 1000000);
}

/* Write <bytes> pattern bytes in one write(); byte i is
 * g_alphabet[(i + seed) % 36].
 */

static int netpolltl_write(FAR const char *path, size_t count,
                           unsigned long seed)
{
  struct timespec start;
  FAR char *buf;
  ssize_t ret;
  size_t i;
  int fd;

  if (count == 0 || count > NETPOLLTL_MAX)
    {
      printf("netpolltl: FAIL write bytes=%zu\n", count);
      return EXIT_FAILURE;
    }

  buf = malloc(count);
  if (buf == NULL)
    {
      printf("netpolltl: FAIL write malloc\n");
      return EXIT_FAILURE;
    }

  for (i = 0; i < count; i++)
    {
      buf[i] = g_alphabet[(i + seed) % (sizeof(g_alphabet) - 1)];
    }

  fd = open(path, O_WRONLY);
  if (fd < 0)
    {
      printf("netpolltl: FAIL write open errno=%d\n", errno);
      free(buf);
      return EXIT_FAILURE;
    }

  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = write(fd, buf, count);
  if (ret != (ssize_t)count)
    {
      printf("netpolltl: FAIL write ret=%zd errno=%d\n", ret, errno);
      close(fd);
      free(buf);
      return EXIT_FAILURE;
    }

  printf("netpolltl: PASS write n=%zd ms=%d\n", ret,
         netpolltl_elapsed_ms(&start));
  close(fd);
  free(buf);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  if (argc == 5 && strcmp(argv[1], "write") == 0)
    {
      return netpolltl_write(argv[2], strtoul(argv[3], NULL, 0),
                             strtoul(argv[4], NULL, 0));
    }

  netpolltl_usage(argv[0]);
  return EXIT_FAILURE;
}
