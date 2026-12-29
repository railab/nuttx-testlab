/****************************************************************************
 * apps/rtbench/rtbench.c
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

/* The Linux image and the host build this file too.  How to measure and
 * what the fields mean: Documentation/realtime.rst.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#ifndef __NuttX__
#  define _GNU_SOURCE 1
#endif

#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <inttypes.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifdef __NuttX__
#  include <nuttx/config.h>
#  ifdef CONFIG_ARCH_PERF_EVENTS
#    include <nuttx/arch.h>
#  endif
#endif

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define RB_NS_PER_SEC   1000000000ull
#define RB_VIO_MAX      64
#define RB_LOADBUF      (16u * 1024u * 1024u)
#define RB_JSON_MAX     8192
#define RB_PKT_MAX      2048
#define RB_STACK_TOUCH  8192
#define RB_RUNID_MAX    32

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct opts_s
{
  const char *mode;
  char run_id[RB_RUNID_MAX + 1];
  int cpu;                /* -c, -1 = unset */
  int prio;               /* -p, 0 = keep policy */
  uint64_t interval_ns;   /* -i (us) */
  uint64_t deadline_ns;   /* -d (us) */
  uint32_t count;         /* -n */
  uint32_t warmup;        /* -w */
  uint32_t seconds;       /* -T */
  const char *host;       /* -H */
  int port;               /* -P */
  uint64_t timeout_ns;    /* -t (ms) */
  uint32_t bytes;         /* -b */
};

struct vio_s
{
  uint32_t cycle;
  uint64_t t_ns;
  const char *kind;
  uint64_t v_ns;
};

