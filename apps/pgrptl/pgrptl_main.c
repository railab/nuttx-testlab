/****************************************************************************
 * apps/pgrptl/pgrptl_main.c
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

/* Process groups and sessions (POSIX.1-2024).  The children ("puppets")
 * are this program again, started with posix_spawnp(): each reads commands
 * from a pipe and answers on another one.  The texts that the cases check
 * are quoted in ntfc/tests/pgrp/test_pgrp.py.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <sys/ioctl.h>
#include <sys/types.h>
#include <sys/wait.h>

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* The command and the answer pipe of a puppet, and those that it passes to
 * a puppet of its own.
 */

#define CMD_FD       20
#define ANS_FD       21
#define CMD2_FD      22
#define ANS2_FD      23

/* No process and no process group has this ID */

#define NO_PID       0x7ffffff0

#define TIMEOUT_MS   5000
#define POLL_MS      20

/* The time for a signal to arrive (or to show that it does not) */

#define SETTLE_MS    500

#define NPIDS        16

#define CHECK(c) \
  do \
    { \
      if (!(c)) \
        { \
          fail(__LINE__, #c); \
          return; \
        } \
    } \
  while (0)

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct cmd_s
{
  char op;
  int  arg;
};

struct ans_s
{
  int ret;
  int err;
  int v[4];
};

struct child_s
{
  pid_t pid;
  int   wfd;
  int   rfd;
};

/* The signals that one process got */

struct signals_s
{
  pid_t pid;
  volatile sig_atomic_t usr1;
  volatile sig_atomic_t intr;
  volatile sig_atomic_t winch;
};

struct case_s
{
  FAR const char *name;
  CODE void (*func)(void);
  bool leader;                 /* Runs in a new session with a terminal */
};

/****************************************************************************
 * Private Function Prototypes
 ****************************************************************************/

static void zombie_kill(void);
static void zombie_getpgid(void);
static void zombie_join(void);
static void zombie_spawn_join(void);
static void zombie_setsid(void);
static void leader_gone(void);
static void wait_moved(void);
static void thread_signal(void);
static void thread_setpgid(void);
static void thread_spawn(void);
static void thread_fork(void);
static void exec_pgrp(void);
static void exec_session(void);
static void spawn_nochild(void);
static void orphan_ttin(void);
static void orphan_exit(void);
static void term_intr(void);
static void term_susp(void);
static void term_winch(void);
static void term_getsid(void);
static void term_eperm_nogroup(void);
static void term_eperm_session(void);

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* In a flat build all pgrptl processes share these variables, and they
 * keep their values until the next boot: main() sets them again.
 */

static struct signals_s g_signals[NPIDS];
static int g_nsignals;

static char g_self[32];             /* The name of this program */
static FAR const char *g_case;
static bool g_done;                 /* The verdict is printed */

static pid_t g_pids[NPIDS];
static int g_npids;

/* The terminal of the session leader cases */

static int g_master = -1;
static int g_slave = -1;

static const struct case_s g_cases[] =
{
  { "zombie_kill", zombie_kill, false },
  { "zombie_getpgid", zombie_getpgid, false },
  { "zombie_join", zombie_join, false },
  { "zombie_spawn_join", zombie_spawn_join, false },
  { "zombie_setsid", zombie_setsid, false },
  { "leader_gone", leader_gone, false },
  { "wait_moved", wait_moved, false },
  { "thread_signal", thread_signal, false },
  { "thread_setpgid", thread_setpgid, false },
  { "thread_spawn", thread_spawn, false },
  { "thread_fork", thread_fork, false },
  { "exec_pgrp", exec_pgrp, false },
  { "exec_session", exec_session, false },
  { "spawn_nochild", spawn_nochild, false },
  { "orphan_ttin", orphan_ttin, false },
  { "orphan_exit", orphan_exit, false },
  { "term_intr", term_intr, true },
  { "term_susp", term_susp, true },
  { "term_winch", term_winch, true },
  { "term_getsid", term_getsid, true },
  { "term_eperm_nogroup", term_eperm_nogroup, true },
  { "term_eperm_session", term_eperm_session, true },
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void fail(int line, FAR const char *expr)
{
  if (!g_done)
    {
      printf("pgrptl: FAIL %s line %d errno %d: %s\n", g_case, line, errno,
             expr);
      g_done = true;
    }
}

#if !defined(CONFIG_ARCH_HAVE_FORK) || !defined(CONFIG_SERIAL_WINSIZE)
static void skip(FAR const char *why)
{
  printf("pgrptl: SKIP %s %s\n", g_case, why);
  g_done = true;
}
#endif

static void msleep(int ms)
{
  usleep(ms * 1000);
}

/* The counters of this process */

static FAR struct signals_s *my_signals(void)
{
  int i;

  for (i = 0; i < NPIDS; i++)
    {
      if (g_signals[i].pid == getpid())
        {
          return &g_signals[i];
        }
    }

  return NULL;
}

static void count_signal(int signo)
{
  FAR struct signals_s *s = my_signals();

  if (s == NULL)
    {
      return;
    }

  if (signo == SIGUSR1)
    {
      s->usr1++;
    }
  else if (signo == SIGINT)
    {
      s->intr++;
    }
  else
    {
      s->winch++;
    }
}

static void count_signals(void)
{
  FAR struct signals_s *s;
  struct sigaction act;

  /* The parent waits for the first answer: no two puppets are here at the
   * same time.
   */

  s = &g_signals[g_nsignals++ % NPIDS];
  memset(s, 0, sizeof(*s));
  s->pid = getpid();

  memset(&act, 0, sizeof(act));
  act.sa_handler = count_signal;
  sigemptyset(&act.sa_mask);
  sigaction(SIGUSR1, &act, NULL);
  sigaction(SIGINT, &act, NULL);
  sigaction(SIGWINCH, &act, NULL);
}

static bool read_all(int fd, FAR void *buf, size_t len)
{
  ssize_t n;

  do
    {
      n = read(fd, buf, len);
    }
  while (n < 0 && errno == EINTR);

  return n == (ssize_t)len;
}

/* Read an answer of a child, or give up after TIMEOUT_MS */

static bool answer(FAR struct child_s *c, FAR struct ans_s *a)
{
  struct pollfd pfd;
  int i;

  pfd.fd     = c->rfd;
  pfd.events = POLLIN;
  for (i = 0; i < TIMEOUT_MS / POLL_MS; i++)
    {
      if (poll(&pfd, 1, POLL_MS) > 0)
        {
          return read_all(c->rfd, a, sizeof(*a));
        }
    }

  return false;
}

static bool command(FAR struct child_s *c, char op, int arg,
                    FAR struct ans_s *a)
{
  struct cmd_s cmd;

  memset(&cmd, 0, sizeof(cmd));
  cmd.op  = op;
  cmd.arg = arg;
  if (write(c->wfd, &cmd, sizeof(cmd)) != sizeof(cmd))
    {
      return false;
    }

  return a == NULL || answer(c, a);
}

/* posix_spawnp() this program with the arguments arg1 and arg2.  in and
 * out become CMD_FD and ANS_FD.  extra (may be NULL) holds two descriptors
 * that become CMD2_FD and ANS2_FD.
 */

static int spawn_self(FAR pid_t *pid, FAR const char *arg1,
                      FAR const char *arg2, short flags, pid_t pgroup,
                      int in, int out, FAR const int *extra)
{
  posix_spawn_file_actions_t actions;
  posix_spawnattr_t attr;
  FAR char *argv[4];
  int ret;

  argv[0] = g_self;
  argv[1] = (FAR char *)arg1;
  argv[2] = (FAR char *)arg2;
  argv[3] = NULL;

  posix_spawn_file_actions_init(&actions);
  posix_spawnattr_init(&attr);
  if (in >= 0)
    {
      posix_spawn_file_actions_adddup2(&actions, in, CMD_FD);
      posix_spawn_file_actions_adddup2(&actions, out, ANS_FD);
    }

  if (extra != NULL)
    {
      posix_spawn_file_actions_adddup2(&actions, extra[0], CMD2_FD);
      posix_spawn_file_actions_adddup2(&actions, extra[1], ANS2_FD);
    }

  ret = posix_spawnattr_setflags(&attr, flags);
  if (ret == 0 && (flags & POSIX_SPAWN_SETPGROUP) != 0)
    {
      ret = posix_spawnattr_setpgroup(&attr, pgroup);
    }

  if (ret == 0)
    {
      ret = posix_spawnp(pid, g_self, &actions, &attr, argv, NULL);
    }

  posix_spawnattr_destroy(&attr);
  posix_spawn_file_actions_destroy(&actions);
  return ret;
}

/* Start a puppet and wait until it answers.  Return 0 or an error number */

static int start_extra(FAR struct child_s *c, short flags, pid_t pgroup,
                       FAR const int *extra)
{
  struct ans_s a;
  int in[2];
  int out[2];
  int ret;

  memset(c, 0, sizeof(*c));
  if (pipe2(in, O_CLOEXEC) < 0 || pipe2(out, O_CLOEXEC) < 0)
    {
      return errno;
    }

  ret = spawn_self(&c->pid, "child", "-", flags, pgroup, in[0], out[1],
                   extra);
  close(in[0]);
  close(out[1]);
  c->wfd = in[1];
  c->rfd = out[0];
  if (ret != 0)
    {
      close(in[1]);
      close(out[0]);
      c->pid = 0;
      return ret;
    }

  if (g_npids < NPIDS)
    {
      g_pids[g_npids++] = c->pid;
    }

  return answer(c, &a) ? 0 : EIO;
}

static int start(FAR struct child_s *c, short flags, pid_t pgroup)
{
  return start_extra(c, flags, pgroup, NULL);
}

/* waitpid() that gives up after TIMEOUT_MS (returns 0) */

static pid_t wait_child(pid_t pid, FAR int *status, int options)
{
  pid_t ret = 0;
  int i;

  for (i = 0; i < TIMEOUT_MS / POLL_MS; i++)
    {
      ret = waitpid(pid, status, options | WNOHANG);
      if (ret != 0)
        {
          break;
        }

      msleep(POLL_MS);
    }

  return ret;
}

/* End the puppet c and leave it as a zombie */

static bool make_zombie(FAR struct child_s *c)
{
  siginfo_t info;
  int i;

  if (!command(c, 'E', 0, NULL))
    {
      return false;
    }

  for (i = 0; i < TIMEOUT_MS / POLL_MS; i++)
    {
      memset(&info, 0, sizeof(info));
      if (waitid(P_PID, c->pid, &info, WEXITED | WNOWAIT | WNOHANG) < 0)
        {
          return false;
        }

      if (info.si_pid == c->pid)
        {
          /* Give the exit time to finish */

          msleep(100);
          return true;
        }

      msleep(POLL_MS);
    }

  return false;
}

/****************************************************************************
 * Puppet
 ****************************************************************************/

static void puppet_ids(FAR struct ans_s *a)
{
  a->v[0] = getpid();
  a->v[1] = getpgrp();
  a->v[2] = getsid(0);
  a->v[3] = getppid();
}

/* A thread of the command 'T': each thread sees the IDs of the process */

static FAR void *ids_thread(FAR void *arg)
{
  FAR volatile int *bad = arg;
  pid_t pgrp = getpgrp();
  pid_t sid = getsid(0);

  for (; ; )
    {
      if (getpgrp() != pgrp || getsid(0) != sid)
        {
          (*bad)++;
        }

      msleep(POLL_MS);
    }

  return NULL;
}

static FAR void *setpgid_thread(FAR void *arg)
{
  FAR struct ans_s *a = arg;

  a->ret = setpgid(0, 0);
  a->err = errno;
  return NULL;
}

static int puppet_main(void)
{
  static volatile int bad;
  struct child_s grand;
  struct cmd_s cmd;
  struct ans_s a;
  FAR char *argv[4];
  pthread_t thread;
  int extra[2];
  int i;

  count_signals();
  memset(&a, 0, sizeof(a));
  puppet_ids(&a);
  write(ANS_FD, &a, sizeof(a));

  while (read_all(CMD_FD, &cmd, sizeof(cmd)))
    {
      memset(&a, 0, sizeof(a));
      errno = 0;
      switch (cmd.op)
        {
          case 'I':  /* IDs */
            puppet_ids(&a);
            break;

          case 'G':  /* setpgid(0, arg) */
            a.ret = setpgid(0, cmd.arg);
            a.err = errno;
            break;

          case 'S':  /* setsid() */
            a.ret = setsid();
            a.err = errno;
            break;

          case 'C':  /* Count the signals */
            msleep(cmd.arg);
            a.v[0] = my_signals()->usr1;
            a.v[1] = my_signals()->intr;
            a.v[2] = my_signals()->winch;
            break;

          case 'E':  /* End */
            _exit(cmd.arg);

          case 'X':  /* exec() this program again */
            argv[0] = g_self;
            argv[1] = "child";
            argv[2] = "-";
            argv[3] = NULL;
            execvp(g_self, argv);
            a.ret = -1;
            a.err = errno;
            break;

          case 'T':  /* Start three threads */
            for (i = 0; i < 3; i++)
              {
                a.err = pthread_create(&thread, NULL, ids_thread,
                                       (FAR void *)&bad);
                if (a.err != 0)
                  {
                    a.ret = -1;
                    break;
                  }
              }

            break;

          case 'B':  /* The threads that saw other IDs */
            a.ret = bad;
            break;

          case 'H':  /* setpgid(0, 0) in a second thread */
            if (pthread_create(&thread, NULL, setpgid_thread, &a) != 0)
              {
                a.ret = -1;
                break;
              }

            pthread_join(thread, NULL);
            a.v[0] = getpid();
            a.v[1] = getpgrp();
            break;

          case 'O':  /* A puppet of the puppet, in a new process group */
            extra[0] = CMD2_FD;
            extra[1] = ANS2_FD;
            a.err = spawn_self(&grand.pid, "child", "-",
                               POSIX_SPAWN_SETPGROUP, 0, extra[0], extra[1],
                               NULL);
            a.ret = a.err == 0 ? grand.pid : -1;
            close(CMD2_FD);
            close(ANS2_FD);
            break;

          case 'Z':  /* A zombie child in the process group of the puppet */
            a.err = start(&grand, 0, 0);
            a.ret = a.err == 0 && make_zombie(&grand) ? grand.pid : -1;
            break;

          default:
            break;
        }

      write(ANS_FD, &a, sizeof(a));
    }

  return 0;
}

/****************************************************************************
 * Cases
 ****************************************************************************/

/* The process group of which only a zombie is left exists */

static void zombie_kill(void)
{
  struct child_s z;
  pid_t g;
  int status;

  CHECK(start(&z, POSIX_SPAWN_SETPGROUP, 0) == 0);
  g = z.pid;
  CHECK(make_zombie(&z));
  CHECK(kill(g, 0) == 0);
  CHECK(kill(-g, 0) == 0);
  CHECK(killpg(g, 0) == 0);
  CHECK(kill(-g, SIGTERM) == 0);
  CHECK(wait_child(-g, &status, 0) == g);
  CHECK(kill(-g, 0) < 0 && errno == ESRCH);
}

static void zombie_getpgid(void)
{
  struct child_s z;

  CHECK(start(&z, POSIX_SPAWN_SETPGROUP, 0) == 0);
  CHECK(make_zombie(&z));
  CHECK(getpgid(z.pid) == z.pid);
  CHECK(getsid(z.pid) == getsid(0));
}

static void zombie_join(void)
{
  struct child_s z;
  struct child_s c;
  struct ans_s a;

  CHECK(start(&z, POSIX_SPAWN_SETPGROUP, 0) == 0);
  CHECK(start(&c, 0, 0) == 0);
  CHECK(make_zombie(&z));
  CHECK(command(&c, 'G', z.pid, &a));
  errno = a.err;
  CHECK(a.ret == 0);
  CHECK(getpgid(c.pid) == z.pid);
}

static void zombie_spawn_join(void)
{
  struct child_s z;
  struct child_s c;

  CHECK(start(&z, POSIX_SPAWN_SETPGROUP, 0) == 0);
  CHECK(make_zombie(&z));
  errno = start(&c, POSIX_SPAWN_SETPGROUP, z.pid);
  CHECK(errno == 0);
  CHECK(getpgid(c.pid) == z.pid);
}

static void zombie_setsid(void)
{
  struct child_s p;
  struct ans_s a;

  CHECK(start(&p, POSIX_SPAWN_SETPGROUP, 0) == 0);
  CHECK(command(&p, 'Z', 0, &a) && a.ret > 0);

  /* p leaves the group: only the zombie is in the group p.pid */

  CHECK(command(&p, 'G', getpgrp(), &a) && a.ret == 0);
  CHECK(command(&p, 'S', 0, &a));
  errno = a.err;
  CHECK(a.ret == -1 && a.err == EPERM);
}

/* A process group lives as long as one process is in it, also without its
 * leader
 */

static void leader_gone(void)
{
  struct child_s a;
  struct child_s b;
  struct child_s c;
  pid_t g;
  pid_t first;
  pid_t second;
  int status;

  CHECK(start(&a, POSIX_SPAWN_SETPGROUP, 0) == 0);
  g = a.pid;
  CHECK(start(&b, POSIX_SPAWN_SETPGROUP, g) == 0);
  CHECK(command(&a, 'E', 0, NULL));
  CHECK(wait_child(a.pid, &status, 0) == a.pid);
  CHECK(getpgid(b.pid) == g);
  CHECK(kill(-g, 0) == 0);
  CHECK(start(&c, POSIX_SPAWN_SETPGROUP, g) == 0);
  CHECK(getpgid(c.pid) == g);
  CHECK(killpg(g, SIGKILL) == 0);
  first = wait_child(-g, &status, 0);
  second = wait_child(-g, &status, 0);
  CHECK((first == b.pid && second == c.pid) ||
        (first == c.pid && second == b.pid));
  CHECK(waitpid(-g, &status, WNOHANG) < 0 && errno == ECHILD);
  CHECK(kill(-g, 0) < 0 && errno == ESRCH);
}

/* waitpid() takes the process group that a child has now */

static void wait_moved(void)
{
  struct child_s a;
  struct child_s b;
  struct ans_s ans;
  int status;

  CHECK(start(&a, 0, 0) == 0);
  CHECK(start(&b, 0, 0) == 0);
  CHECK(command(&a, 'G', 0, &ans) && ans.ret == 0);
  CHECK(command(&b, 'S', 0, &ans) && ans.ret == b.pid);
  CHECK(waitpid(0, &status, WNOHANG) < 0 && errno == ECHILD);
  CHECK(waitpid(-a.pid, &status, WNOHANG) == 0);
  CHECK(waitpid(-b.pid, &status, WNOHANG) == 0);
  CHECK(command(&b, 'E', 7, NULL));
  CHECK(wait_child(-b.pid, &status, 0) == b.pid);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 7);
  CHECK(command(&a, 'E', 8, NULL));
  CHECK(wait_child(-a.pid, &status, 0) == a.pid);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 8);
}

