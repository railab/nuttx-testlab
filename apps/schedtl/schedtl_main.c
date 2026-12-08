/****************************************************************************
 * apps/schedtl/schedtl_main.c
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

#include <nuttx/atomic.h>

#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <mqueue.h>
#include <pthread.h>
#include <sched.h>
#include <semaphore.h>
#include <time.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define SCHEDTL_NS_MS      1000000LL
#define SCHEDTL_NS_S       1000000000LL

/* Priorities.  The threads of a case run at SCHEDTL_PRIO(0..3), below the
 * main thread that sets the case up, or at SCHEDTL_PRIO_HIGH above it.
 * The settle thread is below all of them: it runs only when every thread
 * of the case is blocked.
 */

#define SCHEDTL_PRIO(n)    (100 + 10 * (n))
#define SCHEDTL_PRIO_BELOW 90
#define SCHEDTL_PRIO_MAIN  140
#define SCHEDTL_PRIO_HIGH  150
#define SCHEDTL_PRIO_IDLE  60

#define SCHEDTL_NTHREADS   8
#define SCHEDTL_LOGSIZE    48
#define SCHEDTL_MQNAME     "/schedtl"
#define SCHEDTL_MSGSIZE    4

#define SCHEDTL_ARG(tag)   ((FAR void *)(uintptr_t)(tag))
#define SCHEDTL_TAG(arg)   ((char)(uintptr_t)(arg))
#define SCHEDTL_UPPER(tag) ((char)((tag) - 'a' + 'A'))

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct schedtl_case_s
{
  FAR const char *name;
  CODE bool (*func)(void);
  FAR const char *want;       /* Expected log, NULL: the case checks */
  bool pinned;                /* SMP: all threads on one CPU */
};

/****************************************************************************
 * Private Function Prototypes
 ****************************************************************************/

static bool schedtl_preempt_sem(void);
static bool schedtl_preempt_mq(void);
static bool schedtl_preempt_timer(void);
static bool schedtl_preempted_head(void);
static bool schedtl_unblocked_tail(void);
static bool schedtl_yield(void);
static bool schedtl_setparam_tail(void);
static bool schedtl_prio_raise(void);
static bool schedtl_prio_lower_other(void);
static bool schedtl_prio_lower_self(void);
static bool schedtl_prio_same_other(void);
static bool schedtl_prio_same_self(void);
static bool schedtl_fifo_noslice(void);
static bool schedtl_inherit_chain(void);
static bool schedtl_inherit_chain_late(void);
static bool schedtl_inherit_two(void);
static bool schedtl_getparam(void);
static bool schedtl_protect(void);
static bool schedtl_protect_restore(void);
static bool schedtl_protect_einval(void);
static bool schedtl_wake_cond(void);
static bool schedtl_wake_mqrecv(void);
static bool schedtl_wake_mqsend(void);
static bool schedtl_reprio_sem(void);
static bool schedtl_reprio_mq(void);
static bool schedtl_reprio_mutex(void);
#ifdef CONFIG_SMP
static bool schedtl_migrate(void);
#endif

/****************************************************************************
 * Private Data
 ****************************************************************************/

static const struct schedtl_case_s g_cases[] =
{
  { "preempt_sem", schedtl_preempt_sem, "ahb", true },
  { "preempt_mq", schedtl_preempt_mq, "ahb", true },
  { "preempt_timer", schedtl_preempt_timer, "ahb", true },
  { "preempted_head", schedtl_preempted_head, "ahAb", true },
  { "unblocked_tail", schedtl_unblocked_tail, "12w", true },
  { "yield", schedtl_yield, "abcabcabcsSl", true },
  { "setparam_tail", schedtl_setparam_tail, "abArtsu", true },
  { "prio_raise", schedtl_prio_raise, "rt", true },
  { "prio_lower_other", schedtl_prio_lower_other, "tr", true },
  { "prio_lower_self", schedtl_prio_lower_self, "aAb", true },
  { "prio_same_other", schedtl_prio_same_other, "tr", true },
  { "prio_same_self", schedtl_prio_same_self, "aAb", true },
  { "fifo_noslice", schedtl_fifo_noslice, "aAb", true },
  { "inherit_chain", schedtl_inherit_chain, "lmhxML", true },
  { "inherit_chain_late", schedtl_inherit_chain_late, "lmhxML", true },
  { "inherit_two", schedtl_inherit_two, "l1xm2yL", true },
  { "getparam", schedtl_getparam, NULL, true },
  { "protect", schedtl_protect, "lmxL", true },
  { "protect_restore", schedtl_protect_restore, "lxzL", true },
  { "protect_einval", schedtl_protect_einval, NULL, true },
  { "wake_cond", schedtl_wake_cond, "2-3-1-", true },
  { "wake_mqrecv", schedtl_wake_mqrecv, "2-4-3-1-", true },
  { "wake_mqsend", schedtl_wake_mqsend, "f2431", true },
  { "reprio_sem", schedtl_reprio_sem, "1-2-3-", true },
  { "reprio_mq", schedtl_reprio_mq, "1-2-3-", true },
  { "reprio_mutex", schedtl_reprio_mutex, "123", true },
#ifdef CONFIG_SMP
  { "migrate", schedtl_migrate, NULL, false },
#endif
};

static char g_reason[160];

/* The log of the case: one tag for each event, in the order of the
 * events.
 */

static char g_log[SCHEDTL_LOGSIZE];
static atomic_t g_nlog;

/* The threads of the case, in the order of their creation */

static pthread_t g_thread[SCHEDTL_NTHREADS];
static int g_nthreads;
static bool g_pinned;

/* The settle thread */

static pthread_t g_settle;
static sem_t g_settle_req;
static sem_t g_settle_ack;
static volatile bool g_settle_quit;

/* The objects that the threads of a case block on */

