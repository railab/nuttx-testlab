/****************************************************************************
 * apps/aiotl/aiotl_main.c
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

/* Checks of POSIX asynchronous I/O, <aio.h>.  One case per run:
 *
 *   aiotl <case> [args]
 *
 * and one verdict line, "aiotl: PASS <case>" or "aiotl: FAIL <reason>".
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#include "aiotl.h"

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct aiotl_case_s
{
  FAR const char *name;
  CODE int (*func)(int argc, FAR char **argv);
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static const struct aiotl_case_s g_cases[] =
{
  {"offsets", case_offsets},
  {"append", case_append},
  {"eof", case_eof},
  {"pipe", case_pipe},
  {"epipe", case_epipe},
#ifdef CONFIG_PSEUDOTERM
  {"pty", case_pty},
#endif
  {"fsync", case_fsync},
  {"fsync_pipe", case_fsync_pipe},
  {"full", case_full},
  {"signal", case_signal},
  {"none", case_none},
#ifdef CONFIG_SIG_EVTHREAD
  {"thread", case_thread},
  {"thread_own", case_thread_own},
  {"thread_reuse", case_thread_reuse},
  {"lio_thread", case_lio_thread},
#endif
  {"lio_signal", case_lio_signal},
  {"lio_nop", case_lio_nop},
  {"lio_badfd", case_lio_badfd},
  {"suspend_done", case_suspend_done},
  {"suspend_other", case_suspend_other},
  {"suspend_intr", case_suspend_intr},
  {"suspend_threads", case_suspend_threads},
  {"suspend_loop", case_suspend_loop},
  {"lio_eio", case_lio_eio},
  {"lio_intr", case_lio_intr},
  {"lio_nent", case_lio_nent},
  {"cancel", case_cancel},
  {"cancel_lio", case_cancel_lio},
  {"cancel_task", case_cancel_task},
  {"close", case_close},
  {"close_pipe", case_close_pipe},
  {"exit", case_exit},
  {"exit_blocked", case_exit_blocked},
#ifdef CONFIG_NET_TCP
  {"tcp_copy", case_tcp_copy},
  {"tcp_reset", case_tcp_reset},
#endif
};

/****************************************************************************
 * Public Data
 ****************************************************************************/

struct aiocb g_cb[AIOTL_NCB];
uint8_t g_buf[AIOTL_NCB][AIOTL_BLOCK];
int g_pipe[2][2];

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Set up a control block without a notification */

void aiotl_init(FAR struct aiocb *cb, int fd, FAR void *buf, size_t len,
                off_t offset)
{
  memset(cb, 0, sizeof(*cb));
  cb->aio_fildes                = fd;
  cb->aio_buf                   = buf;
  cb->aio_nbytes                = len;
  cb->aio_offset                = offset;
  cb->aio_sigevent.sigev_notify = SIGEV_NONE;
}

/* Wait at most 'ms' until the request is not in progress any more and
 * return its error status
 */

int aiotl_wait(FAR struct aiocb *cb, unsigned int ms)
{
  struct timespec start;

  clock_gettime(CLOCK_MONOTONIC, &start);
  while (aio_error(cb) == EINPROGRESS && aiotl_elapsed(&start) < ms)
    {
      usleep(5000);
    }

  return aio_error(cb);
}

unsigned int aiotl_elapsed(FAR const struct timespec *since)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (now.tv_sec - since->tv_sec) * 1000 +
         (now.tv_nsec - since->tv_nsec) / 1000000;
}

/* A block of data that is different for every seed */

void aiotl_fill(FAR uint8_t *buf, size_t len, unsigned int seed)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      buf[i] = (uint8_t)(i * 31 + (i >> 8) + seed * 17 + 1);
    }
}

bool aiotl_match(FAR const uint8_t *buf, size_t len, unsigned int seed)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      if (buf[i] != (uint8_t)(i * 31 + (i >> 8) + seed * 17 + 1))
        {
          return false;
        }
    }

  return true;
}

/* Open an empty file */

int aiotl_open(FAR const char *path, int flags)
{
  return open(path, O_CREAT | O_TRUNC | flags, 0666);
}

int aiotl_pipe(int n)
{
  return pipe(g_pipe[n]);
}

/* Close a pipe, the write end first: a blocked read ends with 0 */

void aiotl_pipe_close(int n)
{
  int i;

  for (i = 1; i >= 0; i--)
    {
      if (g_pipe[n][i] >= 0)
        {
          close(g_pipe[n][i]);
          g_pipe[n][i] = -1;
        }
    }
}

int aiotl_thread(FAR pthread_t *thread, pthread_startroutine_t func,
                 FAR void *arg)
{
  pthread_attr_t attr;
  int ret;

  pthread_attr_init(&attr);
  pthread_attr_setstacksize(&attr, CONFIG_TESTLAB_AIOTL_STACKSIZE);
  ret = pthread_create(thread, &attr, func, arg);
  pthread_attr_destroy(&attr);
  return ret;
}

int main(int argc, FAR char *argv[])
{
  size_t i;
  int ret;

  if (argc < 2)
    {
      printf("aiotl: FAIL usage: aiotl <case> [args]\n");
      return EXIT_FAILURE;
    }

  memset(g_cb, 0, sizeof(g_cb));
  memset(g_buf, 0, sizeof(g_buf));
  memset(g_pipe, 0xff, sizeof(g_pipe));

  for (i = 0; i < sizeof(g_cases) / sizeof(g_cases[0]); i++)
    {
      if (strcmp(argv[1], g_cases[i].name) == 0)
        {
          ret = g_cases[i].func(argc - 2, &argv[2]);
          aiotl_pipe_close(0);
          aiotl_pipe_close(1);
          if (ret == EXIT_SUCCESS)
            {
              printf("aiotl: PASS %s\n", argv[1]);
            }

          return ret;
        }
    }

  printf("aiotl: FAIL unknown case %s\n", argv[1]);
  return EXIT_FAILURE;
}