/* A process group signal is one signal for a process, not one per thread */

static void thread_signal(void)
{
  struct child_s c;
  struct ans_s a;

  CHECK(start(&c, POSIX_SPAWN_SETPGROUP, 0) == 0);
  CHECK(command(&c, 'T', 0, &a) && a.ret == 0);
  CHECK(killpg(c.pid, SIGUSR1) == 0);
  CHECK(command(&c, 'C', SETTLE_MS, &a));
  CHECK(a.v[0] == 1);
  CHECK(kill(-c.pid, SIGUSR1) == 0);
  CHECK(command(&c, 'C', SETTLE_MS, &a));
  CHECK(a.v[0] == 2);
  CHECK(command(&c, 'B', 0, &a) && a.ret == 0);
}

/* setpgid() in a second thread moves the process */

static void thread_setpgid(void)
{
  struct child_s c;
  struct ans_s a;

  CHECK(start(&c, 0, 0) == 0);
  CHECK(command(&c, 'H', 0, &a));
  errno = a.err;
  CHECK(a.ret == 0);
  CHECK(a.v[1] == a.v[0]);
  CHECK(getpgid(c.pid) == c.pid);
  CHECK(kill(-c.pid, 0) == 0);
}

struct spawn_arg_s
{
  struct child_s child;
  int ret;
};