static sem_t g_sem1;
static sem_t g_sem2;
static pthread_mutex_t g_mutex_a;
static pthread_mutex_t g_mutex_b;
static pthread_cond_t g_cond = PTHREAD_COND_INITIALIZER;
static int g_tokens;
static mqd_t g_mq = (mqd_t)-1;
static int64_t g_spin_ns;
static struct timespec g_deadline;
static volatile bool g_late;
#ifdef CONFIG_SMP
static int g_ncpus;
static atomic_t g_cpu;
static atomic_t g_seq;
static volatile bool g_stop;
#endif

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Record the reason of a failure.  Always returns false. */

static bool schedtl_fail(FAR const char *fmt, ...)
{
  va_list ap;

  va_start(ap, fmt);
  vsnprintf(g_reason, sizeof(g_reason), fmt, ap);
  va_end(ap);
  return false;
}

static void schedtl_log(char tag)
{
  int i = atomic_add(&g_nlog, 1);

  if (i < SCHEDTL_LOGSIZE - 1)
    {
      g_log[i] = tag;
    }
}

static int64_t schedtl_now(void)
{
  struct timespec ts;

  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (int64_t)ts.tv_sec * SCHEDTL_NS_S + ts.tv_nsec;
}

/* Run without blocking until the monotonic clock reaches ns */

static void schedtl_spin_until(int64_t ns)
{
  while (schedtl_now() < ns)
    {
    }
}

static void schedtl_sem_wait(FAR sem_t *sem)
{
  while (sem_wait(sem) < 0 && errno == EINTR)
    {
    }
}

/* Create a thread of the case with an explicit policy and priority.  On
 * SMP the threads of a pinned case all run on CPU 0, so that they share
 * the thread lists of one processor.
 */

static bool schedtl_create(FAR pthread_t *thread, int policy, int prio,
                           pthread_startroutine_t func, FAR void *arg)
{
  struct sched_param param;
  pthread_attr_t attr;
  int ret;

  pthread_attr_init(&attr);
  param.sched_priority = prio;
  ret = pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
  if (ret == 0)
    {
      ret = pthread_attr_setschedpolicy(&attr, policy);
    }

  if (ret == 0)
    {
      ret = pthread_attr_setschedparam(&attr, &param);
    }

#ifdef CONFIG_SMP
  if (ret == 0)
    {
      cpu_set_t cpuset;
      int cpu;

      CPU_ZERO(&cpuset);
      for (cpu = 0; cpu < (g_pinned ? 1 : g_ncpus); cpu++)
        {
          CPU_SET(cpu, &cpuset);
        }

      ret = pthread_attr_setaffinity_np(&attr, sizeof(cpuset), &cpuset);
    }
#endif

  if (ret == 0)
    {
      ret = pthread_create(thread, &attr, func, arg);
    }

  pthread_attr_destroy(&attr);
  if (ret != 0)
    {
      return schedtl_fail("pthread_create(prio %d)=%d", prio, ret);
    }

  return true;
}

static bool schedtl_spawn_policy(int policy, int prio,
                                 pthread_startroutine_t func, char tag)
{
  if (g_nthreads >= SCHEDTL_NTHREADS)
    {
      return schedtl_fail("too many threads");
    }

  if (!schedtl_create(&g_thread[g_nthreads], policy, prio, func,
                      SCHEDTL_ARG(tag)))
    {
      return false;
    }

  g_nthreads++;
  return true;
}

static bool schedtl_spawn(int prio, pthread_startroutine_t func, char tag)
{
  return schedtl_spawn_policy(SCHED_FIFO, prio, func, tag);
}

/* Wait for the end of all the threads of the case */

static void schedtl_join(void)
{
  int i;

  for (i = 0; i < g_nthreads; i++)
    {
      pthread_join(g_thread[i], NULL);
    }

  g_nthreads = 0;
}

static FAR void *schedtl_settle_thread(FAR void *arg)
{
  for (; ; )
    {
      schedtl_sem_wait(&g_settle_req);
      if (g_settle_quit)
        {
          break;
        }

      sem_post(&g_settle_ack);
    }

  return NULL;
}

/* Block until all the threads of the case are blocked: the settle thread
 * has the lowest priority, so it answers only when no thread of the case
 * is runnable.
 */

static void schedtl_settle(void)
{
  sem_post(&g_settle_req);
  schedtl_sem_wait(&g_settle_ack);
}

/* Spawn a thread and wait until it is blocked */

static bool schedtl_spawn_blocked(int prio, pthread_startroutine_t func,
                                  char tag)
{
  if (!schedtl_spawn(prio, func, tag))
    {
      return false;
    }

  schedtl_settle();
  return true;
}

static bool schedtl_mutex_init(FAR pthread_mutex_t *mutex, int protocol,
                               int ceiling)
{
  pthread_mutexattr_t attr;
  int ret;

  pthread_mutexattr_init(&attr);
  ret = pthread_mutexattr_setprotocol(&attr, protocol);
  if (ret == 0 && protocol == PTHREAD_PRIO_PROTECT)
    {
      ret = pthread_mutexattr_setprioceiling(&attr, ceiling);
    }

  if (ret == 0)
    {
      ret = pthread_mutex_init(mutex, &attr);
    }

  pthread_mutexattr_destroy(&attr);
  if (ret != 0)
    {
      return schedtl_fail("mutex init protocol=%d ret=%d", protocol, ret);
    }

  return true;
}

static bool schedtl_mq_open(long maxmsg)
{
  struct mq_attr attr;

  memset(&attr, 0, sizeof(attr));
  attr.mq_maxmsg = maxmsg;
  attr.mq_msgsize = SCHEDTL_MSGSIZE;
  mq_unlink(SCHEDTL_MQNAME);
  g_mq = mq_open(SCHEDTL_MQNAME, O_CREAT | O_RDWR, 0666, &attr);
  if (g_mq == (mqd_t)-1)
    {
      return schedtl_fail("mq_open errno=%d", errno);
    }

  return true;
}

static bool schedtl_mq_send(char tag)
{
  if (mq_send(g_mq, &tag, 1, 0) < 0)
    {
      return schedtl_fail("mq_send errno=%d", errno);
    }

  return true;
}

