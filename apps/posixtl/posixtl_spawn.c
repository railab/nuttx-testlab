/****************************************************************************
 * apps/posixtl/posixtl_spawn.c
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

/* posix_spawn() file actions and attributes.  The child is this program
 * again, "posixtl child <check> [args]": it checks what it got from the
 * spawn and exits 0 if that is right.  Its files are on a tmpfs that the
 * case mounts at POSIXTL_DIR.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <spawn.h>
#include <sys/mount.h>
#include <sys/wait.h>

#include "posixtl.h"

#ifdef POSIXTL_HAVE_SPAWN

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define POSIXTL_DIR        "/posixtl"
#define POSIXTL_CHILDFD    7
#define POSIXTL_OPENMSG    "posixtl-open\n"
#define POSIXTL_DUP2MSG    "posixtl-dup2"

/* Exit status of a child that the spawn could not complete */

#define POSIXTL_EXIT_SPAWN 127

/* Exit status of the "sigdef" child check */

#define POSIXTL_EXIT_NOTDFL 3
#define POSIXTL_EXIT_NOTIGN 4

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static bool posixtl_mount(void)
{
  if (mount(NULL, POSIXTL_DIR, "tmpfs", 0, NULL) < 0 && errno != EBUSY &&
      errno != EEXIST)
    {
      return posixtl_fail("mount(tmpfs " POSIXTL_DIR ") errno=%d", errno);
    }

  return true;
}

static void posixtl_umount(void)
{
  umount(POSIXTL_DIR);
}

/* Read the file at path into buf as a string */

static bool posixtl_readfile(FAR const char *path, FAR char *buf,
                             size_t size)
{
  ssize_t nread;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return posixtl_fail("open(%s) errno=%d", path, errno);
    }

  nread = read(fd, buf, size - 1);
  close(fd);
  if (nread < 0)
    {
      return posixtl_fail("read(%s) errno=%d", path, errno);
    }

  buf[nread] = '\0';
  return true;
}

/* posix_spawnp() this program as "posixtl child <check> <arg1> <arg2>
 * <arg3>" (arguments that are NULL are left out) and wait for it.  Returns
 * the result of posix_spawnp(); *status is the exit status of the child.
 */

static int posixtl_run(FAR const posix_spawn_file_actions_t *actions,
                       FAR const posix_spawnattr_t *attr,
                       FAR const char *check, FAR const char *arg1,
                       FAR const char *arg2, FAR const char *arg3,
                       FAR int *status)
{
  FAR char *argv[7];
  pid_t pid;
  int wstatus;
  int ret;

  argv[0] = CONFIG_TESTLAB_POSIXTL_PROGNAME;
  argv[1] = "child";
  argv[2] = (FAR char *)check;
  argv[3] = (FAR char *)arg1;
  argv[4] = arg1 != NULL ? (FAR char *)arg2 : NULL;
  argv[5] = arg1 != NULL && arg2 != NULL ? (FAR char *)arg3 : NULL;
  argv[6] = NULL;

  ret = posix_spawnp(&pid, argv[0], actions, attr, argv, NULL);
  if (ret != 0)
    {
      return ret;
    }

  while (waitpid(pid, &wstatus, 0) < 0)
    {
      if (errno != EINTR)
        {
          *status = -errno;
          return 0;
        }
    }

  *status = WIFEXITED(wstatus) ? WEXITSTATUS(wstatus) : -1000;
  return 0;
}

/* posixtl_run() that must start a child that exits 0 */

static bool posixtl_run_ok(FAR const char *what,
                           FAR const posix_spawn_file_actions_t *actions,
                           FAR const posix_spawnattr_t *attr,
                           FAR const char *check, FAR const char *arg1,
                           FAR const char *arg2, FAR const char *arg3)
{
  int status = 0;
  int ret;

  ret = posixtl_run(actions, attr, check, arg1, arg2, arg3, &status);
  if (ret != 0)
    {
      return posixtl_fail("%s: posix_spawnp()=%d", what, ret);
    }

  if (status == POSIXTL_EXIT_NOTDFL || status == POSIXTL_EXIT_NOTIGN)
    {
      return posixtl_fail("%s: in the child the action of the signal "
                          "that shall be %s is not that", what,
                          status == POSIXTL_EXIT_NOTDFL ? "SIG_DFL" :
                          "SIG_IGN");
    }

  if (status != 0)
    {
      return posixtl_fail("%s: child exit status %d", what, status);
    }

  return true;
}

