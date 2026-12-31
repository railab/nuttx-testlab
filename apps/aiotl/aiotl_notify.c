/****************************************************************************
 * apps/aiotl/aiotl_notify.c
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

/* Completion notification: SIGEV_SIGNAL, SIGEV_THREAD, SIGEV_NONE */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <semaphore.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define SIG_ONE         (SIGRTMIN + 1)
#define SIG_LIST        (SIGRTMIN + 2)
#define NREQ            6
#define NOWN            (CONFIG_SCHED_LPNTHREADS + 1)
#define NREUSE          2000
#define VALUE           0x1234
#define LOW_PRIORITY    50
#define HOLD_PRIORITY   (CONFIG_SCHED_LPWORKPRIORITY + 10)

/****************************************************************************
 * Private Data
 ****************************************************************************/

static volatile int g_caught;
static volatile int g_calls[AIOTL_NCB];
static volatile int g_ncalls;
static volatile int g_wrong;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void caught(int signo, FAR siginfo_t *info, FAR void *context)
{
  g_caught++;
}

/* Queue the signal with its value and keep it pending until accepted */

static void sig_setup(int signo)
{
  struct sigaction act;
  sigset_t set;

  memset(&act, 0, sizeof(act));
  act.sa_sigaction = caught;
  act.sa_flags     = SA_SIGINFO;
  sigaction(signo, &act, NULL);

  sigemptyset(&set);
  sigaddset(&set, signo);
  pthread_sigmask(SIG_BLOCK, &set, NULL);
}

/* Return the signal number accepted within 'ms', else -1 */

static int sig_get(int signo, FAR siginfo_t *info, unsigned int ms)
{
  struct timespec ts;
  sigset_t set;
  int ret;

  sigemptyset(&set);
  sigaddset(&set, signo);
  ts.tv_sec  = ms / 1000;
  ts.tv_nsec = (ms % 1000) * 1000000;
  do
    {
      ret = sigtimedwait(&set, info, &ts);
    }
  while (ret < 0 && errno == EINTR);

  return ret;
}

static void sig_event(FAR struct sigevent *event, int signo, int value)
{
  memset(event, 0, sizeof(*event));
  event->sigev_notify          = SIGEV_SIGNAL;
  event->sigev_signo           = signo;
  event->sigev_value.sival_int = value;
}

static int set_priority(int priority)
{
  struct sched_param param;

  param.sched_priority = priority;
  return sched_setparam(0, &param);
}

#ifdef CONFIG_SMP
static FAR void *hold_cpu(FAR void *arg)
{
  FAR volatile bool *held = arg;

  *held = true;
  while (*held)
    {
    }

  return NULL;
}

/* Keep all CPUs but one busy above the priority of the workers: they then
 * preempt a caller with LOW_PRIORITY and end its requests before it goes on
 */

static int hold_cpus(FAR pthread_t *thread, FAR volatile bool *held)
{
  struct sched_param param;
  pthread_attr_t attr;
  cpu_set_t set;
  int ret;
  int i;

  param.sched_priority = HOLD_PRIORITY;
  pthread_attr_init(&attr);
  pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
  pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
  pthread_attr_setschedparam(&attr, &param);
  for (i = 1; i < CONFIG_NCPUS; i++)
    {
      CPU_ZERO(&set);
      CPU_SET(i, &set);
      pthread_attr_setaffinity_np(&attr, sizeof(set), &set);
      held[i] = false;
      ret = pthread_create(&thread[i], &attr, hold_cpu,
                           (FAR void *)&held[i]);
      CHECK(ret == 0, "pthread_create %d", ret);
      while (!held[i])
        {
          usleep(1000);
        }
    }

  pthread_attr_destroy(&attr);
  return EXIT_SUCCESS;
}
#endif

/* Submit a list of 'n' file requests with a list signal; the last 'nnop'
 * of them are LIO_NOP, request 'bad' reads a file open for writing only
 */

static int lio_round(int fd, int n, int nnop, int bad)
{
  FAR struct aiocb *list[NREQ];
  struct sigevent event;
  siginfo_t info;
  int signo;
  int err;
  int i;

  for (i = 0; i < n; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], 16, i * 16);
      g_cb[i].aio_lio_opcode = i < n - nnop ? LIO_WRITE : LIO_NOP;
      if (i == bad)
        {
          g_cb[i].aio_lio_opcode = LIO_READ;
        }

      list[i] = &g_cb[i];
    }

  sig_event(&event, SIG_LIST, VALUE);
  if (lio_listio(LIO_NOWAIT, list, n, &event) < 0)
    {
      CHECK(bad >= 0 && errno == EIO, "lio_listio %d", errno);
    }

  signo = sig_get(SIG_LIST, &info, 3000);
  CHECK(signo == SIG_LIST, "no list signal");
  for (i = 0; i < n - nnop; i++)
    {
      err = aio_error(&g_cb[i]);
      CHECK(err == (i == bad ? EBADF : 0), "request %d status %d", i, err);
    }

  CHECK(info.si_value.sival_int == VALUE, "si_value %d",
        info.si_value.sival_int);
  CHECK(info.si_code == SI_ASYNCIO, "si_code %d", info.si_code);
  CHECK(sig_get(SIG_LIST, &info, 50) < 0, "second list signal");
  return EXIT_SUCCESS;
}