static char schedtl_mq_receive(void)
{
  char msg[SCHEDTL_MSGSIZE];

  if (mq_receive(g_mq, msg, sizeof(msg), NULL) != 1)
    {
      schedtl_fail("mq_receive errno=%d", errno);
      return '?';
    }

  return msg[0];
}

/* The threads of the cases.  The argument is the tag that the thread
 * logs.
 */

static FAR void *schedtl_thr_log(FAR void *arg)
{
  schedtl_log(SCHEDTL_TAG(arg));
  return NULL;
}

static FAR void *schedtl_thr_sem(FAR void *arg)
{
  schedtl_sem_wait(&g_sem1);
  schedtl_log(SCHEDTL_TAG(arg));
  return NULL;
}

static FAR void *schedtl_thr_post(FAR void *arg)
{
  schedtl_log(SCHEDTL_TAG(arg));
  sem_post(&g_sem1);
  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

static FAR void *schedtl_thr_mqrecv(FAR void *arg)
{
  schedtl_mq_receive();
  schedtl_log(SCHEDTL_TAG(arg));
  return NULL;
}

static FAR void *schedtl_thr_mqsend(FAR void *arg)
{
  schedtl_mq_send(SCHEDTL_TAG(arg));
  return NULL;
}

static FAR void *schedtl_thr_sleep(FAR void *arg)
{
  int ret;

  ret = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &g_deadline, NULL);
  if (ret != 0)
    {
      schedtl_fail("clock_nanosleep=%d", ret);
    }

  schedtl_log(SCHEDTL_TAG(arg));
  return NULL;
}

static FAR void *schedtl_thr_yield(FAR void *arg)
{
  int i;

  for (i = 0; i < 3; i++)
    {
      schedtl_log(SCHEDTL_TAG(arg));
      sched_yield();
    }

  return NULL;
}

static FAR void *schedtl_thr_yield_once(FAR void *arg)
{
  schedtl_log(SCHEDTL_TAG(arg));
  sched_yield();
  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

/* Set the own priority to SCHEDTL_PRIO(0) with pthread_setschedparam() */

static FAR void *schedtl_thr_selfparam(FAR void *arg)
{
  struct sched_param param;
  int ret;

  schedtl_log(SCHEDTL_TAG(arg));
  param.sched_priority = SCHEDTL_PRIO(0);
  ret = pthread_setschedparam(pthread_self(), SCHED_FIFO, &param);
  if (ret != 0)
    {
      schedtl_fail("pthread_setschedparam(self)=%d", ret);
    }

  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

/* Set the own priority to SCHEDTL_PRIO(0) with pthread_setschedprio() */

static FAR void *schedtl_thr_selfprio(FAR void *arg)
{
  int ret;

  schedtl_log(SCHEDTL_TAG(arg));
  ret = pthread_setschedprio(pthread_self(), SCHEDTL_PRIO(0));
  if (ret != 0)
    {
      schedtl_fail("pthread_setschedprio(self)=%d", ret);
    }

  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

static FAR void *schedtl_thr_rrquery(FAR void *arg)
{
  struct timespec ts;

  if (sched_rr_get_interval(0, &ts) < 0)
    {
      schedtl_fail("sched_rr_get_interval errno=%d", errno);
      return NULL;
    }

  g_spin_ns = 3 * ((int64_t)ts.tv_sec * SCHEDTL_NS_S + ts.tv_nsec);
  return NULL;
}

static FAR void *schedtl_thr_spin(FAR void *arg)
{
  schedtl_log(SCHEDTL_TAG(arg));
  schedtl_spin_until(schedtl_now() + g_spin_ns);
  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

static FAR void *schedtl_thr_lock_a(FAR void *arg)
{
  int ret;

  ret = pthread_mutex_lock(&g_mutex_a);
  if (ret != 0)
    {
      schedtl_fail("pthread_mutex_lock(a)=%d", ret);
    }

  schedtl_log(SCHEDTL_TAG(arg));
  pthread_mutex_unlock(&g_mutex_a);
  return NULL;
}

static FAR void *schedtl_thr_lock_b(FAR void *arg)
{
  int ret;

  ret = pthread_mutex_lock(&g_mutex_b);
  if (ret != 0)
    {
      schedtl_fail("pthread_mutex_lock(b)=%d", ret);
    }

  schedtl_log(SCHEDTL_TAG(arg));
  pthread_mutex_unlock(&g_mutex_b);
  return NULL;
}

/* Own mutex a (b) while blocked on semaphore 1 (2) */

static FAR void *schedtl_thr_hold_a(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_a);
  schedtl_sem_wait(&g_sem1);
  pthread_mutex_unlock(&g_mutex_a);
  return NULL;
}

static FAR void *schedtl_thr_hold_b(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_b);
  schedtl_sem_wait(&g_sem2);
  pthread_mutex_unlock(&g_mutex_b);
  return NULL;
}

static FAR void *schedtl_thr_cond(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_a);
  while (g_tokens == 0)
    {
      pthread_cond_wait(&g_cond, &g_mutex_a);
    }

  g_tokens--;
  schedtl_log(SCHEDTL_TAG(arg));
  pthread_mutex_unlock(&g_mutex_a);
  return NULL;
}

/* The lowest thread of the inherit_chain cases: owns mutex b */

static FAR void *schedtl_thr_chain_low(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_b);
  schedtl_sem_wait(&g_sem1);
  schedtl_log(SCHEDTL_TAG(arg));
  pthread_mutex_unlock(&g_mutex_b);
  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

/* The middle thread of the inherit_chain cases: owns mutex a and blocks
 * on mutex b.
 */

static FAR void *schedtl_thr_chain_mid(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_a);
  if (g_late)
    {
      schedtl_sem_wait(&g_sem2);
    }

  pthread_mutex_lock(&g_mutex_b);
  schedtl_log(SCHEDTL_TAG(arg));
  pthread_mutex_unlock(&g_mutex_b);
  pthread_mutex_unlock(&g_mutex_a);
  schedtl_log(SCHEDTL_UPPER(SCHEDTL_TAG(arg)));
  return NULL;
}