static FAR void *spawn_thread(FAR void *arg)
{
  FAR struct spawn_arg_s *s = arg;

  s->ret = start(&s->child, POSIX_SPAWN_SETPGROUP, 0);
  return NULL;
}

/* A child that a second thread starts is a child of the process */

static void thread_spawn(void)
{
  struct spawn_arg_s s;
  struct ans_s a;
  pthread_t thread;
  int status;

  CHECK(pthread_create(&thread, NULL, spawn_thread, &s) == 0);
  CHECK(pthread_join(thread, NULL) == 0);
  CHECK(s.ret == 0);
  CHECK(command(&s.child, 'I', 0, &a));
  CHECK(a.v[1] == s.child.pid && a.v[2] == getsid(0));
  CHECK(a.v[3] == getpid());
  CHECK(command(&s.child, 'E', 3, NULL));
  CHECK(wait_child(-s.child.pid, &status, 0) == s.child.pid);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 3);
}

#ifdef CONFIG_ARCH_HAVE_FORK
static int g_hold[2];

static FAR void *fork_thread(FAR void *arg)
{
  FAR pid_t *pid = arg;
  char ch;

  *pid = fork();
  if (*pid == 0)
    {
      close(g_hold[1]);
      read(g_hold[0], &ch, 1);
      _exit(0);
    }

  return NULL;
}
#endif

