/****************************************************************************
 * apps/posixtl/posixtl_main.c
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

#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <poll.h>
#include <signal.h>
#include <time.h>
#include <sys/epoll.h>
#include <sys/select.h>
#include <sys/time.h>

#include "posixtl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* Signal of the timer and sigqueue() cases */

#define POSIXTL_SIGNO      SIGRTMIN

/* Period of the overrun_latched case and the number of periods that the
 * signal of the timer stays blocked.
 */

#define POSIXTL_PERIOD_MS  50
#define POSIXTL_PERIODS    10

/* Duration of the smp_live case and the timeout of its waits */

#define POSIXTL_LIVE_MS    10000
#define POSIXTL_WAIT_MS    100

/* Period of the SIGUSR1 sent to the pselect() thread of smp_live */

#define POSIXTL_KICK_MS    20

/* Threads of the smp_live case */

#define POSIXTL_LIVE_SELECT  0
#define POSIXTL_LIVE_EPOLL   1
#define POSIXTL_LIVE_SYNC    2
#define POSIXTL_LIVE_WRITEA  3
#define POSIXTL_LIVE_WRITEB  4
#define POSIXTL_LIVE_KICK    5
#define POSIXTL_LIVE_NTHREADS 6

/* A posix_close() flag that is neither 0 nor POSIX_CLOSE_RESTART */

#define POSIXTL_BAD_FLAG   0x40

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct posixtl_case_s
{
  FAR const char *name;
  CODE bool (*func)(void);
};

/* State shared by the threads of the smp_live case */

struct posixtl_live_s
{
  int pipea[2];
  int pipeb[2];
  pthread_t threads[POSIXTL_LIVE_NTHREADS];
  pthread_mutex_t lock;
  volatile bool stop;
  unsigned long count[POSIXTL_LIVE_NTHREADS];
  unsigned long eintr;
};

struct posixtl_live_arg_s
{
  FAR struct posixtl_live_s *live;
  int id;
};

/****************************************************************************
 * Private Function Prototypes
 ****************************************************************************/

static bool posixtl_overrun_latched(void);
static bool posixtl_reload(void);
static bool posixtl_thread_exit(void);
static bool posixtl_sender_pid(void);
static bool posixtl_itimer_einval(void);
#ifdef CONFIG_PIPES
static bool posixtl_smp_live(void);
#endif
static bool posixtl_posix_close(void);
static bool posixtl_posix_close_flag(void);
#ifdef CONFIG_PIPES
static bool posixtl_poll_nval(void);
#endif
static bool posixtl_sleep_signal(void);

/****************************************************************************
 * Private Data
 ****************************************************************************/

static const struct posixtl_case_s g_cases[] =
{
  { "overrun_latched", posixtl_overrun_latched },
  { "reload", posixtl_reload },
  { "thread_exit", posixtl_thread_exit },
  { "sender_pid", posixtl_sender_pid },
  { "itimer_einval", posixtl_itimer_einval },
  { "rt_fwd_sem", posixtl_rt_fwd_sem },
  { "rt_fwd_cond", posixtl_rt_fwd_cond },
  { "rt_fwd_mq", posixtl_rt_fwd_mq },
  { "rt_fwd_mutex", posixtl_rt_fwd_mutex },
  { "rt_back_sem", posixtl_rt_back_sem },
  { "rt_back_cond", posixtl_rt_back_cond },
  { "rt_back_mq", posixtl_rt_back_mq },
  { "rt_back_mutex", posixtl_rt_back_mutex },
  { "mono_sem", posixtl_mono_sem },
  { "mono_cond", posixtl_mono_cond },
#ifdef POSIXTL_HAVE_SPAWN
  { "spawn_open", posixtl_spawn_open },
  { "spawn_dup2", posixtl_spawn_dup2 },
  { "spawn_close", posixtl_spawn_close },
  { "spawn_sigmask", posixtl_spawn_sigmask },
  { "spawn_sigdef", posixtl_spawn_sigdef },
  { "spawn_sigcaught", posixtl_spawn_sigcaught },
  { "spawn_sigign", posixtl_spawn_sigign },
  { "spawn_sched", posixtl_spawn_sched },
  { "spawn_open_fail", posixtl_spawn_open_fail },
#endif
#ifdef CONFIG_PIPES
  { "smp_live", posixtl_smp_live },
#endif
  { "posix_close", posixtl_posix_close },
  { "posix_close_flag", posixtl_posix_close_flag },
#ifdef CONFIG_PIPES
  { "poll_nval", posixtl_poll_nval },
#endif
  { "sleep_signal", posixtl_sleep_signal },
};

static char g_reason[160];

/* SIGALRM handler runs of the sleep_signal case */

static volatile sig_atomic_t g_alrm;

/* SIGUSR1 handler runs of the smp_live case */

static volatile sig_atomic_t g_usr1;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* The cases accept their signals with sigtimedwait(): the handler only
 * sets SA_SIGINFO.
 */

