/****************************************************************************
 * apps/posixtl/posixtl_clock.c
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

/* Timed waits with an absolute timeout while CLOCK_REALTIME is set.
 *
 * clock_settime(): "If the value of the CLOCK_REALTIME clock is set via
 * clock_settime(), the new value of the clock shall be used to determine
 * the time of expiration for absolute time services based upon the
 * CLOCK_REALTIME clock. ... If the absolute time requested at the
 * invocation of such a time service is before the new value of the clock,
 * the time service shall expire immediately as if the clock had reached
 * the requested time normally."
 *
 * sem_timedwait(), mq_timedreceive() and pthread_mutex_timedlock(): "The
 * timeout shall expire when the absolute time specified by abstime passes,
 * as measured by the clock on which timeouts are based ..." and it is
 * "based on the CLOCK_REALTIME clock".  pthread_cond_timedwait() measures
 * abstime against the clock attribute of the condition variable, here
 * CLOCK_REALTIME.  sem_clockwait() and pthread_cond_clockwait() measure it
 * against the clock_id argument, here CLOCK_MONOTONIC, which clock_settime()
 * cannot set.
 *
 * A thread blocks in the service; the main thread sets CLOCK_REALTIME and
 * watches when the thread returns, then sets the clock back to the time
 * it would show without the steps.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <mqueue.h>
#include <pthread.h>
#include <semaphore.h>
#include <time.h>

#include "posixtl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define POSIXTL_MQNAME     "/posixtl"
#define POSIXTL_MSGSIZE    8

/* Time that the waiter gets to block before the first step */

#define POSIXTL_BLOCK_MS   300

/* Time that an expired absolute timeout may take to come back */

#define POSIXTL_LATE_MS    2000

/****************************************************************************
 * Private Types
 ****************************************************************************/

enum posixtl_svc_e
{
  POSIXTL_SEM = 0,      /* sem_timedwait() */
  POSIXTL_COND,         /* pthread_cond_timedwait(), CLOCK_REALTIME attr */
  POSIXTL_MQ,           /* mq_timedreceive() */
  POSIXTL_MUTEX,        /* pthread_mutex_timedlock() */
  POSIXTL_SEM_MONO,     /* sem_clockwait(CLOCK_MONOTONIC) */
  POSIXTL_COND_MONO     /* pthread_cond_clockwait(CLOCK_MONOTONIC) */
};