static void thread_fork(void)
{
#ifdef CONFIG_ARCH_HAVE_FORK
  pthread_t thread;
  pid_t pid = -1;
  int status;

  CHECK(pipe2(g_hold, O_CLOEXEC) == 0);
  CHECK(pthread_create(&thread, NULL, fork_thread, &pid) == 0);
  CHECK(pthread_join(thread, NULL) == 0);
  CHECK(pid > 0);
  g_pids[g_npids++] = pid;
  CHECK(setpgid(pid, pid) == 0);
  CHECK(getpgid(pid) == pid);
  close(g_hold[1]);
  CHECK(wait_child(-pid, &status, 0) == pid);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
#else
  skip("no fork()");
#endif
}

/* exec() keeps the process ID, the process group and the session */

static void exec_one(short flags)
{
  struct child_s c;
  struct ans_s before;
  struct ans_s after;
  struct ans_s a;
  int status;

  CHECK(start(&c, flags, 0) == 0);
  CHECK(command(&c, 'I', 0, &before));
  CHECK(command(&c, 'X', 0, &after));
  errno = after.err;
  CHECK(after.ret == 0);

  /* Process ID, process group ID, session and parent process ID */

  CHECK(after.v[0] == before.v[0]);
  CHECK(after.v[1] == before.v[1]);
  CHECK(after.v[2] == before.v[2]);
  CHECK(after.v[3] == before.v[3]);
  CHECK(getpgid(c.pid) == before.v[1]);

  /* Still a process group leader */

  CHECK(command(&c, 'S', 0, &a));
  CHECK(a.ret == -1 && a.err == EPERM);
  CHECK(command(&c, 'E', 5, NULL));
  CHECK(wait_child(-before.v[1], &status, 0) == c.pid);
  CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 5);
}

