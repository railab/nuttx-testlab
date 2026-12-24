/****************************************************************************
 * apps/aiotl/aiotl_cancel.c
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

/* aio_cancel() of requests that wait for the data of a pipe */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#include <sys/wait.h>

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define SIG_ONE         (SIGRTMIN + 1)
#define SIG_LIST        (SIGRTMIN + 2)
#define NREQ            (CONFIG_FS_NAIOC - 1)

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void ignored(int signo, FAR siginfo_t *info, FAR void *context)
{
}

static void sig_setup(int signo)
{
  struct sigaction act;
  sigset_t set;

  memset(&act, 0, sizeof(act));
  act.sa_sigaction = ignored;
  act.sa_flags     = SA_SIGINFO;
  sigaction(signo, &act, NULL);

  sigemptyset(&set);
  sigaddset(&set, signo);
  pthread_sigmask(SIG_BLOCK, &set, NULL);
}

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

/* Submit NREQ reads of one byte of an empty pipe */

static int submit(void)
{
  int i;

  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[0][0], g_buf[i], 1, 0);
      g_cb[i].aio_sigevent.sigev_notify          = SIGEV_SIGNAL;
      g_cb[i].aio_sigevent.sigev_signo           = SIG_ONE;
      g_cb[i].aio_sigevent.sigev_value.sival_int = i;
      CHECK(aio_read(&g_cb[i]) == 0, "aio_read %d", errno);
    }

  usleep(100000);
  return EXIT_SUCCESS;
}

/* After aio_cancel() returned 'ret' for all requests: check the canceled
 * ones, feed the others and check that they end normally
 */

static int check_all(int ret)
{
  static const char data[] = "abcdefghijklmnopqrstuvwxyzABCDEF";
  uint32_t got = 0;
  int canceled = 0;
  int err;
  int i;

  for (i = 0; i < NREQ; i++)
    {
      err = aio_error(&g_cb[i]);
      CHECK(err == EINPROGRESS || err == ECANCELED, "request %d status %d",
            i, err);
      if (err == ECANCELED)
        {
          canceled++;
          CHECK(aio_return(&g_cb[i]) == -1, "canceled request %d return", i);
        }
    }

  CHECK(ret == (canceled == NREQ ? AIO_CANCELED : AIO_NOTCANCELED),
        "aio_cancel %d with %d of %d canceled", ret, canceled, NREQ);

  if (canceled < NREQ)
    {
      CHECK(write(g_pipe[0][1], data, NREQ - canceled) == NREQ - canceled,
            "write %d", errno);
    }

  for (i = 0; i < NREQ; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      if (err == ECANCELED)
        {
          continue;
        }

      CHECK(err == 0 && aio_return(&g_cb[i]) == 1, "request %d status %d",
            i, err);
      err = g_buf[i][0] - 'a';
      CHECK(err >= 0 && err < NREQ - canceled && !(got & (1u << err)),
            "request %d data", i);
      got |= 1u << err;
    }

  return EXIT_SUCCESS;
}

/* Another task: cancel everything on the same descriptor number, which
 * is another file here
 */

