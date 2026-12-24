/****************************************************************************
 * apps/aiotl/aiotl_task.c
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

/* close() and the end of a task with requests in progress */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#include <sys/wait.h>

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NREQ            CONFIG_FS_NAIOC
#define NROUNDS         20

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Return a bit for each of the NREQ blocks found in the file, in any
 * order, or -1 if the file has anything but complete blocks or one twice
 */

static int blocks_found(FAR const char *path)
{
  FAR uint8_t *buf = g_buf[AIOTL_NCB - 1];
  int found = 0;
  ssize_t n;
  int fd;
  int i;

  fd = open(path, O_RDONLY);
  while ((n = read(fd, buf, AIOTL_BLOCK)) == AIOTL_BLOCK)
    {
      for (i = 0; i < NREQ && !aiotl_match(buf, n, i + 1); i++)
        {
        }

      if (i == NREQ || (found & (1 << i)) != 0)
        {
          n = -1;
          break;
        }

      found |= 1 << i;
    }

  close(fd);
  return n == 0 ? found : -1;
}

/* Write NREQ blocks and end without waiting.  The control blocks are on
 * the stack: exit() is called here, while they still exist.
 */

static int exit_child(int argc, FAR char *argv[])
{
  struct aiocb cb[NREQ];
  int fd;
  int i;

  /* A new file: writes of the last child may still be in progress */

  unlink(AIOTL_FILE);
  fd = aiotl_open(AIOTL_FILE, O_WRONLY | O_APPEND);
  if (fd < 0)
    {
      return 1;
    }

  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&cb[i], fd, g_buf[i], AIOTL_BLOCK, 0);
      cb[i].aio_sigevent.sigev_notify = SIGEV_SIGNAL;
      cb[i].aio_sigevent.sigev_signo  = SIGRTMIN + 1;
      if (aio_write(&cb[i]) < 0)
        {
          return 2;
        }
    }

  exit(0);
}

/* End with reads of an empty pipe in progress */

static int blocked_child(int argc, FAR char *argv[])
{
  struct aiocb cb[NREQ - 1];
  uint8_t byte[NREQ - 1];
  int fd = atoi(argv[1]);
  int i;

  for (i = 0; i < NREQ - 1; i++)
    {
      aiotl_init(&cb[i], fd, &byte[i], 1, 0);
      if (aio_read(&cb[i]) < 0)
        {
          return 2;
        }
    }

  usleep(100000);
  exit(0);
}

/* Start a child; return its status after at most AIOTL_WAIT s, else -1.
 * Every 100 ms one byte goes to the pipe, if there is one.
 */

static int child(main_t func, FAR char **args, bool feed)
{
  struct timespec start;
  int status = 0;
  int pid;
  int ret;

  pid = task_create("aiotl_child", CONFIG_TESTLAB_AIOTL_PRIORITY,
                    CONFIG_TESTLAB_AIOTL_STACKSIZE, func, args);
  if (pid < 0)
    {
      return -1;
    }

  clock_gettime(CLOCK_MONOTONIC, &start);
  while ((ret = waitpid(pid, &status, WNOHANG)) == 0)
    {
      if (aiotl_elapsed(&start) > AIOTL_WAIT * 1000)
        {
          return -1;
        }

      usleep(feed ? 100000 : 5000);
      if (feed)
        {
          write(g_pipe[0][1], "x", 1);
        }
    }

  return ret == pid && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

/* All the requests of the system can be used again */

static int all_free(void)
{
  struct timespec start;
  int err;
  int i;

  CHECK(aiotl_pipe(1) == 0, "pipe %d", errno);
  clock_gettime(CLOCK_MONOTONIC, &start);
  for (i = 0; i < NREQ; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[1][0], g_buf[i], 1, 0);
      CHECK(aio_read(&g_cb[i]) == 0, "aio_read %d", errno);
    }

  CHECK(aiotl_elapsed(&start) < 2000, "aio_read after the exit blocks");
  for (i = 0; i < NREQ; i++)
    {
      CHECK(write(g_pipe[1][1], "x", 1) == 1, "write %d", errno);
    }

  for (i = 0; i < NREQ; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "read status %d", err);
    }

  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Close the file with writes in progress and use its number again */

