/****************************************************************************
 * apps/gaitl/gaitl_main.c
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

/* Checks of the Linux asynchronous name lookup, getaddrinfo_a(3).
 *
 * The host DNS server answers the names given on the command line; it
 * delays the answer of the "slow" names, so that a lookup stays in
 * progress for a known time.  Every run prints one verdict line.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <malloc.h>
#include <netdb.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <netinet/in.h>
#include <sys/socket.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define GAITL_NREQ      3
#define GAITL_WAIT_SEC  30          /* Upper bound of any wait */
#define GAITL_SIGNO     SIGUSR1
#define GAITL_VALUE     0x5a
#define GAITL_PORT      4242
#define GAITL_CYCLES    6

#define CHECK(cond, ...) \
  do \
    { \
      if (!(cond)) \
        { \
          printf("gaitl: FAIL " __VA_ARGS__); \
          printf("\n"); \
          return EXIT_FAILURE; \
        } \
    } \
  while (0)

#define CASE(name, nargs, func) {name, nargs, func}

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct gaitl_case_s
{
  FAR const char *name;
  int nargs;
  CODE int (*func)(FAR char **argv);
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* Static: a failed check may leave a lookup in progress */

static struct gaicb g_req[GAITL_NREQ];
static FAR struct gaicb *g_list[GAITL_NREQ];
static struct addrinfo g_hints;

static volatile sig_atomic_t g_caught;
static volatile int g_notified;
static volatile int g_notify_value;
static volatile bool g_notify_other;
static volatile bool g_notify_done;
static pthread_t g_main;
static int g_nreq;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void req_init(int i, FAR const char *name)
{
  memset(&g_req[i], 0, sizeof(g_req[i]));
  g_req[i].ar_name    = name;
  g_req[i].ar_request = &g_hints;
  g_list[i]           = &g_req[i];
}

/* True when the result of the request holds the IPv4 address */

static bool req_has(int i, FAR const char *addr)
{
  FAR struct addrinfo *ai;
  char text[NI_MAXHOST];

  for (ai = g_req[i].ar_result; ai != NULL; ai = ai->ai_next)
    {
      if (getnameinfo(ai->ai_addr, ai->ai_addrlen, text, sizeof(text),
                      NULL, 0, NI_NUMERICHOST) == 0 &&
          strcmp(text, addr) == 0)
        {
          return true;
        }
    }

  return false;
}

static unsigned int elapsed_ms(FAR const struct timespec *since)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (now.tv_sec - since->tv_sec) * 1000 +
         (now.tv_nsec - since->tv_nsec) / 1000000;
}

/* Wait until the request is complete and return its status */

static int req_wait(int i)
{
  FAR const struct gaicb *one[1];
  struct timespec start;
  struct timespec ts;

  one[0]     = &g_req[i];
  ts.tv_sec  = 1;
  ts.tv_nsec = 0;
  clock_gettime(CLOCK_MONOTONIC, &start);
  while (gai_error(&g_req[i]) == EAI_INPROGRESS &&
         elapsed_ms(&start) < GAITL_WAIT_SEC * 1000)
    {
      gai_suspend(one, 1, &ts);
    }

  return gai_error(&g_req[i]);
}

static int submit(int n, FAR struct sigevent *sevp)
{
  g_nreq = n;
  return getaddrinfo_a(GAI_NOWAIT, g_list, n, sevp);
}

/* Return the signal number received within 'sec' seconds, else -1 */

static int sig_get(FAR siginfo_t *info, int sec)
{
  struct timespec ts;
  sigset_t set;

  sigemptyset(&set);
  sigaddset(&set, GAITL_SIGNO);
  ts.tv_sec  = sec;
  ts.tv_nsec = 0;
  return sigtimedwait(&set, info, &ts);
}

static void sig_setup(FAR struct sigevent *sevp)
{
  sigset_t set;

  sigemptyset(&set);
  sigaddset(&set, GAITL_SIGNO);
  pthread_sigmask(SIG_BLOCK, &set, NULL);

  memset(sevp, 0, sizeof(*sevp));
  sevp->sigev_notify          = SIGEV_SIGNAL;
  sevp->sigev_signo           = GAITL_SIGNO;
  sevp->sigev_value.sival_int = GAITL_VALUE;
}

static void thread_notify(union sigval value)
{
  int i;
  bool done = true;

  for (i = 0; i < g_nreq; i++)
    {
      done = done && gai_error(&g_req[i]) != EAI_INPROGRESS;
    }

  g_notify_value = value.sival_int;
  g_notify_other = pthread_equal(pthread_self(), g_main) == 0;
  g_notify_done  = done;
  g_notified++;
}