static void posixtl_handler(int signo, FAR siginfo_t *info,
                            FAR void *context)
{
}

/* Catch signo with an SA_SIGINFO handler: POSIX queues the signals of
 * sigqueue() and SIGEV_SIGNAL only "if the SA_SIGINFO flag is set for
 * that signal".
 */

static bool posixtl_catch(int signo)
{
  struct sigaction act;

  memset(&act, 0, sizeof(act));
  act.sa_sigaction = posixtl_handler;
  act.sa_flags = SA_SIGINFO;
  sigemptyset(&act.sa_mask);
  if (sigaction(signo, &act, NULL) < 0)
    {
      return posixtl_fail("sigaction(%d) errno=%d", signo, errno);
    }

  return true;
}

static bool posixtl_mask(int how, int signo)
{
  sigset_t set;
  int ret;

  sigemptyset(&set);
  sigaddset(&set, signo);
  ret = pthread_sigmask(how, &set, NULL);
  if (ret != 0)
    {
      return posixtl_fail("pthread_sigmask(%d) ret=%d", signo, ret);
    }

  return true;
}

/* Catch and block signo */

static bool posixtl_setup(int signo)
{
  return posixtl_catch(signo) && posixtl_mask(SIG_BLOCK, signo);
}

/* Accept signo within ms milliseconds.  Returns signo, or -1 with errno
 * (EAGAIN: no signal).
 */

static int posixtl_wait(int signo, int ms, FAR siginfo_t *info)
{
  struct timespec ts;
  sigset_t set;

  sigemptyset(&set);
  sigaddset(&set, signo);
  posixtl_ns2ts(ms * POSIXTL_NS_MS, &ts);
  memset(info, 0, sizeof(*info));
  return sigtimedwait(&set, info, &ts);
}

static bool posixtl_create(clockid_t clockid, int signo, int value,
                           FAR timer_t *timerid)
{
  struct sigevent ev;

  memset(&ev, 0, sizeof(ev));
  ev.sigev_notify = SIGEV_SIGNAL;
  ev.sigev_signo = signo;
  ev.sigev_value.sival_int = value;
  if (timer_create(clockid, &ev, timerid) < 0)
    {
      return posixtl_fail("timer_create(%d) errno=%d", (int)clockid,
                          errno);
    }

  return true;
}

static int posixtl_arm(timer_t timerid, int64_t value_ns,
                       int64_t interval_ns)
{
  struct itimerspec spec;

  posixtl_ns2ts(value_ns, &spec.it_value);
  posixtl_ns2ts(interval_ns, &spec.it_interval);
  return timer_settime(timerid, 0, &spec, NULL);
}

/* Check the siginfo_t of a timer signal.  POSIX (2.4.3): "If si_code is
 * one of SI_QUEUE, SI_TIMER, SI_ASYNCIO, or SI_MESGQ, then si_value shall
 * contain the application-specified signal value."  <signal.h>: SI_TIMER
 * "Signal generated by expiration of a timer set by timer_settime()".
 */

static bool posixtl_check_timer_info(FAR const char *what,
                                     FAR const siginfo_t *info,
                                     int signo, int value)
{
  if (info->si_signo != signo || info->si_code != SI_TIMER ||
      info->si_value.sival_int != value)
    {
      return posixtl_fail("%s si_signo=%d si_code=%d si_value=%d, "
                          "want %d SI_TIMER(%d) %d", what, info->si_signo,
                          info->si_code, info->si_value.sival_int, signo,
                          SI_TIMER, value);
    }

  return true;
}

/* Resolution of the timers.  timer_settime(): "Time values that are
 * between two consecutive non-negative integer multiples of the
 * resolution of the specified timer shall be rounded up to the larger
 * multiple of the resolution."  The time left that timer_gettime() reads
 * can be up to one resolution more than the time set.
 */

static int64_t posixtl_res(void)
{
  struct timespec res;

  if (clock_getres(CLOCK_MONOTONIC, &res) < 0)
    {
      return 0;
    }

  return posixtl_ts2ns(&res);
}

/* timer_settime(): "When a timer for which a signal is still pending
 * expires, no signal shall be queued, and a timer overrun shall occur."
 * "The value returned by timer_getoverrun() shall apply to the most recent
 * expiration signal delivery or acceptance for the timer."
 *
 * A periodic timer runs with its signal blocked for POSIXTL_PERIODS
 * periods, then the signal is accepted.  The timer goes on with the signal
 * blocked: the next signal is generated and expirations go by, but none is
 * delivered or accepted, so the count stays the one of the acceptance.
 */