static void exec_pgrp(void)
{
  exec_one(POSIX_SPAWN_SETPGROUP);
}

static void exec_session(void)
{
  exec_one(POSIX_SPAWN_SETSID);
}

/* A posix_spawn() that fails on the process group leaves no child */

static void spawn_nochild(void)
{
  int in[2];
  int out[2];
  struct ans_s a;
  struct pollfd pfd;
  pid_t pid;
  int status;

  CHECK(pipe2(in, O_CLOEXEC) == 0 && pipe2(out, O_CLOEXEC) == 0);
  CHECK(spawn_self(&pid, "child", "-", POSIX_SPAWN_SETPGROUP, NO_PID, in[0],
                   out[1], NULL) == EPERM);
  close(out[1]);

  /* No process holds the answer pipe, and none wrote into it */

  pfd.fd     = out[0];
  pfd.events = POLLIN;
  CHECK(poll(&pfd, 1, SETTLE_MS) == 1);
  CHECK(read(out[0], &a, sizeof(a)) == 0);
  CHECK(waitpid(-1, &status, WNOHANG) < 0 && errno == ECHILD);
}

static bool stopped_by(pid_t pid, int signo)
{
  int status = 0;

  return wait_child(pid, &status, WUNTRACED) == pid && WIFSTOPPED(status) &&
         WSTOPSIG(status) == signo;
}