struct metrics_s
{
  uint64_t lat_min;
  uint64_t lat_max;
  uint64_t lat_sum;
  uint64_t slack_min;
  uint64_t perr_max;
  uint64_t adj_max;
  uint64_t prev_wake;
  uint64_t prev_lat;
  bool contiguous;
  uint32_t count;
  uint32_t misses;
  uint32_t skips;
  uint32_t burst;
  uint32_t burst_max;
  uint32_t nvio;
  uint32_t vdropped;
  struct vio_s ring[RB_VIO_MAX];
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static char g_json[RB_JSON_MAX];

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static size_t jcat(char *buf, size_t pos, const char *fmt, ...);
static int emit_error(const struct opts_s *o, const char *what, int err);
static void metrics_init(struct metrics_s *m);
static void metrics_add(struct metrics_s *m, uint32_t cycle, uint64_t wake,
                        uint64_t lat, uint64_t interval, uint64_t deadline);
static uint64_t advance(struct metrics_s *m, uint32_t cycle, uint64_t wake,
                        uint64_t release, uint64_t interval);
static size_t metrics_json(char *buf, size_t pos, const struct metrics_s *m);
static int rt_setup(const struct opts_s *o);

static void metrics_init(struct metrics_s *m)
{
  memset(m, 0, sizeof(*m));
  m->lat_min = UINT64_MAX;
  m->slack_min = UINT64_MAX;
}

static void vio_add(struct metrics_s *m, uint32_t cycle, uint64_t t,
                    const char *kind, uint64_t v)
{
  if (m->nvio < RB_VIO_MAX)
    {
      m->ring[m->nvio].cycle = cycle;
      m->ring[m->nvio].t_ns = t;
      m->ring[m->nvio].kind = kind;
      m->ring[m->nvio].v_ns = v;
      m->nvio++;
    }
  else
    {
      m->vdropped++;
    }
}

static void metrics_add(struct metrics_s *m, uint32_t cycle, uint64_t wake,
                        uint64_t lat, uint64_t interval, uint64_t deadline)
{
  bool miss = deadline != 0 && lat > deadline;

  m->count++;
  m->lat_sum += lat;

  if (lat < m->lat_min)
    {
      m->lat_min = lat;
    }

  if (lat > m->lat_max)
    {
      m->lat_max = lat;
      vio_add(m, cycle, wake, "newmax_lat", lat);
    }

  uint64_t slack = lat > deadline ? 0 : deadline - lat;

  if (slack < m->slack_min)
    {
      m->slack_min = slack;
    }

  /* a miss keeps contiguity; only advance()'s grid-skip breaks it. */

  if (m->contiguous)
    {
      uint64_t period = wake - m->prev_wake;
      uint64_t perr = period > interval ? period - interval
                                        : interval - period;

      if (perr > m->perr_max)
        {
          m->perr_max = perr;
          vio_add(m, cycle, wake, "newmax_perr", perr);
        }

      uint64_t adj = lat > m->prev_lat ? lat - m->prev_lat
                                       : m->prev_lat - lat;

      if (adj > m->adj_max)
        {
          m->adj_max = adj;
          vio_add(m, cycle, wake, "newmax_adj", adj);
        }
    }

  m->prev_wake = wake;
  m->prev_lat = lat;
  m->contiguous = true;

  if (miss)
    {
      m->misses++;
      m->burst++;
      vio_add(m, cycle, wake, "miss", lat);
      if (m->burst > m->burst_max)
        {
          m->burst_max = m->burst;
        }
    }
  else
    {
      m->burst = 0;
    }
}

static uint64_t advance(struct metrics_s *m, uint32_t cycle, uint64_t wake,
                        uint64_t release, uint64_t interval)
{
  uint64_t next = release + interval;
  uint64_t behind;
  uint64_t skipped;

  if (next >= wake)
    {
      return next;
    }

  behind = wake - next;
  if (behind % interval == 0)
    {
      skipped = behind / interval;
      next = wake;
    }
  else
    {
      skipped = behind / interval + 1;
      next += skipped * interval;
    }

  if (skipped > 0)
    {
      m->skips += (uint32_t)skipped;
      m->burst += (uint32_t)skipped;
      if (m->burst > m->burst_max)
        {
          m->burst_max = m->burst;
        }

      m->contiguous = false;
      vio_add(m, cycle, wake, "skip", skipped);
    }

  return next;
}

static size_t metrics_json(char *buf, size_t pos, const struct metrics_s *m)
{
  uint32_t i;

  pos = jcat(buf, pos,
             ",\"lat_min_ns\":%" PRIu64 ",\"lat_max_ns\":%" PRIu64 ","
             "\"lat_sum_ns\":%" PRIu64 ",\"slack_min_ns\":%" PRIu64 ","
             "\"period_err_max_ns\":%" PRIu64 ","
             "\"adj_change_max_ns\":%" PRIu64 ","
             "\"misses\":%" PRIu32 ",\"skips\":%" PRIu32 ","
             "\"burst_max\":%" PRIu32 ",\"violations_dropped\":%" PRIu32 ","
             "\"violations\":[",
             m->lat_min == UINT64_MAX ? 0 : m->lat_min, m->lat_max,
             m->lat_sum,
             m->slack_min == UINT64_MAX ? 0 : m->slack_min,
             m->perr_max, m->adj_max, m->misses, m->skips,
             m->burst_max, m->vdropped);

  for (i = 0; i < m->nvio; i++)
    {
      pos = jcat(buf, pos,
                 "%s{\"c\":%" PRIu32 ",\"t\":%" PRIu64 ",\"k\":\"%s\","
                 "\"v\":%" PRIu64 "}",
                 i == 0 ? "" : ",",
                 m->ring[i].cycle, m->ring[i].t_ns, m->ring[i].kind,
                 m->ring[i].v_ns);
    }

  return jcat(buf, pos, "]");
}

static int rt_setup(const struct opts_s *o)
{
  volatile unsigned char stack_touch[RB_STACK_TOUCH];
  size_t i;

  for (i = 0; i < sizeof(stack_touch); i += 512)
    {
      stack_touch[i] = 1;
    }

  if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0)
    {
      return emit_error(o, "mlockall", errno);
    }

  /* Raise the priority first: a task that moves to a CPU with a FIFO load of
   * higher priority does not run again until that load ends.
   */

  if (o->prio > 0)
    {
      struct sched_param sp;

      memset(&sp, 0, sizeof(sp));
      sp.sched_priority = o->prio;
      int ret = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);

      if (ret != 0)
        {
          return emit_error(o, "sched_fifo", ret);
        }
    }

  if (o->cpu >= 0)
    {
      cpu_set_t set;

      CPU_ZERO(&set);
      CPU_SET(o->cpu, &set);
      int ret = pthread_setaffinity_np(pthread_self(), sizeof(set), &set);

      if (ret != 0)
        {
          return emit_error(o, "affinity", ret);
        }
    }

  return 0;
}

static uint64_t now_ns(void)
{
  struct timespec ts;

  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (uint64_t)ts.tv_sec * RB_NS_PER_SEC + (uint64_t)ts.tv_nsec;
}