static void thread_setup(FAR struct sigevent *sevp)
{
  g_main = pthread_self();
  memset(sevp, 0, sizeof(*sevp));
  sevp->sigev_notify          = SIGEV_THREAD;
  sevp->sigev_notify_function = thread_notify;
  sevp->sigev_value.sival_int = GAITL_VALUE;
}

static void thread_wait(int sec)
{
  struct timespec start;

  clock_gettime(CLOCK_MONOTONIC, &start);
  while (g_notified == 0 && elapsed_ms(&start) < sec * 1000u)
    {
      usleep(20000);
    }
}

/* GAI_WAIT: name addr missing */

static int case_wait(FAR char **argv)
{
  FAR struct addrinfo *ai;
  int ret;

  g_hints.ai_socktype = SOCK_STREAM;
  req_init(0, argv[0]);
  g_req[0].ar_service = "4242";
  g_list[1] = NULL;
  req_init(2, argv[2]);

  ret = getaddrinfo_a(GAI_WAIT, g_list, 3, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  CHECK(gai_error(&g_req[0]) == 0, "request 0 %d", gai_error(&g_req[0]));
  CHECK(gai_error(&g_req[2]) == EAI_NONAME, "request 2 %d",
        gai_error(&g_req[2]));
  CHECK(req_has(0, argv[1]), "address");

  ai = g_req[0].ar_result;
  CHECK(ai->ai_family == AF_INET && ai->ai_socktype == SOCK_STREAM &&
        ((FAR struct sockaddr_in *)ai->ai_addr)->sin_port ==
        htons(GAITL_PORT), "hints or service ignored");
  freeaddrinfo(ai);
  return EXIT_SUCCESS;
}

static int case_mode(FAR char **argv)
{
  int ret;

  req_init(0, argv[0]);
  ret = getaddrinfo_a(GAI_WAIT + GAI_NOWAIT + 100, g_list, 1, NULL);
  CHECK(ret == EAI_SYSTEM, "returned %d", ret);
  return EXIT_SUCCESS;
}

/* name addr */

static int case_nowait(FAR char **argv)
{
  FAR const struct gaicb *one[1];
  struct timespec start;
  unsigned int ms;
  int ret;

  req_init(0, argv[0]);
  one[0] = &g_req[0];
  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = submit(1, NULL);
  ms = elapsed_ms(&start);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  CHECK(ms < 1000, "GAI_NOWAIT blocked %u ms", ms);
  ret = gai_error(&g_req[0]);
  CHECK(ret == EAI_INPROGRESS, "gai_error %d", ret);

  ret = gai_suspend(one, 1, NULL);
  CHECK(ret == 0, "gai_suspend %d", ret);
  ret = gai_error(&g_req[0]);
  CHECK(ret == 0, "status %d", ret);
  CHECK(req_has(0, argv[1]), "address");
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

/* name addr */

static int case_timeout(FAR char **argv)
{
  FAR const struct gaicb *one[1];
  struct timespec start;
  struct timespec ts;
  unsigned int ms;
  int ret;

  req_init(0, argv[0]);
  one[0] = &g_req[0];
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);

  ts.tv_sec  = 0;
  ts.tv_nsec = 300000000;
  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = gai_suspend(one, 1, &ts);
  ms = elapsed_ms(&start);
  CHECK(ret == EAI_AGAIN, "gai_suspend %d", ret);
  CHECK(ms >= 290 && ms < 1500, "waited %u ms", ms);
  ret = gai_error(&g_req[0]);
  CHECK(ret == EAI_INPROGRESS, "gai_error %d", ret);

  ret = req_wait(0);
  CHECK(ret == 0, "status %d", ret);
  CHECK(req_has(0, argv[1]), "address");
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

/* name addr */

static int case_alldone(FAR char **argv)
{
  FAR const struct gaicb *none[2];
  FAR const struct gaicb *one[1];
  struct timespec ts;
  int ret;

  none[0]    = NULL;
  none[1]    = NULL;
  ts.tv_sec  = 2;
  ts.tv_nsec = 0;
  ret = gai_suspend(none, 2, &ts);
  CHECK(ret == EAI_ALLDONE, "no requests: %d", ret);

  req_init(0, argv[0]);
  one[0] = &g_req[0];
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  ret = req_wait(0);
  CHECK(ret == 0, "status %d", ret);
  ret = gai_suspend(one, 1, &ts);
  CHECK(ret == EAI_ALLDONE, "completed request: %d", ret);
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

static void intr_handler(int signo)
{
  g_caught = 1;
}

static FAR void *intr_thread(FAR void *arg)
{
  usleep(500000);
  pthread_kill(g_main, GAITL_SIGNO);
  return NULL;
}

/* name addr */

static int case_intr(FAR char **argv)
{
  FAR const struct gaicb *one[1];
  struct sigaction sa;
  struct timespec ts;
  pthread_t tid;
  int ret;

  memset(&sa, 0, sizeof(sa));
  sa.sa_handler = intr_handler;
  sigaction(GAITL_SIGNO, &sa, NULL);

  req_init(0, argv[0]);
  one[0] = &g_req[0];
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);

  g_main = pthread_self();
  CHECK(pthread_create(&tid, NULL, intr_thread, NULL) == 0, "thread");

  ts.tv_sec  = GAITL_WAIT_SEC;
  ts.tv_nsec = 0;
  ret = gai_suspend(one, 1, &ts);
  pthread_join(tid, NULL);
  CHECK(g_caught != 0, "signal not caught");
  CHECK(ret == EAI_INTR, "gai_suspend returned %d, not EAI_INTR", ret);
  return EXIT_SUCCESS;
}

/* name1 addr1 name2 addr2 */

static int case_signal(FAR char **argv)
{
  struct sigevent sev;
  siginfo_t info;
  int ret;

  sig_setup(&sev);
  req_init(0, argv[0]);
  req_init(1, argv[2]);
  ret = submit(2, &sev);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);

  ret = sig_get(&info, GAITL_WAIT_SEC);
  CHECK(ret == GAITL_SIGNO, "no signal");
  CHECK(info.si_value.sival_int == GAITL_VALUE, "sigev_value %d",
        info.si_value.sival_int);
  CHECK(gai_error(&g_req[0]) == 0 && gai_error(&g_req[1]) == 0,
        "signal with status %d %d", gai_error(&g_req[0]),
        gai_error(&g_req[1]));
  CHECK(req_has(0, argv[1]) && req_has(1, argv[3]), "address");
  CHECK(sig_get(&info, 1) < 0, "second signal for one batch");
  freeaddrinfo(g_req[0].ar_result);
  freeaddrinfo(g_req[1].ar_result);
  return EXIT_SUCCESS;
}

/* name */

static int case_sicode(FAR char **argv)
{
#ifdef SI_ASYNCNL
  struct sigevent sev;
  siginfo_t info;
  int ret;

  sig_setup(&sev);
  req_init(0, argv[0]);
  ret = submit(1, &sev);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  ret = sig_get(&info, GAITL_WAIT_SEC);
  CHECK(ret == GAITL_SIGNO, "no signal");
  CHECK(info.si_code == SI_ASYNCNL, "si_code %d, not SI_ASYNCNL",
        info.si_code);
  return EXIT_SUCCESS;
#else
  CHECK(false, "SI_ASYNCNL is not defined");
#endif
}

/* name1 addr1 name2 addr2 */

static int case_thread(FAR char **argv)
{
  struct sigevent sev;
  int ret;

  thread_setup(&sev);
  req_init(0, argv[0]);
  req_init(1, argv[2]);
  ret = submit(2, &sev);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);

  thread_wait(GAITL_WAIT_SEC);
  usleep(500000);
  CHECK(g_notified == 1, "function called %d times", g_notified);
  CHECK(g_notify_value == GAITL_VALUE, "sigev_value %d", g_notify_value);
  CHECK(g_notify_other, "called on the submitting thread");
  CHECK(g_notify_done, "called with a lookup in progress");
  CHECK(req_has(0, argv[1]) && req_has(1, argv[3]), "address");
  freeaddrinfo(g_req[0].ar_result);
  freeaddrinfo(g_req[1].ar_result);
  return EXIT_SUCCESS;
}

