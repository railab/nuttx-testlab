/****************************************************************************
 * apps/fstl/fstl_flash.c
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
#include <nuttx/config.h>

#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <nuttx/fs/fs.h>
#include <nuttx/fs/ioctl.h>

#ifdef CONFIG_FS_NXFFS
#  include <nuttx/fs/nxffs.h>
#endif

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FSTL_SECOND_MS 500  /* A second writer must stay blocked that long */

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct fstl_second_s
{
  FAR const char *path;
  sem_t           opened;
  sem_t           close;
  off_t           size;
  uint32_t        seed;
  int             ret;
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int fstl_bad(FAR const char *check, FAR const char *step)
{
  printf("fstl: FAIL %s %s errno=%s\n", check, step, fstl_errname(errno));
  return -1;
}

/* Create path with size pattern bytes, on the media when this returns if
 * the file system has fsync() for the file.
 */

static int fstl_create(FAR const char *path, off_t size, uint32_t seed)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  int ret;
  int fd;

  fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      return -errno;
    }

  ret = fstl_putall(fd, buf, 0, size, seed);
  if (ret >= 0 && fsync(fd) < 0 && errno != EINVAL)
    {
      ret = -errno;
    }

  if (close(fd) < 0 && ret >= 0)
    {
      ret = -errno;
    }

  return ret;
}

/* Return OK if path is exactly size pattern bytes */

static int fstl_whole(FAR const char *path, off_t size, uint32_t seed)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  struct stat st;
  off_t good;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return -errno;
    }

  if (fstat(fd, &st) < 0)
    {
      good = -errno;
    }
  else
    {
      good = fstl_getall(fd, buf, size, seed);
    }

  close(fd);
  if (good < 0)
    {
      return (int)good;
    }

  return good == size && st.st_size == size ? OK : -EIO;
}

/* Return the offset of the first byte of fd, read from its start, that is
 * not the pattern of seed, except from..to where it is the pattern of
 * inner, or zeros if zero is true.  -1 is a read error.
 */

static off_t fstl_ranges(int fd, off_t size, off_t from, off_t to,
                         uint32_t seed, uint32_t inner, bool zero)
{
  uint8_t want[FSTL_PL_BUFSIZE];
  uint8_t got[FSTL_PL_BUFSIZE];
  off_t pos = 0;

  if (lseek(fd, 0, SEEK_SET) != 0)
    {
      return -1;
    }

  while (pos < size)
    {
      off_t end = pos < from ? from : pos < to ? to : size;
      size_t len;
      ssize_t ret;
      ssize_t i;

      end = end < size ? end : size;
      len = end - pos < FSTL_PL_BUFSIZE ? end - pos : FSTL_PL_BUFSIZE;
      ret = read(fd, got, len);
      if (ret < 0)
        {
          return -1;
        }

      if (ret == 0)
        {
          return pos;
        }

      if (pos >= from && pos < to)
        {
          fstl_fill(want, ret, (uint32_t)pos, inner);
          if (zero)
            {
              memset(want, 0, ret);
            }
        }
      else
        {
          fstl_fill(want, ret, (uint32_t)pos, seed);
        }

      for (i = 0; i < ret; i++)
        {
          if (got[i] != want[i])
            {
              return pos + i;
            }
        }

      pos += ret;
    }

  return pos;
}

/* Write len pattern bytes at offset, chunk bytes with each write() */

static int fstl_over(int fd, off_t offset, off_t len, size_t chunk,
                     uint32_t seed)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  off_t end = offset + len;

  while (offset < end)
    {
      size_t n = end - offset < (off_t)chunk ? end - offset : chunk;
      ssize_t ret;

      fstl_fill(buf, n, (uint32_t)offset, seed);
      ret = write(fd, buf, n);
      if (ret != (ssize_t)n)
        {
          printf("fstl: FAIL patch write pos=%lld ret=%zd want=%zu "
                 "errno=%s\n", (long long)offset, ret, n,
                 fstl_errname(ret < 0 ? errno : 0));
          return -1;
        }

      offset += n;
    }

  return OK;
}