struct posixtl_waiter_s
{
  enum posixtl_svc_e svc;
  struct timespec abstime;       /* Absolute timeout of the service */
  sem_t sem;
  pthread_mutex_t mutex;
  pthread_cond_t cond;
  mqd_t mq;
  bool flag;                     /* Condition variable: the condition;
                                  * mutex: unlocked by the main thread */
  volatile bool done;            /* The service returned */
  int result;                    /* 0 or the error number it returned */
  int64_t t_done;                /* CLOCK_MONOTONIC at the return */
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static FAR const char * const g_svcname[] =
{
  "sem_timedwait", "pthread_cond_timedwait", "mq_timedreceive",
  "pthread_mutex_timedlock", "sem_clockwait", "pthread_cond_clockwait"
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int posixtl_cond_wait(FAR struct posixtl_waiter_s *w)
{
  int ret = 0;

  pthread_mutex_lock(&w->mutex);
  while (!w->flag && ret == 0)
    {
      if (w->svc == POSIXTL_COND)
        {
          ret = pthread_cond_timedwait(&w->cond, &w->mutex, &w->abstime);
        }
      else
        {
          ret = pthread_cond_clockwait(&w->cond, &w->mutex,
                                       CLOCK_MONOTONIC, &w->abstime);
        }
    }

  pthread_mutex_unlock(&w->mutex);
  return ret;
}

static FAR void *posixtl_waiter(FAR void *arg)
{
  FAR struct posixtl_waiter_s *w = arg;
  char buf[POSIXTL_MSGSIZE];
  int ret;

  switch (w->svc)
    {
      case POSIXTL_SEM:
        while ((ret = sem_timedwait(&w->sem, &w->abstime)) < 0 &&
               errno == EINTR)
          {
          }

        ret = ret < 0 ? errno : 0;
        break;

      case POSIXTL_SEM_MONO:
        while ((ret = sem_clockwait(&w->sem, CLOCK_MONOTONIC,
                                    &w->abstime)) < 0 && errno == EINTR)
          {
          }

        ret = ret < 0 ? errno : 0;
        break;

      case POSIXTL_COND:
      case POSIXTL_COND_MONO:
        ret = posixtl_cond_wait(w);
        break;

      case POSIXTL_MQ:
        while ((ret = mq_timedreceive(w->mq, buf, sizeof(buf), NULL,
                                      &w->abstime)) < 0 && errno == EINTR)
          {
          }

        ret = ret < 0 ? errno : 0;
        break;

      case POSIXTL_MUTEX:
      default:
        ret = pthread_mutex_timedlock(&w->mutex, &w->abstime);
        if (ret == 0)
          {
            pthread_mutex_unlock(&w->mutex);
          }
        break;
    }

  w->result = ret;
  w->t_done = posixtl_now(CLOCK_MONOTONIC);
  w->done = true;
  return NULL;
}

static bool posixtl_waiter_init(FAR struct posixtl_waiter_s *w,
                                enum posixtl_svc_e svc)
{
  pthread_condattr_t cattr;
  struct mq_attr mattr;
  int ret;

  memset(w, 0, sizeof(*w));
  w->svc = svc;
  w->mq = (mqd_t)-1;
  sem_init(&w->sem, 0, 0);
  pthread_mutex_init(&w->mutex, NULL);
  pthread_condattr_init(&cattr);
  ret = pthread_condattr_setclock(&cattr, CLOCK_REALTIME);
  if (ret == 0)
    {
      ret = pthread_cond_init(&w->cond, &cattr);
    }

  pthread_condattr_destroy(&cattr);
  if (ret != 0)
    {
      return posixtl_fail("pthread_cond_init(CLOCK_REALTIME)=%d", ret);
    }

  if (svc == POSIXTL_MQ)
    {
      memset(&mattr, 0, sizeof(mattr));
      mattr.mq_maxmsg = 1;
      mattr.mq_msgsize = POSIXTL_MSGSIZE;
      mq_unlink(POSIXTL_MQNAME);
      w->mq = mq_open(POSIXTL_MQNAME, O_RDWR | O_CREAT, 0600, &mattr);
      if (w->mq == (mqd_t)-1)
        {
          return posixtl_fail("mq_open errno=%d", errno);
        }
    }

  /* The waiter of pthread_mutex_timedlock() waits for this thread */

  if (svc == POSIXTL_MUTEX)
    {
      pthread_mutex_lock(&w->mutex);
    }

  return true;
}

static void posixtl_waiter_deinit(FAR struct posixtl_waiter_s *w)
{
  if (w->mq != (mqd_t)-1)
    {
      mq_close(w->mq);
      mq_unlink(POSIXTL_MQNAME);
    }

  /* The mutex of pthread_mutex_timedlock() can still be locked here */

  if (w->svc == POSIXTL_MUTEX && !w->flag)
    {
      pthread_mutex_unlock(&w->mutex);
    }

  pthread_cond_destroy(&w->cond);
  pthread_mutex_destroy(&w->mutex);
  sem_destroy(&w->sem);
}

/* Give the waiter what it waits for */

static void posixtl_wake(FAR struct posixtl_waiter_s *w)
{
  switch (w->svc)
    {
      case POSIXTL_SEM:
      case POSIXTL_SEM_MONO:
        sem_post(&w->sem);
        break;

      case POSIXTL_COND:
      case POSIXTL_COND_MONO:
        pthread_mutex_lock(&w->mutex);
        w->flag = true;
        pthread_cond_signal(&w->cond);
        pthread_mutex_unlock(&w->mutex);
        break;

      case POSIXTL_MQ:
        mq_send(w->mq, "x", 1, 0);
        break;

      case POSIXTL_MUTEX:
      default:
        w->flag = true;
        pthread_mutex_unlock(&w->mutex);
        break;
    }
}

/* Wait until the waiter returned or CLOCK_MONOTONIC reaches until_ns */

static bool posixtl_wait_done(FAR struct posixtl_waiter_s *w,
                              int64_t until_ns)
{
  while (!w->done && posixtl_now(CLOCK_MONOTONIC) < until_ns)
    {
      posixtl_sleep_ms(10);
    }

  return w->done;
}

static void posixtl_sleep_until(int64_t until_ns)
{
  int64_t now = posixtl_now(CLOCK_MONOTONIC);

  if (until_ns > now)
    {
      posixtl_sleep_ms((int)((until_ns - now) / POSIXTL_NS_MS));
    }
}

/* Set CLOCK_REALTIME delta_ns away from its current value */

static bool posixtl_step(int64_t delta_ns)
{
  struct timespec ts;

  posixtl_ns2ts(posixtl_now(CLOCK_REALTIME) + delta_ns, &ts);
  if (clock_settime(CLOCK_REALTIME, &ts) < 0)
    {
      return posixtl_fail("clock_settime(CLOCK_REALTIME) errno=%d",
                          errno);
    }

  return true;
}

/* Set CLOCK_REALTIME to the value it would have without the steps */

static void posixtl_restore(int64_t rt0, int64_t mono0)
{
  struct timespec ts;

  posixtl_ns2ts(rt0 + posixtl_now(CLOCK_MONOTONIC) - mono0, &ts);
  clock_settime(CLOCK_REALTIME, &ts);
}

/* Start the waiter with an absolute timeout timeout_ns after the current
 * value of clockid.
 */

static bool posixtl_start(FAR struct posixtl_waiter_s *w,
                          FAR pthread_t *thread, clockid_t clockid,
                          int64_t timeout_ns)
{
  int ret;

  posixtl_ns2ts(posixtl_now(clockid) + timeout_ns, &w->abstime);
  ret = pthread_create(thread, NULL, posixtl_waiter, w);
  if (ret != 0)
    {
      return posixtl_fail("pthread_create=%d", ret);
    }

  posixtl_sleep_ms(POSIXTL_BLOCK_MS);
  if (w->done)
    {
      posixtl_wake(w);
      pthread_join(*thread, NULL);
      return posixtl_fail("%s returned %d before any clock step",
                          g_svcname[w->svc], w->result);
    }

  return true;
}

/* Absolute timeout 10 s ahead, then CLOCK_REALTIME is set 20 s forward:
 * the timeout is now in the past, so the service shall expire immediately
 * with ETIMEDOUT.
 */

static bool posixtl_rt_fwd(enum posixtl_svc_e svc)
{
  struct posixtl_waiter_s w;
  pthread_t thread;
  int64_t rt0 = posixtl_now(CLOCK_REALTIME);
  int64_t mono0 = posixtl_now(CLOCK_MONOTONIC);
  int64_t t_step;
  bool ok = false;

  if (!posixtl_waiter_init(&w, svc))
    {
      goto out;
    }

  if (!posixtl_start(&w, &thread, CLOCK_REALTIME, 10 * POSIXTL_NS_S))
    {
      goto out;
    }

  t_step = posixtl_now(CLOCK_MONOTONIC);
  if (!posixtl_step(20 * POSIXTL_NS_S))
    {
      posixtl_wake(&w);
      pthread_join(thread, NULL);
      goto out;
    }

  if (!posixtl_wait_done(&w, t_step + POSIXTL_LATE_MS * POSIXTL_NS_MS))
    {
      posixtl_restore(rt0, mono0);
      posixtl_wake(&w);
      pthread_join(thread, NULL);
      posixtl_fail("%s still blocked %d ms after CLOCK_REALTIME was set "
                   "10 s past its absolute timeout", g_svcname[svc],
                   POSIXTL_LATE_MS);
      goto out;
    }

  pthread_join(thread, NULL);
  if (w.result != ETIMEDOUT)
    {
      posixtl_fail("%s returned %d after the step, want ETIMEDOUT(%d)",
                   g_svcname[svc], w.result, ETIMEDOUT);
      goto out;
    }

  ok = true;

out:
  posixtl_restore(rt0, mono0);
  posixtl_waiter_deinit(&w);
  return ok;
}

/* Absolute timeout 2 s ahead, then CLOCK_REALTIME is set 10 s back: the
 * timeout is now 12 s away, so the service still blocks 3 s after the
 * start.  Then it gets what it waits for and returns 0.
 */

static bool posixtl_rt_back(enum posixtl_svc_e svc)
{
  struct posixtl_waiter_s w;
  pthread_t thread;
  int64_t rt0 = posixtl_now(CLOCK_REALTIME);
  int64_t mono0 = posixtl_now(CLOCK_MONOTONIC);
  bool ok = false;

  if (!posixtl_waiter_init(&w, svc))
    {
      goto out;
    }

  if (!posixtl_start(&w, &thread, CLOCK_REALTIME, 2 * POSIXTL_NS_S))
    {
      goto out;
    }

  if (!posixtl_step(-10 * POSIXTL_NS_S))
    {
      posixtl_wake(&w);
      pthread_join(thread, NULL);
      goto out;
    }

  if (posixtl_wait_done(&w, mono0 + 3 * POSIXTL_NS_S))
    {
      pthread_join(thread, NULL);
      posixtl_fail("%s returned %d %lld ms after the start; CLOCK_REALTIME"
                   " was set 10 s back, so its 2 s absolute timeout was "
                   "12 s away", g_svcname[svc], w.result,
                   (long long)((w.t_done - mono0) / POSIXTL_NS_MS));
      goto out;
    }

  posixtl_wake(&w);
  pthread_join(thread, NULL);
  if (w.result != 0)
    {
      posixtl_fail("%s returned %d after the wakeup, want 0",
                   g_svcname[svc], w.result);
      goto out;
    }

  ok = true;

out:
  posixtl_restore(rt0, mono0);
  posixtl_waiter_deinit(&w);
  return ok;
}

/* CLOCK_MONOTONIC timeout 3 s ahead.  CLOCK_REALTIME is set 20 s forward,
 * then 40 s back: the service blocks through both and expires when
 * CLOCK_MONOTONIC reaches the timeout.
 */

static bool posixtl_mono(enum posixtl_svc_e svc)
{
  struct posixtl_waiter_s w;
  pthread_t thread;
  int64_t rt0 = posixtl_now(CLOCK_REALTIME);
  int64_t mono0 = posixtl_now(CLOCK_MONOTONIC);
  int64_t deadline;
  bool ok = false;

  if (!posixtl_waiter_init(&w, svc))
    {
      goto out;
    }

  if (!posixtl_start(&w, &thread, CLOCK_MONOTONIC, 3 * POSIXTL_NS_S))
    {
      goto out;
    }

  deadline = posixtl_ts2ns(&w.abstime);
  if (!posixtl_step(20 * POSIXTL_NS_S))
    {
      goto wake;
    }

  posixtl_sleep_until(mono0 + 1300 * POSIXTL_NS_MS);
  if (w.done)
    {
      posixtl_fail("%s returned %d after CLOCK_REALTIME was set 20 s "
                   "forward, %lld ms before its CLOCK_MONOTONIC timeout",
                   g_svcname[svc], w.result,
                   (long long)((deadline - w.t_done) / POSIXTL_NS_MS));
      goto wake;
    }

  if (!posixtl_step(-40 * POSIXTL_NS_S))
    {
      goto wake;
    }

  if (!posixtl_wait_done(&w, deadline +
                         POSIXTL_LATE_MS * POSIXTL_NS_MS))
    {
      posixtl_fail("%s still blocked %d ms after its CLOCK_MONOTONIC "
                   "timeout", g_svcname[svc], POSIXTL_LATE_MS);
      goto wake;
    }

  pthread_join(thread, NULL);
  if (w.result != ETIMEDOUT || w.t_done < deadline)
    {
      posixtl_fail("%s returned %d at %lld ms of its 3000 ms "
                   "CLOCK_MONOTONIC timeout, want ETIMEDOUT(%d) at or "
                   "after it", g_svcname[svc], w.result,
                   (long long)((w.t_done - mono0) / POSIXTL_NS_MS),
                   ETIMEDOUT);
      goto out;
    }

  ok = true;
  goto out;

wake:
  posixtl_wake(&w);
  pthread_join(thread, NULL);

out:
  posixtl_restore(rt0, mono0);
  posixtl_waiter_deinit(&w);
  return ok;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

bool posixtl_rt_fwd_sem(void)
{
  return posixtl_rt_fwd(POSIXTL_SEM);
}

bool posixtl_rt_fwd_cond(void)
{
  return posixtl_rt_fwd(POSIXTL_COND);
}

bool posixtl_rt_fwd_mq(void)
{
  return posixtl_rt_fwd(POSIXTL_MQ);
}

bool posixtl_rt_fwd_mutex(void)
{
  return posixtl_rt_fwd(POSIXTL_MUTEX);
}

bool posixtl_rt_back_sem(void)
{
  return posixtl_rt_back(POSIXTL_SEM);
}

bool posixtl_rt_back_cond(void)
{
  return posixtl_rt_back(POSIXTL_COND);
}

bool posixtl_rt_back_mq(void)
{
  return posixtl_rt_back(POSIXTL_MQ);
}

bool posixtl_rt_back_mutex(void)
{
  return posixtl_rt_back(POSIXTL_MUTEX);
}

bool posixtl_mono_sem(void)
{
  return posixtl_mono(POSIXTL_SEM_MONO);
}

bool posixtl_mono_cond(void)
{
  return posixtl_mono(POSIXTL_COND_MONO);
}
