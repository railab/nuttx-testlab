/****************************************************************************
 * apps/elftl/elfproc_main.c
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

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* The descriptor that the dup2 file action of "fds" makes */

#define ELFPROC_DUPFD   20

/* Bits of the exit status of a child; a clear status is a pass */

#define ELFPROC_BIT0    (1 << 0)
#define ELFPROC_BIT1    (1 << 1)
#define ELFPROC_BIT2    (1 << 2)
#define ELFPROC_BIT3    (1 << 3)
#define ELFPROC_BIT4    (1 << 4)

/* Signals of "sig": caught, ignored and blocked in the parent */

#define ELFPROC_SIGCATCH SIGUSR1
#define ELFPROC_SIGIGN   SIGUSR2
#define ELFPROC_SIGBLOCK SIGALRM

/****************************************************************************
 * Private Data
 ****************************************************************************/

static FAR char g_elfproc_tla[] = "TLA=1";
static FAR char g_elfproc_tlb[] = "TLB=two words";

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void elfproc_handler(int signo)
{
}

/* Spawn path with argv and envp, wait for it and return its exit status,
 * or -1 with the posix_spawn() error in *err.
 */

static int elfproc_run(FAR const char *path,
                       FAR const posix_spawn_file_actions_t *actions,
                       FAR char * const argv[], FAR char * const envp[],
                       FAR int *err)
{
  pid_t pid;
  int status;
  int ret;

  ret = posix_spawn(&pid, path, actions, NULL, argv, envp);
  *err = ret;
  if (ret != 0)
    {
      return -1;
    }

  while (waitpid(pid, &status, 0) < 0)
    {
      if (errno != EINTR)
        {
          *err = errno;
          return -1;
        }
    }

  return WIFEXITED(status) ? WEXITSTATUS(status) : 0x100 | status;
}

/* Child of "fds": open is a descriptor that must be open, closed one that
 * must be closed.  Write one byte to the open one.
 */

static int elfproc_fdchild(int open, int closed)
{
  int status = 0;
  int flags;

  flags = fcntl(open, F_GETFD);
  if (flags < 0)
    {
      status |= ELFPROC_BIT0;
    }
  else if ((flags & FD_CLOEXEC) != 0)
    {
      status |= ELFPROC_BIT1;
    }

  if (write(open, "k", 1) != 1)
    {
      status |= ELFPROC_BIT2;
    }

  errno = 0;
  if (fcntl(closed, F_GETFD) >= 0 || errno != EBADF)
    {
      status |= ELFPROC_BIT3;
    }

  return status;
}

/* Read the byte a child wrote to a pipe */

static int elfproc_readbyte(int fd)
{
  char c = 0;

  if (fcntl(fd, F_SETFL, O_NONBLOCK) < 0 || read(fd, &c, 1) != 1)
    {
      return -1;
    }

  return c;
}

/* FD_CLOEXEC across posix_spawn(), without and with file actions */