static FAR void *fstl_second_thread(FAR void *arg)
{
  FAR struct fstl_second_s *job = arg;
  uint8_t buf[FSTL_PL_BUFSIZE];
  int fd;

  fd = open(job->path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  job->ret = fd < 0 ? -errno : OK;
  sem_post(&job->opened);
  if (fd >= 0)
    {
      sem_wait(&job->close);
      job->ret = fstl_putall(fd, buf, 0, job->size, job->seed);
      if (close(fd) < 0 && job->ret >= 0)
        {
          job->ret = -errno;
        }
    }

  return NULL;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

#ifdef CONFIG_FS_NXFFS

/* nxinit <mtd>: give an MTD device to NXFFS, as board code does before the
 * volume is mounted.  NXFFS reads its state from the FLASH again.
 */

int fstl_nxinit(FAR const char *mtd)
{
  FAR struct inode *inode;
  int ret;

  ret = find_mtddriver(mtd, &inode);
  if (ret < 0)
    {
      errno = -ret;
      return fstl_bad("nxinit", "find_mtddriver");
    }

  ret = nxffs_initialize(inode->u.i_mtd);
  close_mtddriver(inode);
  if (ret < 0)
    {
      errno = -ret;
      return fstl_bad("nxinit", "nxffs_initialize");
    }

  printf("fstl: PASS nxinit\n");
  return OK;
}
#endif

/* volctl <path> <reformat|optimize|integrity> <arg> <expect>: a volume
 * ioctl through a file or the mount point directory.
 */

int fstl_volctl(FAR const char *path, FAR const char *cmd,
                unsigned long arg, FAR const char *expect)
{
  int errcode = 0;
  int req;
  int fd;

  if (strcmp(cmd, "reformat") == 0)
    {
      req = FIOC_REFORMAT;
    }
  else if (strcmp(cmd, "optimize") == 0)
    {
      req = FIOC_OPTIMIZE;
    }
  else if (strcmp(cmd, "integrity") == 0)
    {
      req = FIOC_INTEGRITY;
    }
  else
    {
      errno = EINVAL;
      return fstl_bad("volctl", cmd);
    }

  fd = open(path, O_RDONLY | O_DIRECTORY);
  if (fd < 0)
    {
      fd = open(path, O_RDONLY);
    }

  if (fd < 0)
    {
      return fstl_bad("volctl", "open");
    }

  if (ioctl(fd, req, arg) < 0)
    {
      errcode = errno;
    }

  close(fd);
  return fstl_expect("volctl", cmd, errcode, expect);
}

/* patch <path> <size> <offset> <len>: overwrite a part of a file, -b bytes
 * at a time.  With -a the file is there already and is only checked.
 */

int fstl_patch(FAR const char *path, off_t size, off_t offset, off_t len,
               FAR const struct fstl_opts_s *opts)
{
  size_t chunk = opts->bufsize < FSTL_PL_BUFSIZE ?
                 opts->bufsize : FSTL_PL_BUFSIZE;
  struct stat st;
  off_t good;
  int ret;
  int fd;

  if (!opts->append)
    {
      ret = fstl_create(path, size, opts->seed);
      if (ret < 0)
        {
          errno = -ret;
          return fstl_bad("patch", "create");
        }

      fd = open(path, O_RDWR);
      if (fd < 0)
        {
          return fstl_bad("patch", "open");
        }

      if (lseek(fd, offset, SEEK_SET) != offset)
        {
          fstl_bad("patch", "lseek");
          close(fd);
          return -1;
        }

      if (fstl_over(fd, offset, len, chunk, opts->seed + 1) < 0)
        {
          close(fd);
          return -1;
        }
    }
  else
    {
      fd = open(path, O_RDONLY);
      if (fd < 0)
        {
          return fstl_bad("patch", "open");
        }
    }

  good = fstl_ranges(fd, size, offset, offset + len, opts->seed,
                     opts->seed + 1, false);
  ret = fstat(fd, &st);
  close(fd);
  if (ret < 0 || st.st_size != size || good != size)
    {
      printf("fstl: FAIL patch size=%lld good=%lld want=%lld\n",
             ret < 0 ? -1ll : (long long)st.st_size, (long long)good,
             (long long)size);
      return -1;
    }

  printf("fstl: PASS patch size=%lld\n", (long long)size);
  return OK;
}

/* gap <path> <size> <gap>: write size bytes, seek gap bytes past the end,
 * write size bytes; the gap reads as zeros.
 */

int fstl_gap(FAR const char *path, off_t size, off_t gap,
             FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  off_t total = size + gap + size;
  struct stat st;
  off_t good;
  int ret;
  int fd;

  fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      return fstl_bad("gap", "open");
    }

  ret = fstl_putall(fd, buf, 0, size, opts->seed);
  if (ret < 0)
    {
      errno = -ret;
      fstl_bad("gap", "write");
      goto errout;
    }

  if (lseek(fd, gap, SEEK_CUR) != size + gap)
    {
      fstl_bad("gap", "lseek");
      goto errout;
    }

  /* The seek alone does not extend the file */

  if (fstat(fd, &st) < 0 || st.st_size != size)
    {
      fstl_bad("gap", "extended");
      goto errout;
    }

  ret = fstl_putall(fd, buf, size + gap, size, opts->seed);
  if (ret < 0)
    {
      errno = -ret;
      fstl_bad("gap", "write2");
      goto errout;
    }

  good = fstl_ranges(fd, total, size, size + gap, opts->seed, 0, true);
  if (fstat(fd, &st) < 0 || st.st_size != total || good != total)
    {
      printf("fstl: FAIL gap size=%lld good=%lld want=%lld\n",
             (long long)st.st_size, (long long)good, (long long)total);
      goto errout;
    }

  close(fd);
  printf("fstl: PASS gap size=%lld\n", (long long)total);
  return OK;

errout:
  close(fd);
  return -1;
}

/* resize <path> <old> <new>: create a file of old bytes and set its size
 * to new with truncate(); it keeps its data up to the smaller size, the
 * rest is zeros.
 */

int fstl_resize(FAR const char *path, off_t old, off_t new,
                FAR const struct fstl_opts_s *opts)
{
  struct stat st;
  off_t good;
  int ret;
  int fd;

  ret = fstl_create(path, old, opts->seed);
  if (ret < 0)
    {
      errno = -ret;
      return fstl_bad("resize", "create");
    }

  if (truncate(path, new) < 0)
    {
      return fstl_bad("resize", "truncate");
    }

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return fstl_bad("resize", "open");
    }

  good = fstl_ranges(fd, new, old < new ? old : new, new, opts->seed, 0,
                     true);
  ret = fstat(fd, &st);
  close(fd);
  if (ret < 0 || st.st_size != new || good != new)
    {
      printf("fstl: FAIL resize size=%lld good=%lld want=%lld\n",
             ret < 0 ? -1ll : (long long)st.st_size, (long long)good,
             (long long)new);
      return -1;
    }

  printf("fstl: PASS resize size=%lld\n", (long long)new);
  return OK;
}