/* The low thread of the inherit_two case: owns mutexes a and b */

static FAR void *schedtl_thr_two_low(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_a);
  pthread_mutex_lock(&g_mutex_b);
  schedtl_sem_wait(&g_sem1);
  schedtl_log('l');
  pthread_mutex_unlock(&g_mutex_a);
  schedtl_log('m');
  pthread_mutex_unlock(&g_mutex_b);
  schedtl_log('L');
  return NULL;
}

/* The low thread of the protect case: makes a thread of a priority
 * between its own and the ceiling runnable while it owns the mutex.
 */

static FAR void *schedtl_thr_protect_low(FAR void *arg)
{
  int ret;

  ret = pthread_mutex_lock(&g_mutex_a);
  if (ret != 0)
    {
      schedtl_fail("pthread_mutex_lock(ceiling)=%d", ret);
    }

  schedtl_log('l');
  sem_post(&g_sem1);
  schedtl_log('m');
  pthread_mutex_unlock(&g_mutex_a);
  schedtl_log('L');
  return NULL;
}

/* 2.8.4 Scheduling Policies: "A conforming implementation shall select the
 * thread that is defined as being at the head of the highest priority
 * non-empty thread list to become a running thread".  A thread of a
 * higher priority waits in sem_wait(); the main thread posts.  The waiter
 * is now the head of the highest priority non-empty list: it runs before
 * sem_post() returns.
 */

static bool schedtl_preempt_sem(void)
{
  if (!schedtl_spawn_blocked(SCHEDTL_PRIO_HIGH, schedtl_thr_sem, 'h'))
    {
      return false;
    }

  schedtl_log('a');
  sem_post(&g_sem1);
  schedtl_log('b');
  return true;
}

/* The same with a thread of a higher priority in mq_receive() and
 * mq_send() of the main thread.
 */

static bool schedtl_preempt_mq(void)
{
  if (!schedtl_mq_open(4) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO_HIGH, schedtl_thr_mqrecv, 'h'))
    {
      return false;
    }

  schedtl_log('a');
  schedtl_mq_send('x');
  schedtl_log('b');
  return true;
}

/* The same with a thread of a higher priority in clock_nanosleep():
 * "the current thread [is] suspended from execution until ... the time
 * value of the clock specified by clock_id reaches the absolute time
 * specified by the rqtp argument".  The main thread runs without blocking
 * until 100 ms after that time.
 */

static bool schedtl_preempt_timer(void)
{
  int64_t deadline = schedtl_now() + 100 * SCHEDTL_NS_MS;

  g_deadline.tv_sec = (time_t)(deadline / SCHEDTL_NS_S);
  g_deadline.tv_nsec = (long)(deadline % SCHEDTL_NS_S);
  schedtl_log('a');
  if (!schedtl_spawn(SCHEDTL_PRIO_HIGH, schedtl_thr_sleep, 'h'))
    {
      return false;
    }

  schedtl_spin_until(deadline + 100 * SCHEDTL_NS_MS);
  schedtl_log('b');
  return true;
}

/* SCHED_FIFO: "When a running thread becomes a preempted thread, it
 * becomes the head of the thread list for its priority."  Threads a and b
 * have the same priority and a runs first.  a posts the semaphore of a
 * thread of a higher priority, which preempts it and ends.  a is the head
 * of its list: it goes on before b runs.
 */

static bool schedtl_preempted_head(void)
{
  if (!schedtl_spawn_blocked(SCHEDTL_PRIO_HIGH, schedtl_thr_sem, 'h') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_post, 'a') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'b'))
    {
      return false;
    }

  return true;
}

/* SCHED_FIFO: "When a blocked thread becomes a runnable thread, it
 * becomes the tail of the thread list for its priority."  Thread w is
 * blocked in sem_wait(); threads 1 and 2 of the same priority are
 * runnable when the main thread posts the semaphore.  w runs after them.
 */

static bool schedtl_unblocked_tail(void)
{
  if (!schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_sem, 'w') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, '1') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, '2'))
    {
      return false;
    }

  sem_post(&g_sem1);
  return true;
}

/* SCHED_FIFO: "When a running thread issues the sched_yield() or
 * thrd_yield() function, the thread becomes the tail of the thread list
 * for its priority."  sched_yield(): "shall force the running thread to
 * relinquish the processor until it again becomes the head of its thread
 * list."  Three threads of the same priority log and yield three times:
 * they run in turn.  Then thread s yields while only a thread of a lower
 * priority is runnable: s is the head of its list again at once and goes
 * on first.
 */

static bool schedtl_yield(void)
{
  if (!schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_yield, 'a') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_yield, 'b') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_yield, 'c'))
    {
      return false;
    }

  schedtl_join();
  if (!schedtl_spawn(SCHEDTL_PRIO_BELOW, schedtl_thr_log, 'l') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_yield_once, 's'))
    {
      return false;
    }

  return true;
}

/* SCHED_FIFO: "If a thread whose policy or priority has been modified
 * other than by pthread_setschedprio() is a running thread or is
 * runnable, it then becomes the tail of the thread list for its new
 * priority."  With pthread_setschedparam():
 *
 * - running thread a lowers itself to the priority of runnable thread b:
 *   b runs before a goes on;
 * - runnable thread t is raised to the priority of runnable thread r: r
 *   runs first;
 * - runnable thread u is lowered to the priority of runnable thread s,
 *   which was created after it: s runs first.
 */

static bool schedtl_setparam_tail(void)
{
  struct sched_param param;
  int ret;

  if (!schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'b') ||
      !schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_selfparam, 'a'))
    {
      return false;
    }

  schedtl_join();
  if (!schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_log, 'r') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 't'))
    {
      return false;
    }

  param.sched_priority = SCHEDTL_PRIO(1);
  ret = pthread_setschedparam(g_thread[1], SCHED_FIFO, &param);
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedparam(raise)=%d", ret);
    }

  schedtl_join();
  if (!schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_log, 'u') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 's'))
    {
      return false;
    }

  param.sched_priority = SCHEDTL_PRIO(0);
  ret = pthread_setschedparam(g_thread[0], SCHED_FIFO, &param);
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedparam(lower)=%d", ret);
    }

  return true;
}

