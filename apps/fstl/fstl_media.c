/****************************************************************************
 * apps/fstl/fstl_media.c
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

#include <sys/stat.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* seed = key * FSTL_KEY_INV: the inverse of 0x9e3779b9 modulo 2^32 */

#define FSTL_KEY_INV   0x144cbc89u

/* Version n of the renamed file holds FSTL_PL_SIZE(base, n) bytes */

#define FSTL_PL_STEP   100
#define FSTL_PL_SIZE(base, n) ((off_t)(base) + ((n) % 8) * FSTL_PL_STEP)

#define FSTL_PL_BUFSIZE 512

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Print a progress line and wait until the console has sent it, so that
 * the line is out before the next file system operation starts.
 */

static void fstl_report(FAR const char *what, long long value)
{
  printf("fstl: %s %lld\n", what, value);
  fflush(stdout);
  tcdrain(STDOUT_FILENO);
}

static int fstl_putall(int fd, FAR uint8_t *buf, off_t offset, off_t len,
                       uint32_t seed)
{
  off_t end = offset + len;

  while (offset < end)
    {
      size_t n = end - offset < FSTL_PL_BUFSIZE ?
                 (size_t)(end - offset) : FSTL_PL_BUFSIZE;
      ssize_t ret;

      fstl_fill(buf, n, (uint32_t)offset, seed);
      ret = write(fd, buf, n);
      if (ret <= 0)
        {
          return ret < 0 ? -errno : -EIO;
        }

      offset += ret;
    }

  return OK;
}

/* Check that the first len bytes of fd are the pattern.  Returns the
 * number of good bytes or a negated errno.
 */

static off_t fstl_getall(int fd, FAR uint8_t *buf, off_t len, uint32_t seed)
{
  off_t done = 0;

  while (done < len)
    {
      size_t want = len - done < FSTL_PL_BUFSIZE ?
                    (size_t)(len - done) : FSTL_PL_BUFSIZE;
      ssize_t ret = read(fd, buf, want);
      size_t good;

      if (ret < 0)
        {
          return -errno;
        }

      if (ret == 0)
        {
          break;
        }

      good = fstl_check(buf, ret, (uint32_t)done, seed);
      done += good;
      if (good != (size_t)ret)
        {
          break;
        }
    }

  return done;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* dirents <dir>: the entries of a directory with the type readdir() and
 * lstat() give them; rewinddir() gives the same number again.
 */

int fstl_dirents(FAR const char *dir, FAR const struct fstl_opts_s *opts)
{
  FAR struct dirent *de;
  char path[PATH_MAX];
  struct stat st;
  FAR DIR *dirp;
  int count[2];
  int pass;

  dirp = opendir(dir);
  if (dirp == NULL)
    {
      printf("fstl: FAIL dirents opendir errno=%s\n", fstl_errname(errno));
      return -1;
    }

  for (pass = 0; pass < 2; pass++)
    {
      count[pass] = 0;
      for (; ; )
        {
          errno = 0;
          de = readdir(dirp);
          if (de == NULL)
            {
              break;
            }

          if (strcmp(de->d_name, ".") == 0 ||
              strcmp(de->d_name, "..") == 0)
            {
              continue;
            }

          count[pass]++;
          if (pass != 0)
            {
              continue;
            }

          snprintf(path, sizeof(path), "%s/%s", dir, de->d_name);
          if (lstat(path, &st) < 0)
            {
              printf("fstl: FAIL dirents lstat %s errno=%s\n", de->d_name,
                     fstl_errname(errno));
              closedir(dirp);
              return -1;
            }

          printf("fstl: ent %s type=%u mode=%o size=%lld\n", de->d_name,
                 de->d_type, (unsigned int)st.st_mode,
                 (long long)st.st_size);
        }

      if (errno != 0)
        {
          printf("fstl: FAIL dirents end n=%d errno=%s\n", count[pass],
                 fstl_errname(errno));
          closedir(dirp);
          return -1;
        }

      rewinddir(dirp);
    }

  closedir(dirp);

  if (count[0] != count[1])
    {
      printf("fstl: FAIL dirents rewind n=%d then n=%d\n", count[0],
             count[1]);
      return -1;
    }

  if (opts->count >= 0 && count[0] != opts->count)
    {
      printf("fstl: FAIL dirents n=%d want=%ld\n", count[0], opts->count);
      return -1;
    }

  printf("fstl: PASS dirents n=%d\n", count[0]);
  return OK;
}

/* oflag <how> <path> <expect>: open() with one set of flags, or
 * truncate(), and check the errno.
 */

int fstl_oflag(FAR const char *how, FAR const char *path,
               FAR const char *expect)
{
  int errcode = 0;
  int flags;
  int ret;

  if (strcmp(how, "rdonly") == 0)
    {
      flags = O_RDONLY;
    }
  else if (strcmp(how, "wronly") == 0)
    {
      flags = O_WRONLY;
    }
  else if (strcmp(how, "rdwr") == 0)
    {
      flags = O_RDWR;
    }
  else if (strcmp(how, "wrtrunc") == 0)
    {
      flags = O_WRONLY | O_TRUNC;
    }
  else if (strcmp(how, "wrappend") == 0)
    {
      flags = O_WRONLY | O_APPEND;
    }
  else if (strcmp(how, "rdcreat") == 0)
    {
      flags = O_RDONLY | O_CREAT;
    }
  else if (strcmp(how, "wrcreat") == 0)
    {
      flags = O_WRONLY | O_CREAT;
    }
  else if (strcmp(how, "truncate") == 0)
    {
      flags = -1;
    }
  else
    {
      printf("fstl: FAIL oflag how %s\n", how);
      return -1;
    }

  if (flags < 0)
    {
      ret = truncate(path, 0);
    }
  else
    {
      ret = open(path, flags, 0644);
    }

  if (ret < 0)
    {
      errcode = errno;
    }
  else if (flags >= 0)
    {
      close(ret);
    }

  if (fstl_errparse(expect) != errcode)
    {
      printf("fstl: FAIL oflag %s errno=%s want=%s\n", how,
             fstl_errname(errcode), expect);
      return -1;
    }

  printf("fstl: PASS oflag %s errno=%s\n", how, fstl_errname(errcode));
  return OK;
}

/* plrename <dir> <base>: replace <dir>/cur by rename() for ever.  Version
 * n is written to <dir>/new with the pattern of seed n, synced and
 * closed, then renamed over <dir>/cur.  "fstl: plrename start n" is out
 * before the rename of version n starts, "fstl: plrename done n" after it
 * has returned.  Ends only on an error.
 */

int fstl_plrename(FAR const char *dir, off_t base)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  char cur[PATH_MAX];
  char new[PATH_MAX];
  FAR const char *step;
  uint32_t n;
  int fd;

  snprintf(cur, sizeof(cur), "%s/cur", dir);
  snprintf(new, sizeof(new), "%s/new", dir);

  for (n = 1; ; n++)
    {
      step = "open";
      fd = open(new, O_WRONLY | O_CREAT | O_TRUNC, 0644);
      if (fd < 0)
        {
          break;
        }

      step = "write";
      if (fstl_putall(fd, buf, 0, FSTL_PL_SIZE(base, n), n) < 0 ||
          fsync(fd) < 0)
        {
          close(fd);
          break;
        }

      step = "close";
      if (close(fd) < 0)
        {
          break;
        }

      fstl_report("plrename start", n);

      step = "rename";
      if (rename(new, cur) < 0)
        {
          break;
        }

      fstl_report("plrename done", n);
    }

  printf("fstl: FAIL plrename n=%lu step=%s errno=%s\n", (unsigned long)n,
         step, fstl_errname(errno));
  return -1;
}