/* seekcur <path> <size>: the offset after each write() of -b bytes is the
 * number of bytes written so far.
 */

int fstl_seekcur(FAR const char *path, off_t size,
                 FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  size_t chunk = opts->bufsize < sizeof(buf) ? opts->bufsize : sizeof(buf);
  off_t done;
  off_t pos;
  int fd;

  fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      return fstl_bad("seekcur", "open");
    }

  for (done = 0; done < size; done += chunk)
    {
      fstl_fill(buf, chunk, (uint32_t)done, opts->seed);
      if (write(fd, buf, chunk) != (ssize_t)chunk)
        {
          fstl_bad("seekcur", "write");
          close(fd);
          return -1;
        }

      pos = lseek(fd, 0, SEEK_CUR);
      if (pos != done + (off_t)chunk)
        {
          printf("fstl: FAIL seekcur pos=%lld want=%lld\n", (long long)pos,
                 (long long)done + (long long)chunk);
          close(fd);
          return -1;
        }
    }

  if (close(fd) < 0)
    {
      return fstl_bad("seekcur", "close");
    }

  printf("fstl: PASS seekcur size=%lld\n", (long long)done);
  return OK;
}

/* unlopen <path>: unlink() of an open file removes the name; the data stays
 * readable until the last close, also while a new file has the name.
 */