/* SCHED_FIFO: "If a thread whose priority has been modified by
 * pthread_setschedprio() is a running thread or is runnable, the effect
 * on its position in the thread list depends on the direction of the
 * modification, as follows: If the priority is raised, the thread becomes
 * the tail of the thread list.  If the priority is unchanged, the thread
 * does not change position in the thread list.  If the priority is
 * lowered, the thread becomes the head of the thread list."
 *
 * Raised: runnable thread t is raised to the priority of runnable thread
 * r.  r runs first.
 */

static bool schedtl_prio_raise(void)
{
  int ret;

  if (!schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_log, 'r') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 't'))
    {
      return false;
    }

  ret = pthread_setschedprio(g_thread[1], SCHEDTL_PRIO(1));
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedprio=%d", ret);
    }

  return true;
}

/* Lowered: runnable thread t is lowered to the priority of runnable
 * thread r.  t is the head of the list: it runs first.
 */

static bool schedtl_prio_lower_other(void)
{
  int ret;

  if (!schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_log, 't') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'r'))
    {
      return false;
    }

  ret = pthread_setschedprio(g_thread[0], SCHEDTL_PRIO(0));
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedprio=%d", ret);
    }

  return true;
}

/* Lowered: running thread a lowers itself to the priority of runnable
 * thread b.  a is the head of the list: it goes on before b runs.
 */

static bool schedtl_prio_lower_self(void)
{
  return schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'b') &&
         schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_selfprio, 'a');
}

/* Unchanged: runnable thread t, ahead of runnable thread r of the same
 * priority, is set to its own priority.  t still runs first.
 */

static bool schedtl_prio_same_other(void)
{
  int ret;

  if (!schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 't') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'r'))
    {
      return false;
    }

  ret = pthread_setschedprio(g_thread[0], SCHEDTL_PRIO(0));
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedprio=%d", ret);
    }

  return true;
}

/* Unchanged: running thread a sets itself to its own priority while
 * thread b of the same priority is runnable.  a goes on before b runs.
 */

static bool schedtl_prio_same_self(void)
{
  return schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_selfprio, 'a') &&
         schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_log, 'b');
}

/* SCHED_RR is "identical to the SCHED_FIFO policy with the additional
 * condition that when the implementation detects that a running thread
 * has been executing as a running thread for a time period of the length
 * returned by the sched_rr_get_interval() function or longer, the thread
 * shall become the tail of its thread list".  That condition is not part
 * of SCHED_FIFO: "At no other time is the position of a thread with this
 * scheduling policy within the thread lists affected."  SCHED_FIFO thread
 * a runs without blocking for three round robin intervals while SCHED_RR
 * thread b of the same priority is runnable.  b runs after a ends.
 */

static bool schedtl_fifo_noslice(void)
{
  if (!schedtl_spawn_policy(SCHED_RR, SCHEDTL_PRIO(0), schedtl_thr_rrquery,
                            'q'))
    {
      return false;
    }

  schedtl_join();
  if (g_spin_ns <= 0)
    {
      if (g_reason[0] == '\0')
        {
          schedtl_fail("sched_rr_get_interval() of a SCHED_RR thread is 0");
        }

      return false;
    }

  return schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_spin, 'a') &&
         schedtl_spawn_policy(SCHED_RR, SCHEDTL_PRIO(0), schedtl_thr_log,
                              'b');
}

/* pthread_mutexattr_setprotocol(), PTHREAD_PRIO_INHERIT: "when the
 * calling thread is blocked because the mutex is owned by another thread,
 * that owner thread shall inherit the priority level of the calling
 * thread as long as it continues to own the mutex. ...  Furthermore, if
 * this owner thread itself becomes blocked on another mutex with the
 * protocol attribute having the value PTHREAD_PRIO_INHERIT, the same
 * priority inheritance effect shall be propagated to this other owner
 * thread, in a recursive manner."
 *
 * Thread l (priority 0) owns mutex b; thread m (1) owns mutex a and is
 * blocked on b; thread h (3) blocks on a.  l inherits the priority of h
 * through m: it runs before thread x (2).  Then m gets b with the
 * priority of h, and h gets a.  x, m and l end in the order of their own
 * priorities.
 */

static bool schedtl_chain(bool late)
{
  g_late = late;
  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_INHERIT, 0) ||
      !schedtl_mutex_init(&g_mutex_b, PTHREAD_PRIO_INHERIT, 0) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_chain_low, 'l') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_chain_mid, 'm') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(3), schedtl_thr_lock_a, 'h'))
    {
      return false;
    }

  if (late)
    {
      sem_post(&g_sem2);
      schedtl_settle();
    }

  if (!schedtl_spawn(SCHEDTL_PRIO(2), schedtl_thr_log, 'x'))
    {
      return false;
    }

  sem_post(&g_sem1);
  return true;
}

static bool schedtl_inherit_chain(void)
{
  return schedtl_chain(false);
}

/* The same, but m blocks on mutex b after it has inherited the priority
 * of h: "if this owner thread itself becomes blocked on another mutex".
 */

static bool schedtl_inherit_chain_late(void)
{
  return schedtl_chain(true);
}

/* PTHREAD_PRIO_INHERIT: "When a thread is blocking higher priority
 * threads because of owning one or more non-robust mutexes with the
 * PTHREAD_PRIO_INHERIT protocol attribute, it shall execute at the higher
 * of its priority or the priority of the highest priority thread waiting
 * on any of the non-robust mutexes owned by this thread and initialized
 * with this protocol."
 *
 * Thread l (priority 0) owns mutexes a and b; thread 1 (3) waits on a and
 * thread 2 (1.5) waits on b.  l unlocks a: thread 1 runs.  l now executes
 * at the priority of thread 2: thread x (2) runs before l goes on, thread
 * y (1) does not.  l unlocks b: thread 2 runs, then y, then l.
 */