static bool posixtl_overrun_latched(void)
{
  int64_t period = POSIXTL_PERIOD_MS * POSIXTL_NS_MS;
  siginfo_t info;
  timer_t timerid;
  int first;
  int ret;

  if (!posixtl_setup(POSIXTL_SIGNO) ||
      !posixtl_create(CLOCK_MONOTONIC, POSIXTL_SIGNO, 1, &timerid))
    {
      return false;
    }

  if (posixtl_arm(timerid, period, period) != 0)
    {
      posixtl_fail("timer_settime errno=%d", errno);
      goto out;
    }

  posixtl_sleep_ms(POSIXTL_PERIOD_MS * POSIXTL_PERIODS);
  if (posixtl_wait(POSIXTL_SIGNO, 2000, &info) != POSIXTL_SIGNO)
    {
      posixtl_fail("no timer signal errno=%d", errno);
      goto out;
    }

  if (!posixtl_check_timer_info("first", &info, POSIXTL_SIGNO, 1))
    {
      goto out;
    }

  first = timer_getoverrun(timerid);
  posixtl_sleep_ms(POSIXTL_PERIOD_MS * 7 / 2);
  ret = timer_getoverrun(timerid);
  if (ret != first)
    {
      posixtl_fail("overrun=%d at the acceptance, %d %d ms later with no "
                   "signal accepted, want the same", first, ret,
                   POSIXTL_PERIOD_MS * 7 / 2);
      goto out;
    }

  timer_delete(timerid);
  return true;

out:
  timer_delete(timerid);
  return false;
}

/* Check an itimerspec: it_value in value_lo..value_hi (plus one
 * resolution if value_hi is not zero) and it_interval.
 */

static bool posixtl_check_spec(FAR const char *what,
                               FAR const struct itimerspec *spec,
                               int64_t value_lo, int64_t value_hi,
                               int64_t interval)
{
  int64_t value = posixtl_ts2ns(&spec->it_value);
  int64_t ival = posixtl_ts2ns(&spec->it_interval);

  if (value_hi > 0)
    {
      value_hi += posixtl_res();
    }

  if (value < value_lo || value > value_hi || ival != interval)
    {
      return posixtl_fail("%s it_value=%lld it_interval=%lld, want "
                          "%lld..%lld %lld", what, (long long)value,
                          (long long)ival, (long long)value_lo,
                          (long long)value_hi, (long long)interval);
    }

  return true;
}

/* timer_settime(): "The reload value of the timer shall be set to the
 * value specified by the it_interval member of value."  timer_gettime():
 * "The it_interval member of value shall contain the reload value last
 * set by timer_settime()."  This holds for a call that disarms the timer
 * too.
 */

static bool posixtl_reload(void)
{
  struct itimerspec spec;
  timer_t timerid;
  int64_t ms = POSIXTL_NS_MS;
  bool ok;

  if (!posixtl_setup(POSIXTL_SIGNO) ||
      !posixtl_create(CLOCK_MONOTONIC, POSIXTL_SIGNO, 5, &timerid))
    {
      return false;
    }

  ok = posixtl_arm(timerid, 2000 * ms, 300 * ms) == 0;
  ok = ok && timer_gettime(timerid, &spec) == 0;
  ok = ok && posixtl_check_spec("armed", &spec, 1, 2000 * ms, 300 * ms);
  ok = ok && posixtl_arm(timerid, 0, 0) == 0;
  ok = ok && timer_gettime(timerid, &spec) == 0;
  ok = ok && posixtl_check_spec("disarmed with it_interval 0", &spec,
                                0, 0, 0);
  if (!ok && g_reason[0] == '\0')
    {
      posixtl_fail("timer_settime/gettime errno=%d", errno);
    }

  timer_delete(timerid);
  return ok;
}

static FAR void *posixtl_thread_timer(FAR void *arg)
{
  FAR timer_t *timerid = arg;

  if (!posixtl_create(CLOCK_MONOTONIC, POSIXTL_SIGNO, 0x77, timerid) ||
      posixtl_arm(*timerid, 300 * POSIXTL_NS_MS, 0) != 0)
    {
      return (FAR void *)1;
    }

  return NULL;
}

/* timer_create(): "The timer_create() function shall create a per-process
 * timer".  2.4.1 SIGEV_SIGNAL: "The signal specified in sigev_signo shall
 * be generated for the process when the event of interest occurs."  A
 * thread creates and arms a timer and exits: the timer belongs to the
 * process, so it stays and its signal comes to the process.
 */

static bool posixtl_thread_exit(void)
{
  pthread_t thread;
  siginfo_t info;
  timer_t timerid;
  FAR void *result;
  int ret;

  if (!posixtl_setup(POSIXTL_SIGNO))
    {
      return false;
    }

  ret = pthread_create(&thread, NULL, posixtl_thread_timer, &timerid);
  if (ret != 0)
    {
      return posixtl_fail("pthread_create=%d", ret);
    }

  pthread_join(thread, &result);
  if (result != NULL)
    {
      return posixtl_fail("thread: %s", g_reason);
    }

  if (posixtl_wait(POSIXTL_SIGNO, 2000, &info) != POSIXTL_SIGNO)
    {
      return posixtl_fail("no signal of the timer of the exited thread "
                          "errno=%d", errno);
    }

  timer_delete(timerid);
  return posixtl_check_timer_info("timer of the exited thread", &info,
                                  POSIXTL_SIGNO, 0x77);
}