/* The same at the priority of the shell and below the worker threads */

static int lio_rounds(int n, int nnop, int bad)
{
  struct sched_param param;
  int fd;
  int i;
  int ret = EXIT_SUCCESS;

  sig_setup(SIG_LIST);
  sched_getparam(0, &param);
  fd = aiotl_open(AIOTL_FILE, O_WRONLY);
  CHECK(fd >= 0, "open %d", errno);

  for (i = 0; i < 20 && ret == EXIT_SUCCESS; i++)
    {
      CHECK(set_priority(i & 1 ? LOW_PRIORITY : param.sched_priority) == 0,
            "sched_setparam %d", errno);
      ret = lio_round(fd, n, nnop, bad);
    }

  set_priority(param.sched_priority);
  close(fd);
  return ret;
}

#ifdef CONFIG_SIG_EVTHREAD
static void notify(union sigval value)
{
  pthread_mutex_lock(&g_lock);
  if (value.sival_int >= 0 && value.sival_int < AIOTL_NCB)
    {
      g_calls[value.sival_int]++;
      g_wrong += aio_error(&g_cb[value.sival_int]) == EINPROGRESS;
    }
  else
    {
      g_wrong++;
    }

  g_ncalls++;
  pthread_mutex_unlock(&g_lock);
}

/* Return when all the functions run at the same time, or after 3 s */

static void notify_meet(union sigval value)
{
  struct timespec start;

  pthread_mutex_lock(&g_lock);
  g_ncalls++;
  pthread_mutex_unlock(&g_lock);

  clock_gettime(CLOCK_MONOTONIC, &start);
  while (g_ncalls < NOWN)
    {
      if (aiotl_elapsed(&start) > 3000)
        {
          g_wrong++;
          break;
        }

      usleep(10000);
    }

  pthread_mutex_lock(&g_lock);
  g_calls[0]++;
  pthread_mutex_unlock(&g_lock);
}

static void thread_event(FAR struct sigevent *event,
                         CODE void (*func)(union sigval), int value)
{
  memset(event, 0, sizeof(*event));
  event->sigev_notify          = SIGEV_THREAD;
  event->sigev_notify_function = func;
  event->sigev_value.sival_int = value;
}

static void calls_reset(void)
{
  memset((FAR void *)g_calls, 0, sizeof(g_calls));
  g_ncalls = 0;
  g_wrong  = 0;
}

/* Wait until the counter has the value */

static void calls_wait(FAR volatile int *counter, int value)
{
  struct timespec start;

  clock_gettime(CLOCK_MONOTONIC, &start);
  while (*counter < value && aiotl_elapsed(&start) < AIOTL_WAIT * 1000)
    {
      usleep(5000);
    }
}
#endif

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* One queued signal for each request, with its value and SI_ASYNCIO */

int case_signal(int argc, FAR char **argv)
{
  siginfo_t info;
  int seen[NREQ];
  int fd;
  int i;
  int v;

  memset(seen, 0, sizeof(seen));
  sig_setup(SIG_ONE);
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);

  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], AIOTL_BLOCK, i * AIOTL_BLOCK);
      sig_event(&g_cb[i].aio_sigevent, SIG_ONE, i);
      CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
    }

  for (i = 0; i < NREQ; i++)
    {
      CHECK(sig_get(SIG_ONE, &info, 5000) == SIG_ONE, "signal %d of %d", i,
            NREQ);
      v = info.si_value.sival_int;
      CHECK(info.si_signo == SIG_ONE, "si_signo %d", info.si_signo);
      CHECK(info.si_code == SI_ASYNCIO, "si_code %d", info.si_code);
      CHECK(v >= 0 && v < NREQ && !seen[v], "si_value %d", v);
      seen[v] = 1;
      CHECK(aio_error(&g_cb[v]) == 0, "request %d status %d", v,
            aio_error(&g_cb[v]));
    }

  CHECK(sig_get(SIG_ONE, &info, 100) < 0, "one signal too many");
  close(fd);
  return EXIT_SUCCESS;
}

/* SIGEV_NONE: no signal at all */

int case_none(int argc, FAR char **argv)
{
  struct sigaction act;
  int err;
  int fd;
  int i;
  int signo;

  g_caught = 0;
  memset(&act, 0, sizeof(act));
  act.sa_sigaction = caught;
  act.sa_flags     = SA_SIGINFO;
  for (signo = 1; signo <= SIGRTMAX; signo++)
    {
      if (signo != SIGKILL && signo != SIGSTOP && signo != SIGCHLD)
        {
          sigaction(signo, &act, NULL);
        }
    }

  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], 16, i * 16);
      CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "status %d", err);
    }

  usleep(50000);
  CHECK(g_caught == 0, "signals with SIGEV_NONE: %d", g_caught);
  close(fd);
  return EXIT_SUCCESS;
}