/* True for the results of gai_cancel() on a request that was not done */

static bool cancel_refused(int ret)
{
#ifdef EAI_NOTCANCELED
  return ret == EAI_NOTCANCELED;
#else
  return false;
#endif
}

/* slow1 addr1 slow2 addr2: cancel only the second request */

static int case_cancel_queued(FAR char **argv)
{
  int canceled;
  int ret;

  req_init(0, argv[0]);
  req_init(1, argv[2]);
  ret = submit(2, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  usleep(300000);

  canceled = gai_cancel(&g_req[1]);
  CHECK(canceled == EAI_CANCELED || cancel_refused(canceled),
        "gai_cancel %d", canceled);
  if (canceled == EAI_CANCELED)
    {
      CHECK(gai_error(&g_req[1]) == EAI_CANCELED, "canceled request %d",
            gai_error(&g_req[1]));
    }
  else
    {
      CHECK(req_wait(1) == 0, "refused request %d", gai_error(&g_req[1]));
    }

  ret = req_wait(0);
  CHECK(ret == 0, "request that was not canceled: %d", ret);
  CHECK(req_has(0, argv[1]), "address");
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

/* slow signal|thread: cancel the only request, expect the notification */

static int case_cancel(FAR char **argv)
{
  bool thread = strcmp(argv[1], "thread") == 0;
  struct sigevent sev;
  siginfo_t info;
  int canceled;
  int ret;

  if (thread)
    {
      thread_setup(&sev);
    }
  else
    {
      sig_setup(&sev);
    }

  req_init(0, argv[0]);
  ret = submit(1, &sev);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  usleep(300000);

  canceled = gai_cancel(&g_req[0]);
  CHECK(canceled == EAI_CANCELED || cancel_refused(canceled),
        "gai_cancel %d", canceled);
  ret = canceled == EAI_CANCELED ? gai_error(&g_req[0]) : req_wait(0);
  CHECK(ret == (canceled == EAI_CANCELED ? EAI_CANCELED : 0),
        "status %d after gai_cancel %d", ret, canceled);

  if (thread)
    {
      thread_wait(10);
      CHECK(g_notified == 1, "function called %d times", g_notified);
    }
  else
    {
      CHECK(sig_get(&info, 10) == GAITL_SIGNO, "no signal");
    }

  ret = gai_cancel(&g_req[0]);
  CHECK(ret == EAI_ALLDONE, "second gai_cancel %d", ret);
  return EXIT_SUCCESS;
}

/* name addr */

static int case_cancel_done(FAR char **argv)
{
  int ret;

  req_init(0, argv[0]);
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  ret = req_wait(0);
  CHECK(ret == 0, "status %d", ret);
  ret = gai_cancel(&g_req[0]);
  CHECK(ret == EAI_ALLDONE, "gai_cancel %d", ret);
  CHECK(gai_error(&g_req[0]) == 0, "status %d", gai_error(&g_req[0]));
  CHECK(req_has(0, argv[1]), "address lost");
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

/* slow1 slow2: gai_cancel(NULL) */

static int case_cancel_null(FAR char **argv)
{
  int canceled;
  int ret;

  req_init(0, argv[0]);
  req_init(1, argv[1]);
  ret = submit(2, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  usleep(300000);

  canceled = gai_cancel(NULL);
  CHECK(canceled == EAI_CANCELED || canceled == EAI_ALLDONE ||
        cancel_refused(canceled), "gai_cancel(NULL) %d", canceled);
  return EXIT_SUCCESS;
}

static int case_notcanceled(FAR char **argv)
{
#ifdef EAI_NOTCANCELED
  return EXIT_SUCCESS;
#else
  CHECK(false, "EAI_NOTCANCELED is not defined");
#endif
}

static int case_strerror(FAR char **argv)
{
  static const int codes[] =
    {
      EAI_INPROGRESS, EAI_CANCELED, EAI_ALLDONE, EAI_INTR
    };

  char unknown[64];
  char text[4][64];
  int i;
  int j;

  strlcpy(unknown, gai_strerror(12345), sizeof(unknown));
  for (i = 0; i < 4; i++)
    {
      strlcpy(text[i], gai_strerror(codes[i]), sizeof(text[i]));
      printf("gaitl: code %d \"%s\"\n", codes[i], text[i]);
      CHECK(text[i][0] != '\0' && strcmp(text[i], unknown) != 0 &&
            strncmp(text[i], "Unknown", 7) != 0, "no text for %d",
            codes[i]);
      for (j = 0; j < i; j++)
        {
          CHECK(strcmp(text[i], text[j]) != 0, "same text for %d and %d",
                codes[i], codes[j]);
        }
    }

  return EXIT_SUCCESS;
}

/* slow addr1 fast addr2: the fast name completes first */

static int case_parallel(FAR char **argv)
{
  FAR const struct gaicb *one[1];
  struct timespec ts;
  int ret;

  req_init(0, argv[0]);
  req_init(1, argv[2]);
  one[0] = &g_req[1];
  ret = submit(2, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);

  ts.tv_sec  = 2;
  ts.tv_nsec = 0;
  ret = gai_suspend(one, 1, &ts);
  CHECK(ret == 0, "second request waits for the first: %d", ret);
  CHECK(req_has(1, argv[3]), "address");
  ret = gai_error(&g_req[0]);
  CHECK(ret == EAI_INPROGRESS, "first request %d", ret);
  CHECK(req_wait(0) == 0, "first request %d", gai_error(&g_req[0]));
  CHECK(req_has(0, argv[1]), "address");
  freeaddrinfo(g_req[0].ar_result);
  freeaddrinfo(g_req[1].ar_result);
  return EXIT_SUCCESS;
}

/* One canceled lookup and one complete lookup */

static int cancel_cycle(FAR const char *slow, FAR const char *fast)
{
  int ret;

  req_init(0, slow);
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  usleep(200000);
  gai_cancel(&g_req[0]);
  ret = req_wait(0);
  CHECK(ret == EAI_CANCELED || ret == 0, "canceled request %d", ret);
  if (ret == 0)
    {
      freeaddrinfo(g_req[0].ar_result);
    }

  req_init(0, fast);
  ret = submit(1, NULL);
  CHECK(ret == 0, "getaddrinfo_a %d", ret);
  ret = req_wait(0);
  CHECK(ret == 0, "lookup after gai_cancel %d", ret);
  freeaddrinfo(g_req[0].ar_result);
  return EXIT_SUCCESS;
}

/* slow fast: no memory or descriptor is lost */

static int case_leak(FAR char **argv)
{
  struct mallinfo before;
  struct mallinfo after;
  int fd_before;
  int fd_after;
  int i;

  for (i = 0; i < 2; i++)
    {
      if (cancel_cycle(argv[0], argv[1]) != EXIT_SUCCESS)
        {
          return EXIT_FAILURE;
        }
    }

  sleep(2);
  before    = mallinfo();
  fd_before = dup(1);
  close(fd_before);

  for (i = 0; i < GAITL_CYCLES; i++)
    {
      if (cancel_cycle(argv[0], argv[1]) != EXIT_SUCCESS)
        {
          return EXIT_FAILURE;
        }
    }

  sleep(2);
  after    = mallinfo();
  fd_after = dup(1);
  close(fd_after);

  printf("gaitl: heap %d -> %d fd %d -> %d\n", (int)before.uordblks,
         (int)after.uordblks, fd_before, fd_after);
  CHECK(fd_after == fd_before, "descriptor leak");

  /* Less than one worker stack for all the cycles */

  CHECK((int)after.uordblks - (int)before.uordblks <
        CONFIG_NETDB_GETADDRINFO_A_STACKSIZE / 2, "heap grew");
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  static const struct gaitl_case_s cases[] =
    {
      CASE("wait", 3, case_wait),
      CASE("mode", 1, case_mode),
      CASE("nowait", 2, case_nowait),
      CASE("timeout", 2, case_timeout),
      CASE("alldone", 2, case_alldone),
      CASE("intr", 2, case_intr),
      CASE("signal", 4, case_signal),
      CASE("sicode", 1, case_sicode),
      CASE("thread", 4, case_thread),
      CASE("cancel-queued", 4, case_cancel_queued),
      CASE("cancel", 2, case_cancel),
      CASE("cancel-done", 2, case_cancel_done),
      CASE("cancel-null", 2, case_cancel_null),
      CASE("notcanceled", 0, case_notcanceled),
      CASE("strerror", 0, case_strerror),
      CASE("parallel", 4, case_parallel),
      CASE("leak", 2, case_leak)
    };

  size_t i;

  /* A flat build keeps the data of the last run */

  g_caught   = 0;
  g_notified = 0;

  memset(&g_hints, 0, sizeof(g_hints));
  g_hints.ai_family = AF_INET;

  for (i = 0; argc > 1 && i < sizeof(cases) / sizeof(cases[0]); i++)
    {
      if (strcmp(argv[1], cases[i].name) == 0 &&
          argc == 2 + cases[i].nargs)
        {
          if (cases[i].func(&argv[2]) != EXIT_SUCCESS)
            {
              return EXIT_FAILURE;
            }

          printf("gaitl: PASS %s\n", cases[i].name);
          return EXIT_SUCCESS;
        }
    }

  printf("gaitl: FAIL usage\n");
  return EXIT_FAILURE;
}
