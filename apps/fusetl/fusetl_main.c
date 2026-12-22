/****************************************************************************
 * apps/fusetl/fusetl_main.c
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
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/param.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "fusetl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define MNT        "/mnt/fuse"
#define F(name)    MNT "/" name
#define DATALEN    10000

#define FUSETL_CASE(n, s) {#n, case_ ## n, s}

/* Fail the check with a short description of what was seen */

#define CHECK(cond, ...) \
  do \
    { \
      if (!(cond)) \
        { \
          snprintf(g_detail, sizeof(g_detail), __VA_ARGS__); \
          return __LINE__; \
        } \
    } \
  while (0)

#define CHECK_ERR(call, err) \
  do \
    { \
      int r_; \
      errno = 0; \
      r_ = (call); \
      CHECK(r_ < 0 && errno == (err), "ret=%d errno=%d want=%d", \
            r_, errno, (err)); \
    } \
  while (0)

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct fusetl_case_s
{
  FAR const char *name;
  CODE int      (*run)(FAR struct fusetl_srv_s *srv);
  CODE void     (*setup)(FAR struct fusetl_srv_s *srv);
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static char g_detail[96];
static bool g_mounted;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static long fusetl_ms(void)
{
  struct timespec ts;

  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int fusetl_mount(int fd)
{
  char data[16];

  snprintf(data, sizeof(data), "fd=%d", fd);
  if (mount(NULL, MNT, "fuse", 0, data) < 0)
    {
      return -errno;
    }

  g_mounted = true;
  return 0;
}

static int fusetl_umount(void)
{
  if (umount(MNT) < 0)
    {
      return -errno;
    }

  g_mounted = false;
  return 0;
}

/* Create a file of len bytes of a known pattern */

static int fusetl_put(FAR const char *path, size_t len)
{
  uint8_t buf[256];
  size_t off;
  size_t n;
  size_t i;
  int fd;

  fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0666);
  CHECK(fd >= 0, "open=%d", errno);

  for (off = 0; off < len; off += n)
    {
      n = len - off > sizeof(buf) ? sizeof(buf) : len - off;
      for (i = 0; i < n; i++)
        {
          buf[i] = (off + i) * 7 + 3;
        }

      CHECK(write(fd, buf, n) == (ssize_t)n, "write=%d", errno);
    }

  CHECK(close(fd) == 0, "close=%d", errno);
  return 0;
}

static bool fusetl_pattern(FAR const uint8_t *buf, size_t len, size_t off)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      if (buf[i] != (uint8_t)((off + i) * 7 + 3))
        {
          return false;
        }
    }

  return true;
}

/* Basic file operations; both what the server holds and what is read back */