/* 2.4.3: "SI_QUEUE The signal was sent by the sigqueue() function."  "If
 * si_code is SI_USER or SI_QUEUE, ... then the signal was generated by a
 * process and si_pid and si_uid shall be set to the process ID and the
 * real user ID of the sender, respectively."  "If si_code is one of
 * SI_QUEUE, ... then si_value shall contain the application-specified
 * signal value."
 */

static bool posixtl_check_queue_info(FAR const char *what,
                                     FAR const siginfo_t *info, int signo,
                                     int code, int value)
{
  if (info->si_signo != signo || info->si_code != code ||
      info->si_pid != getpid() || info->si_uid != getuid())
    {
      return posixtl_fail("%s si_signo=%d si_code=%d si_pid=%d si_uid=%d, "
                          "want %d %d %d %d", what, info->si_signo,
                          info->si_code, (int)info->si_pid,
                          (int)info->si_uid, signo, code, (int)getpid(),
                          (int)getuid());
    }

  if (code == SI_QUEUE && info->si_value.sival_int != value)
    {
      return posixtl_fail("%s si_value=%d, want %d", what,
                          info->si_value.sival_int, value);
    }

  return true;
}

static FAR void *posixtl_thread_send(FAR void *arg)
{
  union sigval value;

  value.sival_int = 0x99;
  if (sigqueue(getpid(), POSIXTL_SIGNO, value) != 0 ||
      kill(getpid(), SIGUSR1) != 0)
    {
      return (FAR void *)1;
    }

  return NULL;
}

/* 2.4.3: "If si_code is SI_USER or SI_QUEUE, ... si_pid and si_uid shall
 * be set to the process ID and the real user ID of the sender".  The
 * sender is a second thread of the process: its process ID is getpid().
 */

static bool posixtl_sender_pid(void)
{
  pthread_t thread;
  siginfo_t info;
  FAR void *result;
  int ret;

  if (!posixtl_setup(POSIXTL_SIGNO) || !posixtl_setup(SIGUSR1))
    {
      return false;
    }

  ret = pthread_create(&thread, NULL, posixtl_thread_send, NULL);
  if (ret != 0)
    {
      return posixtl_fail("pthread_create=%d", ret);
    }

  pthread_join(thread, &result);
  if (result != NULL)
    {
      return posixtl_fail("sigqueue/kill in the thread failed");
    }

  if (posixtl_wait(POSIXTL_SIGNO, 1000, &info) != POSIXTL_SIGNO)
    {
      return posixtl_fail("no queued signal errno=%d", errno);
    }

  if (!posixtl_check_queue_info("sigqueue() from a thread", &info,
                                POSIXTL_SIGNO, SI_QUEUE, 0x99))
    {
      return false;
    }

  if (posixtl_wait(SIGUSR1, 1000, &info) != SIGUSR1)
    {
      return posixtl_fail("no kill() signal errno=%d", errno);
    }

  return posixtl_check_queue_info("kill() from a thread", &info, SIGUSR1,
                                  SI_USER, 0);
}

/* setitimer() (POSIX.1-2017): "The setitimer() function shall fail if:
 * [EINVAL] The value argument is not in canonical form.  (In canonical
 * form, the number of microseconds is a non-negative integer less than
 * 1000000 and the number of seconds is a non-negative integer.)"
 */

static bool posixtl_itimer_einval(void)
{
  static const suseconds_t usecs[] =
  {
    1000000, -1
  };

  struct itimerval itv;
  unsigned int i;
  int ret;

  for (i = 0; i < 2; i++)
    {
      memset(&itv, 0, sizeof(itv));
      itv.it_value.tv_sec = 1;
      itv.it_value.tv_usec = usecs[i];
      errno = 0;
      ret = setitimer(ITIMER_REAL, &itv, NULL);
      if (ret != -1 || errno != EINVAL)
        {
          memset(&itv, 0, sizeof(itv));
          setitimer(ITIMER_REAL, &itv, NULL);
          return posixtl_fail("setitimer(tv_usec=%ld)=%d errno=%d, want "
                              "-1 EINVAL", (long)usecs[i], ret, errno);
        }
    }

  return true;
}

#ifdef CONFIG_PIPES
static void posixtl_usr1(int signo)
{
  g_usr1++;
}

/* Record the first failure of a smp_live thread and stop all of them */

static void posixtl_live_fail(FAR struct posixtl_live_s *live,
                              FAR const char *what, int err)
{
  pthread_mutex_lock(&live->lock);
  if (g_reason[0] == '\0')
    {
      posixtl_fail("%s errno=%d", what, err);
    }

  live->stop = true;
  pthread_mutex_unlock(&live->lock);
}

/* Pin the calling thread to one CPU */