static int sleep_until(uint64_t t)
{
  struct timespec ts;
  int ret;

  ts.tv_sec = (time_t)(t / RB_NS_PER_SEC);
  ts.tv_nsec = (long)(t % RB_NS_PER_SEC);

  do
    {
      ret = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL);
    }
  while (ret == EINTR);

  return ret;
}

static size_t jcat(char *buf, size_t pos, const char *fmt, ...)
{
  va_list ap;
  int n;

  if (pos >= RB_JSON_MAX)
    {
      return pos;
    }

  va_start(ap, fmt);
  n = vsnprintf(buf + pos, RB_JSON_MAX - pos, fmt, ap);
  va_end(ap);

  if (n < 0)
    {
      return pos;
    }

  return pos + (size_t)n < RB_JSON_MAX ? pos + (size_t)n : RB_JSON_MAX;
}

static size_t json_prefix(char *buf, const struct opts_s *o)
{
  return jcat(buf, 0,
              "{\"schema\":\"rtbench.v2\",\"mode\":\"%s\","
              "\"run_id\":\"%s\","
              "\"cpu\":%d,\"prio\":%d,\"interval_ns\":%" PRIu64 ","
              "\"deadline_ns\":%" PRIu64 ",\"warmup\":%" PRIu32 ","
              "\"count\":%" PRIu32,
              o->mode, o->run_id, o->cpu, o->prio,
              o->interval_ns, o->deadline_ns, o->warmup, o->count);
}

static int emit_error(const struct opts_s *o, const char *what, int err)
{
  size_t pos;

  pos = json_prefix(g_json, o);
  pos = jcat(g_json, pos, ",\"error\":\"%s\",\"errno\":%d}", what, err);
  (void)pos;
  puts(g_json);
  fflush(stdout);
  return -1;
}

static int mode_clock(const struct opts_s *o)
{
  struct timespec res;
  struct timespec a;
  struct timespec b;
  uint64_t dmin = UINT64_MAX;
  uint64_t dmax = 0;
  uint64_t freq = 0;
  uint64_t start;
  uint64_t elapsed;
  uint32_t backwards = 0;
  uint32_t errors = 0;
  uint32_t i;
  size_t pos;

  if (rt_setup(o) < 0)
    {
      return -1;
    }

  if (clock_getres(CLOCK_MONOTONIC, &res) != 0)
    {
      return emit_error(o, "clock_getres", errno);
    }

  start = now_ns();

  for (i = 0; i < o->count; i++)
    {
      if (clock_gettime(CLOCK_MONOTONIC, &a) != 0 ||
          clock_gettime(CLOCK_MONOTONIC, &b) != 0)
        {
          errors++;
          continue;
        }

      uint64_t ta = (uint64_t)a.tv_sec * RB_NS_PER_SEC + (uint64_t)a.tv_nsec;
      uint64_t tb = (uint64_t)b.tv_sec * RB_NS_PER_SEC + (uint64_t)b.tv_nsec;

      if (tb < ta)
        {
          backwards++;
          continue;
        }

      uint64_t d = tb - ta;

      if (d < dmin)
        {
          dmin = d;
        }

      if (d > dmax)
        {
          dmax = d;
        }
    }

#if defined(__NuttX__) && defined(CONFIG_ARCH_PERF_EVENTS)
  freq = up_perf_getfreq();
#endif

  if (o->seconds > 0)
    {
      int ret = sleep_until(start + (uint64_t)o->seconds * RB_NS_PER_SEC);

      if (ret != 0)
        {
          return emit_error(o, "sleep", ret);
        }
    }

  elapsed = now_ns() - start;

  pos = json_prefix(g_json, o);
  pos = jcat(g_json, pos,
             ",\"samples\":%" PRIu32 ",\"delta_min_ns\":%" PRIu64 ","
             "\"delta_max_ns\":%" PRIu64 ",\"backwards\":%" PRIu32 ","
             "\"errors\":%" PRIu32 ",\"res_ns\":%" PRIu64 ","
             "\"freq_hz\":%" PRIu64 ",\"elapsed_ns\":%" PRIu64 "}",
             o->count, dmin == UINT64_MAX ? 0 : dmin, dmax,
             backwards, errors,
             (uint64_t)res.tv_sec * RB_NS_PER_SEC + (uint64_t)res.tv_nsec,
             freq, elapsed);
  (void)pos;
  puts(g_json);
  fflush(stdout);

  return (backwards == 0 && errors == 0) ? 0 : -1;
}