static int case_basic(FAR struct fusetl_srv_s *srv)
{
  FAR struct fusetl_node_s *node;
  FAR struct dirent *de;
  FAR uint8_t *buf;
  struct statfs sfs;
  struct stat st;
  char target[32];
  uint64_t dir;
  int seen = 0;
  size_t off;
  ssize_t n;
  DIR *dirp;
  int line;
  int fd;

  line = fusetl_put(F("data"), DATALEN);
  if (line != 0)
    {
      return line;
    }

  node = fusetl_srv_find(srv, FUSE_ROOT_ID, "data", NULL);
  CHECK(node != NULL && node->size == DATALEN &&
        fusetl_pattern(node->data, DATALEN, 0), "server content");

  buf = malloc(DATALEN);
  CHECK(buf != NULL, "malloc");
  fd = open(F("data"), O_RDONLY);
  CHECK(fd >= 0, "open=%d", errno);
  for (off = 0; off < DATALEN; off += n)
    {
      n = read(fd, buf + off, DATALEN - off);
      CHECK(n > 0, "read=%d errno=%d", (int)n, errno);
    }

  CHECK(read(fd, buf, 1) == 0, "no end of file");
  CHECK(fusetl_pattern(buf, DATALEN, 0), "read back");
  CHECK(fstat(fd, &st) == 0 && st.st_size == DATALEN &&
        S_ISREG(st.st_mode), "fstat");
  close(fd);
  free(buf);

  CHECK(mkdir(F("dir"), 0777) == 0, "mkdir=%d", errno);
  CHECK(rename(F("data"), F("dir/moved")) == 0, "rename=%d", errno);
  CHECK_ERR(stat(F("data"), &st), ENOENT);
  CHECK(fusetl_srv_find(srv, FUSE_ROOT_ID, "dir", &dir) != NULL &&
        fusetl_srv_find(srv, dir, "moved", NULL) != NULL,
        "server rename");

  CHECK(link(F("dir/moved"), F("hard")) == 0, "link=%d", errno);
  CHECK(stat(F("hard"), &st) == 0 && st.st_nlink == 2 &&
        st.st_size == DATALEN, "hard link nlink");
  CHECK(symlink("dir/moved", F("soft")) == 0, "symlink=%d", errno);
  CHECK(lstat(F("soft"), &st) == 0 && S_ISLNK(st.st_mode), "lstat");
  n = readlink(F("soft"), target, sizeof(target));
  CHECK(n == 9 && memcmp(target, "dir/moved", 9) == 0, "readlink=%d",
        (int)n);
  CHECK(stat(F("soft"), &st) == 0 && st.st_size == DATALEN, "follow");

  dirp = opendir(MNT);
  CHECK(dirp != NULL, "opendir=%d", errno);
  while ((de = readdir(dirp)) != NULL)
    {
      if (strcmp(de->d_name, "dir") == 0 && de->d_type == DT_DIR)
        {
          seen |= 1;
        }
      else if (strcmp(de->d_name, "hard") == 0 && de->d_type == DT_REG)
        {
          seen |= 2;
        }
      else if (strcmp(de->d_name, "soft") == 0 && de->d_type == DT_LNK)
        {
          seen |= 4;
        }
      else
        {
          seen |= 8;
        }
    }

  closedir(dirp);
  CHECK(seen == 7, "readdir=%d", seen);

  CHECK_ERR(rmdir(F("dir")), ENOTEMPTY);
  CHECK(unlink(F("dir/moved")) == 0 && unlink(F("hard")) == 0 &&
        unlink(F("soft")) == 0 && rmdir(F("dir")) == 0,
        "remove=%d", errno);
  CHECK(fusetl_srv_find(srv, FUSE_ROOT_ID, "dir", NULL) == NULL,
        "server rmdir");

  CHECK(statfs(MNT, &sfs) == 0, "statfs=%d", errno);
  CHECK(sfs.f_type == 0x65735546 && sfs.f_bsize == 4096 &&
        sfs.f_blocks == 1000 && sfs.f_bfree == 600 &&
        sfs.f_bavail == 500 && sfs.f_ffree == 7,
        "statfs type=%lx", (unsigned long)sfs.f_type);
  CHECK(srv->len_bad == 0, "header len");
  return 0;
}

static void setup_init(FAR struct fusetl_srv_s *srv)
{
  srv->init_delay = 500;
}

static int case_init(FAR struct fusetl_srv_s *srv)
{
  struct stat st;
  long start = fusetl_ms();
  long ms;

  CHECK(stat(MNT, &st) == 0, "stat=%d", errno);
  ms = fusetl_ms() - start;
  CHECK(srv->first_op == FUSE_INIT, "first=%d", srv->first_op);
  CHECK(srv->init_major == 7, "major=%d", srv->init_major);
  CHECK(srv->count[FUSE_INIT] == 1, "inits=%d", srv->count[FUSE_INIT]);
  CHECK(ms >= 300, "stat returned after %ld ms", ms);
  CHECK(srv->early == 0, "request before the INIT reply");
  return 0;
}

/* A server speaking an older minor version of the protocol */

static void setup_oldminor(FAR struct fusetl_srv_s *srv)
{
  srv->init_minor = 22;
}

static int case_oldminor(FAR struct fusetl_srv_s *srv)
{
  struct stat st;

  CHECK(stat(MNT, &st) == 0, "errno=%d", errno);
  return fusetl_put(F("old"), 100);
}