static void posixtl_pin(int cpu)
{
#ifdef CONFIG_SMP
  cpu_set_t set;

  CPU_ZERO(&set);
  CPU_SET(cpu % CPU_SETSIZE, &set);
  pthread_setaffinity_np(pthread_self(), sizeof(set), &set);
#endif
}

/* Read all that is in the O_NONBLOCK read end of a pipe */

static bool posixtl_drain(int fd)
{
  char buf[64];

  while (read(fd, buf, sizeof(buf)) > 0)
    {
    }

  return errno == EAGAIN;
}

/* pselect() on the read end of pipe A with a mask that unblocks SIGUSR1,
 * which is blocked in all threads.  "If none of the selected descriptors
 * are ready for the requested operation, the pselect() ... function shall
 * block until at least one of the requested operations becomes ready,
 * until the timeout occurs, or until interrupted by a signal."  [EINTR]
 * "The function was interrupted by a signal."
 */

static void posixtl_live_select(FAR struct posixtl_live_s *live)
{
  struct timespec ts;
  sigset_t mask;
  fd_set rfds;
  int ret;

  pthread_sigmask(SIG_BLOCK, NULL, &mask);
  sigdelset(&mask, SIGUSR1);
  while (!live->stop)
    {
      FD_ZERO(&rfds);
      FD_SET(live->pipea[0], &rfds);
      posixtl_ns2ts(POSIXTL_WAIT_MS * POSIXTL_NS_MS, &ts);
      ret = pselect(live->pipea[0] + 1, &rfds, NULL, NULL, &ts, &mask);
      if (ret < 0 && errno != EINTR)
        {
          posixtl_live_fail(live, "pselect()", errno);
          return;
        }

      if (ret < 0)
        {
          live->eintr++;
        }
      else if (ret > 0 && !posixtl_drain(live->pipea[0]))
        {
          posixtl_live_fail(live, "read pipe A", errno);
          return;
        }

      live->count[POSIXTL_LIVE_SELECT]++;
    }
}

/* epoll_pwait() on the read end of pipe B with the mask of the thread */

static void posixtl_live_epoll(FAR struct posixtl_live_s *live)
{
  struct epoll_event ev;
  sigset_t mask;
  int epfd;
  int ret;

  pthread_sigmask(SIG_BLOCK, NULL, &mask);
  epfd = epoll_create1(EPOLL_CLOEXEC);
  if (epfd < 0)
    {
      posixtl_live_fail(live, "epoll_create1", errno);
      return;
    }

  memset(&ev, 0, sizeof(ev));
  ev.events = EPOLLIN;
  ev.data.fd = live->pipeb[0];
  if (epoll_ctl(epfd, EPOLL_CTL_ADD, live->pipeb[0], &ev) < 0)
    {
      posixtl_live_fail(live, "epoll_ctl", errno);
      close(epfd);
      return;
    }

  while (!live->stop)
    {
      ret = epoll_pwait(epfd, &ev, 1, POSIXTL_WAIT_MS, &mask);
      if (ret < 0 && errno != EINTR)
        {
          posixtl_live_fail(live, "epoll_pwait", errno);
          break;
        }

      if (ret > 0 && !posixtl_drain(live->pipeb[0]))
        {
          posixtl_live_fail(live, "read pipe B", errno);
          break;
        }

      live->count[POSIXTL_LIVE_EPOLL]++;
    }

  close(epfd);
}

/* sync() and a read of /proc/self/group/fd, which go over all the files
 * of the process, the pipes included.
 */

static void posixtl_live_sync(FAR struct posixtl_live_s *live)
{
  char buf[128];
  ssize_t nbytes;
  int fd;

  while (!live->stop)
    {
      sync();
      fd = open("/proc/self/group/fd", O_RDONLY);
      if (fd < 0)
        {
          posixtl_live_fail(live, "open /proc/self/group/fd", errno);
          return;
        }

      while ((nbytes = read(fd, buf, sizeof(buf))) > 0)
        {
        }

      close(fd);
      if (nbytes < 0)
        {
          posixtl_live_fail(live, "read /proc/self/group/fd", errno);
          return;
        }

      live->count[POSIXTL_LIVE_SYNC]++;
      sched_yield();
    }
}

/* O_NONBLOCK writes to one pipe */

static void posixtl_live_write(FAR struct posixtl_live_s *live, int id,
                               int fd)
{
  char buf[16];

  memset(buf, id, sizeof(buf));
  while (!live->stop)
    {
      if (write(fd, buf, sizeof(buf)) < 0)
        {
          if (errno != EAGAIN)
            {
              posixtl_live_fail(live, "write", errno);
              return;
            }

          usleep(1000);
        }
      else
        {
          live->count[id]++;
          sched_yield();
        }
    }
}

/* SIGUSR1 to the pselect() thread every POSIXTL_KICK_MS */