static bool schedtl_inherit_two(void)
{
  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_INHERIT, 0) ||
      !schedtl_mutex_init(&g_mutex_b, PTHREAD_PRIO_INHERIT, 0) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_two_low, 'l') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(3), schedtl_thr_lock_a, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1) + 5, schedtl_thr_lock_b,
                             '2') ||
      !schedtl_spawn(SCHEDTL_PRIO(2), schedtl_thr_log, 'x') ||
      !schedtl_spawn(SCHEDTL_PRIO(1), schedtl_thr_log, 'y'))
    {
      return false;
    }

  sem_post(&g_sem1);
  return true;
}

/* pthread_getschedparam(): "The priority value returned from
 * pthread_getschedparam() shall be the value specified by the most recent
 * pthread_setschedparam(), pthread_setschedprio(), or pthread_create()
 * call affecting the target thread.  It shall not reflect any temporary
 * adjustments to its priority as a result of any priority inheritance or
 * ceiling functions."
 *
 * A thread created with priority 0 owns a PTHREAD_PRIO_INHERIT mutex that
 * a thread of priority 3 waits on; another one owns a PTHREAD_PRIO_PROTECT
 * mutex with ceiling 3.  pthread_getschedparam() returns priority 0 for
 * both.
 */

static bool schedtl_getparam(void)
{
  struct sched_param param;
  int inherit;
  int protect;
  int policy;
  int ret;

  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_INHERIT, 0) ||
      !schedtl_mutex_init(&g_mutex_b, PTHREAD_PRIO_PROTECT,
                          SCHEDTL_PRIO(3)) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_hold_a, 'l') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(3), schedtl_thr_lock_a, 'h') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_hold_b, 'p'))
    {
      return false;
    }

  ret = pthread_getschedparam(g_thread[0], &policy, &param);
  inherit = param.sched_priority;
  if (ret == 0)
    {
      ret = pthread_getschedparam(g_thread[2], &policy, &param);
    }

  protect = param.sched_priority;
  sem_post(&g_sem1);
  sem_post(&g_sem2);
  if (ret != 0)
    {
      return schedtl_fail("pthread_getschedparam=%d", ret);
    }

  if (inherit != SCHEDTL_PRIO(0) || protect != SCHEDTL_PRIO(0))
    {
      return schedtl_fail("priority of the owner of a PRIO_INHERIT mutex "
                          "%d, of a PRIO_PROTECT mutex %d, want %d %d",
                          inherit, protect, SCHEDTL_PRIO(0),
                          SCHEDTL_PRIO(0));
    }

  return true;
}

/* PTHREAD_PRIO_PROTECT: "When a thread owns one or more non-robust
 * mutexes initialized with the PTHREAD_PRIO_PROTECT protocol, it shall
 * execute at the higher of its priority or the highest of the priority
 * ceilings of all the non-robust mutexes owned by this thread and
 * initialized with this attribute, regardless of whether other threads
 * are blocked on any of these non-robust mutexes or not."
 *
 * Thread l (priority 0) owns a mutex with ceiling 3 and posts the
 * semaphore of thread x (2).  l executes at the ceiling: it goes on, and x
 * runs when l unlocks the mutex.
 */

static bool schedtl_protect(void)
{
  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_PROTECT,
                          SCHEDTL_PRIO(3)) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_sem, 'x') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_protect_low, 'l'))
    {
      return false;
    }

  return true;
}

/* Thread x of the protect_restore case: makes thread z runnable */

static FAR void *schedtl_thr_post2(FAR void *arg)
{
  schedtl_sem_wait(&g_sem1);
  schedtl_log(SCHEDTL_TAG(arg));
  sem_post(&g_sem2);
  return NULL;
}

static FAR void *schedtl_thr_sem2(FAR void *arg)
{
  schedtl_sem_wait(&g_sem2);
  schedtl_log(SCHEDTL_TAG(arg));
  return NULL;
}

/* The low thread of the protect_restore case */

static FAR void *schedtl_thr_restore_low(FAR void *arg)
{
  pthread_mutex_lock(&g_mutex_a);
  schedtl_log('l');
  sem_post(&g_sem1);
  pthread_mutex_unlock(&g_mutex_a);
  schedtl_log('L');
  return NULL;
}

/* PTHREAD_PRIO_PROTECT: the thread executes at the ceiling "When a thread
 * owns one or more non-robust mutexes initialized with the
 * PTHREAD_PRIO_PROTECT protocol"; a thread that owns none has its own
 * priority, and "A conforming implementation shall select the thread that
 * is defined as being at the head of the highest priority non-empty
 * thread list to become a running thread".
 *
 * Thread l (priority 100) owns a mutex with ceiling 3 and posts the
 * semaphore of thread x (2).  When l unlocks the mutex, x preempts it and
 * posts the semaphore of thread z (priority 101).  l owns no mutex: z has
 * the higher priority and runs before l goes on.
 */

static bool schedtl_protect_restore(void)
{
  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_PROTECT,
                          SCHEDTL_PRIO(3)) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_post2, 'x') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0) + 1, schedtl_thr_sem2, 'z') ||
      !schedtl_spawn(SCHEDTL_PRIO(0), schedtl_thr_restore_low, 'l'))
    {
      return false;
    }

  return true;
}

/* pthread_mutex_lock(): "[EINVAL] The mutex was created with the protocol
 * attribute having the value PTHREAD_PRIO_PROTECT and the calling
 * thread's priority is higher than the mutex's current priority ceiling."
 * The main thread has a priority above the ceiling.
 */

static bool schedtl_protect_einval(void)
{
  int ret;

  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_PROTECT,
                          SCHEDTL_PRIO(3)))
    {
      return false;
    }

  ret = pthread_mutex_lock(&g_mutex_a);
  if (ret == 0)
    {
      pthread_mutex_unlock(&g_mutex_a);
    }

  if (ret != EINVAL)
    {
      return schedtl_fail("pthread_mutex_lock() above the ceiling=%d, "
                          "want EINVAL(%d)", ret, EINVAL);
    }

  ret = pthread_mutex_trylock(&g_mutex_a);
  if (ret == 0)
    {
      pthread_mutex_unlock(&g_mutex_a);
    }

  if (ret != EINVAL)
    {
      return schedtl_fail("pthread_mutex_trylock() above the ceiling=%d, "
                          "want EINVAL(%d)", ret, EINVAL);
    }

  return true;
}