/* Child checks.  Each returns the exit status: 0 if right, else 1 with a
 * "posixtl-child:" line on its stdout.
 */

static int posixtl_child_bad(FAR const char *fmt, ...) printf_like(1, 2);

static int posixtl_child_bad(FAR const char *fmt, ...)
{
  va_list ap;

  printf("posixtl-child: ");
  va_start(ap, fmt);
  vprintf(fmt, ap);
  va_end(ap);
  printf("\n");
  return 1;
}

/* "fd <fd>": fd is open for writing with O_APPEND; write the message */

static int posixtl_child_fd(int fd)
{
  int flags = fcntl(fd, F_GETFL);
  ssize_t len = strlen(POSIXTL_OPENMSG);

  if (flags < 0)
    {
      return posixtl_child_bad("fcntl(%d, F_GETFL) errno=%d", fd, errno);
    }

  if ((flags & (O_ACCMODE | O_APPEND)) != (O_WRONLY | O_APPEND))
    {
      return posixtl_child_bad("fd %d flags 0x%x, want O_WRONLY|O_APPEND "
                               "0x%x", fd, flags, O_WRONLY | O_APPEND);
    }

  if (write(fd, POSIXTL_OPENMSG, len) != len)
    {
      return posixtl_child_bad("write(%d) errno=%d", fd, errno);
    }

  return 0;
}

/* "isopen <fd> <0|1>": fd is open (1) or gives EBADF (0) */

static int posixtl_child_isopen(int fd, bool open)
{
  int ret = fcntl(fd, F_GETFD);

  if (open && ret < 0)
    {
      return posixtl_child_bad("fd %d not open errno=%d", fd, errno);
    }

  if (!open && (ret >= 0 || errno != EBADF))
    {
      return posixtl_child_bad("fcntl(%d, F_GETFD)=%d errno=%d, want -1 "
                               "EBADF", fd, ret, ret < 0 ? errno : 0);
    }

  return 0;
}

/* "mask <s1> <s2>": exactly signals s1 and s2 are blocked */

static int posixtl_child_mask(int s1, int s2)
{
  sigset_t set;
  int signo;

  if (sigprocmask(SIG_BLOCK, NULL, &set) < 0)
    {
      return posixtl_child_bad("sigprocmask errno=%d", errno);
    }

  for (signo = 1; signo < NSIG; signo++)
    {
      bool want = signo == s1 || signo == s2;

      if (signo == SIGKILL || signo == SIGSTOP)
        {
          continue;
        }

      if ((sigismember(&set, signo) == 1) != want)
        {
          return posixtl_child_bad("signal %d %sblocked, want %sblocked",
                                   signo, want ? "not " : "",
                                   want ? "" : "not ");
        }
    }

  return 0;
}

/* "sigdef <dfl> <ign>": the action of dfl is SIG_DFL (else exit status
 * 3), of ign SIG_IGN (else 4).  Signal number 0: no check.
 */

static int posixtl_child_sigdef(int dfl, int ign)
{
  struct sigaction act;

  if (dfl != 0 &&
      (sigaction(dfl, NULL, &act) < 0 || act.sa_handler != SIG_DFL))
    {
      return POSIXTL_EXIT_NOTDFL;
    }

  if (ign != 0 &&
      (sigaction(ign, NULL, &act) < 0 || act.sa_handler != SIG_IGN))
    {
      return POSIXTL_EXIT_NOTIGN;
    }

  return 0;
}

/* "sched <policy> <priority>" */

static int posixtl_child_sched(int policy, int prio)
{
  struct sched_param param;
  int ret = sched_getscheduler(0);

  if (ret != policy || sched_getparam(0, &param) < 0 ||
      param.sched_priority != prio)
    {
      return posixtl_child_bad("policy %d priority %d, want %d %d", ret,
                               param.sched_priority, policy, prio);
    }

  return 0;
}

