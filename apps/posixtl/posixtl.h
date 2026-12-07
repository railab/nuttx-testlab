/****************************************************************************
 * apps/posixtl/posixtl.h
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

#ifndef __APPS_POSIXTL_POSIXTL_H
#define __APPS_POSIXTL_POSIXTL_H

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>
#include <nuttx/compiler.h>

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define POSIXTL_NS_MS      1000000LL
#define POSIXTL_NS_S       1000000000LL

/* The spawn cases need posix_spawn() and a file system for their files */

#if defined(CONFIG_LIBC_EXECFUNCS) && defined(CONFIG_FS_TMPFS) && \
    defined(CONFIG_SCHED_WAITPID)
#  define POSIXTL_HAVE_SPAWN 1
#endif

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

/* Helpers (posixtl_main.c) */

bool posixtl_fail(FAR const char *fmt, ...) printf_like(1, 2);
int64_t posixtl_ts2ns(FAR const struct timespec *ts);
void posixtl_ns2ts(int64_t ns, FAR struct timespec *ts);
void posixtl_sleep_ms(int ms);
int64_t posixtl_now(clockid_t clockid);

/* CLOCK_REALTIME steps and timed waits (posixtl_clock.c) */

bool posixtl_rt_fwd_sem(void);
bool posixtl_rt_fwd_cond(void);
bool posixtl_rt_fwd_mq(void);
bool posixtl_rt_fwd_mutex(void);
bool posixtl_rt_back_sem(void);
bool posixtl_rt_back_cond(void);
bool posixtl_rt_back_mq(void);
bool posixtl_rt_back_mutex(void);
bool posixtl_mono_sem(void);
bool posixtl_mono_cond(void);

/* posix_spawn() file actions and attributes (posixtl_spawn.c) */

#ifdef POSIXTL_HAVE_SPAWN
bool posixtl_spawn_open(void);
bool posixtl_spawn_dup2(void);
bool posixtl_spawn_close(void);
bool posixtl_spawn_sigmask(void);
bool posixtl_spawn_sigdef(void);
bool posixtl_spawn_sigcaught(void);
bool posixtl_spawn_sigign(void);
bool posixtl_spawn_sched(void);
bool posixtl_spawn_open_fail(void);
int posixtl_child(int argc, FAR char *argv[]);
#endif

#endif /* __APPS_POSIXTL_POSIXTL_H */
