/****************************************************************************
 * apps/aiotl/aiotl.h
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

#ifndef __APPS_EXTERNAL_AIOTL_AIOTL_H
#define __APPS_EXTERNAL_AIOTL_AIOTL_H

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <sys/types.h>

#include <aio.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define AIOTL_NCB       32          /* Control blocks */
#define AIOTL_BLOCK     1024        /* Bytes of one data block */
#define AIOTL_WAIT      10          /* Upper bound of a completion, s */
#define AIOTL_FILE      "/tl/aiotl.dat"
#define AIOTL_FILE2     "/tl/aiotl2.dat"

/* Fail the case.  Any request still in progress ends when aiotl_main()
 * closes the write ends of the pipes.
 */

#define CHECK(cond, ...) \
  do \
    { \
      if (!(cond)) \
        { \
          printf("aiotl: FAIL " __VA_ARGS__); \
          printf("\n"); \
          return EXIT_FAILURE; \
        } \
    } \
  while (0)

/****************************************************************************
 * Public Data
 ****************************************************************************/

/* Static: a failed case may leave a request in progress */

extern struct aiocb g_cb[AIOTL_NCB];
extern uint8_t g_buf[AIOTL_NCB][AIOTL_BLOCK];
extern int g_pipe[2][2];

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

/* Helpers, aiotl_main.c */

void aiotl_init(FAR struct aiocb *cb, int fd, FAR void *buf, size_t len,
                off_t offset);
int aiotl_wait(FAR struct aiocb *cb, unsigned int ms);
unsigned int aiotl_elapsed(FAR const struct timespec *since);
void aiotl_fill(FAR uint8_t *buf, size_t len, unsigned int seed);
bool aiotl_match(FAR const uint8_t *buf, size_t len, unsigned int seed);
int aiotl_open(FAR const char *path, int flags);
int aiotl_pipe(int n);
void aiotl_pipe_close(int n);
int aiotl_thread(FAR pthread_t *thread, pthread_startroutine_t func,
                 FAR void *arg);

/* Cases */

int case_offsets(int argc, FAR char **argv);
int case_append(int argc, FAR char **argv);
int case_eof(int argc, FAR char **argv);
int case_pipe(int argc, FAR char **argv);
int case_epipe(int argc, FAR char **argv);
int case_pty(int argc, FAR char **argv);
int case_fsync(int argc, FAR char **argv);
int case_fsync_pipe(int argc, FAR char **argv);
int case_full(int argc, FAR char **argv);

int case_signal(int argc, FAR char **argv);
int case_none(int argc, FAR char **argv);
int case_thread(int argc, FAR char **argv);
int case_thread_own(int argc, FAR char **argv);
int case_thread_reuse(int argc, FAR char **argv);
int case_lio_signal(int argc, FAR char **argv);
int case_lio_nop(int argc, FAR char **argv);
int case_lio_badfd(int argc, FAR char **argv);
int case_lio_thread(int argc, FAR char **argv);

int case_suspend_done(int argc, FAR char **argv);
int case_suspend_other(int argc, FAR char **argv);
int case_suspend_intr(int argc, FAR char **argv);
int case_suspend_threads(int argc, FAR char **argv);
int case_suspend_loop(int argc, FAR char **argv);
int case_lio_eio(int argc, FAR char **argv);
int case_lio_intr(int argc, FAR char **argv);
int case_lio_nent(int argc, FAR char **argv);

int case_cancel(int argc, FAR char **argv);
int case_cancel_lio(int argc, FAR char **argv);
int case_cancel_task(int argc, FAR char **argv);

int case_close(int argc, FAR char **argv);
int case_close_pipe(int argc, FAR char **argv);
int case_exit(int argc, FAR char **argv);
int case_exit_blocked(int argc, FAR char **argv);

#ifdef CONFIG_NET_TCP
int case_tcp_copy(int argc, FAR char **argv);
int case_tcp_reset(int argc, FAR char **argv);
#endif

#endif /* __APPS_EXTERNAL_AIOTL_AIOTL_H */