int fstl_unlopen(FAR const char *path)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  FAR const char *step = "create";
  struct stat st;
  int ret;
  int fd = -1;

  ret = fstl_create(path, 3000, 1);
  if (ret < 0)
    {
      goto errout;
    }

  step = "open";
  ret = fd = open(path, O_RDONLY);
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "read";
  ret = fstl_getall(fd, buf, 1000, 1) == 1000 ? OK : -EIO;
  if (ret < 0)
    {
      goto errout;
    }

  step = "unlink";
  ret = unlink(path);
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "name";
  ret = stat(path, &st);
  if (ret == 0 || errno != ENOENT)
    {
      ret = ret == 0 ? -EEXIST : -errno;
      goto errout;
    }

  step = "new";
  ret = fstl_create(path, 2000, 2);
  if (ret < 0)
    {
      goto errout;
    }

  step = "old-data";
  ret = lseek(fd, 0, SEEK_SET) == 0 &&
        fstl_getall(fd, buf, 3000, 1) == 3000 ? OK : -EIO;
  if (ret < 0)
    {
      goto errout;
    }

  step = "close";
  ret = close(fd);
  fd = -1;
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "new-data";
  ret = fstl_whole(path, 2000, 2);
  if (ret < 0)
    {
      goto errout;
    }

  printf("fstl: PASS unlopen\n");
  return OK;

errout:
  if (fd >= 0)
    {
      close(fd);
    }

  errno = -ret;
  return fstl_bad("unlopen", step);
}

/* renopen <old> <new>: rename() of an open file; the descriptor goes on
 * reading and writing the same file.
 */

int fstl_renopen(FAR const char *old, FAR const char *new)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  FAR const char *step = "create";
  int ret;
  int fd = -1;

  ret = fstl_create(old, 3000, 3);
  if (ret < 0)
    {
      goto errout;
    }

  step = "open";
  ret = fd = open(old, O_RDWR);
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "read";
  ret = fstl_getall(fd, buf, 1000, 3) == 1000 ? OK : -EIO;
  if (ret < 0)
    {
      goto errout;
    }

  step = "rename";
  ret = rename(old, new);
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "read2";
  ret = lseek(fd, 0, SEEK_SET) == 0 &&
        fstl_getall(fd, buf, 3000, 3) == 3000 ? OK : -EIO;
  if (ret < 0)
    {
      goto errout;
    }

  step = "write";
  ret = fstl_putall(fd, buf, 3000, 1000, 3);
  if (ret < 0)
    {
      goto errout;
    }

  step = "close";
  ret = close(fd);
  fd = -1;
  if (ret < 0)
    {
      ret = -errno;
      goto errout;
    }

  step = "new-data";
  ret = fstl_whole(new, 4000, 3);
  if (ret < 0)
    {
      goto errout;
    }

  printf("fstl: PASS renopen\n");
  return OK;

errout:
  if (fd >= 0)
    {
      close(fd);
    }

  errno = -ret;
  return fstl_bad("renopen", step);
}

/* fillvol <dir> <size>: create files f0, f1, ... of size bytes until the
 * volume is full (at most -n files).  The file that does not fit is
 * removed.  File i holds the pattern of seed i + 1.
 */

int fstl_fillvol(FAR const char *dir, off_t size,
                 FAR const struct fstl_opts_s *opts)
{
  char path[PATH_MAX];
  int ret = OK;
  long n;

  for (n = 0; opts->count < 0 || n < opts->count; n++)
    {
      snprintf(path, sizeof(path), "%s/f%ld", dir, n);
      ret = fstl_create(path, size, n + 1);
      if (ret < 0)
        {
          unlink(path);
          break;
        }
    }

  printf("fstl: %s fillvol n=%ld errno=%s\n",
         ret == OK || ret == -ENOSPC ? "PASS" : "FAIL", n,
         fstl_errname(-ret));
  return ret == OK || ret == -ENOSPC ? OK : -1;
}

/* chkvol <dir> <size>: the first -n files of fillvol are whole */