static int case_errors(FAR struct fusetl_srv_s *srv)
{
  struct statfs sfs;
  struct stat st;
  char c = 'x';
  int line;
  int fd;

  line = fusetl_put(F("f"), 10);
  if (line != 0)
    {
      return line;
    }

#define FAULT(op, err) (srv->fail_op = (op), srv->fail_errno = (err))

  FAULT(FUSE_OPEN, EACCES);
  CHECK_ERR(open(F("f"), O_RDONLY), EACCES);
  FAULT(FUSE_CREATE, ENOSPC);
  CHECK_ERR(open(F("new"), O_WRONLY | O_CREAT, 0666), ENOSPC);
  FAULT(FUSE_MKDIR, EROFS);
  CHECK_ERR(mkdir(F("d"), 0777), EROFS);
  FAULT(FUSE_UNLINK, EPERM);
  CHECK_ERR(unlink(F("f")), EPERM);
  FAULT(FUSE_RENAME, EXDEV);
  CHECK_ERR(rename(F("f"), F("g")), EXDEV);
  FAULT(FUSE_LOOKUP, EACCES);
  CHECK_ERR(stat(F("f"), &st), EACCES);
  FAULT(FUSE_STATFS, EIO);
  CHECK_ERR(statfs(MNT, &sfs), EIO);

  FAULT(0, 0);
  fd = open(F("f"), O_RDWR);
  CHECK(fd >= 0, "open=%d", errno);
  FAULT(FUSE_WRITE, ENOSPC);
  CHECK_ERR((int)write(fd, &c, 1), ENOSPC);
  FAULT(FUSE_READ, EIO);
  CHECK_ERR((int)read(fd, &c, 1), EIO);
  FAULT(FUSE_GETATTR, ENOENT);
  CHECK_ERR(fstat(fd, &st), ENOENT);
  FAULT(FUSE_FSYNC, EIO);
  CHECK_ERR(fsync(fd), EIO);
  FAULT(0, 0);
  close(fd);
  return 0;
}

static int case_header(FAR struct fusetl_srv_s *srv)
{
  struct stat st;

  CHECK_ERR(stat(F("none"), &st), ENOENT);
  CHECK(srv->pid == (uint32_t)getpid(), "pid=%u want=%d",
        (unsigned int)srv->pid, getpid());
  CHECK(srv->uid == geteuid() && srv->gid == getegid(), "uid=%u gid=%u",
        (unsigned int)srv->uid, (unsigned int)srv->gid);
  CHECK(srv->len_bad == 0, "header len");
  return 0;
}

static int case_umask(FAR struct fusetl_srv_s *srv)
{
  struct stat st;
  mode_t old = umask(027);
  int fd;

  fd = open(F("f"), O_WRONLY | O_CREAT, 0666);
  CHECK(fd >= 0, "open=%d", errno);
  close(fd);
  CHECK(mkdir(F("d"), 0777) == 0, "mkdir=%d", errno);
  umask(old);
  CHECK(stat(F("f"), &st) == 0 && (st.st_mode & 07777) == 0640,
        "file mode=%o", (unsigned int)st.st_mode);
  CHECK(stat(F("d"), &st) == 0 && (st.st_mode & 07777) == 0750,
        "dir mode=%o", (unsigned int)st.st_mode);
  return 0;
}

static int case_excl(FAR struct fusetl_srv_s *srv)
{
  int line = fusetl_put(F("f"), 10);

  if (line != 0)
    {
      return line;
    }

  CHECK_ERR(open(F("f"), O_WRONLY | O_CREAT | O_EXCL, 0666), EEXIST);
  return 0;
}

static void setup_fsync(FAR struct fusetl_srv_s *srv)
{
  srv->fail_op    = FUSE_FSYNC;
  srv->fail_errno = ENOSYS;
}

static int case_fsync(FAR struct fusetl_srv_s *srv)
{
  int fd = open(F("f"), O_WRONLY | O_CREAT, 0666);
  int ret;

  CHECK(fd >= 0, "open=%d", errno);
  ret = fsync(fd);
  CHECK(ret == 0, "errno=%d", errno);
  CHECK(fsync(fd) == 0, "second errno=%d", errno);
  close(fd);
  return 0;
}