/* SIGTTIN and SIGTTOU do not stop a process of an orphaned process group */

static void orphan_ttin(void)
{
  static const int sigs[] =
  {
    SIGTTIN, SIGTTOU
  };

  struct child_s o;
  struct child_s n;
  struct ans_s a;
  int status;
  int i;

  for (i = 0; i < 2; i++)
    {
      /* The parent of o is in another session: its group is orphaned */

      CHECK(start(&o, POSIX_SPAWN_SETSID, 0) == 0);
      CHECK(kill(-o.pid, sigs[i]) == 0);
      msleep(SETTLE_MS);
      CHECK(waitpid(o.pid, &status, WUNTRACED | WNOHANG) == 0);
      CHECK(command(&o, 'I', 0, &a));
      CHECK(command(&o, 'E', 0, NULL));
      CHECK(wait_child(o.pid, &status, 0) == o.pid);

      /* The group of n is not orphaned */

      CHECK(start(&n, POSIX_SPAWN_SETPGROUP, 0) == 0);
      CHECK(kill(-n.pid, sigs[i]) == 0);
      CHECK(stopped_by(n.pid, sigs[i]));
      CHECK(kill(n.pid, SIGKILL) == 0);
      CHECK(wait_child(n.pid, &status, 0) == n.pid);
    }
}

