/****************************************************************************
 * apps/aiotl/aiotl_wait.c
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

/* aio_suspend() and lio_listio(LIO_WAIT) */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <sched.h>
#include <semaphore.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define SIG_INTR        (SIGRTMIN + 3)
#define LOW_PRIORITY    50
#define NLOOP           1500
#define NWARMUP         10
#define NSTEPS          50
#define NLIST           (1024 * 1024)

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct waiter_s
{
  pthread_t thread;
  volatile bool started;
  volatile bool done;
  int id;
  int ret;
  int err;
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static struct waiter_s g_waiter[2];
static pthread_t g_target;
static volatile int g_caught;
static sem_t g_go;
static FAR struct aiocb *g_long[AIO_LISTIO_MAX + 1];

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void caught(int signo)
{
  g_caught++;
}

/* Wait in aio_suspend() for one request */

static FAR void *waiter(FAR void *arg)
{
  FAR struct waiter_s *w = arg;
  FAR const struct aiocb *list[1];
  struct timespec ts;

  list[0]    = &g_cb[w->id];
  ts.tv_sec  = 5;
  ts.tv_nsec = 0;
  w->started = true;
  w->ret     = aio_suspend(list, 1, &ts);
  w->err     = errno;
  w->done    = true;
  return NULL;
}

/* Interrupt g_target after 300 ms */

static FAR void *interrupter(FAR void *arg)
{
  usleep(300000);
  pthread_kill(g_target, SIG_INTR);
  return NULL;
}

/* Complete the read of the pipe 2 ms after each post of g_go */

static FAR void *feeder(FAR void *arg)
{
  int i;

  for (i = 0; i < NWARMUP + NLOOP; i++)
    {
      sem_wait(&g_go);
      usleep(2000);
      write(g_pipe[0][1], "x", 1);
    }

  return NULL;
}

/* Prepare the signal and start the thread that sends it */

static int interrupt_later(FAR pthread_t *thread)
{
  struct sigaction act;

  memset(&act, 0, sizeof(act));
  act.sa_handler = caught;
  sigaction(SIG_INTR, &act, NULL);
  g_caught = 0;
  g_target = pthread_self();
  return aiotl_thread(thread, interrupter, NULL);
}

/* Two threads wait for one request each; request 'first' is done first */

static int suspend_two(int first)
{
  struct timespec start;
  FAR struct waiter_s *w;
  int err;
  int i;
  int n;

  for (i = 0; i < 2; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[i][0], g_buf[i], 1, 0);
      CHECK(aio_read(&g_cb[i]) == 0, "aio_read %d", errno);
    }

  for (i = 0; i < 2; i++)
    {
      memset(&g_waiter[i], 0, sizeof(g_waiter[i]));
      g_waiter[i].id = i;
      CHECK(aiotl_thread(&g_waiter[i].thread, waiter, &g_waiter[i]) == 0,
            "pthread_create");
    }

  while (!g_waiter[0].started || !g_waiter[1].started)
    {
      usleep(1000);
    }

  /* Let both threads block; without it the test only sees less */

  usleep(200000);

  for (i = 0; i < 2; i++)
    {
      n = i == 0 ? first : 1 - first;
      w = &g_waiter[n];
      if (i == 0 && g_waiter[1 - n].done)
        {
          printf("aiotl: thread %d returned early\n", 1 - n);
        }

      write(g_pipe[n][1], "x", 1);
      err = aiotl_wait(&g_cb[n], AIOTL_WAIT * 1000);
      clock_gettime(CLOCK_MONOTONIC, &start);
      while (!w->done && aiotl_elapsed(&start) < 2000)
        {
          usleep(5000);
        }

      if (!w->done || w->ret != 0 || err != 0)
        {
          write(g_pipe[1 - n][1], "x", 1);
          pthread_join(g_waiter[0].thread, NULL);
          pthread_join(g_waiter[1].thread, NULL);
          CHECK(false, "thread %d: request done, aio_suspend %d errno %d",
                n, w->ret, w->err);
        }
    }

  pthread_join(g_waiter[0].thread, NULL);
  pthread_join(g_waiter[1].thread, NULL);
  return EXIT_SUCCESS;
}

/* The request completes before, during and after the start of the call: the
 * delay of the call, counted in calls of aio_error(), goes from 0 to twice
 * the time that the request takes.  The null elements after the request make
 * the start of the call long.  The caller has a lower priority than the
 * workers and the feeder, so the request can complete at any point of the
 * call, also with one CPU.
 */