static int mode_periodic(const struct opts_s *o)
{
  struct metrics_s m;
  uint64_t release;
  uint64_t total = (uint64_t)o->warmup + o->count;
  uint64_t i;
  size_t pos;
  int ret;

  metrics_init(&m);

  if (rt_setup(o) < 0)
    {
      return -1;
    }

  release = now_ns() + 10 * o->interval_ns;

  for (i = 0; i < total; i++)
    {
      ret = sleep_until(release);
      if (ret != 0)
        {
          return emit_error(o, "sleep", ret);
        }

      uint64_t wake = now_ns();
      uint64_t lat = wake > release ? wake - release : 0;

      if (i >= o->warmup)
        {
          uint32_t cycle = (uint32_t)(i - o->warmup);

          metrics_add(&m, cycle, wake, lat, o->interval_ns, o->deadline_ns);
          release = advance(&m, cycle, wake, release, o->interval_ns);
        }
      else
        {
          release += o->interval_ns;
          if (release < wake)
            {
              release += ((wake - release) / o->interval_ns + 1)
                         * o->interval_ns;
            }
        }
    }

  pos = json_prefix(g_json, o);
  pos = metrics_json(g_json, pos, &m);
  pos = jcat(g_json, pos, "}");
  (void)pos;
  puts(g_json);
  fflush(stdout);

  return m.count == o->count ? 0 : -1;
}

static uint32_t xorshift(uint32_t *s)
{
  *s ^= *s << 13;
  *s ^= *s >> 17;
  *s ^= *s << 5;
  return *s;
}

static int mode_load(const struct opts_s *o)
{
  uint8_t *buf;
  uint64_t bmin = UINT64_MAX;
  uint64_t bmax = 0;
  uint32_t batches = 0;
  uint32_t state = 0x12345678;
  uint32_t seconds = o->seconds > 0 ? o->seconds : 15;
  size_t i;
  size_t pos;

  buf = malloc(RB_LOADBUF);
  if (buf == NULL)
    {
      return emit_error(o, "malloc", errno);
    }

  memset(buf, 1, RB_LOADBUF);

  if (rt_setup(o) < 0)
    {
      free(buf);
      return -1;
    }

  printf("RTBENCH_READY %s load\n", o->run_id);
  fflush(stdout);

  uint64_t start = now_ns();
  uint64_t end = start + (uint64_t)seconds * RB_NS_PER_SEC;
  uint64_t t0 = start;

  while (now_ns() < end)
    {
      for (i = 0; i < RB_LOADBUF; i += 64)
        {
          state = xorshift(&state);
          buf[i] = (uint8_t)state;
          state += buf[(i * 7) & (RB_LOADBUF - 1)];
        }

      uint64_t t1 = now_ns();
      uint64_t d = t1 - t0;

      t0 = t1;

      if (d < bmin)
        {
          bmin = d;
        }

      if (d > bmax)
        {
          bmax = d;
        }

      batches++;
    }

  uint64_t duration = now_ns() - start;

  pos = json_prefix(g_json, o);
  pos = jcat(g_json, pos,
             ",\"batches\":%" PRIu32 ",\"batch_min_ns\":%" PRIu64 ","
             "\"batch_max_ns\":%" PRIu64 ",\"duration_ns\":%" PRIu64 ","
             "\"checksum\":%" PRIu32 "}",
             batches, bmin == UINT64_MAX ? 0 : bmin, bmax, duration, state);
  (void)pos;
  puts(g_json);
  fflush(stdout);
  free(buf);

  return batches > 0 ? 0 : -1;
}

static int udp_wait_reply(int fd, uint64_t deadline_abs, uint32_t want_seq,
                          uint32_t bytes, uint32_t *seq_errors,
                          uint64_t *c_out)
{
  uint8_t rx[RB_PKT_MAX];

  for (; ; )
    {
      uint64_t now = now_ns();

      if (now >= deadline_abs)
        {
          return 1;                            /* timeout */
        }

      struct pollfd pfd;

      pfd.fd = fd;
      pfd.events = POLLIN;

      int ms = (int)((deadline_abs - now + 999999) / 1000000);
      int ret = poll(&pfd, 1, ms);

      if (ret < 0)
        {
          if (errno == EINTR)
            {
              continue;
            }

          return -1;
        }

      if (ret == 0)
        {
          return 1;
        }

      ssize_t n = recv(fd, rx, sizeof(rx), 0);

      if (n < 0)
        {
          if (errno == EINTR || errno == EAGAIN)
            {
              continue;
            }

          return -1;
        }

      if ((uint32_t)n != bytes)
        {
          (*seq_errors)++;
          continue;
        }

      uint32_t seq;

      memcpy(&seq, rx, 4);
      seq = ntohl(seq);
      if (seq != want_seq)
        {
          if (seq < want_seq)
            {
              continue;               /* stale late reply, not an error */
            }

          (*seq_errors)++;
          continue;
        }

      *c_out = now_ns();
      return 0;
    }
}