static void posixtl_itoa(FAR char *buf, size_t size, int value)
{
  snprintf(buf, size, "%d", value);
}

/* Parent and child policies and priorities of the spawn_sched case */

static int posixtl_other_policy(int policy)
{
#if CONFIG_RR_INTERVAL > 0
  return policy == SCHED_FIFO ? SCHED_RR : SCHED_FIFO;
#else
  return SCHED_FIFO;
#endif
}

static bool posixtl_spawn_sched_one(FAR const char *what, short flags,
                                    int policy, int want_policy, int prio)
{
  struct sched_param param;
  posix_spawnattr_t attr;
  char spolicy[12];
  char sprio[12];
  bool ok;
  int ret;

  posix_spawnattr_init(&attr);
  param.sched_priority = prio;
  ret = posix_spawnattr_setflags(&attr, flags);
  if (ret == 0)
    {
      ret = posix_spawnattr_setschedparam(&attr, &param);
    }

#ifdef POSIX_SPAWN_SETSCHEDULER
  if (ret == 0 && (flags & POSIX_SPAWN_SETSCHEDULER) != 0)
    {
      ret = posix_spawnattr_setschedpolicy(&attr, policy);
    }
#endif

  if (ret != 0)
    {
      posix_spawnattr_destroy(&attr);
      return posixtl_fail("%s: spawn attribute=%d", what, ret);
    }

  posixtl_itoa(spolicy, sizeof(spolicy), want_policy);
  posixtl_itoa(sprio, sizeof(sprio), prio);
  ok = posixtl_run_ok(what, NULL, &attr, "sched", spolicy, sprio, NULL);
  posix_spawnattr_destroy(&attr);
  return ok;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* The child: argv[0] is the check */

int posixtl_child(int argc, FAR char *argv[])
{
  int a1 = argc > 1 ? atoi(argv[1]) : 0;
  int a2 = argc > 2 ? atoi(argv[2]) : 0;

  if (strcmp(argv[0], "fd") == 0)
    {
      return posixtl_child_fd(a1);
    }
  else if (strcmp(argv[0], "isopen") == 0)
    {
      return posixtl_child_isopen(a1, a2 != 0);
    }
  else if (strcmp(argv[0], "print") == 0 && argc > 1)
    {
      printf("%s\n", argv[1]);
      fflush(stdout);
      return 0;
    }
  else if (strcmp(argv[0], "mask") == 0)
    {
      return posixtl_child_mask(a1, a2);
    }
  else if (strcmp(argv[0], "sigdef") == 0)
    {
      return posixtl_child_sigdef(a1, a2);
    }
  else if (strcmp(argv[0], "sched") == 0)
    {
      return posixtl_child_sched(a1, a2);
    }
  else if (strcmp(argv[0], "exit0") == 0)
    {
      return 0;
    }

  return posixtl_child_bad("unknown check %s", argv[0]);
}

/* posix_spawn_file_actions_addopen(): "shall cause the file named by path
 * to be opened (as if open(path, oflag, mode) had been called, and the
 * returned file descriptor, if not fildes, had been changed to fildes)
 * when a new process is spawned".  The child finds POSIXTL_CHILDFD open
 * for writing with O_APPEND and writes to the file through it.
 */

bool posixtl_spawn_open(void)
{
  posix_spawn_file_actions_t actions;
  char fdstr[12];
  char buf[64];
  bool ok;
  int ret;

  if (!posixtl_mount())
    {
      return false;
    }

  posix_spawn_file_actions_init(&actions);
  ret = posix_spawn_file_actions_addopen(&actions, POSIXTL_CHILDFD,
                                         POSIXTL_DIR "/open",
                                         O_WRONLY | O_CREAT | O_TRUNC |
                                         O_APPEND, 0644);
  if (ret != 0)
    {
      posix_spawn_file_actions_destroy(&actions);
      posixtl_umount();
      return posixtl_fail("posix_spawn_file_actions_addopen()=%d", ret);
    }

  posixtl_itoa(fdstr, sizeof(fdstr), POSIXTL_CHILDFD);
  ok = posixtl_run_ok("open action", &actions, NULL, "fd", fdstr, NULL,
                      NULL);
  posix_spawn_file_actions_destroy(&actions);
  if (ok)
    {
      ok = posixtl_readfile(POSIXTL_DIR "/open", buf, sizeof(buf));
    }

  if (ok && strcmp(buf, POSIXTL_OPENMSG) != 0)
    {
      ok = posixtl_fail("file of the open action holds \"%s\", want "
                        "\"posixtl-open\"", buf);
    }

  unlink(POSIXTL_DIR "/open");
  posixtl_umount();
  return ok;
}

/* posix_spawn_file_actions_adddup2(): "shall cause the file descriptor
 * fildes to be duplicated as newfildes (as if dup2(fildes, newfildes) had
 * been called) when a new process is spawned".  A file is duplicated as
 * the standard output of the child: what the child prints ends up in the
 * file.
 */

bool posixtl_spawn_dup2(void)
{
  posix_spawn_file_actions_t actions;
  char buf[64];
  bool ok;
  int ret;
  int fd;

  if (!posixtl_mount())
    {
      return false;
    }

  fd = open(POSIXTL_DIR "/out", O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      posixtl_umount();
      return posixtl_fail("open(" POSIXTL_DIR "/out) errno=%d", errno);
    }

  posix_spawn_file_actions_init(&actions);
  ret = posix_spawn_file_actions_adddup2(&actions, fd, STDOUT_FILENO);
  ok = ret == 0 || posixtl_fail("posix_spawn_file_actions_adddup2()=%d",
                                ret);
  ok = ok && posixtl_run_ok("dup2 action", &actions, NULL, "print",
                            POSIXTL_DUP2MSG, NULL, NULL);
  posix_spawn_file_actions_destroy(&actions);
  close(fd);
  if (ok)
    {
      ok = posixtl_readfile(POSIXTL_DIR "/out", buf, sizeof(buf));
    }

  if (ok && strcmp(buf, POSIXTL_DUP2MSG "\n") != 0)
    {
      ok = posixtl_fail("stdout file of the child holds \"%s\", want \""
                        POSIXTL_DUP2MSG "\\n\"", buf);
    }

  unlink(POSIXTL_DIR "/out");
  posixtl_umount();
  return ok;
}

/* posix_spawn(): "If file_actions is a null pointer, then file descriptors
 * open in the calling process shall remain open in the child process,
 * except for those whose FD_CLOEXEC or FD_CLOFORK flag is set".
 * posix_spawn_file_actions_addclose(): "shall cause the file descriptor
 * fildes to be closed (as if close(fildes) had been called) when a new
 * process is spawned".  The fd is open in a child without file actions
 * and gives EBADF in a child with the close action.
 */

bool posixtl_spawn_close(void)
{
  posix_spawn_file_actions_t actions;
  char fdstr[12];
  bool ok;
  int ret;
  int fd;

  if (!posixtl_mount())
    {
      return false;
    }

  fd = open(POSIXTL_DIR "/close", O_RDONLY | O_CREAT, 0644);
  if (fd < 0)
    {
      posixtl_umount();
      return posixtl_fail("open(" POSIXTL_DIR "/close) errno=%d", errno);
    }

  posixtl_itoa(fdstr, sizeof(fdstr), fd);
  ok = posixtl_run_ok("no file actions", NULL, NULL, "isopen", fdstr, "1",
                      NULL);
  posix_spawn_file_actions_init(&actions);
  ret = posix_spawn_file_actions_addclose(&actions, fd);
  ok = ok && (ret == 0 ||
              posixtl_fail("posix_spawn_file_actions_addclose()=%d", ret));
  ok = ok && posixtl_run_ok("close action", &actions, NULL, "isopen",
                            fdstr, "0", NULL);
  posix_spawn_file_actions_destroy(&actions);
  close(fd);
  unlink(POSIXTL_DIR "/close");
  posixtl_umount();
  return ok;
}

/* posix_spawn(): "If the POSIX_SPAWN_SETSIGMASK flag is set in the
 * spawn-flags attribute of the object referenced by attrp, the child
 * process shall initially have the signal mask specified in the
 * spawn-sigmask attribute of the object referenced by attrp."  The parent
 * blocks SIGUSR2; the attribute blocks SIGUSR1 and SIGRTMIN.
 */

bool posixtl_spawn_sigmask(void)
{
  posix_spawnattr_t attr;
  sigset_t set;
  char s1[12];
  char s2[12];
  bool ok;
  int ret;

  sigemptyset(&set);
  sigaddset(&set, SIGUSR2);
  ret = pthread_sigmask(SIG_SETMASK, &set, NULL);
  if (ret != 0)
    {
      return posixtl_fail("pthread_sigmask=%d", ret);
    }

  sigemptyset(&set);
  sigaddset(&set, SIGUSR1);
  sigaddset(&set, SIGRTMIN);
  posix_spawnattr_init(&attr);
  ret = posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK);
  if (ret == 0)
    {
      ret = posix_spawnattr_setsigmask(&attr, &set);
    }

  if (ret != 0)
    {
      posix_spawnattr_destroy(&attr);
      return posixtl_fail("spawn attribute=%d", ret);
    }

  posixtl_itoa(s1, sizeof(s1), SIGUSR1);
  posixtl_itoa(s2, sizeof(s2), SIGRTMIN);
  ok = posixtl_run_ok("POSIX_SPAWN_SETSIGMASK", NULL, &attr, "mask", s1,
                      s2, NULL);
  posix_spawnattr_destroy(&attr);
  return ok;
}

