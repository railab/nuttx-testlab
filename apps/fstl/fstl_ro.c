/****************************************************************************
 * apps/fstl/fstl_ro.c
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
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/crc32.h>

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FSTL_RO_CHUNK   100
#define FSTL_RO_THREADS 8
#define FSTL_RO_READS   64

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct fstl_rdconc_s
{
  FAR const char *path;
  off_t           size;
  uint32_t        seed;
  uint32_t        rand;
  int             ret;
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Read up to len bytes and check them against the pattern at offset.
 * Returns the number of bytes read, or a negated errno (EIO: wrong data).
 */

static ssize_t fstl_ro_read(int fd, off_t offset, size_t len, uint32_t seed)
{
  uint8_t buf[FSTL_RO_CHUNK];
  size_t done = 0;

  while (done < len)
    {
      ssize_t ret = read(fd, buf, len - done < sizeof(buf) ?
                                  len - done : sizeof(buf));

      if (ret < 0)
        {
          return -errno;
        }

      if (ret == 0)
        {
          break;
        }

      if (fstl_check(buf, ret, (uint32_t)(offset + done), seed) !=
          (size_t)ret)
        {
          return -EIO;
        }

      done += ret;
    }

  return done;
}

/* lseek(), which must return want and leave the offset there, then read
 * the pattern from there: FSTL_RO_CHUNK bytes, or less at the end of the
 * file.  Returns 0, or -1 after a FAIL verdict.
 */

static int fstl_ro_seek(FAR const char *check, int fd, off_t offset,
                        int whence, off_t want, off_t size, uint32_t seed)
{
  ssize_t expect = 0;
  ssize_t nread;
  off_t pos;
  off_t cur;

  errno = 0;
  pos = lseek(fd, offset, whence);
  if (pos != want)
    {
      printf("fstl: FAIL rdpos %s lseek=%lld want=%lld errno=%s\n", check,
             (long long)pos, (long long)want, fstl_errname(errno));
      return -1;
    }

  cur = lseek(fd, 0, SEEK_CUR);
  if (cur != want)
    {
      printf("fstl: FAIL rdpos %s offset=%lld want=%lld\n", check,
             (long long)cur, (long long)want);
      return -1;
    }

  if (want < size)
    {
      expect = size - want < FSTL_RO_CHUNK ? size - want : FSTL_RO_CHUNK;
    }

  nread = fstl_ro_read(fd, want, FSTL_RO_CHUNK, seed);
  if (nread != expect)
    {
      printf("fstl: FAIL rdpos %s at=%lld read=%zd want=%zd\n", check,
             (long long)want, nread, expect);
      return -1;
    }

  return OK;
}

/* A failing lseek() must give EINVAL and leave the offset alone */

static int fstl_ro_neg(int fd, off_t offset, int whence)
{
  off_t before = lseek(fd, 0, SEEK_CUR);
  off_t after;
  off_t pos;
  int errcode;

  errno   = 0;
  pos     = lseek(fd, offset, whence);
  errcode = errno;
  after   = lseek(fd, 0, SEEK_CUR);

  if (pos != (off_t)-1 || errcode != EINVAL || after != before)
    {
      printf("fstl: FAIL rdpos neg lseek=%lld errno=%s offset=%lld "
             "want=%lld\n", (long long)pos, fstl_errname(errcode),
             (long long)after, (long long)before);
      return -1;
    }

  return OK;
}

static int fstl_ro_pread(int fd, off_t size, uint32_t seed)
{
  uint8_t buf[FSTL_RO_CHUNK];
  off_t at[3];
  ssize_t ret;
  int i;

  at[0] = size / 2;
  at[1] = 0;
  at[2] = size - FSTL_RO_CHUNK;

  if (fstl_ro_read(fd, 0, 10, seed) != 10)
    {
      printf("fstl: FAIL rdpos pread first read\n");
      return -1;
    }

  for (i = 0; i < 3; i++)
    {
      ret = pread(fd, buf, sizeof(buf), at[i]);
      if (ret <= 0 ||
          fstl_check(buf, ret, (uint32_t)at[i], seed) != (size_t)ret)
        {
          printf("fstl: FAIL rdpos pread at=%lld ret=%zd errno=%s\n",
                 (long long)at[i], ret, fstl_errname(errno));
          return -1;
        }
    }

  ret = pread(fd, buf, sizeof(buf), size);
  if (ret != 0)
    {
      printf("fstl: FAIL rdpos pread end ret=%zd\n", ret);
      return -1;
    }

  /* The file offset is still behind the first read */

  ret = fstl_ro_read(fd, 10, 50, seed);
  if (ret != 50)
    {
      printf("fstl: FAIL rdpos pread offset ret=%zd\n", ret);
      return -1;
    }

  return OK;
}