int case_close(int argc, FAR char **argv)
{
  int done;
  int err;
  int fd;
  int fd2;
  int i;
  int j;

  for (i = 0; i < NREQ; i++)
    {
      aiotl_fill(g_buf[i], AIOTL_BLOCK, i + 1);
    }

  for (j = 0; j < NROUNDS; j++)
    {
      fd = aiotl_open(AIOTL_FILE, O_WRONLY | O_APPEND);
      CHECK(fd >= 0, "open %d", errno);
      for (i = 0; i < NREQ; i++)
        {
          aiotl_init(&g_cb[i], fd, g_buf[i], AIOTL_BLOCK, 0);
          CHECK(aio_write(&g_cb[i]) == 0, "aio_write %d", errno);
        }

      CHECK(close(fd) == 0, "close %d", errno);
      fd2 = aiotl_open(AIOTL_FILE2, O_RDWR);
      CHECK(fd2 == fd, "descriptor %d after %d", fd2, fd);

      done = 0;
      for (i = 0; i < NREQ; i++)
        {
          err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
          CHECK(err == 0 || err == ECANCELED, "request %d status %d", i,
                err);
          if (err == 0)
            {
              CHECK(aio_return(&g_cb[i]) == AIOTL_BLOCK, "request %d", i);
              done |= 1 << i;
            }
        }

      CHECK(lseek(fd2, 0, SEEK_END) == 0, "data in the wrong file");
      close(fd2);
      err = blocks_found(AIOTL_FILE);
      CHECK(err == done, "round %d: blocks 0x%x of 0x%x in the file", j,
            err, done);
    }

  return EXIT_SUCCESS;
}

/* Close the read end of a pipe with a read in progress */

int case_close_pipe(int argc, FAR char **argv)
{
  struct timespec start;
  unsigned int ms;
  int err;

  signal(SIGPIPE, SIG_IGN);
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 1, 0);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
  err = aiotl_wait(&g_cb[0], 100);
  CHECK(err == EINPROGRESS, "status before close %d", err);

  clock_gettime(CLOCK_MONOTONIC, &start);
  CHECK(close(g_pipe[0][0]) == 0, "close %d", errno);
  g_pipe[0][0] = -1;
  ms = aiotl_elapsed(&start);
  CHECK(ms < 2000, "close took %u ms", ms);

  err = aiotl_wait(&g_cb[0], 100);
  if (err == ECANCELED)
    {
      CHECK(aio_return(&g_cb[0]) == -1, "canceled request return");
      return EXIT_SUCCESS;
    }

  CHECK(err == EINPROGRESS, "status after close %d", err);
  CHECK(write(g_pipe[0][1], "z", 1) == 1, "write %d", errno);
  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  CHECK(err == 0 && aio_return(&g_cb[0]) == 1 && g_buf[0][0] == 'z',
        "status after write %d", err);
  return EXIT_SUCCESS;
}

/* A task ends with writes in progress */

int case_exit(int argc, FAR char **argv)
{
  int i;
  int ret;

  for (i = 0; i < NREQ; i++)
    {
      aiotl_fill(g_buf[i], AIOTL_BLOCK, i + 1);
    }

  for (i = 0; i < NROUNDS; i++)
    {
      ret = child(exit_child, NULL, false);
      CHECK(ret == 0, "round %d child %d", i, ret);
      ret = blocks_found(AIOTL_FILE);
      CHECK(ret >= 0, "round %d damaged file", i);
    }

  return all_free();
}

/* A task ends with reads of an empty pipe in progress */

int case_exit_blocked(int argc, FAR char **argv)
{
  FAR char *args[2];
  char text[8];
  int i;
  int ret;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  snprintf(text, sizeof(text), "%d", g_pipe[0][0]);
  args[0] = text;
  args[1] = NULL;
  ret = child(blocked_child, args, true);
  CHECK(ret == 0, "child %d", ret);

  /* The status may be there before the last request is done */

  for (i = 0; i < NREQ; i++)
    {
      CHECK(write(g_pipe[0][1], "x", 1) == 1, "write %d", errno);
    }

  return all_free();
}