/* plwhole <path> <base>: the file is one whole version written by
 * plrename: its first word gives the seed n, its size is that of version
 * n and all of it is the pattern of seed n.
 */

int fstl_plwhole(FAR const char *path, off_t base)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  struct stat st;
  uint32_t key;
  uint32_t n;
  off_t good;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL plwhole open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  if (fstat(fd, &st) < 0 || read(fd, buf, 4) != 4 ||
      lseek(fd, 0, SEEK_SET) != 0)
    {
      printf("fstl: FAIL plwhole head size=%lld errno=%s\n",
             (long long)st.st_size, fstl_errname(errno));
      close(fd);
      return -1;
    }

  key = (uint32_t)buf[0] | ((uint32_t)buf[1] << 8) |
        ((uint32_t)buf[2] << 16) | ((uint32_t)buf[3] << 24);
  n   = key * FSTL_KEY_INV;

  good = fstl_getall(fd, buf, st.st_size, n);
  close(fd);

  if (st.st_size != FSTL_PL_SIZE(base, n) || good != st.st_size)
    {
      printf("fstl: FAIL plwhole n=%lu size=%lld want=%lld good=%lld\n",
             (unsigned long)n, (long long)st.st_size,
             (long long)FSTL_PL_SIZE(base, n), (long long)good);
      return -1;
    }

  printf("fstl: PASS plwhole n=%lu size=%lld\n", (unsigned long)n,
         (long long)st.st_size);
  return OK;
}

/* plappend <path> <chunk>: append chunks of the pattern for ever, each
 * followed by fsync().  "fstl: plappend synced <size>" is printed after
 * the fsync() that made the file that long has returned.  Ends only on
 * an error.
 */

int fstl_plappend(FAR const char *path, off_t chunk,
                  FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  FAR const char *step = "open";
  struct stat st;
  off_t size = 0;
  int fd;

  fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0644);
  if (fd >= 0)
    {
      step = "fstat";
      if (fstat(fd, &st) == 0)
        {
          for (size = st.st_size; ; )
            {
              step = "write";
              if (fstl_putall(fd, buf, size, chunk, opts->seed) < 0)
                {
                  break;
                }

              step = "fsync";
              if (fsync(fd) < 0)
                {
                  break;
                }

              size += chunk;
              fstl_report("plappend synced", size);
            }
        }
    }

  printf("fstl: FAIL plappend size=%lld step=%s errno=%s\n",
         (long long)size, step, fstl_errname(errno));
  if (fd >= 0)
    {
      close(fd);
    }

  return -1;
}

/* plprefix <path> <min>: the file holds at least min bytes and its first
 * min bytes are the pattern.
 */

int fstl_plprefix(FAR const char *path, off_t min,
                  FAR const struct fstl_opts_s *opts)
{
  uint8_t buf[FSTL_PL_BUFSIZE];
  struct stat st;
  off_t good;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL plprefix open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  if (fstat(fd, &st) < 0)
    {
      printf("fstl: FAIL plprefix fstat errno=%s\n", fstl_errname(errno));
      close(fd);
      return -1;
    }

  good = fstl_getall(fd, buf, min, opts->seed);
  close(fd);

  if (st.st_size < min || good != min)
    {
      printf("fstl: FAIL plprefix size=%lld min=%lld good=%lld\n",
             (long long)st.st_size, (long long)min, (long long)good);
      return -1;
    }

  printf("fstl: PASS plprefix size=%lld min=%lld\n", (long long)st.st_size,
         (long long)min);
  return OK;
}