/* posix_spawn(): "Except for SIGCHLD, signals set to be ignored by the
 * calling process image shall be set to be ignored by the child process,
 * unless otherwise specified by the POSIX_SPAWN_SETSIGDEF flag being set
 * in the spawn-flags attribute of the object referenced by attrp and the
 * signals being indicated in the spawn-sigdefault attribute of the object
 * referenced by attrp."  "If the POSIX_SPAWN_SETSIGDEF flag is set ...,
 * the signals specified in the spawn-sigdefault attribute of the same
 * object shall be set to their default actions in the child process."
 * The parent ignores SIGUSR1 and SIGUSR2; spawn-sigdefault holds SIGUSR1.
 */

bool posixtl_spawn_sigdef(void)
{
  posix_spawnattr_t attr;
  sigset_t set;
  char s1[12];
  char s2[12];
  bool ok;
  int ret;

  if (signal(SIGUSR1, SIG_IGN) == SIG_ERR ||
      signal(SIGUSR2, SIG_IGN) == SIG_ERR)
    {
      return posixtl_fail("signal(SIG_IGN) errno=%d", errno);
    }

  sigemptyset(&set);
  sigaddset(&set, SIGUSR1);
  posix_spawnattr_init(&attr);
  ret = posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGDEF);
  if (ret != 0)
    {
      posix_spawnattr_destroy(&attr);
      return posixtl_fail("posix_spawnattr_setflags()=%d", ret);
    }

  ret = posix_spawnattr_setsigdefault(&attr, &set);
  if (ret != 0)
    {
      posix_spawnattr_destroy(&attr);
      return posixtl_fail("posix_spawnattr_setsigdefault()=%d, want 0",
                          ret);
    }

  posixtl_itoa(s1, sizeof(s1), SIGUSR1);
  posixtl_itoa(s2, sizeof(s2), SIGUSR2);
  ok = posixtl_run_ok("POSIX_SPAWN_SETSIGDEF", NULL, &attr, "sigdef", s1,
                      s2, NULL);
  posix_spawnattr_destroy(&attr);
  return ok;
}