static int case_release(FAR struct fusetl_srv_s *srv)
{
  int fd = open(F("f"), O_WRONLY | O_CREAT, 0666);
  int fd2;

  CHECK(fd >= 0, "open=%d", errno);
  fd2 = dup(fd);
  CHECK(fd2 >= 0, "dup=%d", errno);
  CHECK(close(fd) == 0, "close=%d", errno);
  CHECK(srv->count[FUSE_RELEASE] == 0, "released early");
  CHECK(write(fd2, "abc", 3) == 3, "write=%d", errno);
  CHECK(close(fd2) == 0, "close=%d", errno);
  CHECK(srv->count[FUSE_RELEASE] == 1, "releases=%d",
        srv->count[FUSE_RELEASE]);
  return 0;
}

static int case_flush(FAR struct fusetl_srv_s *srv)
{
  int fd = open(F("f"), O_WRONLY | O_CREAT, 0666);
  int fd2;

  CHECK(fd >= 0, "open=%d", errno);
  fd2 = dup(fd);
  CHECK(fd2 >= 0, "dup=%d", errno);
  close(fd);
  close(fd2);
  CHECK(srv->count[FUSE_FLUSH] == 2, "flushes=%d",
        srv->count[FUSE_FLUSH]);
  return 0;
}

static int case_forget(FAR struct fusetl_srv_s *srv)
{
  FAR struct fusetl_node_s *node;
  struct stat st;
  int line;

  line = fusetl_put(F("f"), 10);
  if (line != 0)
    {
      return line;
    }

  node = fusetl_srv_find(srv, FUSE_ROOT_ID, "f", NULL);
  CHECK(node != NULL, "no node");
  CHECK(stat(F("f"), &st) == 0, "stat=%d", errno);
  CHECK(unlink(F("f")) == 0, "unlink=%d", errno);
  usleep(500000);
  CHECK(node->forgotten == node->lookups, "lookups=%u forgotten=%u",
        (unsigned int)node->lookups, (unsigned int)node->forgotten);
  return 0;
}

static void setup_mknod(FAR struct fusetl_srv_s *srv)
{
  srv->fail_op    = FUSE_CREATE;
  srv->fail_errno = ENOSYS;
}

static int case_mknod(FAR struct fusetl_srv_s *srv)
{
  int fd = open(F("f"), O_WRONLY | O_CREAT, 0666);

  CHECK(fd >= 0, "errno=%d", errno);
  CHECK(write(fd, "abc", 3) == 3, "write=%d", errno);
  close(fd);
  CHECK(srv->count[FUSE_MKNOD] == 1, "mknods=%d", srv->count[FUSE_MKNOD]);
  return 0;
}

static int case_otrunc(FAR struct fusetl_srv_s *srv)
{
  struct stat st;
  int line;
  int fd;

  line = fusetl_put(F("f"), 100);
  if (line != 0)
    {
      return line;
    }

  fd = open(F("f"), O_WRONLY | O_TRUNC);
  CHECK(fd >= 0, "open=%d", errno);
  CHECK(fstat(fd, &st) == 0, "fstat=%d", errno);
  close(fd);
  CHECK(st.st_size == 0, "size=%d", (int)st.st_size);
  return 0;
}

static int case_badreply(FAR struct fusetl_srv_s *srv)
{
  struct fuse_out_header out;
  int ret;

  memset(&out, 0, sizeof(out));
  out.len    = sizeof(out);
  out.unique = 0x7fff1234;
  errno = 0;
  ret = write(srv->fd, &out, sizeof(out));
  CHECK(ret < 0 && (errno == ENOENT || errno == EINVAL),
        "unknown unique ret=%d errno=%d", ret, errno);
  CHECK_ERR((int)write(srv->fd, &out, 8), EINVAL);
  return 0;
}

static void setup_replylen(FAR struct fusetl_srv_s *srv)
{
  srv->badlen = true;
}

static int case_replylen(FAR struct fusetl_srv_s *srv)
{
  struct stat st;

  stat(MNT, &st);
  CHECK(srv->badlen_errno == EINVAL, "write errno=%d", srv->badlen_errno);
  return 0;
}