/* pthread_cond_signal(): "shall unblock at least one of the threads that
 * are blocked on the specified condition variable cond"; "If more than
 * one thread is blocked on a condition variable, the scheduling policy
 * shall determine the order in which threads are unblocked."  Threads of
 * priority 0, 2 and 1 wait in this order.  The main thread signals three
 * times with the mutex locked and waits each time until the threads are
 * blocked again: one thread goes on per signal, in the order of the
 * priorities.
 */

static bool schedtl_wake_cond(void)
{
  int i;

  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_NONE, 0) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_cond, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_cond, '2') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_cond, '3'))
    {
      return false;
    }

  for (i = 0; i < 3; i++)
    {
      pthread_mutex_lock(&g_mutex_a);
      g_tokens++;
      pthread_cond_signal(&g_cond);
      pthread_mutex_unlock(&g_mutex_a);
      schedtl_settle();
      schedtl_log('-');
    }

  return true;
}

/* mq_receive(): "If more than one thread is waiting to receive a message
 * when a message arrives at an empty queue and the Priority Scheduling
 * option is supported, then the thread of highest priority that has been
 * waiting the longest shall be selected to receive the message."  Threads
 * 1 (priority 0), 2 (2), 3 (1) and 4 (2) wait in this order; one message
 * is sent at a time.
 */

static bool schedtl_wake_mqrecv(void)
{
  int i;

  if (!schedtl_mq_open(4) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_mqrecv, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_mqrecv, '2') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_mqrecv, '3') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_mqrecv, '4'))
    {
      return false;
    }

  for (i = 0; i < 4; i++)
    {
      schedtl_mq_send('x');
      schedtl_settle();
      schedtl_log('-');
    }

  return true;
}

/* mq_send(): "If more than one thread is waiting to send when space
 * becomes available in the message queue and the Priority Scheduling
 * option is supported, then the thread of the highest priority that has
 * been waiting the longest shall be unblocked to send its message."  The
 * queue holds one message and is full.  Threads 1 (priority 0), 2 (2), 3
 * (1) and 4 (2) block in mq_send() in this order, each with its tag as
 * the message and the same message priority.  The main thread receives
 * one message at a time.
 */

static bool schedtl_wake_mqsend(void)
{
  int i;

  if (!schedtl_mq_open(1) || !schedtl_mq_send('f') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_mqsend, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_mqsend, '2') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_mqsend, '3') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_mqsend, '4'))
    {
      return false;
    }

  for (i = 0; i < 5; i++)
    {
      schedtl_log(schedtl_mq_receive());
      schedtl_settle();
    }

  return true;
}

/* Raise the first thread of the case (priority 0) above the third one
 * (priority 2) with pthread_setschedprio() and lower the third one below
 * the second one (priority 1) with pthread_setschedparam().
 */

static bool schedtl_reprio(void)
{
  struct sched_param param;
  int ret;

  ret = pthread_setschedprio(g_thread[0], SCHEDTL_PRIO(3));
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedprio=%d", ret);
    }

  param.sched_priority = SCHEDTL_PRIO(0) + 5;
  ret = pthread_setschedparam(g_thread[2], SCHED_FIFO, &param);
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedparam=%d", ret);
    }

  return true;
}

/* sem_post(): "In the case of the schedulers SCHED_FIFO and SCHED_RR, the
 * highest priority waiting thread shall be unblocked".  Threads 1, 2 and
 * 3 wait with priorities 0, 1 and 2.  The priorities are then changed to
 * 3, 1 and 0.5: at the time of each sem_post() the highest priority
 * waiting thread is 1, then 2, then 3.
 */

static bool schedtl_reprio_sem(void)
{
  int i;

  if (!schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_sem, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_sem, '2') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_sem, '3') ||
      !schedtl_reprio())
    {
      return false;
    }

  for (i = 0; i < 3; i++)
    {
      sem_post(&g_sem1);
      schedtl_settle();
      schedtl_log('-');
    }

  return true;
}

/* mq_receive(): "the thread of highest priority that has been waiting
 * the longest shall be selected to receive the message."  The same with
 * three threads waiting in mq_receive().
 */

static bool schedtl_reprio_mq(void)
{
  int i;

  if (!schedtl_mq_open(4) ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_mqrecv, '1') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_mqrecv, '2') ||
      !schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_mqrecv, '3') ||
      !schedtl_reprio())
    {
      return false;
    }

  for (i = 0; i < 3; i++)
    {
      schedtl_mq_send('x');
      schedtl_settle();
      schedtl_log('-');
    }

  return true;
}

/* pthread_mutex_unlock(): "the scheduling policy shall determine which
 * thread shall acquire the mutex."  The same with three threads blocked
 * on a mutex.
 */

static bool schedtl_reprio_mutex(void)
{
  bool ok;

  if (!schedtl_mutex_init(&g_mutex_a, PTHREAD_PRIO_NONE, 0))
    {
      return false;
    }

  pthread_mutex_lock(&g_mutex_a);
  ok = schedtl_spawn_blocked(SCHEDTL_PRIO(0), schedtl_thr_lock_a, '1') &&
       schedtl_spawn_blocked(SCHEDTL_PRIO(1), schedtl_thr_lock_a, '2') &&
       schedtl_spawn_blocked(SCHEDTL_PRIO(2), schedtl_thr_lock_a, '3') &&
       schedtl_reprio();
  pthread_mutex_unlock(&g_mutex_a);
  return ok;
}

#ifdef CONFIG_SMP
static FAR void *schedtl_thr_report_cpu(FAR void *arg)
{
  while (!g_stop)
    {
      atomic_set(&g_cpu, sched_getcpu());
      atomic_add(&g_seq, 1);
    }

  return NULL;
}