static int suspend_loop(FAR const struct aiocb **list)
{
  struct sched_param param;
  struct timespec ts;
  pthread_t thread;
  sigset_t old;
  sigset_t all;
  long polls = 0;
  long delay;
  int err;
  int i;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  sem_init(&g_go, 0, 0);

  /* No signal is for the feeder */

  sigfillset(&all);
  pthread_sigmask(SIG_SETMASK, &all, &old);
  ret = aiotl_thread(&thread, feeder, NULL);
  pthread_sigmask(SIG_SETMASK, &old, NULL);
  CHECK(ret == 0, "pthread_create %d", ret);
  param.sched_priority = LOW_PRIORITY;
  CHECK(sched_setparam(0, &param) == 0, "sched_setparam %d", errno);

  list[0]    = &g_cb[0];
  ts.tv_sec  = 3;
  ts.tv_nsec = 0;
  for (i = 0; i < NWARMUP + NLOOP; i++)
    {
      aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 1, 0);
      CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
      sem_post(&g_go);
      if (i < NWARMUP)
        {
          while (aio_error(&g_cb[0]) == EINPROGRESS)
            {
              polls++;
            }

          continue;
        }

      delay = polls / NWARMUP * 2 * (i % NSTEPS) / NSTEPS;
      while (delay-- > 0)
        {
          aio_error(&g_cb[0]);
        }

      ret = aio_suspend(list, NLIST, &ts);
      err = errno;
      CHECK(ret == 0, "loop %d: request status %d, aio_suspend errno %d", i,
            aio_error(&g_cb[0]), err);
      CHECK(aio_error(&g_cb[0]) == 0, "status %d", aio_error(&g_cb[0]));
    }

  pthread_join(thread, NULL);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* A list with a completed request: no wait for the other one */

int case_suspend_done(int argc, FAR char **argv)
{
  FAR const struct aiocb *list[2];
  struct timespec start;
  struct timespec ts;
  unsigned int ms;
  int err;
  int fd;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 1, 0);
  aiotl_init(&g_cb[1], fd, g_buf[1], 1, 0);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
  CHECK(aio_write(&g_cb[1]) == 0, "aio_write %d", errno);
  err = aiotl_wait(&g_cb[1], AIOTL_WAIT * 1000);
  CHECK(err == 0, "write status %d", err);

  list[0]    = &g_cb[0];
  list[1]    = &g_cb[1];
  ts.tv_sec  = 5;
  ts.tv_nsec = 0;
  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = aio_suspend(list, 2, &ts);
  ms  = aiotl_elapsed(&start);
  CHECK(ret == 0, "aio_suspend errno %d", errno);
  CHECK(ms < 1000, "aio_suspend took %u ms", ms);
  CHECK(aio_error(&g_cb[0]) == EINPROGRESS, "read status");
  close(fd);
  return EXIT_SUCCESS;
}

/* A request that is not in the list does not end the wait */

int case_suspend_other(int argc, FAR char **argv)
{
  FAR const struct aiocb *list[1];
  struct timespec start;
  struct timespec ts;
  unsigned int ms;
  int err;
  int fd;
  int i;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 1, 0);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
  for (i = 1; i < 5; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], AIOTL_BLOCK, 0);
      CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
    }

  list[0]    = &g_cb[0];
  ts.tv_sec  = 0;
  ts.tv_nsec = 500000000;
  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = aio_suspend(list, 1, &ts);
  err = errno;
  ms  = aiotl_elapsed(&start);
  CHECK(ret == -1 && err == EAGAIN, "aio_suspend %d errno %d", ret, err);
  CHECK(ms >= 499 && ms < 3000, "aio_suspend took %u ms", ms);
  CHECK(aio_error(&g_cb[0]) == EINPROGRESS, "read status");
  for (i = 1; i < 5; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "write status %d", err);
    }

  close(fd);
  return EXIT_SUCCESS;
}

/* A signal ends the wait; the request goes on */

int case_suspend_intr(int argc, FAR char **argv)
{
  FAR const struct aiocb *list[1];
  struct timespec ts;
  pthread_t thread;
  int err;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 1, 0);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);

  CHECK(interrupt_later(&thread) == 0, "pthread_create");
  list[0]    = &g_cb[0];
  ts.tv_sec  = 5;
  ts.tv_nsec = 0;
  ret = aio_suspend(list, 1, &ts);
  err = errno;
  pthread_join(thread, NULL);
  CHECK(ret == -1 && err == EINTR, "aio_suspend %d errno %d", ret, err);
  CHECK(g_caught == 1, "signal handler calls %d", g_caught);
  CHECK(aio_error(&g_cb[0]) == EINPROGRESS, "read status");

  write(g_pipe[0][1], "x", 1);
  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  CHECK(err == 0 && aio_return(&g_cb[0]) == 1, "read after EINTR %d", err);
  return EXIT_SUCCESS;
}