static int case_notify(FAR struct fusetl_srv_s *srv)
{
  struct fuse_notify_inval_inode_out inval;
  struct stat st;
  int ret;

  CHECK(stat(MNT, &st) == 0, "stat=%d", errno);
  memset(&inval, 0, sizeof(inval));
  inval.ino = FUSE_ROOT_ID;
  ret = fusetl_srv_notify(srv, FUSE_NOTIFY_INVAL_INODE, &inval,
                          sizeof(inval));
  CHECK(ret == 0, "inval=%d", ret);
  CHECK(stat(MNT, &st) == 0, "stat after=%d", errno);
  return 0;
}

static int case_notifybad(FAR struct fusetl_srv_s *srv)
{
  struct stat st;
  int ret;

  CHECK(stat(MNT, &st) == 0, "stat=%d", errno);
  ret = fusetl_srv_notify(srv, 1000, &st, 8);
  CHECK(ret == -EINVAL, "notify=%d want=%d", ret, -EINVAL);
  return 0;
}

/* Make the file ready after a while and wake the poller */

static FAR void *fusetl_waker(FAR void *param)
{
  FAR struct fusetl_srv_s *srv = param;
  struct fuse_notify_poll_wakeup_out wake;

  usleep(300000);
  wake.kh    = srv->kh;
  srv->ready = POLLIN;
  fusetl_srv_notify(srv, FUSE_NOTIFY_POLL, &wake, sizeof(wake));
  return NULL;
}

static int fusetl_pollwake(FAR struct fusetl_srv_s *srv, short events)
{
  struct pollfd fds;
  pthread_t waker;
  long start;
  long ms;
  int line;
  int ret;

  line = fusetl_put(F("f"), 10);
  if (line != 0)
    {
      return line;
    }

  fds.fd     = open(F("f"), O_RDWR);
  fds.events = events;
  CHECK(fds.fd >= 0, "open=%d", errno);

  /* Not ready, no notification: the poll times out */

  ret = poll(&fds, 1, 200);
  CHECK(ret == 0, "idle poll=%d revents=%x errno=%d", ret,
        (unsigned int)fds.revents, errno);

  CHECK(pthread_create(&waker, NULL, fusetl_waker, srv) == 0, "thread");
  start = fusetl_ms();
  ret = poll(&fds, 1, 5000);
  ms = fusetl_ms() - start;
  pthread_join(waker, NULL);
  close(fds.fd);
  CHECK(ret == 1 && ms >= 200 && ms < 4000, "poll=%d ms=%ld", ret, ms);
  CHECK(fds.revents == POLLIN, "revents=%x", (unsigned int)fds.revents);
  return 0;
}

static int case_poll(FAR struct fusetl_srv_s *srv)
{
  return fusetl_pollwake(srv, POLLIN);
}

static int case_pollevents(FAR struct fusetl_srv_s *srv)
{
  return fusetl_pollwake(srv, POLLIN | POLLOUT);
}

static int case_pollready(FAR struct fusetl_srv_s *srv)
{
  struct pollfd fds;
  long start;
  int ret;

  fds.fd     = open(F("f"), O_RDWR | O_CREAT, 0666);
  fds.events = POLLIN | POLLOUT;
  CHECK(fds.fd >= 0, "open=%d", errno);
  srv->ready = POLLOUT;
  start = fusetl_ms();
  ret = poll(&fds, 1, 5000);
  CHECK(ret == 1 && fds.revents == POLLOUT && fusetl_ms() - start < 4000,
        "poll=%d revents=%x", ret, (unsigned int)fds.revents);
  close(fds.fd);
  return 0;
}

static void setup_pollnosys(FAR struct fusetl_srv_s *srv)
{
  srv->fail_op    = FUSE_POLL;
  srv->fail_errno = ENOSYS;
}