/* The end of the parent makes the group of its child orphaned */

static void orphan_exit(void)
{
  struct child_s p;
  struct child_s g;
  struct ans_s a;
  int extra[2];
  int in[2];
  int out[2];
  int status;

  CHECK(pipe2(in, O_CLOEXEC) == 0 && pipe2(out, O_CLOEXEC) == 0);
  extra[0] = in[0];
  extra[1] = out[1];
  CHECK(start_extra(&p, 0, 0, extra) == 0);
  g.wfd = in[1];
  g.rfd = out[0];
  close(in[0]);
  close(out[1]);
  CHECK(command(&p, 'O', 0, &a) && a.ret > 0);
  g.pid = a.ret;
  g_pids[g_npids++] = g.pid;
  CHECK(answer(&g, &a));
  CHECK(getpgid(g.pid) == g.pid);
  CHECK(command(&p, 'E', 0, NULL));
  CHECK(wait_child(p.pid, &status, 0) == p.pid);

  CHECK(kill(g.pid, SIGTSTP) == 0);
  msleep(SETTLE_MS);

  /* A stopped process does not answer */

  CHECK(command(&g, 'I', 0, &a));
  CHECK(a.v[1] == g.pid);
  CHECK(command(&g, 'E', 0, NULL));
}

/****************************************************************************
 * Session leader cases: the caller has the slave of a pseudo-terminal as
 * its controlling terminal
 ****************************************************************************/

/* Two puppets in the foreground process group and one in a background
 * group
 */

static bool term_jobs(FAR struct child_s *fg1, FAR struct child_s *fg2,
                      FAR struct child_s *bg)
{
  return start(fg1, POSIX_SPAWN_SETPGROUP, 0) == 0 &&
         start(fg2, POSIX_SPAWN_SETPGROUP, fg1->pid) == 0 &&
         start(bg, POSIX_SPAWN_SETPGROUP, 0) == 0 &&
         tcsetpgrp(g_slave, fg1->pid) == 0;
}

static void term_intr(void)
{
  struct child_s fg1;
  struct child_s fg2;
  struct child_s bg;
  struct ans_s a;

  CHECK(term_jobs(&fg1, &fg2, &bg));
  CHECK(write(g_master, "\003", 1) == 1);
  CHECK(command(&fg1, 'C', SETTLE_MS, &a) && a.v[1] == 1);
  CHECK(command(&fg2, 'C', 0, &a) && a.v[1] == 1);
  CHECK(command(&bg, 'C', 0, &a) && a.v[1] == 0);
  CHECK(my_signals()->intr == 0);
}

static void term_susp(void)
{
  struct child_s fg1;
  struct child_s fg2;
  struct child_s bg;
  struct ans_s a;
  pid_t first;
  pid_t second;
  int status;
  int i;

  CHECK(term_jobs(&fg1, &fg2, &bg));
  CHECK(write(g_master, "\032", 1) == 1);
  first = wait_child(-fg1.pid, &status, WUNTRACED);
  CHECK(first > 0 && WIFSTOPPED(status) && WSTOPSIG(status) == SIGTSTP);
  second = wait_child(-fg1.pid, &status, WUNTRACED);
  CHECK(second > 0 && second != first && WIFSTOPPED(status) &&
        WSTOPSIG(status) == SIGTSTP);
  CHECK(waitpid(bg.pid, &status, WUNTRACED | WNOHANG) == 0);
  CHECK(command(&bg, 'I', 0, &a));

  CHECK(killpg(fg1.pid, SIGCONT) == 0);
  for (i = 0; i < 2; i++)
    {
      first = wait_child(-fg1.pid, &status, WCONTINUED);
      CHECK(first > 0 && WIFCONTINUED(status));
    }

  CHECK(command(&fg1, 'I', 0, &a));
  CHECK(command(&fg2, 'I', 0, &a));
}

