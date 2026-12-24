/****************************************************************************
 * apps/fstl/fstl_task.c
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

#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <sched.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FSTL_REFS_OPENS  128   /* Opens of the file by each of two tasks */
#define FSTL_REFS_SIZE   64
#define FSTL_REFS_OLD    7     /* Pattern seed of the unlinked file */
#define FSTL_REFS_NEW    8     /* Pattern seed of the new file */
#define FSTL_CHILD_ARGS  6

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Open path FSTL_REFS_OPENS times for reading into fds */

static int fstl_refs_open(FAR const char *path, FAR int *fds)
{
  int i;

  for (i = 0; i < FSTL_REFS_OPENS; i++)
    {
      fds[i] = open(path, O_RDONLY);
      if (fds[i] < 0)
        {
          return -1;
        }
    }

  return OK;
}

static void fstl_refs_close(FAR int *fds)
{
  int i;

  for (i = 0; i < FSTL_REFS_OPENS; i++)
    {
      if (fds[i] >= 0)
        {
          close(fds[i]);
          fds[i] = -1;
        }
    }
}

/* Every descriptor reads the old data and fstat() gives st_nlink 0.
 * Returns the index of the first bad descriptor, or -1.
 */

static int fstl_refs_check(FAR const int *fds)
{
  uint8_t buf[FSTL_REFS_SIZE];
  struct stat st;
  int i;

  for (i = 0; i < FSTL_REFS_OPENS; i++)
    {
      if (pread(fds[i], buf, sizeof(buf), 0) != sizeof(buf) ||
          fstl_check(buf, sizeof(buf), 0, FSTL_REFS_OLD) != sizeof(buf) ||
          fstat(fds[i], &st) < 0 || st.st_nlink != 0 ||
          st.st_size != FSTL_REFS_SIZE)
        {
          return i;
        }
    }

  return -1;
}

static int fstl_writefile(FAR const char *path, uint32_t seed)
{
  uint8_t buf[FSTL_REFS_SIZE];
  int fd;

  fstl_fill(buf, sizeof(buf), 0, seed);
  fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (fd < 0)
    {
      return -1;
    }

  if (write(fd, buf, sizeof(buf)) != sizeof(buf))
    {
      close(fd);
      return -1;
    }

  return close(fd);
}

/* Child of refs: open the file, report, wait for the parent, check */

static int fstl_child_refs(FAR const char *path, int rfd, int wfd)
{
  int fds[FSTL_REFS_OPENS];
  char c = 'r';
  int bad;

  memset(fds, 0xff, sizeof(fds));
  if (fstl_refs_open(path, fds) < 0)
    {
      printf("fstl child: refs open errno=%s\n", fstl_errname(errno));
      fstl_refs_close(fds);
      return EXIT_FAILURE;
    }

  if (write(wfd, &c, 1) != 1 || read(rfd, &c, 1) != 1)
    {
      printf("fstl child: refs pipe errno=%s\n", fstl_errname(errno));
      fstl_refs_close(fds);
      return EXIT_FAILURE;
    }

  bad = fstl_refs_check(fds);
  fstl_refs_close(fds);
  if (bad >= 0)
    {
      printf("fstl child: refs check fd=%d\n", bad);
      return EXIT_FAILURE;
    }

  return EXIT_SUCCESS;
}

/* Child of procrd: wait until the write end of the pipe is closed */

static int fstl_child_block(int rfd, int wfd)
{
  char c;

  close(wfd);
  while (read(rfd, &c, 1) > 0)
    {
    }

  return EXIT_SUCCESS;
}