static void posixtl_live_kick(FAR struct posixtl_live_s *live)
{
  while (!live->stop)
    {
      usleep(POSIXTL_KICK_MS * 1000);
      pthread_kill(live->threads[POSIXTL_LIVE_SELECT], SIGUSR1);
      live->count[POSIXTL_LIVE_KICK]++;
    }
}

/* The waiting threads run on CPUs 0 and 2, their writers on CPUs 1 and 3
 * (modulo the number of CPUs).
 */

static FAR void *posixtl_live_main(FAR void *arg)
{
  FAR struct posixtl_live_arg_s *la = arg;
  FAR struct posixtl_live_s *live = la->live;

  switch (la->id)
    {
      case POSIXTL_LIVE_SELECT:
        posixtl_pin(0);
        posixtl_live_select(live);
        break;

      case POSIXTL_LIVE_EPOLL:
        posixtl_pin(2);
        posixtl_live_epoll(live);
        break;

      case POSIXTL_LIVE_SYNC:
        posixtl_live_sync(live);
        break;

      case POSIXTL_LIVE_WRITEA:
        posixtl_pin(1);
        posixtl_live_write(live, la->id, live->pipea[1]);
        break;

      case POSIXTL_LIVE_WRITEB:
        posixtl_pin(3);
        posixtl_live_write(live, la->id, live->pipeb[1]);
        break;

      default:
        posixtl_live_kick(live);
        break;
    }

  return NULL;
}

static bool posixtl_live_pipe(FAR int *fds)
{
  if (pipe(fds) < 0)
    {
      return posixtl_fail("pipe errno=%d", errno);
    }

  if (fcntl(fds[0], F_SETFL, O_NONBLOCK) < 0 ||
      fcntl(fds[1], F_SETFL, O_NONBLOCK) < 0)
    {
      return posixtl_fail("O_NONBLOCK errno=%d", errno);
    }

  return true;
}

/* Threads of the case, one priority below the main thread, so that it
 * stops them at the end
 */

static bool posixtl_live_start(FAR struct posixtl_live_s *live,
                               FAR struct posixtl_live_arg_s *args)
{
  struct sched_param param;
  pthread_attr_t attr;
  int policy;
  int ret;
  int i;

  pthread_getschedparam(pthread_self(), &policy, &param);
  param.sched_priority--;
  pthread_attr_init(&attr);
  pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
  pthread_attr_setschedpolicy(&attr, policy);
  pthread_attr_setschedparam(&attr, &param);
  for (i = 0; i < POSIXTL_LIVE_NTHREADS; i++)
    {
      args[i].live = live;
      args[i].id = i;
      ret = pthread_create(&live->threads[i], &attr, posixtl_live_main,
                           &args[i]);
      if (ret != 0)
        {
          live->stop = true;
          while (i-- > 0)
            {
              pthread_join(live->threads[i], NULL);
            }

          pthread_attr_destroy(&attr);
          return posixtl_fail("pthread_create=%d", ret);
        }
    }

  pthread_attr_destroy(&attr);
  return true;
}

/* SMP liveness: for POSIXTL_LIVE_MS one thread waits in pselect() with a
 * signal mask on pipe A, one in epoll_pwait() on pipe B, one calls sync()
 * and reads /proc/self/group/fd, and writers on other CPUs write to the
 * pipes.  Each call must return ("shall block until at least one of the
 * requested operations becomes ready, until the timeout occurs, or until
 * interrupted by a signal"): the case must end and each thread must make
 * progress.
 */

static bool posixtl_smp_live(void)
{
  struct posixtl_live_arg_s args[POSIXTL_LIVE_NTHREADS];
  struct posixtl_live_s live;
  struct sigaction act;
  bool ok = true;
  int i;

  memset(&live, 0, sizeof(live));
  pthread_mutex_init(&live.lock, NULL);
  memset(&act, 0, sizeof(act));
  act.sa_handler = posixtl_usr1;
  sigemptyset(&act.sa_mask);
  if (sigaction(SIGUSR1, &act, NULL) < 0)
    {
      return posixtl_fail("sigaction errno=%d", errno);
    }

  if (!posixtl_mask(SIG_BLOCK, SIGUSR1) ||
      !posixtl_live_pipe(live.pipea) || !posixtl_live_pipe(live.pipeb) ||
      !posixtl_live_start(&live, args))
    {
      return false;
    }

  for (i = 0; i < POSIXTL_LIVE_MS / 100 && !live.stop; i++)
    {
      posixtl_sleep_ms(100);
    }

  pthread_mutex_lock(&live.lock);
  live.stop = true;
  pthread_mutex_unlock(&live.lock);
  for (i = 0; i < POSIXTL_LIVE_NTHREADS; i++)
    {
      pthread_join(live.threads[i], NULL);
    }

  close(live.pipea[0]);
  close(live.pipea[1]);
  close(live.pipeb[0]);
  close(live.pipeb[1]);
  if (g_reason[0] != '\0')
    {
      return false;
    }

  for (i = 0; i < POSIXTL_LIVE_NTHREADS; i++)
    {
      ok = ok && live.count[i] > 0;
    }

  printf("posixtl: smp_live select=%lu eintr=%lu epoll=%lu sync=%lu "
         "writea=%lu writeb=%lu kick=%lu\n",
         live.count[POSIXTL_LIVE_SELECT], live.eintr,
         live.count[POSIXTL_LIVE_EPOLL], live.count[POSIXTL_LIVE_SYNC],
         live.count[POSIXTL_LIVE_WRITEA], live.count[POSIXTL_LIVE_WRITEB],
         live.count[POSIXTL_LIVE_KICK]);
  return ok ? true : posixtl_fail("a thread made no progress");
}