static void term_winch(void)
{
#ifdef CONFIG_SERIAL_WINSIZE
  struct child_s fg1;
  struct child_s fg2;
  struct child_s bg;
  struct winsize ws;
  struct ans_s a;

  CHECK(term_jobs(&fg1, &fg2, &bg));
  CHECK(tcgetwinsize(g_slave, &ws) == 0);
  ws.ws_row = 33;
  ws.ws_col = 101;
  CHECK(tcsetwinsize(g_slave, &ws) == 0);
  CHECK(command(&fg1, 'C', SETTLE_MS, &a) && a.v[2] == 1);
  CHECK(command(&fg2, 'C', 0, &a) && a.v[2] == 1);
  CHECK(command(&bg, 'C', 0, &a) && a.v[2] == 0);

  /* The same size again: no signal */

  CHECK(tcsetwinsize(g_slave, &ws) == 0);
  CHECK(command(&fg1, 'C', SETTLE_MS, &a) && a.v[2] == 1);
#else
  skip("no CONFIG_SERIAL_WINSIZE");
#endif
}

static void term_getsid(void)
{
  struct child_s fg1;
  struct child_s fg2;
  struct child_s bg;

  CHECK(tcgetpgrp(g_slave) == getpgrp());
  CHECK(tcgetsid(g_slave) == getpid());
  CHECK(term_jobs(&fg1, &fg2, &bg));
  CHECK(tcgetpgrp(g_slave) == fg1.pid);
  CHECK(tcgetsid(g_slave) == getpid());
}

static void term_eperm_nogroup(void)
{
  CHECK(tcsetpgrp(g_slave, NO_PID) < 0 && errno == EPERM);
  CHECK(tcgetpgrp(g_slave) == getpgrp());
}

static void term_eperm_session(void)
{
  struct child_s other;

  CHECK(start(&other, POSIX_SPAWN_SETSID, 0) == 0);
  CHECK(tcsetpgrp(g_slave, other.pid) < 0 && errno == EPERM);
  CHECK(tcgetpgrp(g_slave) == getpgrp());
}

static bool term_open(void)
{
  FAR const char *name = NULL;

  g_master = posix_openpt(O_RDWR | O_NOCTTY | O_CLOEXEC);
  if (g_master >= 0 && grantpt(g_master) == 0 && unlockpt(g_master) == 0)
    {
      name = ptsname(g_master);
    }

  if (name != NULL)
    {
      g_slave = open(name, O_RDWR | O_NOCTTY | O_CLOEXEC);
    }

  /* How a session leader gets its controlling terminal is
   * implementation-defined: TIOCSCTTY, as on Linux.
   */

  return g_slave >= 0 && ioctl(g_slave, TIOCSCTTY, 0) == 0;
}

/* Run a case, print its verdict and end the children that are left */

static int run_case(FAR const struct case_s *c)
{
  int status;
  int i;

  c->func();
  for (i = 0; i < g_npids; i++)
    {
      kill(g_pids[i], SIGKILL);
    }

  for (i = 0; i < g_npids; i++)
    {
      wait_child(g_pids[i], &status, 0);
    }

  if (!g_done)
    {
      printf("pgrptl: PASS %s\n", g_case);
    }

  fflush(stdout);
  return 0;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const struct case_s *c = NULL;
  FAR const char *name;
  bool leader;
  pid_t pid;
  size_t i;
  int status;
  int ret;

  /* Not the pointer: in a flat build it would be into the stack of the last
   * process that ran main().
   */

  strlcpy(g_self, argv[0], sizeof(g_self));
  if (argc > 1 && strcmp(argv[1], "child") == 0)
    {
      return puppet_main();
    }

  leader = argc > 2 && strcmp(argv[1], "leader") == 0;
  name = leader ? argv[2] : argc > 1 ? argv[1] : "";
  for (i = 0; i < sizeof(g_cases) / sizeof(g_cases[0]); i++)
    {
      if (strcmp(name, g_cases[i].name) == 0)
        {
          c = &g_cases[i];
        }
    }

  if (c == NULL)
    {
      printf("usage: pgrptl <case>\n");
      return 1;
    }

  if (!leader)
    {
      g_done     = false;
      g_npids    = 0;
      g_nsignals = 0;
      memset(g_signals, 0, sizeof(g_signals));
    }

  g_case = c->name;
  if (leader)
    {
      count_signals();
      if (!term_open())
        {
          fail(__LINE__, "no controlling terminal");
          fflush(stdout);
          return 0;
        }

      return run_case(c);
    }

  if (!c->leader)
    {
      return run_case(c);
    }

  ret = spawn_self(&pid, "leader", name, POSIX_SPAWN_SETSID, 0, -1, -1,
                   NULL);
  if (ret != 0 || waitpid(pid, &status, 0) != pid)
    {
      printf("pgrptl: FAIL %s no session leader %d\n", name, ret);
    }

  return 0;
}