static pid_t fstl_reap(pid_t pid, FAR int *status)
{
  pid_t ret;

  do
    {
      ret = waitpid(pid, status, 0);
    }
  while (ret < 0 && errno == EINTR);

  return ret;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Entry of a child task: argv[1] is "child", argv[2] the kind */

int fstl_child(int argc, FAR char *argv[])
{
  if (argc == 6 && strcmp(argv[2], "refs") == 0)
    {
      return fstl_child_refs(argv[3], atoi(argv[4]), atoi(argv[5]));
    }

  if (argc == 5 && strcmp(argv[2], "block") == 0)
    {
      return fstl_child_block(atoi(argv[3]), atoi(argv[4]));
    }

#ifdef CONFIG_FS_SHMFS
  if (argc == 4 && strcmp(argv[2], "shm") == 0)
    {
      return fstl_shmchild(argv[3]);
    }
#endif

  printf("fstl child: usage\n");
  return EXIT_FAILURE;
}

/* Start a child task group running fstl_child() with args (NULL
 * terminated, args[0] = "child").  The child gets copies of the open
 * descriptors.  Returns the PID or a negated errno.
 */

pid_t fstl_spawn(FAR char *args[])
{
#ifdef CONFIG_BUILD_KERNEL
  FAR char *argv[FSTL_CHILD_ARGS + 2];
  pid_t pid;
  int ret;
  int i;

  argv[0] = CONFIG_TESTLAB_FSTL_PROGNAME;
  for (i = 0; i < FSTL_CHILD_ARGS && args[i] != NULL; i++)
    {
      argv[i + 1] = args[i];
    }

  argv[i + 1] = NULL;
  ret = posix_spawnp(&pid, CONFIG_TESTLAB_FSTL_PROGNAME, NULL, NULL, argv,
                     NULL);
  return ret != 0 ? -ret : pid;
#else
  pid_t pid;

  pid = task_create("fstl_child", CONFIG_TESTLAB_FSTL_PRIORITY,
                    CONFIG_TESTLAB_FSTL_STACKSIZE, fstl_child, args);
  return pid < 0 ? -errno : pid;
#endif
}

/* Two task groups open one file FSTL_REFS_OPENS times each; the file is
 * unlinked and a new file of the same name is created.  All descriptors
 * still read the old data and fstat() gives st_nlink 0.
 */

int fstl_refs(FAR const char *path)
{
  int fds[FSTL_REFS_OPENS];
  int p2c[2] =
    {
      -1, -1
    };

  int c2p[2] =
    {
      -1, -1
    };

  char rfd[12];
  char wfd[12];
  FAR char *args[6];
  pid_t pid = -1;
  int status;
  int step = 0;
  int bad;
  char c;

  memset(fds, 0xff, sizeof(fds));

  /* 1: the old file, two pipes, the child */

  step++;
  unlink(path);
  if (fstl_writefile(path, FSTL_REFS_OLD) < 0 || pipe(p2c) < 0 ||
      pipe(c2p) < 0)
    {
      goto fail;
    }

  snprintf(rfd, sizeof(rfd), "%d", p2c[0]);
  snprintf(wfd, sizeof(wfd), "%d", c2p[1]);
  args[0] = "child";
  args[1] = "refs";
  args[2] = (FAR char *)path;
  args[3] = rfd;
  args[4] = wfd;
  args[5] = NULL;
  pid = fstl_spawn(args);
  if (pid < 0)
    {
      errno = -pid;
      goto fail;
    }

  /* 2: the child has opened the file; open it here as well */

  step++;
  close(c2p[1]);
  c2p[1] = -1;
  if (read(c2p[0], &c, 1) != 1 || fstl_refs_open(path, fds) < 0)
    {
      goto fail;
    }

  /* 3: unlink it and create a new file of the same name */

  step++;
  if (unlink(path) < 0 || fstl_writefile(path, FSTL_REFS_NEW) < 0)
    {
      goto fail;
    }

  /* 4: the descriptors of this task read the old data */

  step++;
  bad = fstl_refs_check(fds);
  if (bad >= 0)
    {
      printf("fstl: refs bad fd=%d\n", bad);
      goto fail;
    }

  /* 5: the new file holds the new data */

  step++;
  fstl_refs_close(fds);
  fds[0] = open(path, O_RDONLY);
  if (fds[0] < 0)
    {
      goto fail;
    }

  {
    uint8_t buf[FSTL_REFS_SIZE];

    if (read(fds[0], buf, sizeof(buf)) != sizeof(buf) ||
        fstl_check(buf, sizeof(buf), 0, FSTL_REFS_NEW) != sizeof(buf))
      {
        goto fail;
      }
  }

  /* 6: the descriptors of the child read the old data */

  step++;
  c = 'g';
  if (write(p2c[1], &c, 1) != 1 || fstl_reap(pid, &status) != pid)
    {
      goto fail;
    }

  pid = -1;
  if (!WIFEXITED(status) || WEXITSTATUS(status) != EXIT_SUCCESS)
    {
      errno = 0;
      goto fail;
    }

  fstl_refs_close(fds);
  close(p2c[0]);
  close(p2c[1]);
  close(c2p[0]);
  unlink(path);
  printf("fstl: PASS refs opens=%d\n", 2 * FSTL_REFS_OPENS);
  return OK;

fail:
  printf("fstl: FAIL refs step=%d errno=%s\n", step, fstl_errname(errno));
  fstl_refs_close(fds);
  if (p2c[1] >= 0)
    {
      close(p2c[1]);
    }

  if (pid > 0)
    {
      fstl_reap(pid, &status);
    }

  if (p2c[0] >= 0)
    {
      close(p2c[0]);
    }

  if (c2p[0] >= 0)
    {
      close(c2p[0]);
    }

  if (c2p[1] >= 0)
    {
      close(c2p[1]);
    }

  return -1;
}

/* opendir("/proc") while a child runs, the child exits and is reaped,
 * then readdir() to the end lists the names given and the PID of the
 * caller.
 */

int fstl_procrd(int argc, FAR char *argv[])
{
  char self[12];
  char rfd[12];
  char wfd[12];
  FAR char *args[5];
  FAR struct dirent *ent;
  FAR DIR *dirp;
  uint32_t seen = 0;
  uint32_t want;
  int pipefd[2];
  int status;
  int count = 0;
  pid_t pid;
  int i;

  if (argc > 30)
    {
      printf("fstl: FAIL procrd usage\n");
      return -1;
    }

  want = (1u << (argc + 1)) - 1;
  snprintf(self, sizeof(self), "%d", (int)getpid());

  if (pipe(pipefd) < 0)
    {
      printf("fstl: FAIL procrd pipe errno=%s\n", fstl_errname(errno));
      return -1;
    }

  snprintf(rfd, sizeof(rfd), "%d", pipefd[0]);
  snprintf(wfd, sizeof(wfd), "%d", pipefd[1]);
  args[0] = "child";
  args[1] = "block";
  args[2] = rfd;
  args[3] = wfd;
  args[4] = NULL;
  pid = fstl_spawn(args);
  close(pipefd[0]);
  if (pid < 0)
    {
      printf("fstl: FAIL procrd spawn errno=%s\n", fstl_errname(-pid));
      close(pipefd[1]);
      return -1;
    }

  /* The child runs: open the directory, then let the child end */

  dirp = opendir("/proc");
  close(pipefd[1]);
  if (fstl_reap(pid, &status) != pid)
    {
      printf("fstl: FAIL procrd waitpid errno=%s\n", fstl_errname(errno));
      if (dirp != NULL)
        {
          closedir(dirp);
        }

      return -1;
    }

  if (dirp == NULL)
    {
      printf("fstl: FAIL procrd opendir errno=%s\n", fstl_errname(errno));
      return -1;
    }

  /* Read to the end */

  errno = 0;
  while ((ent = readdir(dirp)) != NULL)
    {
      count++;
      if (strcmp(ent->d_name, self) == 0)
        {
          seen |= 1;
        }

      for (i = 0; i < argc; i++)
        {
          if (strcmp(ent->d_name, argv[i]) == 0)
            {
              seen |= 1u << (i + 1);
            }
        }
    }

  closedir(dirp);
  if (seen != want)
    {
      printf("fstl: FAIL procrd n=%d child=%d seen=0x%" PRIx32
             " want=0x%" PRIx32 "\n", count, (int)pid, seen, want);
      return -1;
    }

  printf("fstl: PASS procrd n=%d child=%d\n", count, (int)pid);
  return OK;
}

/* cwdexec <dir> <path|name> <status> [args...]: chdir(dir), then exec */

int fstl_cwdexec(int argc, FAR char *argv[])
{
  if (argc < 3)
    {
      printf("fstl: FAIL cwdexec usage\n");
      return -1;
    }

  if (chdir(argv[0]) < 0)
    {
      printf("fstl: FAIL cwdexec chdir errno=%s\n", fstl_errname(errno));
      return -1;
    }

  return fstl_exec(argc - 1, &argv[1]);
}

/* The current directory <dir>/a/b; rename() of <dir>/a to <dir>/c moves
 * it to <dir>/c/b.
 */

int fstl_cwdmv(FAR const char *dir)
{
  char path[PATH_MAX];
  char cwd[PATH_MAX];
  char want[PATH_MAX];
  struct stat st;
  int step = 0;
  int fd;

  /* 1: make <dir>/a/b the current directory */

  step++;
  snprintf(path, sizeof(path), "%s/a", dir);
  if (mkdir(path, 0755) < 0)
    {
      goto fail;
    }

  snprintf(path, sizeof(path), "%s/a/b", dir);
  if (mkdir(path, 0755) < 0 || chdir(path) < 0)
    {
      goto fail;
    }

  /* 2: rename the parent */

  step++;
  snprintf(path, sizeof(path), "%s/a", dir);
  snprintf(want, sizeof(want), "%s/c", dir);
  if (rename(path, want) < 0)
    {
      goto fail;
    }

  /* 3: getcwd() gives the new path */

  step++;
  snprintf(want, sizeof(want), "%s/c/b", dir);
  if (getcwd(cwd, sizeof(cwd)) == NULL || strcmp(cwd, want) != 0)
    {
      printf("fstl: cwdmv cwd=%s\n", getcwd(cwd, sizeof(cwd)) ?
             cwd : "(null)");
      goto fail;
    }

  /* 4: a relative path names a file in the moved directory */

  step++;
  fd = open("f", O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (fd < 0)
    {
      goto fail;
    }

  close(fd);
  snprintf(path, sizeof(path), "%s/c/b/f", dir);
  if (stat(path, &st) < 0 || !S_ISREG(st.st_mode))
    {
      goto fail;
    }

  chdir("/");
  printf("fstl: PASS cwdmv cwd=%s\n", want);
  return OK;

fail:
  printf("fstl: FAIL cwdmv step=%d errno=%s\n", step, fstl_errname(errno));
  chdir("/");
  return -1;
}

/* A tmpfs mounted at <mnt> holds the current directory: umount() fails
 * with EBUSY and the file system stays mounted; after chdir("/") it is
 * unmounted.
 */

int fstl_cwdumount(FAR const char *mnt)
{
  char path[PATH_MAX];
  struct stat st;
  int errcode = 0;
  int step = 0;

  /* 1: mount, make <mnt>/d the current directory */

  step++;
  if (mount(NULL, mnt, "tmpfs", 0, NULL) < 0)
    {
      goto fail;
    }

  snprintf(path, sizeof(path), "%s/d", mnt);
  if (mkdir(path, 0755) < 0 || chdir(path) < 0)
    {
      goto fail_mounted;
    }

  /* 2: umount() fails with EBUSY */

  step++;
  errno = 0;
  if (umount(mnt) == 0)
    {
      printf("fstl: FAIL cwdumount umount succeeded\n");
      chdir("/");
      return -1;
    }

  errcode = errno;
  if (errcode != EBUSY)
    {
      goto fail_mounted;
    }

  /* 3: the file system is still mounted */

  step++;
  if (stat(path, &st) < 0 || !S_ISDIR(st.st_mode) ||
      stat(".", &st) < 0)
    {
      goto fail_mounted;
    }

  /* 4: out of it, umount() succeeds */

  step++;
  if (chdir("/") < 0 || umount(mnt) < 0)
    {
      goto fail_mounted;
    }

  printf("fstl: PASS cwdumount errno=%s\n", fstl_errname(errcode));
  return OK;

fail_mounted:
  if (errcode == 0)
    {
      errcode = errno;
    }

  chdir("/");
  umount(mnt);
  printf("fstl: FAIL cwdumount step=%d errno=%s\n", step,
         fstl_errname(errcode));
  return -1;

fail:
  printf("fstl: FAIL cwdumount step=%d errno=%s\n", step,
         fstl_errname(errno));
  return -1;
}

/* fdkeep <unlink|rename> <path> <path2>: write the pattern of seed 1 to
 * path and open it.  "unlink" removes path and writes the pattern of seed 2
 * to path2, "rename" moves path to path2.  The open descriptor must still
 * read the pattern of seed 1 and fstat() it with st_nlink 0 ("unlink") or 1
 * ("rename").
 */

int fstl_fdkeep(FAR const char *op, FAR const char *path,
                FAR const char *path2)
{
  bool unlinked = strcmp(op, "unlink") == 0;
  uint8_t buf[FSTL_REFS_SIZE];
  FAR const char *data = "bad";
  struct stat st;
  int errcode = 0;
  ssize_t nread;
  int ret = -1;
  int fd;

  memset(&st, 0, sizeof(st));
  unlink(path);
  unlink(path2);
  if (fstl_writefile(path, 1) < 0 || (fd = open(path, O_RDONLY)) < 0)
    {
      printf("fstl: FAIL fdkeep setup errno=%s\n", fstl_errname(errno));
      return -1;
    }

  if (unlinked ? unlink(path) < 0 || fstl_writefile(path2, 2) < 0 :
                 rename(path, path2) < 0)
    {
      printf("fstl: FAIL fdkeep %s errno=%s\n", op, fstl_errname(errno));
      close(fd);
      return -1;
    }

  nread = pread(fd, buf, sizeof(buf), 0);
  if (nread == sizeof(buf) &&
      fstl_check(buf, sizeof(buf), 0, 1) == sizeof(buf))
    {
      data = "old";
    }
  else if (nread == sizeof(buf) &&
           fstl_check(buf, sizeof(buf), 0, 2) == sizeof(buf))
    {
      data = "new";
    }

  if (fstat(fd, &st) < 0)
    {
      errcode = errno;
    }

  close(fd);
  if (strcmp(data, "old") == 0 && errcode == 0 &&
      st.st_nlink == (unlinked ? 0 : 1) && st.st_size == sizeof(buf))
    {
      ret = OK;
    }

  printf("fstl: %s fdkeep data=%s fstat=%s nlink=%u size=%lld\n",
         ret == OK ? "PASS" : "FAIL", data, fstl_errname(errcode),
         (unsigned int)st.st_nlink, (long long)st.st_size);
  return ret;
}