#ifdef CONFIG_SIG_EVTHREAD
/* The function is called once for each request, with its value */

int case_thread(int argc, FAR char **argv)
{
  int fd;
  int i;

  calls_reset();
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], AIOTL_BLOCK, i * AIOTL_BLOCK);
      thread_event(&g_cb[i].aio_sigevent, notify, i);
      CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
    }

  calls_wait(&g_ncalls, NREQ);
  usleep(100000);
  for (i = 0; i < NREQ; i++)
    {
      CHECK(g_calls[i] == 1, "request %d: %d calls", i, g_calls[i]);
    }

  CHECK(g_wrong == 0, "wrong value or request in progress");
  close(fd);
  return EXIT_SUCCESS;
}

/* The functions of several requests run at the same time */

int case_thread_own(int argc, FAR char **argv)
{
  int fd;
  int i;

  calls_reset();
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  for (i = 0; i < NOWN; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], 16, i * 16);
      thread_event(&g_cb[i].aio_sigevent, notify_meet, i);
      CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
    }

  calls_wait(&g_calls[0], NOWN);
  close(fd);
  CHECK(g_calls[0] == NOWN, "%d of %d calls", g_calls[0], NOWN);
  CHECK(g_wrong == 0, "a function waits for another one to return");
  return EXIT_SUCCESS;
}

/* Use the control block again as soon as the request is done */

int case_thread_reuse(int argc, FAR char **argv)
{
  struct timespec start;
  int fd;
  int i;

  calls_reset();
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  clock_gettime(CLOCK_MONOTONIC, &start);
  for (i = 0; i < NREUSE; i++)
    {
      aiotl_init(&g_cb[0], fd, g_buf[0], 1, 0);
      thread_event(&g_cb[0].aio_sigevent, notify, 0);
      CHECK(aio_write(&g_cb[0]) == 0, "aio_write %d", errno);
      while (aio_error(&g_cb[0]) == EINPROGRESS)
        {
          CHECK(aiotl_elapsed(&start) < 60000, "request %d hangs", i);
          sched_yield();
        }

      CHECK(aio_return(&g_cb[0]) == 1, "request %d", i);
    }

  calls_wait(&g_ncalls, NREUSE);
  close(fd);
  CHECK(g_ncalls == NREUSE, "lost calls: %d of %d", NREUSE - g_ncalls,
        NREUSE);
  return EXIT_SUCCESS;
}

/* One call when the last request of the list is done */

int case_lio_thread(int argc, FAR char **argv)
{
  FAR struct aiocb *list[NREQ];
  struct sigevent event;
  int fd;
  int i;

  calls_reset();
  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], fd, g_buf[i], 16, i * 16);
      g_cb[i].aio_lio_opcode = LIO_WRITE;
      list[i] = &g_cb[i];
    }

  /* Request 2 waits for the data of the pipe */

  aiotl_init(&g_cb[2], g_pipe[0][0], g_buf[2], 1, 0);
  g_cb[2].aio_lio_opcode = LIO_READ;

  thread_event(&event, notify, 2);
  CHECK(lio_listio(LIO_NOWAIT, list, NREQ, &event) == 0, "lio_listio %d",
        errno);
  usleep(200000);
  CHECK(g_ncalls == 0, "call before the last request is done");
  CHECK(write(g_pipe[0][1], "x", 1) == 1, "write %d", errno);
  calls_wait(&g_ncalls, 1);
  usleep(100000);
  CHECK(g_ncalls == 1, "%d calls", g_ncalls);
  CHECK(g_calls[2] == 1 && g_wrong == 0, "value or request in progress");
  close(fd);
  return EXIT_SUCCESS;
}
#endif

/* The list signal: once, with its value and SI_ASYNCIO */

int case_lio_signal(int argc, FAR char **argv)
{
  return lio_rounds(NREQ, 0, -1);
}

/* The same with LIO_NOP as the last element of the list */

int case_lio_nop(int argc, FAR char **argv)
{
  int ret;

#ifdef CONFIG_SMP
  volatile bool held[CONFIG_NCPUS];
  pthread_t thread[CONFIG_NCPUS];
  int i;

  /* Block the signal first, the threads inherit the mask */

  sig_setup(SIG_LIST);
  ret = hold_cpus(thread, held);
  if (ret != EXIT_SUCCESS)
    {
      return ret;
    }
#endif

  ret = lio_rounds(3, 1, -1);

#ifdef CONFIG_SMP
  for (i = 1; i < CONFIG_NCPUS; i++)
    {
      held[i] = false;
      pthread_join(thread[i], NULL);
    }
#endif

  return ret;
}

/* The same with a read of a file that is open for writing only */

int case_lio_badfd(int argc, FAR char **argv)
{
  return lio_rounds(NREQ, 0, 2);
}