#endif

/* posix_close() (POSIX.1-2024): "Upon successful completion, 0 shall be
 * returned"; "The posix_close() function shall fail if: [EBADF] The
 * fildes argument is not a open file descriptor."  A closed descriptor:
 * fcntl() "shall fail if: [EBADF] The fildes argument is not a valid open
 * file descriptor".
 */

static bool posixtl_closed(FAR const char *what, int fd)
{
  int ret;

  errno = 0;
  ret = fcntl(fd, F_GETFD);
  if (ret != -1 || errno != EBADF)
    {
      if (ret >= 0)
        {
          close(fd);
        }

      return posixtl_fail("%s: fcntl(F_GETFD)=%d errno=%d, want -1 "
                          "EBADF (descriptor closed)", what, ret, errno);
    }

  return true;
}

static bool posixtl_posix_close(void)
{
  int fd;
  int ret;

  fd = open("/dev/null", O_RDONLY);
  if (fd < 0)
    {
      return posixtl_fail("open /dev/null errno=%d", errno);
    }

  errno = 0;
  ret = posix_close(fd, 0);
  if (ret != 0)
    {
      return posixtl_fail("posix_close(fd, 0)=%d errno=%d, want 0", ret,
                          errno);
    }

  if (!posixtl_closed("posix_close(fd, 0)", fd))
    {
      return false;
    }

  errno = 0;
  ret = posix_close(-1, 0);
  if (ret != -1 || errno != EBADF)
    {
      return posixtl_fail("posix_close(-1, 0)=%d errno=%d, want -1 EBADF",
                          ret, errno);
    }

  return true;
}

/* posix_close(): "If flag is invalid, posix_close() may fail with errno
 * set to [EINVAL], but shall otherwise behave as if flag had been 0 and
 * close fildes."
 */

static bool posixtl_posix_close_flag(void)
{
  int fd;
  int ret;

  if (POSIXTL_BAD_FLAG == POSIX_CLOSE_RESTART)
    {
      return posixtl_fail("flag 0x%x is POSIX_CLOSE_RESTART",
                          POSIXTL_BAD_FLAG);
    }

  fd = open("/dev/null", O_RDONLY);
  if (fd < 0)
    {
      return posixtl_fail("open /dev/null errno=%d", errno);
    }

  errno = 0;
  ret = posix_close(fd, POSIXTL_BAD_FLAG);
  if (ret != 0 && (ret != -1 || errno != EINVAL))
    {
      return posixtl_fail("posix_close(fd, 0x%x)=%d errno=%d, want 0 or "
                          "-1 EINVAL", POSIXTL_BAD_FLAG, ret, errno);
    }

  return posixtl_closed("posix_close(fd, invalid flag)", fd);
}

#ifdef CONFIG_PIPES
/* poll(): "POLLNVAL The specified fd value is not an open file
 * descriptor."  "In each pollfd structure, poll() or ppoll() shall clear
 * the revents member, except that where the application requested a
 * report on a condition by setting one of the bits of events listed
 * above, poll() or ppoll() shall set the corresponding bit in revents if
 * the requested condition is true."  "A positive value shall indicate the
 * total number of pollfd structures that have selected events (that is,
 * those for which the revents member is non-zero)."
 *
 * A descriptor that is not open comes before a pipe with data: both
 * entries are reported.
 */

static bool posixtl_poll_nval(void)
{
  struct pollfd pfd[2];
  int pipefd[2];
  int closed;
  int ret;
  bool ok;

  if (pipe(pipefd) < 0)
    {
      return posixtl_fail("pipe errno=%d", errno);
    }

  /* Closed after the pipe is made, so that pipe() cannot reuse it */

  closed = open("/dev/null", O_RDONLY);
  if (closed < 0)
    {
      posixtl_fail("open /dev/null errno=%d", errno);
      ok = false;
      goto out;
    }

  close(closed);

  ok = write(pipefd[1], "x", 1) == 1;
  if (!ok)
    {
      posixtl_fail("write pipe errno=%d", errno);
      goto out;
    }

  memset(pfd, 0, sizeof(pfd));
  pfd[0].fd = closed;
  pfd[0].events = POLLIN;
  pfd[1].fd = pipefd[0];
  pfd[1].events = POLLIN;

  errno = 0;
  ret = poll(pfd, 2, 0);
  ok = ret == 2 && pfd[0].revents == POLLNVAL &&
       pfd[1].revents == POLLIN;
  if (!ok)
    {
      posixtl_fail("poll={closed,pipe}=%d errno=%d revents=0x%x,0x%x, "
                   "want 2 POLLNVAL,POLLIN", ret, errno, pfd[0].revents,
                   pfd[1].revents);
    }

out:
  close(pipefd[0]);
  close(pipefd[1]);
  return ok;
}
#endif