/* posix_spawn(): "Signals set to be caught by the calling process shall be
 * set to the default action in the child process."  The parent catches
 * SIGUSR1; the child has no spawn attributes.
 */

static void posixtl_sighandler(int signo)
{
}

bool posixtl_spawn_sigcaught(void)
{
  char s1[12];

  if (signal(SIGUSR1, posixtl_sighandler) == SIG_ERR)
    {
      return posixtl_fail("signal() errno=%d", errno);
    }

  posixtl_itoa(s1, sizeof(s1), SIGUSR1);
  return posixtl_run_ok("caught signal", NULL, NULL, "sigdef", s1, "0",
                        NULL);
}

/* posix_spawn(): "Except for SIGCHLD, signals set to be ignored by the
 * calling process image shall be set to be ignored by the child process,
 * unless otherwise specified by the POSIX_SPAWN_SETSIGDEF flag ...".  The
 * parent ignores SIGUSR2; the child has no spawn attributes.
 */

bool posixtl_spawn_sigign(void)
{
  char s2[12];

  if (signal(SIGUSR2, SIG_IGN) == SIG_ERR)
    {
      return posixtl_fail("signal(SIG_IGN) errno=%d", errno);
    }

  posixtl_itoa(s2, sizeof(s2), SIGUSR2);
  return posixtl_run_ok("ignored signal", NULL, NULL, "sigdef", "0", s2,
                        NULL);
}