/* Wait until the thread of the migrate case has reported its CPU twice
 * more.  The second report was read after the call of this function.
 */

static bool schedtl_wait_report(void)
{
  int seq = atomic_read(&g_seq);
  int i;

  for (i = 0; i < 2000; i++)
    {
      if (atomic_read(&g_seq) - seq >= 2)
        {
          return true;
        }

      usleep(1000);
    }

  return false;
}

/* NuttX Documentation/os/scheduling/index.rst: "Every thread has an
 * affinity mask, the set of cores where it is allowed to run, and the
 * scheduler only picks a core inside that mask."  "pthread_setaffinity_np()
 * changes it afterwards.  A set with a single CPU pins the thread to that
 * CPU."  sched_setaffinity(): "If the thread specified by pid is not
 * currently running on one of the CPUs specified in mask, then that
 * thread is migrated to one of the CPUs specified in mask."
 *
 * A thread that never blocks reports sched_getcpu().  The main thread
 * sets its affinity to each CPU in turn, twice: after
 * pthread_setaffinity_np() returns the thread goes on running, and only
 * on that CPU.
 */

static bool schedtl_migrate(void)
{
  cpu_set_t cpuset;
  bool ok = true;
  int round;
  int cpu;
  int ret;
  int i;

  if (!schedtl_spawn(SCHEDTL_PRIO(2), schedtl_thr_report_cpu, 't'))
    {
      return false;
    }

  for (round = 0; round < 2 * g_ncpus && ok; round++)
    {
      cpu = round % g_ncpus;
      CPU_ZERO(&cpuset);
      CPU_SET(cpu, &cpuset);
      ret = pthread_setaffinity_np(g_thread[0], sizeof(cpuset), &cpuset);
      if (ret != 0)
        {
          ok = schedtl_fail("pthread_setaffinity_np(cpu %d)=%d", cpu, ret);
          break;
        }

      for (i = 0; i < 20 && ok; i++)
        {
          if (!schedtl_wait_report())
            {
              ok = schedtl_fail("thread does not run after "
                                "pthread_setaffinity_np(cpu %d)", cpu);
            }
          else if (atomic_read(&g_cpu) != cpu)
            {
              ok = schedtl_fail("thread runs on cpu %d after "
                                "pthread_setaffinity_np(cpu %d)",
                                (int)atomic_read(&g_cpu), cpu);
            }
        }
    }

  g_stop = true;
  return ok;
}
#endif

/* Make the main thread a SCHED_FIFO thread of priority SCHEDTL_PRIO_MAIN
 * on CPU 0 and start the settle thread.
 */

static bool schedtl_setup(bool pinned)
{
  struct sched_param param;
  int ret;

#ifdef CONFIG_SMP
  cpu_set_t cpuset;
#endif

  /* The data of a built-in application keeps its values between runs */

  memset(g_log, 0, sizeof(g_log));
  atomic_set(&g_nlog, 0);
  g_reason[0] = '\0';
  g_nthreads = 0;
  g_settle_quit = false;
  g_tokens = 0;
  g_mq = (mqd_t)-1;
  g_spin_ns = 0;
  g_late = false;

#ifdef CONFIG_SMP
  g_ncpus = (int)sysconf(_SC_NPROCESSORS_ONLN);
  if (g_ncpus < 2)
    {
      return schedtl_fail("sysconf(_SC_NPROCESSORS_ONLN)=%d", g_ncpus);
    }

  atomic_set(&g_cpu, -1);
  atomic_set(&g_seq, 0);
  g_stop = false;

  CPU_ZERO(&cpuset);
  CPU_SET(0, &cpuset);
  if (sched_setaffinity(0, sizeof(cpuset), &cpuset) < 0)
    {
      return schedtl_fail("sched_setaffinity errno=%d", errno);
    }
#endif

  param.sched_priority = SCHEDTL_PRIO_MAIN;
  ret = pthread_setschedparam(pthread_self(), SCHED_FIFO, &param);
  if (ret != 0)
    {
      return schedtl_fail("pthread_setschedparam(main)=%d", ret);
    }

  sem_init(&g_sem1, 0, 0);
  sem_init(&g_sem2, 0, 0);
  sem_init(&g_settle_req, 0, 0);
  sem_init(&g_settle_ack, 0, 0);
  g_pinned = true;
  if (!schedtl_create(&g_settle, SCHED_FIFO, SCHEDTL_PRIO_IDLE,
                      schedtl_settle_thread, NULL))
    {
      return false;
    }

  g_pinned = pinned;
  return true;
}

static void schedtl_teardown(void)
{
  schedtl_join();
  g_settle_quit = true;
  sem_post(&g_settle_req);
  pthread_join(g_settle, NULL);
  if (g_mq != (mqd_t)-1)
    {
      mq_close(g_mq);
      mq_unlink(SCHEDTL_MQNAME);
    }
}

static bool schedtl_run(FAR const struct schedtl_case_s *tcase)
{
  bool ok;

  if (!schedtl_setup(tcase->pinned))
    {
      return false;
    }

  ok = tcase->func();
  schedtl_teardown();
  return ok && g_reason[0] == '\0' &&
         (tcase->want == NULL || strcmp(g_log, tcase->want) == 0);
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  unsigned int i;

  if (argc != 2)
    {
      fprintf(stderr, "Usage: %s <case>\n", argv[0]);
      return 2;
    }

  for (i = 0; i < sizeof(g_cases) / sizeof(g_cases[0]); i++)
    {
      if (strcmp(argv[1], g_cases[i].name) == 0)
        {
          if (schedtl_run(&g_cases[i]))
            {
              printf("schedtl: PASS %s log=%s\n", argv[1], g_log);
              return 0;
            }

          printf("schedtl: FAIL %s log=%s want=%s %s\n", argv[1], g_log,
                 g_cases[i].want != NULL ? g_cases[i].want : "",
                 g_reason);
          return 1;
        }
    }

  printf("schedtl: FAIL %s unknown case\n", argv[1]);
  return 2;
}