int fstl_chkvol(FAR const char *dir, off_t size,
                FAR const struct fstl_opts_s *opts)
{
  char path[PATH_MAX];
  long n;
  int ret;

  for (n = 0; n < opts->count; n++)
    {
      snprintf(path, sizeof(path), "%s/f%ld", dir, n);
      ret = fstl_whole(path, size, n + 1);
      if (ret < 0)
        {
          printf("fstl: FAIL chkvol f%ld errno=%s\n", n,
                 fstl_errname(-ret));
          return -1;
        }
    }

  printf("fstl: PASS chkvol n=%ld\n", n);
  return OK;
}

/* fillone <path>: append -b bytes at a time to one file until the volume is
 * full.  The file holds what the write() calls reported as written.
 */

int fstl_fillone(FAR const char *path, FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  size_t chunk = opts->bufsize < sizeof(buf) ? opts->bufsize : sizeof(buf);
  off_t done = 0;
  ssize_t nwritten;
  struct stat st;
  int errcode;
  int ret;
  int fd;

  fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      return fstl_bad("fillone", "open");
    }

  for (; ; )
    {
      fstl_fill(buf, chunk, (uint32_t)done, opts->seed);
      nwritten = write(fd, buf, chunk);
      if (nwritten <= 0)
        {
          break;
        }

      done += nwritten;
    }

  errcode = nwritten < 0 ? errno : 0;
  if (close(fd) < 0)
    {
      return fstl_bad("fillone", "close");
    }

  if (errcode != ENOSPC)
    {
      printf("fstl: FAIL fillone write size=%lld errno=%s want=ENOSPC\n",
             (long long)done, fstl_errname(errcode));
      return -1;
    }

  ret = fstl_whole(path, done, opts->seed);
  if (ret < 0)
    {
      st.st_size = -1;
      stat(path, &st);
      printf("fstl: FAIL fillone data written=%lld st_size=%lld errno=%s\n",
             (long long)done, (long long)st.st_size, fstl_errname(-ret));
      return -1;
    }

  printf("fstl: PASS fillone size=%lld\n", (long long)done);
  return OK;
}

/* rewrite <path> <size> <count>: replace the contents of a file with
 * O_TRUNC again and again and check each version.
 */

int fstl_rewrite(FAR const char *path, off_t size, int count)
{
  int ret;
  int i;

  for (i = 1; i <= count; i++)
    {
      ret = fstl_create(path, size, i);
      if (ret < 0)
        {
          printf("fstl: FAIL rewrite write n=%d errno=%s\n", i,
                 fstl_errname(-ret));
          return -1;
        }

      ret = fstl_whole(path, size, i);
      if (ret < 0)
        {
          printf("fstl: FAIL rewrite data n=%d errno=%s\n", i,
                 fstl_errname(-ret));
          return -1;
        }
    }

  printf("fstl: PASS rewrite n=%d\n", count);
  return OK;
}

/* twowr <path1> <path2> <size>: a second open() for writing blocks until
 * the first writer closes its file.
 */

int fstl_twowr(FAR const char *path1, FAR const char *path2, off_t size)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  struct fstl_second_s job;
  FAR const char *step = "write";
  struct timespec ts;
  pthread_attr_t attr;
  pthread_t thread;
  bool early;
  int ret;
  int fd;

  fd = open(path1, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fd < 0)
    {
      return fstl_bad("twowr", "open");
    }

  memset(&job, 0, sizeof(job));
  job.path = path2;
  job.size = size;
  job.seed = 2;
  sem_init(&job.opened, 0, 0);
  sem_init(&job.close, 0, 0);

  ret = fstl_putall(fd, buf, 0, size / 2, 1);
  if (ret < 0)
    {
      close(fd);
      goto errout;
    }

  step = "pthread_create";
  pthread_attr_init(&attr);
  pthread_attr_setstacksize(&attr, CONFIG_TESTLAB_FSTL_STACKSIZE);
  ret = -pthread_create(&thread, &attr, fstl_second_thread, &job);
  pthread_attr_destroy(&attr);
  if (ret < 0)
    {
      close(fd);
      goto errout;
    }

  clock_gettime(CLOCK_REALTIME, &ts);
  ts.tv_nsec += FSTL_SECOND_MS * 1000000l;
  ts.tv_sec  += ts.tv_nsec / 1000000000l;
  ts.tv_nsec %= 1000000000l;
  early = sem_timedwait(&job.opened, &ts) == 0;
  if (early)
    {
      /* Two writers are active, to go on may crash the system: stay here
       * until it is rebooted.
       */

      printf("fstl: FAIL twowr second open did not wait\n");
      fflush(stdout);
      for (; ; )
        {
          pause();
        }
    }

  step = "write2";
  ret = fstl_putall(fd, buf, size / 2, size - size / 2, 1);
  if (close(fd) < 0 && ret >= 0)
    {
      ret = -errno;
    }

  sem_post(&job.close);
  pthread_join(thread, NULL);
  if (ret < 0)
    {
      goto errout;
    }

  step = "second";
  ret = job.ret;
  if (ret < 0)
    {
      goto errout;
    }

  step = "data1";
  ret = fstl_whole(path1, size, 1);
  if (ret < 0)
    {
      goto errout;
    }

  step = "data2";
  ret = fstl_whole(path2, size, 2);
  if (ret < 0)
    {
      goto errout;
    }

  sem_destroy(&job.close);
  sem_destroy(&job.opened);
  printf("fstl: PASS twowr\n");
  return OK;