static int case_pollnosys(FAR struct fusetl_srv_s *srv)
{
  struct pollfd fds;
  int ret;

  fds.fd     = open(F("f"), O_RDWR | O_CREAT, 0666);
  fds.events = POLLIN | POLLOUT;
  CHECK(fds.fd >= 0, "open=%d", errno);
  ret = poll(&fds, 1, 1000);
  CHECK(ret == 1, "poll=%d errno=%d", ret, errno);
  CHECK(fds.revents == (POLLIN | POLLOUT), "revents=%x",
        (unsigned int)fds.revents);
  close(fds.fd);
  return 0;
}

static int case_ioctl(FAR struct fusetl_srv_s *srv)
{
  struct fusetl_ioc_s ioc;
  int fd = open(F("f"), O_RDWR | O_CREAT, 0666);
  int ret;
  int i;

  CHECK(fd >= 0, "open=%d", errno);
  for (i = 0; i < 4; i++)
    {
      ioc.word[i] = 100 * i;
    }

  ret = ioctl(fd, FUSETL_IOCWR, (unsigned long)&ioc);
  CHECK(ret == 0, "ioctl=%d errno=%d", ret, errno);
  CHECK(ioc.word[0] == 1 && ioc.word[3] == 301, "data=%u,%u",
        (unsigned int)ioc.word[0], (unsigned int)ioc.word[3]);
  CHECK(srv->in_size == sizeof(ioc) && srv->out_size == sizeof(ioc),
        "in=%u out=%u", (unsigned int)srv->in_size,
        (unsigned int)srv->out_size);
  close(fd);
  return 0;
}

static int case_ioctldir(FAR struct fusetl_srv_s *srv)
{
  struct fusetl_ioc_s ioc;
  int fd = open(F("f"), O_RDWR | O_CREAT, 0666);

  CHECK(fd >= 0, "open=%d", errno);
  memset(&ioc, 0, sizeof(ioc));
  CHECK(ioctl(fd, FUSETL_IOCW, (unsigned long)&ioc) == 0, "ioctl=%d",
        errno);
  CHECK(srv->out_size == 0, "IOW in=%u out=%u",
        (unsigned int)srv->in_size, (unsigned int)srv->out_size);
  CHECK(ioctl(fd, FUSETL_IOCR, (unsigned long)&ioc) == 0, "ioctl=%d",
        errno);
  CHECK(srv->in_size == 0, "IOR in=%u out=%u",
        (unsigned int)srv->in_size, (unsigned int)srv->out_size);
  close(fd);
  return 0;
}

/* The server closes the device while a request waits for its reply */

static int case_abort(FAR struct fusetl_srv_s *srv)
{
  struct stat st;
  int ret;

  CHECK(stat(MNT, &st) == 0, "stat=%d", errno);
  errno = 0;
  ret = stat(F(FUSETL_HANG), &st);
  CHECK(ret < 0 && (errno == ENOTCONN || errno == ECONNABORTED),
        "pending ret=%d errno=%d", ret, errno);
  CHECK_ERR(stat(MNT, &st), ENOTCONN);
  CHECK_ERR(mkdir(F("d"), 0777), ENOTCONN);
  return 0;
}

static const struct fusetl_case_s g_cases[] =
{
  FUSETL_CASE(basic, NULL),
  FUSETL_CASE(init, setup_init),
  FUSETL_CASE(oldminor, setup_oldminor),
  FUSETL_CASE(errors, NULL),
  FUSETL_CASE(header, NULL),
  FUSETL_CASE(umask, NULL),
  FUSETL_CASE(excl, NULL),
  FUSETL_CASE(fsync, setup_fsync),
  FUSETL_CASE(release, NULL),
  FUSETL_CASE(flush, NULL),
  FUSETL_CASE(forget, NULL),
  FUSETL_CASE(mknod, setup_mknod),
  FUSETL_CASE(otrunc, NULL),
  FUSETL_CASE(badreply, NULL),
  FUSETL_CASE(replylen, setup_replylen),
  FUSETL_CASE(notify, NULL),
  FUSETL_CASE(notifybad, NULL),
  FUSETL_CASE(poll, NULL),
  FUSETL_CASE(pollevents, NULL),
  FUSETL_CASE(pollready, NULL),
  FUSETL_CASE(pollnosys, setup_pollnosys),
  FUSETL_CASE(ioctl, NULL),
  FUSETL_CASE(ioctldir, NULL),
  FUSETL_CASE(abort, NULL),
};