/* Two threads in aio_suspend(), each for its own request */

int case_suspend_threads(int argc, FAR char **argv)
{
  int i;

  CHECK(aiotl_pipe(0) == 0 && aiotl_pipe(1) == 0, "pipe %d", errno);
  for (i = 0; i < 4; i++)
    {
      if (suspend_two(i & 1) != EXIT_SUCCESS)
        {
          return EXIT_FAILURE;
        }
    }

  return EXIT_SUCCESS;
}

int case_suspend_loop(int argc, FAR char **argv)
{
  FAR const struct aiocb **list;
  int ret;

  list = calloc(NLIST, sizeof(*list));
  CHECK(list != NULL, "calloc");
  ret = suspend_loop(list);
  free(list);
  return ret;
}

/* LIO_WAIT with a request that fails: EIO, the others are done */

int case_lio_eio(int argc, FAR char **argv)
{
  FAR struct aiocb *list[3];
  int err;
  int fd;
  int i;
  int ret;

  fd = aiotl_open(AIOTL_FILE, O_WRONLY);
  CHECK(fd >= 0, "open %d", errno);
  for (i = 0; i < 3; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], 16, i * 16);
      g_cb[i].aio_lio_opcode = i == 1 ? LIO_READ : LIO_WRITE;
      list[i] = &g_cb[i];
    }

  ret = lio_listio(LIO_WAIT, list, 3, NULL);
  err = errno;
  for (i = 0; i < 3; i++)
    {
      CHECK(aio_error(&g_cb[i]) == (i == 1 ? EBADF : 0),
            "request %d status %d", i, aio_error(&g_cb[i]));
    }

  close(fd);
  CHECK(ret == -1 && err == EIO, "lio_listio %d errno %d", ret, err);
  return EXIT_SUCCESS;
}

/* A signal ends LIO_WAIT; the requests go on */

int case_lio_intr(int argc, FAR char **argv)
{
  FAR struct aiocb *list[2];
  pthread_t thread;
  int err;
  int i;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  for (i = 0; i < 2; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[0][0], g_buf[i], 1, 0);
      g_cb[i].aio_lio_opcode = LIO_READ;
      list[i] = &g_cb[i];
    }

  CHECK(interrupt_later(&thread) == 0, "pthread_create");
  ret = lio_listio(LIO_WAIT, list, 2, NULL);
  err = errno;
  pthread_join(thread, NULL);
  CHECK(ret == -1 && err == EINTR, "lio_listio %d errno %d", ret, err);
  for (i = 0; i < 2; i++)
    {
      CHECK(aio_error(&g_cb[i]) == EINPROGRESS, "request %d status %d", i,
            aio_error(&g_cb[i]));
    }

  CHECK(write(g_pipe[0][1], "xy", 2) == 2, "write %d", errno);
  for (i = 0; i < 2; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0 && aio_return(&g_cb[i]) == 1,
            "request %d after EINTR %d", i, err);
    }

  return EXIT_SUCCESS;
}

/* A list that is too long: EINVAL and no request started */

int case_lio_nent(int argc, FAR char **argv)
{
  int err;
  int fd;
  int ret;

  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  memset(g_long, 0, sizeof(g_long));
  aiotl_init(&g_cb[0], fd, g_buf[0], 16, 0);
  g_cb[0].aio_lio_opcode = LIO_WRITE;
  g_long[0] = &g_cb[0];

  ret = lio_listio(LIO_WAIT, g_long, AIO_LISTIO_MAX + 1, NULL);
  err = errno;
  CHECK(ret == -1 && err == EINVAL, "lio_listio %d errno %d", ret, err);
  usleep(200000);
  CHECK(lseek(fd, 0, SEEK_END) == 0, "a request was started");

  ret = lio_listio(LIO_WAIT, g_long, AIO_LISTIO_MAX, NULL);
  CHECK(ret == 0, "lio_listio of AIO_LISTIO_MAX errno %d", errno);
  CHECK(lseek(fd, 0, SEEK_END) == 16, "file size");
  close(fd);
  return EXIT_SUCCESS;
}