static int mode_udp(const struct opts_s *o)
{
  struct metrics_s m;
  struct sockaddr_in peer;
  uint8_t tx[RB_PKT_MAX];
  uint64_t wake_max = 0;
  uint64_t rt_min = UINT64_MAX;
  uint64_t rt_max = 0;
  uint32_t timeouts = 0;
  uint32_t seq_errors = 0;
  uint32_t sent = 0;
  uint32_t received = 0;
  size_t pos;
  int fd;

  if (o->host == NULL)
    {
      return emit_error(o, "no_host", EINVAL);
    }

  metrics_init(&m);
  memset(&peer, 0, sizeof(peer));
  peer.sin_family = AF_INET;
  peer.sin_port = htons((uint16_t)o->port);
  if (inet_pton(AF_INET, o->host, &peer.sin_addr) != 1)
    {
      return emit_error(o, "bad_host", EINVAL);
    }

  fd = socket(AF_INET, SOCK_DGRAM, 0);
  if (fd < 0)
    {
      return emit_error(o, "socket", errno);
    }

  if (connect(fd, (struct sockaddr *)&peer, sizeof(peer)) != 0)
    {
      close(fd);
      return emit_error(o, "connect", errno);
    }

  memset(tx, 0x55, sizeof(tx));

  if (rt_setup(o) < 0)
    {
      close(fd);
      return -1;
    }

  uint64_t release = now_ns() + 10 * o->interval_ns;
  uint64_t total = (uint64_t)o->warmup + o->count;
  uint64_t i;

  for (i = 0; i < total; i++)
    {
      int ret = sleep_until(release);

      if (ret != 0)
        {
          close(fd);
          return emit_error(o, "sleep", ret);
        }

      uint64_t wake = now_ns();
      bool measured = i >= o->warmup;
      uint32_t cycle = measured ? (uint32_t)(i - o->warmup) : 0;

      uint32_t seq = htonl((uint32_t)i);

      memcpy(tx, &seq, 4);

      ssize_t n;

      do
        {
          n = send(fd, tx, o->bytes, 0);
        }
      while (n < 0 && errno == EINTR);

      uint64_t c = 0;

      if (n != (ssize_t)o->bytes)
        {
          ret = -1;
        }
      else
        {
          if (measured)
            {
              sent++;
            }

          ret = udp_wait_reply(fd, wake + o->timeout_ns, (uint32_t)i,
                               o->bytes, &seq_errors, &c);
        }

      if (measured)
        {
          if (ret == 0)
            {
              received++;

              uint64_t wl = wake > release ? wake - release : 0;
              uint64_t rt = c - wake;
              uint64_t comp = c - release;

              if (wl > wake_max)
                {
                  wake_max = wl;
                }

              if (rt < rt_min)
                {
                  rt_min = rt;
                }

              if (rt > rt_max)
                {
                  rt_max = rt;
                }

              metrics_add(&m, cycle, c, comp, o->interval_ns,
                          o->deadline_ns);
              release = advance(&m, cycle, c, release, o->interval_ns);
            }
          else
            {
              if (ret == 1)
                {
                  timeouts++;
                }

              m.misses++;
              m.burst++;
              if (m.burst > m.burst_max)
                {
                  m.burst_max = m.burst;
                }

              m.contiguous = false;
              vio_add(&m, cycle, now_ns(), ret == 1 ? "timeout" : "err", 0);
              release = advance(&m, cycle, now_ns(), release,
                                o->interval_ns);
            }
        }
      else
        {
          uint64_t nnow = now_ns();

          release += o->interval_ns;
          if (release < nnow)
            {
              release += ((nnow - release) / o->interval_ns + 1)
                         * o->interval_ns;
            }
        }
    }

  close(fd);

  pos = json_prefix(g_json, o);
  pos = metrics_json(g_json, pos, &m);
  pos = jcat(g_json, pos,
             ",\"wake_max_ns\":%" PRIu64 ",\"rt_min_ns\":%" PRIu64 ","
             "\"rt_max_ns\":%" PRIu64 ",\"timeouts\":%" PRIu32 ","
             "\"seq_errors\":%" PRIu32 ",\"sent\":%" PRIu32 ","
             "\"received\":%" PRIu32 "}",
             wake_max, rt_min == UINT64_MAX ? 0 : rt_min, rt_max,
             timeouts, seq_errors, sent, received);
  (void)pos;
  puts(g_json);
  fflush(stdout);

  return (timeouts == 0 && seq_errors == 0 &&
          received == o->count) ? 0 : -1;
}