errout:
  sem_destroy(&job.close);
  sem_destroy(&job.opened);
  errno = -ret;
  return fstl_bad("twowr", step);
}

/* dupwr <path>: write through a descriptor and its dup() in turn; both
 * share the file offset.
 */

int fstl_dupwr(FAR const char *path)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  int fds[2];
  int ret = OK;
  int i;

  fds[0] = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if (fds[0] < 0)
    {
      return fstl_bad("dupwr", "open");
    }

  fds[1] = dup(fds[0]);
  if (fds[1] < 0)
    {
      fstl_bad("dupwr", "dup");
      close(fds[0]);
      return -1;
    }

  for (i = 0; i < 6 && ret >= 0; i++)
    {
      ret = fstl_putall(fds[i & 1], buf, i * 300, 300, 5);
    }

  close(fds[0]);
  if (close(fds[1]) < 0 && ret >= 0)
    {
      ret = -errno;
    }

  if (ret >= 0)
    {
      ret = fstl_whole(path, 6 * 300, 5);
    }

  if (ret < 0)
    {
      errno = -ret;
      return fstl_bad("dupwr", "data");
    }

  printf("fstl: PASS dupwr\n");
  return OK;
}

/* packrd <path> <size>: read half of a file, make the file system collect
 * its garbage (FIOC_OPTIMIZE, argument -b), read the other half.
 */

int fstl_packrd(FAR const char *path, off_t size,
                FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  off_t half = (size / 2) & ~3;
  off_t pos;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return fstl_bad("packrd", "open");
    }

  if (fstl_getall(fd, buf, half, opts->seed) != half)
    {
      fstl_bad("packrd", "read");
      goto errout;
    }

  if (ioctl(fd, FIOC_OPTIMIZE, (unsigned long)opts->bufsize) < 0)
    {
      fstl_bad("packrd", "optimize");
      goto errout;
    }

  for (pos = half; pos < size; )
    {
      ssize_t ret = read(fd, buf, sizeof(buf));

      if (ret <= 0 ||
          fstl_check(buf, ret, (uint32_t)pos, opts->seed) != (size_t)ret)
        {
          printf("fstl: FAIL packrd pos=%lld ret=%zd\n", (long long)pos,
                 ret);
          goto errout;
        }

      pos += ret;
    }

  close(fd);
  printf("fstl: PASS packrd size=%lld\n", (long long)size);
  return OK;

errout:
  close(fd);
  return -1;
}

/* umbusy <path> <mount point>: umount2() with flags 0 fails while a file of
 * the volume is open, and the file stays usable.
 */

int fstl_umbusy(FAR const char *path, FAR const char *mnt)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  int errcode = 0;
  int ret;
  int fd;

  ret = fstl_create(path, 1000, 6);
  if (ret < 0)
    {
      errno = -ret;
      return fstl_bad("umbusy", "create");
    }

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return fstl_bad("umbusy", "open");
    }

  if (umount2(mnt, 0) < 0)
    {
      errcode = errno;
    }

  ret = errcode != 0 && fstl_getall(fd, buf, 1000, 6) == 1000;
  close(fd);
  if (errcode != 0 && !ret)
    {
      return fstl_bad("umbusy", "read");
    }

  return fstl_expect("umbusy", "umount2", errcode, "EBUSY");
}