/* posix_spawn(): "If the POSIX_SPAWN_SETSCHEDPARAM flag is set in the
 * spawn-flags attribute of the object referenced by attrp, but
 * POSIX_SPAWN_SETSCHEDULER is not set, the new process image shall
 * initially have the scheduling policy of the calling process with the
 * scheduling parameters specified in the spawn-schedparam attribute".  "If
 * the POSIX_SPAWN_SETSCHEDULER flag is set ... (regardless of the setting
 * of the POSIX_SPAWN_SETSCHEDPARAM flag), the new process image shall
 * initially have the scheduling policy specified in the spawn-schedpolicy
 * attribute ... and the scheduling parameters specified in the
 * spawn-schedparam attribute of the same object."  <spawn.h> shall define
 * both flags.
 */

bool posixtl_spawn_sched(void)
{
#ifndef POSIX_SPAWN_SETSCHEDULER
  return posixtl_fail("POSIX_SPAWN_SETSCHEDULER is not defined");
#else
  struct sched_param param;
  int policy = sched_getscheduler(0);
  int other = posixtl_other_policy(policy);

  if (policy < 0 || sched_getparam(0, &param) < 0)
    {
      return posixtl_fail("sched_getscheduler/getparam errno=%d", errno);
    }

  return posixtl_spawn_sched_one("POSIX_SPAWN_SETSCHEDPARAM",
                                 POSIX_SPAWN_SETSCHEDPARAM, policy, policy,
                                 param.sched_priority - 10) &&
         posixtl_spawn_sched_one("POSIX_SPAWN_SETSCHEDULER",
                                 POSIX_SPAWN_SETSCHEDULER |
                                 POSIX_SPAWN_SETSCHEDPARAM, other, other,
                                 param.sched_priority - 20);
#endif
}

/* posix_spawn(): "If the file_actions argument is not a null pointer, and
 * specifies any ... open actions to be performed, and if posix_spawn() or
 * posix_spawnp() fails for any of the reasons that would cause ... open()
 * to fail, ..., an error value shall be returned as described by ...
 * open() ...; or, if the error occurs after the calling process
 * successfully returns, the child process shall exit with exit status
 * 127."  open() of a path in a missing directory fails with ENOENT.
 */

bool posixtl_spawn_open_fail(void)
{
  posix_spawn_file_actions_t actions;
  int status = 0;
  int ret;

  if (!posixtl_mount())
    {
      return false;
    }

  posix_spawn_file_actions_init(&actions);
  ret = posix_spawn_file_actions_addopen(&actions, POSIXTL_CHILDFD,
                                         POSIXTL_DIR "/missing/file",
                                         O_RDONLY, 0);
  if (ret == 0)
    {
      ret = posixtl_run(&actions, NULL, "exit0", NULL, NULL, NULL,
                        &status);
    }
  else
    {
      posixtl_fail("posix_spawn_file_actions_addopen()=%d", ret);
      ret = -1;
    }

  posix_spawn_file_actions_destroy(&actions);
  posixtl_umount();
  if (ret == 0 && status != POSIXTL_EXIT_SPAWN)
    {
      return posixtl_fail("posix_spawnp()=0 and child exit status %d, "
                          "want ENOENT(%d) or exit status 127", status,
                          ENOENT);
    }

  if (ret != 0 && ret != ENOENT)
    {
      return ret > 0 ? posixtl_fail("posix_spawnp()=%d, want ENOENT(%d) "
                                    "or exit status 127", ret, ENOENT) :
                       false;
    }

  return true;
}

#endif /* POSIXTL_HAVE_SPAWN */