static void posixtl_alrm(int signo)
{
  g_alrm++;
}

/* sleep(): "If sleep() returns due to delivery of a signal, the return
 * value shall be the "unslept" amount (the requested time minus the time
 * actually slept) in seconds."
 *
 * SIGALRM from alarm(1) is caught during sleep(5); the time actually
 * slept is measured with CLOCK_MONOTONIC, and the return value must be
 * the requested time minus it, within the one-second unit of the result.
 */

static bool posixtl_sleep_signal(void)
{
  struct sigaction act;
  struct sigaction old;
  struct timespec t0;
  struct timespec t1;
  long long slept;
  long long unslept;
  unsigned int ret;
  bool ok;

  memset(&act, 0, sizeof(act));
  act.sa_handler = posixtl_alrm;
  sigemptyset(&act.sa_mask);
  if (sigaction(SIGALRM, &act, &old) < 0)
    {
      return posixtl_fail("sigaction(SIGALRM) errno=%d", errno);
    }

  g_alrm = 0;
  clock_gettime(CLOCK_MONOTONIC, &t0);
  alarm(1);
  ret = sleep(5);
  clock_gettime(CLOCK_MONOTONIC, &t1);
  alarm(0);
  sigaction(SIGALRM, &old, NULL);

  slept = (t1.tv_sec - t0.tv_sec) * POSIXTL_NS_S +
          (t1.tv_nsec - t0.tv_nsec);
  unslept = 5 * POSIXTL_NS_S - slept;
  ok = g_alrm == 1 && slept < 5 * POSIXTL_NS_S &&
       (long long)ret * POSIXTL_NS_S > unslept - POSIXTL_NS_S &&
       (long long)ret * POSIXTL_NS_S < unslept + POSIXTL_NS_S;
  if (!ok)
    {
      return posixtl_fail("sleep(5) with SIGALRM after 1 s=%u alarms=%d "
                          "slept=%lld ms, want the unslept %lld ms in s",
                          ret, (int)g_alrm, slept / POSIXTL_NS_MS,
                          unslept / POSIXTL_NS_MS);
    }

  return true;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Record the reason of a failure.  Always returns false. */

bool posixtl_fail(FAR const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  vsnprintf(g_reason, sizeof(g_reason), fmt, ap);
  va_end(ap);
  return false;
}

int64_t posixtl_ts2ns(FAR const struct timespec *ts)
{
  return (int64_t)ts->tv_sec * POSIXTL_NS_S + ts->tv_nsec;
}

void posixtl_ns2ts(int64_t ns, FAR struct timespec *ts)
{
  ts->tv_sec = (time_t)(ns / POSIXTL_NS_S);
  ts->tv_nsec = (long)(ns % POSIXTL_NS_S);
}

void posixtl_sleep_ms(int ms)
{
  struct timespec ts;

  posixtl_ns2ts(ms * POSIXTL_NS_MS, &ts);
  while (nanosleep(&ts, &ts) < 0 && errno == EINTR)
    {
    }
}

/* Current value of clockid in nanoseconds, 0 on error */

int64_t posixtl_now(clockid_t clockid)
{
  struct timespec ts;

  if (clock_gettime(clockid, &ts) < 0)
    {
      return 0;
    }

  return posixtl_ts2ns(&ts);
}

int main(int argc, FAR char *argv[])
{
  unsigned int i;

#ifdef POSIXTL_HAVE_SPAWN
  /* "posixtl child ...": the child of a spawn case, see posixtl_spawn.c */

  if (argc >= 3 && strcmp(argv[1], "child") == 0)
    {
      return posixtl_child(argc - 2, &argv[2]);
    }
#endif

  if (argc != 2)
    {
      fprintf(stderr, "Usage: %s <case>\n", argv[0]);
      return 2;
    }

  for (i = 0; i < sizeof(g_cases) / sizeof(g_cases[0]); i++)
    {
      if (strcmp(argv[1], g_cases[i].name) == 0)
        {
          g_reason[0] = '\0';
          if (g_cases[i].func())
            {
              printf("posixtl: PASS %s\n", argv[1]);
              return 0;
            }

          printf("posixtl: FAIL %s %s\n", argv[1], g_reason);
          return 1;
        }
    }

  printf("posixtl: FAIL %s unknown case\n", argv[1]);
  return 2;
}