static int mode_echo(const struct opts_s *o)
{
#ifndef __linux__
  return emit_error(o, "echo_linux_only", ENOTSUP);
#else
  struct sockaddr_in addr;
  uint64_t proc_max = 0;
  uint32_t received = 0;
  uint32_t echoed = 0;
  size_t pos;
  int fd;

  fd = socket(AF_INET, SOCK_DGRAM, 0);
  if (fd < 0)
    {
      return emit_error(o, "socket", errno);
    }

  memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_ANY);
  addr.sin_port = htons((uint16_t)o->port);

  if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0)
    {
      close(fd);
      return emit_error(o, "bind", errno);
    }

  if (rt_setup(o) < 0)
    {
      close(fd);
      return -1;
    }

  printf("RTBENCH_READY %s echo\n", o->run_id);
  fflush(stdout);

  while (echoed < o->count)
    {
      uint8_t data[RB_PKT_MAX];
      struct sockaddr_in from;
      socklen_t fromlen = sizeof(from);
      struct pollfd pfd;

      pfd.fd = fd;
      pfd.events = POLLIN;

      int ret = poll(&pfd, 1, (int)(o->timeout_ns / 1000000));

      if (ret < 0 && errno == EINTR)
        {
          continue;
        }

      if (ret <= 0)
        {
          break;                        /* peer gone */
        }

      ssize_t n = recvfrom(fd, data, sizeof(data), 0,
                           (struct sockaddr *)&from, &fromlen);

      if (n <= 0)
        {
          continue;
        }

      uint64_t t_rx = now_ns();

      received++;

      ssize_t sn;

      do
        {
          sn = sendto(fd, data, (size_t)n, 0, (struct sockaddr *)&from,
                      fromlen);
        }
      while (sn < 0 && errno == EINTR);

      if (sn != n)
        {
          continue;
        }

      uint64_t t_tx = now_ns();

      echoed++;

      uint64_t proc = t_tx - t_rx;

      if (proc > proc_max)
        {
          proc_max = proc;
        }
    }

  close(fd);

  pos = json_prefix(g_json, o);
  pos = jcat(g_json, pos,
             ",\"received\":%" PRIu32 ",\"echoed\":%" PRIu32 ","
             "\"proc_max_ns\":%" PRIu64 "}",
             received, echoed, proc_max);
  (void)pos;
  puts(g_json);
  fflush(stdout);

  return echoed == o->count ? 0 : -1;
#endif /* __linux__ */
}

static bool runid_ok(const char *s)
{
  size_t i;
  size_t n = strlen(s);

  if (n == 0 || n > RB_RUNID_MAX)
    {
      return false;
    }

  for (i = 0; i < n; i++)
    {
      if (!isalnum((unsigned char)s[i]) && s[i] != '-' && s[i] != '_')
        {
          return false;
        }
    }

  return true;
}

static int parse_uint(const char *s, uint64_t *out)
{
  char *end;
  unsigned long long v;

  if (s == NULL || *s == '\0' || *s == '-')
    {
      return -1;
    }

  errno = 0;
  v = strtoull(s, &end, 10);
  if (errno != 0 || *end != '\0')
    {
      return -1;
    }

  *out = (uint64_t)v;
  return 0;
}