/* Both descriptors of a dup() share one file offset */

static int fstl_ro_dup(int fd, uint32_t seed)
{
  ssize_t first;
  ssize_t second;
  ssize_t third;
  int fd2;

  first = fstl_ro_read(fd, 0, 70, seed);
  fd2   = dup(fd);
  if (fd2 < 0)
    {
      printf("fstl: FAIL rdpos dup errno=%s\n", fstl_errname(errno));
      return -1;
    }

  second = fstl_ro_read(fd2, 70, 90, seed);
  close(fd2);
  third = fstl_ro_read(fd, 160, 40, seed);

  if (first != 70 || second != 90 || third != 40)
    {
      printf("fstl: FAIL rdpos dup read=%zd,%zd,%zd want=70,90,40\n",
             first, second, third);
      return -1;
    }

  return OK;
}

static FAR void *fstl_rdconc_thread(FAR void *arg)
{
  FAR struct fstl_rdconc_s *job = arg;
  ssize_t ret = OK;
  int fd;
  int i;

  fd = open(job->path, O_RDONLY);
  if (fd < 0)
    {
      job->ret = -errno;
      return NULL;
    }

  for (i = 0; i < FSTL_RO_READS; i++)
    {
      off_t pos;

      job->rand = job->rand * 1103515245 + 12345;
      pos       = (off_t)((job->rand >> 8) % (job->size - FSTL_RO_CHUNK));

      if (lseek(fd, pos, SEEK_SET) != pos)
        {
          ret = -ESPIPE;
          break;
        }

      ret = fstl_ro_read(fd, pos, FSTL_RO_CHUNK, job->seed);
      if (ret != FSTL_RO_CHUNK)
        {
          ret = ret < 0 ? ret : -EIO;
          break;
        }
    }

  close(fd);
  job->ret = ret < 0 ? (int)ret : OK;
  return NULL;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* crc <path>: read the file to its end; its size and CRC-32 (the one of
 * zlib and ZIP).
 */

int fstl_crc(FAR const char *path, FAR const struct fstl_opts_s *opts)
{
  uint32_t crc = 0xffffffff;
  long long size = 0;
  FAR uint8_t *buf;
  ssize_t ret;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL crc open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  buf = malloc(opts->bufsize);
  if (buf == NULL)
    {
      printf("fstl: FAIL crc malloc\n");
      close(fd);
      return -1;
    }

  while ((ret = read(fd, buf, opts->bufsize)) > 0)
    {
      crc   = crc32part(buf, ret, crc);
      size += ret;
    }

  if (ret < 0)
    {
      printf("fstl: FAIL crc read at=%lld errno=%s\n", size,
             fstl_errname(errno));
    }
  else
    {
      printf("fstl: PASS crc size=%lld crc=%08lx\n", size,
             (unsigned long)(crc ^ 0xffffffff));
    }

  free(buf);
  close(fd);
  return ret < 0 ? -1 : OK;
}

/* rdpos <case> <path> <size>: file offsets of a pattern file that is only
 * read; size is at least 400.
 */

int fstl_rdpos(FAR const char *check, FAR const char *path, off_t size,
               FAR const struct fstl_opts_s *opts)
{
  uint32_t seed = opts->seed;
  int ret = -1;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0 || size < 4 * FSTL_RO_CHUNK)
    {
      printf("fstl: FAIL rdpos %s open errno=%s\n", check,
             fstl_errname(errno));
      if (fd >= 0)
        {
          close(fd);
        }

      return -1;
    }

  if (strcmp(check, "set") == 0)
    {
      /* Forward, backward, to the start, to the last byte, to the end */

      if (fstl_ro_seek(check, fd, size / 2, SEEK_SET, size / 2, size,
                       seed) == 0 &&
          fstl_ro_seek(check, fd, size / 3, SEEK_SET, size / 3, size,
                       seed) == 0 &&
          fstl_ro_seek(check, fd, 0, SEEK_SET, 0, size, seed) == 0 &&
          fstl_ro_seek(check, fd, size - 1, SEEK_SET, size - 1, size,
                       seed) == 0)
        {
          ret = fstl_ro_seek(check, fd, size, SEEK_SET, size, size, seed);
        }
    }
  else if (strcmp(check, "cur") == 0)
    {
      /* Each successful check reads FSTL_RO_CHUNK bytes */

      if (fstl_ro_seek(check, fd, 7, SEEK_CUR, 7, size, seed) == 0 &&
          fstl_ro_seek(check, fd, 13, SEEK_CUR, 20 + FSTL_RO_CHUNK, size,
                       seed) == 0)
        {
          ret = fstl_ro_seek(check, fd, -2 * FSTL_RO_CHUNK, SEEK_CUR, 20,
                             size, seed);
        }
    }
  else if (strcmp(check, "end") == 0)
    {
      if (fstl_ro_seek(check, fd, 0, SEEK_END, size, size, seed) == 0 &&
          fstl_ro_seek(check, fd, -1, SEEK_END, size - 1, size,
                       seed) == 0)
        {
          ret = fstl_ro_seek(check, fd, -size, SEEK_END, 0, size, seed);
        }
    }
  else if (strcmp(check, "beyond") == 0)
    {
      /* Past the end, then back into the file */

      if (fstl_ro_seek(check, fd, size + 1000, SEEK_SET, size + 1000, size,
                       seed) == 0)
        {
          ret = fstl_ro_seek(check, fd, size - 50, SEEK_SET, size - 50,
                             size, seed);
        }
    }
  else if (strcmp(check, "neg") == 0)
    {
      if (fstl_ro_read(fd, 0, 30, seed) == 30 &&
          fstl_ro_neg(fd, -1, SEEK_SET) == 0)
        {
          ret = fstl_ro_neg(fd, -31, SEEK_CUR);
        }
    }
  else if (strcmp(check, "pread") == 0)
    {
      ret = fstl_ro_pread(fd, size, seed);
    }
  else if (strcmp(check, "dup") == 0)
    {
      ret = fstl_ro_dup(fd, seed);
    }
  else
    {
      printf("fstl: FAIL rdpos case %s\n", check);
    }

  close(fd);
  if (ret == OK)
    {
      printf("fstl: PASS rdpos %s\n", check);
    }

  return ret;
}