static int cancel_child(int argc, FAR char *argv[])
{
  int fd = atoi(argv[1]);
  int file;
  int ret;

  file = open(AIOTL_FILE, O_RDWR | O_CREAT, 0666);
  if (file < 0 || dup2(file, fd) < 0)
    {
      return 99;
    }

  ret = aio_cancel(fd, NULL);
  close(file);
  return ret < 0 ? 98 : ret;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Cancel one request, then all of the descriptor */

int case_cancel(int argc, FAR char **argv)
{
  siginfo_t info;
  uint32_t seen = 0;
  int err;
  int i;
  int ret;

  sig_setup(SIG_ONE);
  CHECK(aiotl_pipe(0) == 0 && aiotl_pipe(1) == 0, "pipe %d", errno);
  if (submit() != EXIT_SUCCESS)
    {
      return EXIT_FAILURE;
    }

  /* A request on another descriptor */

  aiotl_init(&g_cb[NREQ], g_pipe[1][0], g_buf[NREQ], 1, 0);
  CHECK(aio_read(&g_cb[NREQ]) == 0, "aio_read %d", errno);

  ret = aio_cancel(g_pipe[0][0], &g_cb[NREQ - 1]);
  err = aio_error(&g_cb[NREQ - 1]);
  CHECK((ret == AIO_CANCELED && err == ECANCELED) ||
        (ret == AIO_NOTCANCELED && err == EINPROGRESS),
        "aio_cancel of one request %d status %d", ret, err);
  for (i = 0; i < NREQ - 1; i++)
    {
      CHECK(aio_error(&g_cb[i]) == EINPROGRESS, "request %d status", i);
    }

  ret = aio_cancel(g_pipe[0][0], NULL);
  if (check_all(ret) != EXIT_SUCCESS)
    {
      return EXIT_FAILURE;
    }

  for (i = 0; i < NREQ; i++)
    {
      CHECK(sig_get(SIG_ONE, &info, 5000) == SIG_ONE, "signal %d of %d", i,
            NREQ);
      err = info.si_value.sival_int;
      CHECK(err >= 0 && err < NREQ && !(seen & (1u << err)),
            "signal value %d", err);
      seen |= 1u << err;
    }

  CHECK(sig_get(SIG_ONE, &info, 100) < 0, "one signal too many");

  CHECK(aio_error(&g_cb[NREQ]) == EINPROGRESS,
        "request on another descriptor %d", aio_error(&g_cb[NREQ]));
  CHECK(write(g_pipe[1][1], "x", 1) == 1, "write %d", errno);
  err = aiotl_wait(&g_cb[NREQ], AIOTL_WAIT * 1000);
  CHECK(err == 0 && aio_return(&g_cb[NREQ]) == 1,
        "request on another descriptor %d", err);
  ret = aio_cancel(g_pipe[0][0], NULL);
  CHECK(ret == AIO_ALLDONE, "aio_cancel at the end %d", ret);
  return EXIT_SUCCESS;
}

/* The list signal comes when the last request that was not canceled is
 * done
 */

int case_cancel_lio(int argc, FAR char **argv)
{
  FAR struct aiocb *list[NREQ];
  struct sigevent event;
  siginfo_t info;
  int busy = 0;
  int i;
  int ret;

  sig_setup(SIG_LIST);
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[0][0], g_buf[i], 1, 0);
      g_cb[i].aio_lio_opcode = LIO_READ;
      list[i] = &g_cb[i];
    }

  memset(&event, 0, sizeof(event));
  event.sigev_notify          = SIGEV_SIGNAL;
  event.sigev_signo           = SIG_LIST;
  event.sigev_value.sival_int = 77;
  CHECK(lio_listio(LIO_NOWAIT, list, NREQ, &event) == 0, "lio_listio %d",
        errno);
  usleep(100000);

  ret = aio_cancel(g_pipe[0][0], NULL);
  for (i = 0; i < NREQ; i++)
    {
      busy += aio_error(&g_cb[i]) == EINPROGRESS;
    }

  if (busy > 0)
    {
      CHECK(sig_get(SIG_LIST, &info, 200) < 0,
            "list signal with %d requests in progress", busy);
    }

  if (check_all(ret) != EXIT_SUCCESS)
    {
      return EXIT_FAILURE;
    }

  CHECK(sig_get(SIG_LIST, &info, 5000) == SIG_LIST, "no list signal");
  CHECK(info.si_value.sival_int == 77, "si_value %d",
        info.si_value.sival_int);
  CHECK(sig_get(SIG_LIST, &info, 100) < 0, "second list signal");
  return EXIT_SUCCESS;
}

/* aio_cancel() of one task and the requests of another one */

int case_cancel_task(int argc, FAR char **argv)
{
  FAR char *args[2];
  char text[8];
  int canceled = 0;
  int status = 0;
  int err;
  int i;
  int pid;

  sig_setup(SIG_ONE);
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  if (submit() != EXIT_SUCCESS)
    {
      return EXIT_FAILURE;
    }

  snprintf(text, sizeof(text), "%d", g_pipe[0][0]);
  args[0] = text;
  args[1] = NULL;
  pid = task_create("aiotl_child", CONFIG_TESTLAB_AIOTL_PRIORITY,
                    CONFIG_TESTLAB_AIOTL_STACKSIZE, cancel_child, args);
  CHECK(pid > 0, "task_create %d", errno);
  CHECK(waitpid(pid, &status, 0) == pid, "waitpid %d", errno);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) < 98, "child status 0x%x",
        status);

  for (i = 0; i < NREQ; i++)
    {
      canceled += aio_error(&g_cb[i]) == ECANCELED;
    }

  CHECK(canceled == 0, "requests canceled by another task: %d", canceled);
  CHECK(WEXITSTATUS(status) == AIO_ALLDONE, "aio_cancel of the child %d",
        WEXITSTATUS(status));

  for (i = 0; i < NREQ; i++)
    {
      CHECK(write(g_pipe[0][1], "x", 1) == 1, "write %d", errno);
    }

  for (i = 0; i < NREQ; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "request %d status %d", i, err);
    }

  return EXIT_SUCCESS;
}
