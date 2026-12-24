/****************************************************************************
 * apps/aiotl/aiotl_data.c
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

/* Data and errors: files, pipes, pseudo terminals, aio_fsync() */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <semaphore.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#include <sys/stat.h>

#ifdef CONFIG_PSEUDOTERM
#  include <pty.h>
#  include <termios.h>
#endif

#include "aiotl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NTHREADS        4
#define NDEPTH          4           /* Requests in flight of one thread */
#define NBLOCKS         32          /* Blocks of one thread */
#define TOTAL           (NTHREADS * NBLOCKS)
#define RECORD          200         /* O_APPEND record */
#define NROUNDS         8
#define NSYNC           100
#define NFULL           (CONFIG_FS_NAIOC + 4)

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct worker_s
{
  pthread_t thread;
  int fd;
  int id;
  int op;                           /* LIO_WRITE or LIO_READ */
  size_t len;
  int err;                          /* First bad error status */
  int bad;                          /* Requests with a wrong result */
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static struct worker_s g_worker[NTHREADS];
static sem_t g_submitted;
static volatile bool g_late;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Run NBLOCKS requests, NDEPTH at a time, on the blocks of this thread.
 * The blocks of the threads interleave in the file.
 */

static FAR void *worker(FAR void *arg)
{
  FAR struct worker_s *w = arg;
  FAR struct aiocb *cb;
  FAR uint8_t *buf;
  int block;
  int err;
  int i;
  int j;

  for (i = 0; i < NBLOCKS; i += NDEPTH)
    {
      for (j = 0; j < NDEPTH; j++)
        {
          block = (i + NDEPTH - 1 - j) * NTHREADS + w->id;
          cb    = &g_cb[w->id * NDEPTH + j];
          buf   = g_buf[w->id * NDEPTH + j];
          aiotl_init(cb, w->fd, buf, w->len, (off_t)block * w->len);
          if (w->op == LIO_WRITE)
            {
              aiotl_fill(buf, w->len, block);
              buf[0] = block;
              err = aio_write(cb);
            }
          else
            {
              memset(buf, 0, w->len);
              err = aio_read(cb);
            }

          if (err < 0)
            {
              w->err = errno;
              return NULL;
            }
        }

      for (j = 0; j < NDEPTH; j++)
        {
          block = (i + NDEPTH - 1 - j) * NTHREADS + w->id;
          cb    = &g_cb[w->id * NDEPTH + j];
          buf   = g_buf[w->id * NDEPTH + j];
          err   = aiotl_wait(cb, AIOTL_WAIT * 1000);
          if (err != 0)
            {
              w->err = err;
              return NULL;
            }

          if (aio_return(cb) != (ssize_t)w->len)
            {
              w->bad++;
            }
          else if (w->op == LIO_READ)
            {
              if (buf[0] != block)
                {
                  w->bad++;
                }
              else
                {
                  buf[0] = (uint8_t)(block * 17 + 1);
                  w->bad += !aiotl_match(buf, w->len, block);
                }
            }
        }
    }

  return NULL;
}

/* Run the workers; return the first error, -1 for wrong results or 0 */

static int workers(int fd, int op, size_t len)
{
  int ret = 0;
  int i;

  for (i = 0; i < NTHREADS; i++)
    {
      memset(&g_worker[i], 0, sizeof(g_worker[i]));
      g_worker[i].fd  = fd;
      g_worker[i].id  = i;
      g_worker[i].op  = op;
      g_worker[i].len = len;
      if (aiotl_thread(&g_worker[i].thread, worker, &g_worker[i]) != 0)
        {
          g_worker[i].thread = 0;
          g_worker[i].err    = ENOMEM;
        }
    }

  for (i = 0; i < NTHREADS; i++)
    {
      if (g_worker[i].thread != 0)
        {
          pthread_join(g_worker[i].thread, NULL);
        }

      if (g_worker[i].err != 0)
        {
          ret = g_worker[i].err;
        }
      else if (g_worker[i].bad != 0 && ret == 0)
        {
          ret = -1;
        }
    }

  return ret;
}

/* Read the file with read() and count the records that are not intact or
 * not where they belong ('any': they may be anywhere, but only once)
 */

static int file_bad(FAR const char *path, size_t len, bool any)
{
  static uint8_t seen[TOTAL];
  FAR uint8_t *buf = g_buf[AIOTL_NCB - 1];
  uint8_t first;
  int bad = 0;
  int fd;
  int i;

  memset(seen, 0, sizeof(seen));
  fd = open(path, O_RDONLY);
  for (i = 0; i < TOTAL; i++)
    {
      if (read(fd, buf, len) != (ssize_t)len)
        {
          bad++;
          continue;
        }

      first = buf[0];
      if (first >= TOTAL || seen[first] || (!any && first != i))
        {
          bad++;
          continue;
        }

      seen[first] = 1;
      buf[0]      = (uint8_t)(first * 17 + 1);
      bad        += !aiotl_match(buf, len, first);
    }

  if (read(fd, buf, 1) != 0)
    {
      bad++;
    }

  close(fd);
  return bad;
}

/* Complete the reads of case_full() when a submission blocks */

static FAR void *feeder(FAR void *arg)
{
  struct timespec ts;
  int i;

  clock_gettime(CLOCK_REALTIME, &ts);
  ts.tv_sec += 3;
  if (sem_timedwait(&g_submitted, &ts) < 0)
    {
      g_late = true;
    }

  for (i = 0; i < NFULL; i++)
    {
      write(g_pipe[0][1], "x", 1);
    }

  return NULL;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* Many requests of many threads at different offsets of one file */

int case_offsets(int argc, FAR char **argv)
{
  int fd;
  int i;
  int ret;

  for (i = 0; i < NROUNDS; i++)
    {
      fd = aiotl_open(AIOTL_FILE, O_RDWR);
      CHECK(fd >= 0, "open %d", errno);
      ret = workers(fd, LIO_WRITE, AIOTL_BLOCK);
      CHECK(ret == 0, "round %d write %d", i, ret);
      ret = file_bad(AIOTL_FILE, AIOTL_BLOCK, false);
      CHECK(ret == 0, "round %d misplaced written blocks: %d", i, ret);
      ret = workers(fd, LIO_READ, AIOTL_BLOCK);
      CHECK(ret != -1, "round %d misplaced read blocks: %d", i,
            g_worker[0].bad + g_worker[1].bad + g_worker[2].bad +
            g_worker[3].bad);
      CHECK(ret == 0, "round %d read %d", i, ret);
      close(fd);
    }

  return EXIT_SUCCESS;
}

/* O_APPEND: every record is in the file once and in one piece */

int case_append(int argc, FAR char **argv)
{
  int fd;
  int i;
  int ret;

  for (i = 0; i < NROUNDS; i++)
    {
      fd = aiotl_open(AIOTL_FILE, O_WRONLY | O_APPEND);
      CHECK(fd >= 0, "open %d", errno);
      ret = workers(fd, LIO_WRITE, RECORD);
      close(fd);
      CHECK(ret == 0, "round %d write %d", i, ret);
      ret = file_bad(AIOTL_FILE, RECORD, true);
      CHECK(ret == 0, "round %d damaged records: %d", i, ret);
    }

  return EXIT_SUCCESS;
}

/* A read that starts before, at and after the end of the file */

int case_eof(int argc, FAR char **argv)
{
  static const int expect[3] =
  {
    5, 0, 0
  };

  int err;
  int fd;
  int i;
  ssize_t ret;

  fd = aiotl_open(AIOTL_FILE, O_RDWR);
  CHECK(fd >= 0, "open %d", errno);
  aiotl_fill(g_buf[3], 100, 1);
  CHECK(write(fd, g_buf[3], 100) == 100, "write %d", errno);

  aiotl_init(&g_cb[0], fd, g_buf[0], 64, 95);
  aiotl_init(&g_cb[1], fd, g_buf[1], 64, 100);
  aiotl_init(&g_cb[2], fd, g_buf[2], 64, 200);
  for (i = 0; i < 3; i++)
    {
      CHECK(aio_read(&g_cb[i]) == 0, "aio_read %d: %d", i, errno);
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "aio_error %d: %d", i, err);
      ret = aio_return(&g_cb[i]);
      CHECK(ret == expect[i], "aio_return %d: %zd", i, ret);
    }

  CHECK(memcmp(g_buf[0], &g_buf[3][95], 5) == 0, "data");
  close(fd);
  return EXIT_SUCCESS;
}

/* A read of an empty pipe waits for the data of an aio_write() */

int case_pipe(int argc, FAR char **argv)
{
  struct timespec start;
  unsigned int ms;
  int err;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  aiotl_fill(g_buf[1], 100, 7);
  aiotl_init(&g_cb[0], g_pipe[0][0], g_buf[0], 100, 4096);
  aiotl_init(&g_cb[1], g_pipe[0][1], g_buf[1], 100, 8192);

  clock_gettime(CLOCK_MONOTONIC, &start);
  CHECK(aio_read(&g_cb[0]) == 0, "aio_read %d", errno);
  ms = aiotl_elapsed(&start);
  CHECK(ms < 1000, "aio_read took %u ms", ms);
  err = aiotl_wait(&g_cb[0], 200);
  CHECK(err == EINPROGRESS, "aio_error of the empty pipe %d", err);

  CHECK(aio_write(&g_cb[1]) == 0, "aio_write %d", errno);
  err = aiotl_wait(&g_cb[1], AIOTL_WAIT * 1000);
  CHECK(err == 0, "write status %d", err);
  CHECK(aio_return(&g_cb[1]) == 100, "write return");
  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  CHECK(err == 0, "read status %d", err);
  CHECK(aio_return(&g_cb[0]) == 100, "read return");
  CHECK(aiotl_match(g_buf[0], 100, 7), "data");
  return EXIT_SUCCESS;
}

/* A write to a pipe without a reader */

int case_epipe(int argc, FAR char **argv)
{
  ssize_t ret;
  int err;

  signal(SIGPIPE, SIG_IGN);
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  close(g_pipe[0][0]);
  g_pipe[0][0] = -1;

  aiotl_init(&g_cb[0], g_pipe[0][1], g_buf[0], 10, 0);
  CHECK(aio_write(&g_cb[0]) == 0 || errno == EPIPE, "aio_write %d", errno);
  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  CHECK(err == EPIPE, "aio_error %d", err);
  ret = aio_return(&g_cb[0]);
  CHECK(ret == -1, "aio_return %zd", ret);
  return EXIT_SUCCESS;
}

#ifdef CONFIG_PSEUDOTERM
/* Both directions of a pseudo terminal, the reads wait for the data */

int case_pty(int argc, FAR char **argv)
{
  struct termios tio;
  int err;
  int fd[2];
  int i;

  CHECK(openpty(&fd[0], &fd[1], NULL, NULL, NULL) == 0, "openpty %d",
        errno);
  CHECK(tcgetattr(fd[1], &tio) == 0, "tcgetattr %d", errno);
  cfmakeraw(&tio);
  tio.c_cc[VMIN]  = 1;
  tio.c_cc[VTIME] = 0;
  CHECK(tcsetattr(fd[1], TCSANOW, &tio) == 0, "tcsetattr %d", errno);

  for (i = 0; i < 2; i++)
    {
      aiotl_init(&g_cb[i], fd[i], g_buf[i], 40, 0);
      CHECK(aio_read(&g_cb[i]) == 0, "aio_read %d: %d", i, errno);
    }

  err = aiotl_wait(&g_cb[0], 200);
  CHECK(err == EINPROGRESS, "master status without data %d", err);
  err = aio_error(&g_cb[1]);
  CHECK(err == EINPROGRESS, "slave status without data %d", err);

  for (i = 0; i < 2; i++)
    {
      aiotl_fill(g_buf[2 + i], 40, i);
      aiotl_init(&g_cb[2 + i], fd[1 - i], g_buf[2 + i], 40, 0);
      CHECK(aio_write(&g_cb[2 + i]) == 0, "aio_write %d: %d", i, errno);
      err = aiotl_wait(&g_cb[2 + i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "write %d status %d", i, err);
      CHECK(aio_return(&g_cb[2 + i]) == 40, "write %d return", i);
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "read %d status %d", i, err);

      /* A raw terminal read may return any part of the data */

      err = aio_return(&g_cb[i]);
      CHECK(err > 0 && err <= 40, "read %d return %d", i, err);
      CHECK(aiotl_match(g_buf[i], err, i), "read %d data", i);
    }

  close(fd[1]);
  close(fd[0]);
  return EXIT_SUCCESS;
}
#endif

/* No write queued before aio_fsync() is in progress when it is done */

int case_fsync(int argc, FAR char **argv)
{
  int nwrites = CONFIG_FS_NAIOC - 1;
  int err;
  int fd;
  int i;
  int j;

  for (i = 0; i < NSYNC; i++)
    {
      fd = aiotl_open(AIOTL_FILE, O_RDWR);
      CHECK(fd >= 0, "open %d", errno);
      for (j = 0; j < nwrites; j++)
        {
          aiotl_init(&g_cb[j], fd, g_buf[0], sizeof(g_buf) / 2, 0);
          CHECK(aio_write(&g_cb[j]) == 0, "aio_write %d", errno);
        }

      aiotl_init(&g_cb[nwrites], fd, NULL, 0, 0);
      CHECK(aio_fsync(O_SYNC, &g_cb[nwrites]) == 0, "aio_fsync %d", errno);
      while ((err = aio_error(&g_cb[nwrites])) == EINPROGRESS)
        {
          sched_yield();
        }

      CHECK(err == 0, "aio_fsync status %d", err);
      for (j = 0; j < nwrites; j++)
        {
          err = aio_error(&g_cb[j]);
          CHECK(err != EINPROGRESS, "write in progress after aio_fsync");
          CHECK(err == 0, "write status %d", err);
        }

      close(fd);
    }

  return EXIT_SUCCESS;
}

/* aio_fsync() of a pipe */

int case_fsync_pipe(int argc, FAR char **argv)
{
  int err;

  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  aiotl_init(&g_cb[0], g_pipe[0][1], NULL, 0, 0);
  if (aio_fsync(O_SYNC, &g_cb[0]) < 0)
    {
      CHECK(errno == EINVAL, "aio_fsync %d", errno);
      return EXIT_SUCCESS;
    }

  err = aiotl_wait(&g_cb[0], AIOTL_WAIT * 1000);
  CHECK(err == EINVAL, "aio_error %d", err);
  CHECK(aio_return(&g_cb[0]) == -1 && errno == EINVAL, "aio_return %d",
        errno);
  return EXIT_SUCCESS;
}

/* More requests in progress than there are containers */

int case_full(int argc, FAR char **argv)
{
  struct timespec start;
  pthread_t thread;
  int queued = 0;
  int err;
  int i;

  CHECK(NFULL <= AIOTL_NCB, "CONFIG_FS_NAIOC");
  CHECK(aiotl_pipe(0) == 0, "pipe %d", errno);
  sem_init(&g_submitted, 0, 0);
  g_late = false;
  CHECK(aiotl_thread(&thread, feeder, NULL) == 0, "pthread_create");

  clock_gettime(CLOCK_MONOTONIC, &start);
  for (i = 0; i < NFULL; i++)
    {
      aiotl_init(&g_cb[i], g_pipe[0][0], g_buf[i], 1, 0);
      if (aio_read(&g_cb[i]) < 0)
        {
          err = errno;
          sem_post(&g_submitted);
          CHECK(err == EAGAIN, "aio_read %d: %d", i, err);
          break;
        }

      queued++;
    }

  sem_post(&g_submitted);
  pthread_join(thread, NULL);
  for (i = 0; i < queued; i++)
    {
      err = aiotl_wait(&g_cb[i], AIOTL_WAIT * 1000);
      CHECK(err == 0, "status %d: %d", i, err);
    }

  CHECK(!g_late, "aio_read waits for another request");
  return EXIT_SUCCESS;
}
