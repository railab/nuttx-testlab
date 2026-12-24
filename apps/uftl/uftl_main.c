/****************************************************************************
 * apps/uftl/uftl_main.c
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

#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/fs/userfs.h>

/****************************************************************************
 * Private Types
 ****************************************************************************/

/* The served volume: a directory of another file system */

struct uftl_vol_s
{
  FAR const char *root;      /* Directory that is served */
  FAR const char *failop;    /* Operation that fails, or NULL */
  int             failerr;   /* Its errno */
  int             nopen;     /* Open files and directories */
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Return the negated errno that was asked for if op is to fail, else 0 */

static int uftl_fail(FAR struct uftl_vol_s *vol, FAR const char *op)
{
  return vol->failop != NULL && strcmp(vol->failop, op) == 0 ?
         -vol->failerr : 0;
}

static FAR const char *uftl_path(FAR struct uftl_vol_s *vol,
                                  FAR const char *relpath, FAR char *path)
{
  if (relpath[0] == '\0')
    {
      strlcpy(path, vol->root, PATH_MAX);
    }
  else
    {
      snprintf(path, PATH_MAX, "%s/%s", vol->root, relpath);
    }

  return path;
}

static int uftl_result(int ret)
{
  return ret < 0 ? -errno : ret;
}

static int uftl_open(FAR void *volinfo, FAR const char *relpath,
                      int oflags, mode_t mode, FAR void **openinfo)
{
  FAR struct uftl_vol_s *vol = volinfo;
  char path[PATH_MAX];
  int fd = uftl_fail(vol, "open");

  if (fd < 0)
    {
      return fd;
    }

  fd = open(uftl_path(vol, relpath, path), oflags, mode);
  if (fd < 0)
    {
      return -errno;
    }

  *openinfo = (FAR void *)(intptr_t)fd;
  vol->nopen++;
  return OK;
}

static int uftl_close(FAR void *volinfo, FAR void *openinfo)
{
  FAR struct uftl_vol_s *vol = volinfo;

  vol->nopen--;
  return uftl_result(close((intptr_t)openinfo));
}

static ssize_t uftl_read(FAR void *volinfo, FAR void *openinfo,
                          FAR char *buffer, size_t buflen)
{
  ssize_t ret = uftl_fail(volinfo, "read");

  return ret < 0 ? ret :
         uftl_result(read((intptr_t)openinfo, buffer, buflen));
}

static ssize_t uftl_write(FAR void *volinfo, FAR void *openinfo,
                           FAR const char *buffer, size_t buflen)
{
  ssize_t ret = uftl_fail(volinfo, "write");

  return ret < 0 ? ret :
         uftl_result(write((intptr_t)openinfo, buffer, buflen));
}

static off_t uftl_seek(FAR void *volinfo, FAR void *openinfo, off_t offset,
                        int whence)
{
  off_t ret = lseek((intptr_t)openinfo, offset, whence);

  return ret < 0 ? -errno : ret;
}

static int uftl_ioctl(FAR void *volinfo, FAR void *openinfo, int cmd,
                       unsigned long arg)
{
  return uftl_result(ioctl((intptr_t)openinfo, cmd, arg));
}

static int uftl_sync(FAR void *volinfo, FAR void *openinfo)
{
  int ret = uftl_fail(volinfo, "sync");

  return ret < 0 ? ret : uftl_result(fsync((intptr_t)openinfo));
}

static int uftl_dup(FAR void *volinfo, FAR void *oldinfo,
                     FAR void **newinfo)
{
  FAR struct uftl_vol_s *vol = volinfo;
  int fd = dup((intptr_t)oldinfo);

  if (fd < 0)
    {
      return -errno;
    }

  *newinfo = (FAR void *)(intptr_t)fd;
  vol->nopen++;
  return OK;
}

static int uftl_fstat(FAR void *volinfo, FAR void *openinfo,
                       FAR struct stat *buf)
{
  return uftl_result(fstat((intptr_t)openinfo, buf));
}

static int uftl_truncate(FAR void *volinfo, FAR void *openinfo,
                          off_t length)
{
  return uftl_result(ftruncate((intptr_t)openinfo, length));
}

static int uftl_opendir(FAR void *volinfo, FAR const char *relpath,
                         FAR void **dir)
{
  FAR struct uftl_vol_s *vol = volinfo;
  char path[PATH_MAX];
  int ret = uftl_fail(vol, "opendir");

  if (ret < 0)
    {
      return ret;
    }

  *dir = opendir(uftl_path(vol, relpath, path));
  if (*dir == NULL)
    {
      return -errno;
    }

  vol->nopen++;
  return OK;
}

static int uftl_closedir(FAR void *volinfo, FAR void *dir)
{
  FAR struct uftl_vol_s *vol = volinfo;

  vol->nopen--;
  return uftl_result(closedir(dir));
}

/* The end of a directory is reported as ENOENT (struct
 * mountpt_operations)
 */

static int uftl_readdir(FAR void *volinfo, FAR void *dir,
                         FAR struct dirent *entry)
{
  FAR struct dirent *de;

  errno = 0;
  de = readdir(dir);
  if (de == NULL)
    {
      return errno != 0 ? -errno : -ENOENT;
    }

  *entry = *de;
  return OK;
}

static int uftl_rewinddir(FAR void *volinfo, FAR void *dir)
{
  rewinddir(dir);
  return OK;
}

static int uftl_statfs(FAR void *volinfo, FAR struct statfs *buf)
{
  FAR struct uftl_vol_s *vol = volinfo;

  int ret = uftl_result(statfs(vol->root, buf));

  buf->f_type = USERFS_MAGIC;
  return ret;
}

static int uftl_unlink(FAR void *volinfo, FAR const char *relpath)
{
  char path[PATH_MAX];
  int ret = uftl_fail(volinfo, "unlink");

  return ret < 0 ? ret :
         uftl_result(unlink(uftl_path(volinfo, relpath, path)));
}

static int uftl_mkdir(FAR void *volinfo, FAR const char *relpath,
                       mode_t mode)
{
  char path[PATH_MAX];
  int ret = uftl_fail(volinfo, "mkdir");

  return ret < 0 ? ret :
         uftl_result(mkdir(uftl_path(volinfo, relpath, path), mode));
}

static int uftl_rmdir(FAR void *volinfo, FAR const char *relpath)
{
  char path[PATH_MAX];
  int ret = uftl_fail(volinfo, "rmdir");

  return ret < 0 ? ret :
         uftl_result(rmdir(uftl_path(volinfo, relpath, path)));
}

static int uftl_rename(FAR void *volinfo, FAR const char *oldrelpath,
                        FAR const char *newrelpath)
{
  char oldpath[PATH_MAX];
  char newpath[PATH_MAX];
  int ret = uftl_fail(volinfo, "rename");

  return ret < 0 ? ret :
         uftl_result(rename(uftl_path(volinfo, oldrelpath, oldpath),
                             uftl_path(volinfo, newrelpath, newpath)));
}

static int uftl_stat(FAR void *volinfo, FAR const char *relpath,
                      FAR struct stat *buf)
{
  char path[PATH_MAX];
  int ret = uftl_fail(volinfo, "stat");

  return ret < 0 ? ret :
         uftl_result(stat(uftl_path(volinfo, relpath, path), buf));
}

/* A volume with open files refuses to be unmounted */

static int uftl_destroy(FAR void *volinfo)
{
  FAR struct uftl_vol_s *vol = volinfo;

  return vol->nopen > 0 ? -EBUSY : OK;
}

static int uftl_fchstat(FAR void *volinfo, FAR void *openinfo,
                         FAR const struct stat *buf, int flags)
{
  return -ENOSYS;
}

static int uftl_chstat(FAR void *volinfo, FAR const char *relpath,
                        FAR const struct stat *buf, int flags)
{
  char path[PATH_MAX];

  if ((flags & CH_STAT_MODE) == 0)
    {
      return -ENOSYS;
    }

  return uftl_result(chmod(uftl_path(volinfo, relpath, path),
                            buf->st_mode & 07777));
}

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* The optional methods stay NULL */

static const struct userfs_operations_s g_uftl_ops =
{
  .open      = uftl_open,
  .close     = uftl_close,
  .read      = uftl_read,
  .write     = uftl_write,
  .seek      = uftl_seek,
  .ioctl     = uftl_ioctl,
  .sync      = uftl_sync,
  .dup       = uftl_dup,
  .fstat     = uftl_fstat,
  .truncate  = uftl_truncate,
  .opendir   = uftl_opendir,
  .closedir  = uftl_closedir,
  .readdir   = uftl_readdir,
  .rewinddir = uftl_rewinddir,
  .statfs    = uftl_statfs,
  .unlink    = uftl_unlink,
  .mkdir     = uftl_mkdir,
  .rmdir     = uftl_rmdir,
  .rename    = uftl_rename,
  .stat      = uftl_stat,
  .destroy   = uftl_destroy,
  .fchstat   = uftl_fchstat,
  .chstat    = uftl_chstat
};

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* uftl <dir> <mnt> <mxwrite> [failop errno]: serve <dir> at <mnt> until
 * it is unmounted; userfs_run() returns OK then (nuttx/fs/userfs.h).
 */

int main(int argc, FAR char *argv[])
{
  struct uftl_vol_s vol;
  int ret;

  if (argc != 4 && argc != 6)
    {
      fprintf(stderr, "Usage: %s <dir> <mnt> <mxwrite> [op errno]\n"
              "  op: open read write sync opendir unlink mkdir rmdir\n"
              "      rename stat; errno: number\n", argv[0]);
      return EXIT_FAILURE;
    }

  memset(&vol, 0, sizeof(vol));
  vol.root = argv[1];
  if (argc == 6)
    {
      vol.failop  = argv[4];
      vol.failerr = atoi(argv[5]);
    }

  ret = userfs_run(argv[2], &g_uftl_ops, &vol, atoi(argv[3]));
  printf("uftl: %s ret=%d open=%d\n",
         ret == OK && vol.nopen == 0 ? "PASS" : "FAIL", ret,
         vol.nopen);
  return ret == OK && vol.nopen == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