static void usage(void)
{
  fprintf(stderr,
          "usage: rtbench <periodic|load|udp|echo|clock> -r RUN_ID\n"
          "  [-c CPU] [-p FIFO_PRIO] [-i INTERVAL_US] [-d DEADLINE_US]\n"
          "  [-n COUNT] [-w WARMUP] [-T SECONDS] [-H HOST] [-P PORT]\n"
          "  [-t TIMEOUT_MS] [-b BYTES]\n");
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

#ifndef RTBENCH_NO_MAIN
int main(int argc, char *argv[])
{
  struct opts_s o;
  uint64_t v;
  int c;
  int ret;

  memset(&o, 0, sizeof(o));
  o.cpu = -1;
  o.interval_ns = 1000 * 1000ull;
  o.deadline_ns = 1000 * 1000ull;
  o.count = 1000;
  o.seconds = 0;
  o.port = 8888;
  o.timeout_ns = 1000ull * 1000 * 1000;
  o.bytes = 64;

  if (argc < 2)
    {
      usage();
      return 1;
    }

  o.mode = argv[1];

  /* Parse options after the mode word.  Shift argv by one and reset optind
   * to 1 so the mode is treated as the program name: NuttX getopt resets
   * optind to 1 on a fresh call and ignores an optind of 2, unlike glibc.
   */

  optind = 1;

  while ((c = getopt(argc - 1, argv + 1,
                     "r:c:p:i:d:n:w:T:H:P:t:b:")) != -1)
    {
      switch (c)
        {
          case 'r':
            if (!runid_ok(optarg))
              {
                usage();
                return 1;
              }

            strncpy(o.run_id, optarg, RB_RUNID_MAX);
            break;

          case 'c':
            if (parse_uint(optarg, &v) < 0 || v > 1023)
              {
                usage();
                return 1;
              }

            o.cpu = (int)v;
            break;

          case 'p':
            if (parse_uint(optarg, &v) < 0 || v > 255)
              {
                usage();
                return 1;
              }

            o.prio = (int)v;
            break;

          case 'i':
            if (parse_uint(optarg, &v) < 0 || v == 0)
              {
                usage();
                return 1;
              }

            o.interval_ns = v * 1000;
            break;

          case 'd':
            if (parse_uint(optarg, &v) < 0)
              {
                usage();
                return 1;
              }

            o.deadline_ns = v * 1000;
            break;

          case 'n':
            if (parse_uint(optarg, &v) < 0 || v == 0 || v > UINT32_MAX)
              {
                usage();
                return 1;
              }

            o.count = (uint32_t)v;
            break;

          case 'w':
            if (parse_uint(optarg, &v) < 0 || v > UINT32_MAX)
              {
                usage();
                return 1;
              }

            o.warmup = (uint32_t)v;
            break;

          case 'T':
            if (parse_uint(optarg, &v) < 0 || v > 172800)
              {
                usage();
                return 1;
              }

            o.seconds = (uint32_t)v;
            break;

          case 'H':
            o.host = optarg;
            break;

          case 'P':
            if (parse_uint(optarg, &v) < 0 || v == 0 || v > 65535)
              {
                usage();
                return 1;
              }

            o.port = (int)v;
            break;

          case 't':
            if (parse_uint(optarg, &v) < 0 || v == 0)
              {
                usage();
                return 1;
              }

            o.timeout_ns = v * 1000 * 1000;
            break;

          case 'b':
            if (parse_uint(optarg, &v) < 0 || v < 8 || v > RB_PKT_MAX)
              {
                usage();
                return 1;
              }

            o.bytes = (uint32_t)v;
            break;

          default:
            usage();
            return 1;
        }
    }

  if (o.run_id[0] == '\0')
    {
      usage();
      return 1;
    }

  printf("RTBENCH_BEGIN %s\n", o.run_id);
  fflush(stdout);

  if (strcmp(o.mode, "clock") == 0)
    {
      ret = mode_clock(&o);
    }
  else if (strcmp(o.mode, "periodic") == 0)
    {
      ret = mode_periodic(&o);
    }
  else if (strcmp(o.mode, "load") == 0)
    {
      ret = mode_load(&o);
    }
  else if (strcmp(o.mode, "udp") == 0)
    {
      ret = mode_udp(&o);
    }
  else if (strcmp(o.mode, "echo") == 0)
    {
      ret = mode_echo(&o);
    }
  else
    {
      ret = emit_error(&o, "unknown_mode", EINVAL);
    }

  printf("RTBENCH_END %s %s\n", o.run_id, ret == 0 ? "PASS" : "FAIL");
  fflush(stdout);
  return ret == 0 ? 0 : 1;
}
#endif /* RTBENCH_NO_MAIN */