/* Run one check against a server thread of its own */

static int fusetl_run(FAR const struct fusetl_case_s *tc)
{
  FAR struct fusetl_srv_s *srv = fusetl_srv_new();
  int line;
  int ret;

  if (srv == NULL)
    {
      return __LINE__;
    }

  if (tc->setup != NULL)
    {
      tc->setup(srv);
    }

  srv->fd = open("/dev/fuse", O_RDWR);
  CHECK(srv->fd >= 0, "open=%d", errno);
  CHECK(fusetl_srv_start(srv) == 0, "thread");
  ret = fusetl_mount(srv->fd);
  CHECK(ret == 0, "mount=%d", ret);

  line = tc->run(srv);
  srv->fail_op = 0;

  /* A failed check may leave files open:  then the umount fails */

  ret = fusetl_umount();
  if (ret < 0)
    {
      if (line == 0)
        {
          snprintf(g_detail, sizeof(g_detail), "umount=%d", ret);
          line = __LINE__;
        }

      return line;
    }

  pthread_join(srv->thread, NULL);
  if (srv->fd >= 0)
    {
      close(srv->fd);
    }

  fusetl_srv_free(srv);
  return line;
}

/* /dev/fuse before a file system is attached to it, and after umount */

static int fusetl_device(FAR const char *name)
{
  FAR struct fusetl_srv_s *srv = fusetl_srv_new();
  struct pollfd fds;
  uint8_t small[64];
  int fd;
  int ret;

  CHECK(srv != NULL, "malloc");
  fd = open("/dev/fuse", O_RDWR | O_NONBLOCK);
  CHECK(fd >= 0, "open=%d", errno);

  if (strcmp(name, "eperm") == 0)
    {
      CHECK_ERR((int)read(fd, srv->req, sizeof(srv->req)), EPERM);
      close(fd);
      fusetl_srv_free(srv);
      return 0;
    }

  /* The INIT request is queued by the mount and can be polled */

  ret = fusetl_mount(fd);
  CHECK(ret == 0, "mount=%d", ret);
  fds.fd     = fd;
  fds.events = POLLIN;
  CHECK(poll(&fds, 1, 1000) == 1 && (fds.revents & POLLIN) != 0,
        "no POLLIN");
  CHECK(read(fd, srv->req, sizeof(srv->req)) >=
        (ssize_t)sizeof(struct fuse_in_header), "read=%d", errno);
  CHECK(poll(&fds, 1, 100) == 0, "POLLIN with no request");
  CHECK_ERR((int)read(fd, small, sizeof(small)), EAGAIN);

  /* Answer it, then serve the rest until the umount */

  {
    FAR struct fuse_in_header *h = (FAR void *)srv->req;
    struct
    {
      struct fuse_out_header hout;
      struct fuse_init_out   init;
    } reply;

    memset(&reply, 0, sizeof(reply));
    reply.hout.len       = sizeof(reply);
    reply.hout.unique    = h->unique;
    reply.init.major     = FUSE_KERNEL_VERSION;
    reply.init.minor     = FUSE_KERNEL_MINOR_VERSION;
    reply.init.max_write = FUSE_MAX_WRITE_BUFFER;
    CHECK(write(fd, &reply, sizeof(reply)) == (ssize_t)sizeof(reply),
          "init reply=%d", errno);
  }

  CHECK(fcntl(fd, F_SETFL, 0) == 0, "fcntl=%d", errno);
  srv->fd = fd;
  CHECK(fusetl_srv_start(srv) == 0, "thread");
  ret = fusetl_umount();
  CHECK(ret == 0, "umount=%d", ret);
  pthread_join(srv->thread, NULL);
  CHECK_ERR((int)read(fd, srv->req, sizeof(srv->req)), ENODEV);
  close(fd);
  fusetl_srv_free(srv);
  return 0;
}

/* Serve a file system on dir until it is unmounted */