/* rdconc <path> <size>: -n threads, each with its own descriptor, read
 * the pattern at pseudo-random offsets at the same time.
 */

int fstl_rdconc(FAR const char *path, off_t size,
                FAR const struct fstl_opts_s *opts)
{
  struct fstl_rdconc_s jobs[FSTL_RO_THREADS];
  pthread_t threads[FSTL_RO_THREADS];
  int nthreads = opts->count < 0 ? 4 : (int)opts->count;
  pthread_attr_t attr;
  int failed = 0;
  int started;
  int i;

  if (nthreads < 1 || nthreads > FSTL_RO_THREADS || size <= FSTL_RO_CHUNK)
    {
      printf("fstl: FAIL rdconc args\n");
      return -1;
    }

  pthread_attr_init(&attr);
  pthread_attr_setstacksize(&attr, CONFIG_TESTLAB_FSTL_STACKSIZE);

  for (started = 0; started < nthreads; started++)
    {
      jobs[started].path = path;
      jobs[started].size = size;
      jobs[started].seed = opts->seed;
      jobs[started].rand = started + 1;
      jobs[started].ret  = -EINVAL;

      if (pthread_create(&threads[started], &attr, fstl_rdconc_thread,
                         &jobs[started]) != 0)
        {
          break;
        }
    }

  pthread_attr_destroy(&attr);

  for (i = 0; i < started; i++)
    {
      pthread_join(threads[i], NULL);
      if (jobs[i].ret < 0)
        {
          printf("fstl: rdconc thread=%d errno=%s\n", i,
                 fstl_errname(-jobs[i].ret));
          failed++;
        }
    }

  printf("fstl: %s rdconc n=%d started=%d failed=%d\n",
         started == nthreads && failed == 0 ? "PASS" : "FAIL", nthreads,
         started, failed);
  return started == nthreads && failed == 0 ? OK : -1;
}

/* busy <mnt> <path> <size>: umount() of mnt while <path> on it is open
 * fails with EBUSY, the open file reads on; after close() it succeeds.
 */

int fstl_busy(FAR const char *mnt, FAR const char *path, off_t size,
              FAR const struct fstl_opts_s *opts)
{
  ssize_t first;
  ssize_t rest;
  int errcode;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL busy open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  first   = fstl_ro_read(fd, 0, size / 2, opts->seed);
  errcode = umount(mnt) < 0 ? errno : 0;
  rest    = fstl_ro_read(fd, size / 2, size, opts->seed);
  close(fd);

  if (errcode != EBUSY || first != size / 2 || rest != size - size / 2)
    {
      printf("fstl: FAIL busy umount errno=%s want=EBUSY read=%zd,%zd\n",
             fstl_errname(errcode), first, rest);
      return -1;
    }

  if (umount(mnt) < 0)
    {
      printf("fstl: FAIL busy closed errno=%s\n", fstl_errname(errno));
      return -1;
    }

  printf("fstl: PASS busy\n");
  return OK;
}