/* plnew <dir> <base>: create files n1, n2, ... for ever.  File n has the
 * size and contents of version n of plrename.  "fstl: plnew start n" is out
 * before file n is created, "fstl: plnew done n" after its close() has
 * returned.  Ends only on an error.
 */

int fstl_plnew(FAR const char *dir, off_t base)
{
  char path[PATH_MAX];
  uint32_t n;
  int ret;

  for (n = 1; ; n++)
    {
      snprintf(path, sizeof(path), "%s/n%lu", dir, (unsigned long)n);
      fstl_report("plnew start", n);
      ret = fstl_create(path, FSTL_PL_SIZE(base, n), n);
      if (ret < 0)
        {
          break;
        }

      fstl_report("plnew done", n);
    }

  printf("fstl: FAIL plnew n=%lu errno=%s\n", (unsigned long)n,
         fstl_errname(-ret));
  return -1;
}

/* Run one of the checks of this file.  Returns -ENOSYS if check, with that
 * number of arguments, is none of them.
 */

int fstl_flash(FAR const char *check, int nargs, FAR char *args[],
               FAR const struct fstl_opts_s *opts)
{
  off_t num[3];
  int i;

  /* Numeric arguments follow the path */

  for (i = 0; i < 3; i++)
    {
      num[i] = i + 1 < nargs ? (off_t)strtoll(args[i + 1], NULL, 0) : 0;
    }

#ifdef CONFIG_FS_NXFFS
  if (strcmp(check, "nxinit") == 0 && nargs == 1)
    {
      return fstl_nxinit(args[0]);
    }
#endif

  if (strcmp(check, "volctl") == 0 && nargs == 4)
    {
      return fstl_volctl(args[0], args[1], strtoul(args[2], NULL, 0),
                         args[3]);
    }
  else if (strcmp(check, "patch") == 0 && nargs == 4)
    {
      return fstl_patch(args[0], num[0], num[1], num[2], opts);
    }
  else if (strcmp(check, "gap") == 0 && nargs == 3)
    {
      return fstl_gap(args[0], num[0], num[1], opts);
    }
  else if (strcmp(check, "resize") == 0 && nargs == 3)
    {
      return fstl_resize(args[0], num[0], num[1], opts);
    }
  else if (strcmp(check, "seekcur") == 0 && nargs == 2)
    {
      return fstl_seekcur(args[0], num[0], opts);
    }
  else if (strcmp(check, "unlopen") == 0 && nargs == 1)
    {
      return fstl_unlopen(args[0]);
    }
  else if (strcmp(check, "renopen") == 0 && nargs == 2)
    {
      return fstl_renopen(args[0], args[1]);
    }
  else if (strcmp(check, "fillvol") == 0 && nargs == 2)
    {
      return fstl_fillvol(args[0], num[0], opts);
    }
  else if (strcmp(check, "chkvol") == 0 && nargs == 2)
    {
      return fstl_chkvol(args[0], num[0], opts);
    }
  else if (strcmp(check, "fillone") == 0 && nargs == 1)
    {
      return fstl_fillone(args[0], opts);
    }
  else if (strcmp(check, "rewrite") == 0 && nargs == 3)
    {
      return fstl_rewrite(args[0], num[0], (int)num[1]);
    }
  else if (strcmp(check, "twowr") == 0 && nargs == 3)
    {
      return fstl_twowr(args[0], args[1], num[1]);
    }
  else if (strcmp(check, "dupwr") == 0 && nargs == 1)
    {
      return fstl_dupwr(args[0]);
    }
  else if (strcmp(check, "packrd") == 0 && nargs == 2)
    {
      return fstl_packrd(args[0], num[0], opts);
    }
  else if (strcmp(check, "umbusy") == 0 && nargs == 2)
    {
      return fstl_umbusy(args[0], args[1]);
    }
  else if (strcmp(check, "plnew") == 0 && nargs == 2)
    {
      return fstl_plnew(args[0], num[0]);
    }

  return -ENOSYS;
}