static int fusetl_serve(FAR const char *dir)
{
  FAR struct fusetl_srv_s *srv = fusetl_srv_new();
  char data[16];
  int total = 0;
  int i;

  CHECK(srv != NULL, "malloc");
  srv->fd = open("/dev/fuse", O_RDWR);
  CHECK(srv->fd >= 0, "open=%d", errno);
  CHECK(fusetl_srv_start(srv) == 0, "thread");
  snprintf(data, sizeof(data), "fd=%d", srv->fd);
  CHECK(mount(NULL, dir, "fuse", 0, data) == 0, "mount=%d", errno);
  printf("fusetl: ready\n");
  fflush(stdout);
  pthread_join(srv->thread, NULL);
  for (i = 0; i < FUSETL_NOPS; i++)
    {
      total += srv->count[i];
    }

  close(srv->fd);
  fusetl_srv_free(srv);
  CHECK(total > 0, "no requests");
  return 0;
}

/* Checks of any mounted directory */

static int fusetl_dir(FAR const char *name, FAR const char *dir)
{
  char path[PATH_MAX];
  struct pollfd fds;
  struct stat st;
  char buf[8];
  off_t off;
  int ret;
  int fd;

  snprintf(path, sizeof(path), "%s/%s.tmp", dir, name);
  fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0666);
  CHECK(fd >= 0, "open=%d", errno);
  CHECK(write(fd, "0123456789", 10) == 10, "write=%d", errno);

  if (strcmp(name, "seekcur") == 0)
    {
      off = lseek(fd, 0, SEEK_CUR);
      CHECK(off == 10, "SEEK_CUR=%d errno=%d", (int)off, errno);
      CHECK(lseek(fd, 2, SEEK_SET) == 2, "SEEK_SET=%d", errno);
      CHECK(read(fd, buf, 3) == 3, "read=%d", errno);
      off = lseek(fd, 1, SEEK_CUR);
      CHECK(off == 6, "SEEK_CUR=%d errno=%d", (int)off, errno);
    }
  else if (strcmp(name, "pollreg") == 0)
    {
      fds.fd     = fd;
      fds.events = POLLIN | POLLOUT;
      ret = poll(&fds, 1, 1000);
      CHECK(ret == 1, "poll=%d errno=%d", ret, errno);
      CHECK(fds.revents == (POLLIN | POLLOUT), "revents=%x",
            (unsigned int)fds.revents);
    }
  else if (strcmp(name, "unlinkopen") == 0)
    {
      CHECK(unlink(path) == 0, "unlink=%d", errno);
      CHECK_ERR(stat(path, &st), ENOENT);
      CHECK(lseek(fd, 0, SEEK_SET) == 0, "lseek=%d", errno);
      CHECK(read(fd, buf, 8) == 8 && memcmp(buf, "01234567", 8) == 0,
            "read=%d", errno);
      CHECK(fstat(fd, &st) == 0 && st.st_size == 10, "fstat=%d", errno);
    }
  else
    {
      CHECK(false, "unknown check");
    }

  close(fd);
  unlink(path);
  return 0;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const char *name;
  int line = __LINE__;
  int i;

  if (argc < 2)
    {
      fprintf(stderr, "Usage: %s <check> [dir] | serve <dir>\n", argv[0]);
      return 1;
    }

  name = argv[1];
  snprintf(g_detail, sizeof(g_detail), "unknown check");

  if (strcmp(name, "serve") == 0 && argc == 3)
    {
      line = fusetl_serve(argv[2]);
    }
  else if (strcmp(name, "eperm") == 0 || strcmp(name, "nonblock") == 0)
    {
      line = fusetl_device(name);
    }
  else if (argc == 3)
    {
      line = fusetl_dir(name, argv[2]);
    }
  else
    {
      for (i = 0; i < nitems(g_cases); i++)
        {
          if (strcmp(name, g_cases[i].name) == 0)
            {
              line = fusetl_run(&g_cases[i]);
              break;
            }
        }
    }

  if (line != 0)
    {
      printf("fusetl: FAIL %s line=%d %s\n", name, line, g_detail);
      return 1;
    }

  printf("fusetl: PASS %s\n", name);
  return 0;
}