static int elfproc_fds(FAR const char *path)
{
  posix_spawn_file_actions_t actions;
  char arg1[16];
  char arg2[16];
  FAR char *argv[5];
  int keep[2];
  int cloexec[2];
  int err = 0;
  int nul;
  int act;
  int nulbyte;
  int actbyte;

  if (pipe(keep) < 0 || pipe2(cloexec, O_CLOEXEC) < 0)
    {
      printf("elfproc: FAIL fds pipe errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  /* No file actions: keep[1] stays open, cloexec[1] is closed */

  snprintf(arg1, sizeof(arg1), "%d", keep[1]);
  snprintf(arg2, sizeof(arg2), "%d", cloexec[1]);
  argv[0] = (FAR char *)path;
  argv[1] = "fdchild";
  argv[2] = arg1;
  argv[3] = arg2;
  argv[4] = NULL;
  nul = elfproc_run(path, NULL, argv, environ, &err);
  if (nul < 0)
    {
      printf("elfproc: FAIL fds spawn err=%d\n", err);
      return EXIT_FAILURE;
    }

  nulbyte = elfproc_readbyte(keep[0]);

  /* dup2 file action of cloexec[1]: the new descriptor is open without
   * FD_CLOEXEC, cloexec[1] itself is closed.
   */

  posix_spawn_file_actions_init(&actions);
  posix_spawn_file_actions_adddup2(&actions, cloexec[1], ELFPROC_DUPFD);
  snprintf(arg1, sizeof(arg1), "%d", ELFPROC_DUPFD);
  act = elfproc_run(path, &actions, argv, environ, &err);
  posix_spawn_file_actions_destroy(&actions);
  if (act < 0)
    {
      printf("elfproc: FAIL fds spawn actions err=%d\n", err);
      return EXIT_FAILURE;
    }

  actbyte = elfproc_readbyte(cloexec[0]);

  close(keep[0]);
  close(keep[1]);
  close(cloexec[0]);
  close(cloexec[1]);

  /* The status of each child and the byte it wrote are the result */

  printf("elfproc: PASS fds null=%d,%d actions=%d,%d\n",
         nul, nulbyte, act, actbyte);
  return EXIT_SUCCESS;
}

/* Child of "sig": report the dispositions and the mask it got */

static int elfproc_sigchild(void)
{
  struct sigaction sa;
  sigset_t mask;
  int status = 0;

  if (sigaction(ELFPROC_SIGCATCH, NULL, &sa) < 0 ||
      sa.sa_handler != SIG_DFL)
    {
      status |= ELFPROC_BIT0;
    }

  if (sigaction(ELFPROC_SIGIGN, NULL, &sa) < 0 ||
      sa.sa_handler != SIG_IGN)
    {
      status |= ELFPROC_BIT1;
    }

  if (sigprocmask(SIG_BLOCK, NULL, &mask) < 0 ||
      sigismember(&mask, ELFPROC_SIGBLOCK) != 1)
    {
      status |= ELFPROC_BIT2;
    }

  return status;
}

/* Signal dispositions and mask across posix_spawn() */

static int elfproc_sig(FAR const char *path)
{
  struct sigaction sa;
  sigset_t mask;
  FAR char *argv[3];
  int status;
  int err = 0;

  memset(&sa, 0, sizeof(sa));
  sa.sa_handler = elfproc_handler;
  sigemptyset(&sa.sa_mask);
  if (sigaction(ELFPROC_SIGCATCH, &sa, NULL) < 0)
    {
      printf("elfproc: FAIL sig sigaction errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sa.sa_handler = SIG_IGN;
  if (sigaction(ELFPROC_SIGIGN, &sa, NULL) < 0)
    {
      printf("elfproc: FAIL sig ignore errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  sigemptyset(&mask);
  sigaddset(&mask, ELFPROC_SIGBLOCK);
  if (sigprocmask(SIG_BLOCK, &mask, NULL) < 0)
    {
      printf("elfproc: FAIL sig sigprocmask errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  argv[0] = (FAR char *)path;
  argv[1] = "sigchild";
  argv[2] = NULL;
  status = elfproc_run(path, NULL, argv, environ, &err);
  if (status < 0 || status > 7)
    {
      printf("elfproc: FAIL sig status=%d err=%d\n", status, err);
      return EXIT_FAILURE;
    }

  printf("elfproc: PASS sig caught=%s ignored=%s blocked=%s\n",
         (status & ELFPROC_BIT0) != 0 ? "other" : "default",
         (status & ELFPROC_BIT1) != 0 ? "other" : "ignored",
         (status & ELFPROC_BIT2) != 0 ? "no" : "yes");
  return EXIT_SUCCESS;
}

/* Child of "argmax": argv[2] is the length of argv[3], a pattern;
 * argv[4] is a fixed string; the environment is exactly TLA and TLB.
 */

static int elfproc_argchild(int argc, FAR char *argv[])
{
  FAR const char *tla;
  FAR const char *tlb;
  size_t len;
  size_t i;
  int status = 0;
  int n;

  if (argc != 5)
    {
      return ELFPROC_BIT0;
    }

  len = strtoul(argv[2], NULL, 10);
  if (strlen(argv[3]) != len)
    {
      status |= ELFPROC_BIT1;
    }

  for (i = 0; i < len && argv[3][i] != '\0'; i++)
    {
      if (argv[3][i] != 'a' + (char)(i % 26))
        {
          status |= ELFPROC_BIT2;
          break;
        }
    }

  if (strcmp(argv[4], "two words") != 0)
    {
      status |= ELFPROC_BIT3;
    }

  n = 0;
  while (environ != NULL && environ[n] != NULL)
    {
      n++;
    }

  tla = getenv("TLA");
  tlb = getenv("TLB");
  if (n != 2 || tla == NULL || tlb == NULL || strcmp(tla, "1") != 0 ||
      strcmp(tlb, "two words") != 0)
    {
      status |= ELFPROC_BIT4;
    }

  return status;
}

/* argv and envp of exactly {ARG_MAX} bytes, then one byte more */

static int elfproc_argmax(FAR const char *path)
{
  FAR char *envp[3];
  FAR char *argv[6];
  char lenarg[16];
  FAR char *pad;
  long argmax;
  size_t used;
  size_t len;
  size_t i;
  int status;
  int err = 0;
  int big;

  argmax = sysconf(_SC_ARG_MAX);
  if (argmax <= 0)
    {
      printf("elfproc: FAIL argmax sysconf=%ld\n", argmax);
      return EXIT_FAILURE;
    }

  envp[0] = g_elfproc_tla;
  envp[1] = g_elfproc_tlb;
  envp[2] = NULL;

  /* NuttX counts each string with its terminator and its pointer.  The
   * length argument is written with its maximum width so that its size
   * does not depend on the length.
   */

  snprintf(lenarg, sizeof(lenarg), "%010d", 0);
  used = strlen(path) + strlen("argchild") + strlen(lenarg) +
         strlen("two words") + strlen(g_elfproc_tla) +
         strlen(g_elfproc_tlb) + 6 + 7 * sizeof(FAR char *);
  if ((long)used >= argmax)
    {
      printf("elfproc: FAIL argmax used=%zu max=%ld\n", used, argmax);
      return EXIT_FAILURE;
    }

  len = argmax - used - 1;
  pad = malloc(len + 2);
  if (pad == NULL)
    {
      printf("elfproc: FAIL argmax malloc\n");
      return EXIT_FAILURE;
    }

  for (i = 0; i < len + 1; i++)
    {
      pad[i] = 'a' + (char)(i % 26);
    }

  pad[len] = '\0';
  snprintf(lenarg, sizeof(lenarg), "%010zu", len);
  argv[0] = (FAR char *)path;
  argv[1] = "argchild";
  argv[2] = lenarg;
  argv[3] = pad;
  argv[4] = "two words";
  argv[5] = NULL;
  status = elfproc_run(path, NULL, argv, envp, &err);

  /* One byte more than {ARG_MAX} */

  pad[len] = 'a' + (char)(len % 26);
  pad[len + 1] = '\0';
  snprintf(lenarg, sizeof(lenarg), "%010zu", len + 1);
  big = elfproc_run(path, NULL, argv, envp, &err);
  free(pad);

  printf("elfproc: %s argmax max=%ld status=%d big=%s\n",
         status == 0 && big < 0 && err == E2BIG ? "PASS" : "FAIL",
         argmax, status, big >= 0 ? "spawned" :
         err == E2BIG ? "E2BIG" : strerror(err));
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  if (argc == 3 && strcmp(argv[1], "fds") == 0)
    {
      return elfproc_fds(argv[2]);
    }

  if (argc == 4 && strcmp(argv[1], "fdchild") == 0)
    {
      return elfproc_fdchild(atoi(argv[2]), atoi(argv[3]));
    }

  if (argc == 3 && strcmp(argv[1], "sig") == 0)
    {
      return elfproc_sig(argv[2]);
    }

  if (argc == 2 && strcmp(argv[1], "sigchild") == 0)
    {
      return elfproc_sigchild();
    }

  if (argc == 3 && strcmp(argv[1], "argmax") == 0)
    {
      return elfproc_argmax(argv[2]);
    }

  if (argc >= 2 && strcmp(argv[1], "argchild") == 0)
    {
      return elfproc_argchild(argc, argv);
    }

  fprintf(stderr, "Usage: %s fds|sig|argmax <path of elfproc>\n",
          argv[0]);
  return EXIT_FAILURE;
}
