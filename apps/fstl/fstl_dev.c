/****************************************************************************
 * apps/fstl/fstl_dev.c
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.  The
 * ASF licenses this file to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance with the
 * License.  You may obtain a copy of the License at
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
#include <sys/types.h>

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/crc32.h>
#include <nuttx/fs/fs.h>
#include <nuttx/fs/ioctl.h>

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FSTL_HEAD       16    /* Data bytes printed in hex */
#define FSTL_GUARD      16    /* Bytes after the read area */
#define FSTL_FILLER     0xa5  /* Value of the unread buffer */
#define FSTL_MAXREADERS 4

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct fstl_reader_s
{
  FAR const char *path;
  pthread_t       thread;
  size_t          size;
  int             count;
  int             id;
  int             errcode;
  size_t          total;
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static pthread_mutex_t g_fstl_print = PTHREAD_MUTEX_INITIALIZER;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void fstl_hex(FAR char *str, FAR const uint8_t *buf, size_t len)
{
  size_t i;

  if (len > FSTL_HEAD)
    {
      len = FSTL_HEAD;
    }

  for (i = 0; i < len; i++)
    {
      snprintf(&str[i * 2], 3, "%02x", buf[i]);
    }

  if (len == 0)
    {
      strlcpy(str, "-", 2);
    }
}

/* One reader: count read() calls of size bytes, one line per call */

static FAR void *fstl_reader(FAR void *arg)
{
  FAR struct fstl_reader_s *reader = arg;
  char head[FSTL_HEAD * 2 + 1];
  FAR uint8_t *buf;
  size_t area = reader->size + FSTL_GUARD;
  ssize_t nread;
  size_t i;
  int fd;
  int n;

  buf = malloc(area);
  if (buf == NULL)
    {
      reader->errcode = ENOMEM;
      return NULL;
    }

  fd = open(reader->path, O_RDONLY);
  if (fd < 0)
    {
      reader->errcode = errno;
      free(buf);
      return NULL;
    }

  for (n = 0; n < reader->count; n++)
    {
      memset(buf, FSTL_FILLER, area);
      nread = read(fd, buf, reader->size);
      if (nread <= 0 || (size_t)nread > reader->size)
        {
          reader->errcode = nread < 0 ? errno : EIO;
          break;
        }

      /* Nothing after the returned bytes may be changed */

      for (i = nread; i < area && buf[i] == FSTL_FILLER; i++)
        {
        }

      fstl_hex(head, buf, nread);
      pthread_mutex_lock(&g_fstl_print);
      printf("fstl: rand t=%d i=%d ret=%zd crc=%08" PRIx32
             " head=%s tail=%d\n",
             reader->id, n, nread, crc32(buf, nread), head, i == area);
      pthread_mutex_unlock(&g_fstl_print);

      if (i != area)
        {
          reader->errcode = EFAULT;
          break;
        }

      reader->total += nread;
    }

  close(fd);
  free(buf);
  return NULL;
}

/* Open a device for writing, write the pattern, optionally fsync, close.
 * Returns the name of the first failed stage ("done" if none) and its
 * errno.
 */

static FAR const char *fstl_devwr_run(FAR const char *path, off_t offset,
                                      size_t len, uint32_t seed, bool sync,
                                      FAR int *errcode)
{
  FAR const char *stage = "done";
  FAR uint8_t *buf;
  ssize_t nwritten;
  int fd;

  *errcode = 0;
  buf = malloc(len);
  if (buf == NULL)
    {
      *errcode = ENOMEM;
      return "alloc";
    }

  fstl_fill(buf, len, (uint32_t)offset, seed);

  fd = open(path, O_RDWR);
  if (fd < 0)
    {
      *errcode = errno;
      free(buf);
      return "open";
    }

  nwritten = pwrite(fd, buf, len, offset);
  if (nwritten != (ssize_t)len)
    {
      *errcode = nwritten < 0 ? errno : EIO;
      stage    = "write";
    }
  else if (sync && fsync(fd) < 0)
    {
      *errcode = errno;
      stage    = "sync";
    }

  if (close(fd) < 0 && *errcode == 0)
    {
      *errcode = errno;
      stage    = "close";
    }

  free(buf);
  return stage;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* BIOC_GEOMETRY of a block device */

int fstl_geom(FAR const char *path)
{
  struct geometry geo;
  int ret;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL geom step=open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  memset(&geo, 0, sizeof(geo));
  ret = ioctl(fd, BIOC_GEOMETRY, (unsigned long)((uintptr_t)&geo));
  if (ret < 0)
    {
      printf("fstl: FAIL geom step=ioctl errno=%s\n", fstl_errname(errno));
      close(fd);
      return -1;
    }

  close(fd);
  printf("fstl: PASS geom nsectors=%ju sectorsize=%ju writeenabled=%d\n",
         (uintmax_t)geo.geo_nsectors, (uintmax_t)geo.geo_sectorsize,
         geo.geo_writeenabled);
  return OK;
}

/* One pread() of a device: the errno must be the expected one */

int fstl_devrd(FAR const char *path, off_t offset, size_t len,
               FAR const char *expect)
{
  char head[FSTL_HEAD * 2 + 1];
  int expcode = fstl_errparse(expect);
  FAR uint8_t *buf;
  int errcode = 0;
  ssize_t nread;
  int fd;

  buf = malloc(len);
  if (expcode < 0 || buf == NULL)
    {
      printf("fstl: FAIL devrd step=setup\n");
      free(buf);
      return -1;
    }

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL devrd step=open errno=%s\n", fstl_errname(errno));
      free(buf);
      return -1;
    }

  nread = pread(fd, buf, len, offset);
  if (nread < 0)
    {
      errcode = errno;
      nread   = 0;
    }

  close(fd);
  fstl_hex(head, buf, nread);
  printf("fstl: %s devrd ret=%zd errno=%s crc=%08" PRIx32 " head=%s\n",
         errcode == expcode ? "PASS" : "FAIL", nread,
         fstl_errname(errcode), crc32(buf, nread), head);
  free(buf);
  return errcode == expcode ? OK : -1;
}

/* Write the pattern to a device: the first failed stage (open, write,
 * sync, close; "done" if none) and its errno must be the expected ones.
 */

int fstl_devwr(FAR const char *path, off_t offset, size_t len,
               FAR const char *expstage, FAR const char *expect,
               bool sync, FAR const struct fstl_opts_s *opts)
{
  FAR const char *stage;
  int errcode;
  bool pass;

  stage = fstl_devwr_run(path, offset, len, opts->seed, sync, &errcode);
  pass  = strcmp(stage, expstage) == 0 && errcode == fstl_errparse(expect);
  printf("fstl: %s %s stage=%s errno=%s\n", pass ? "PASS" : "FAIL",
         sync ? "devsync" : "devwr", stage, fstl_errname(errcode));
  return pass ? OK : -1;
}

/* Read a character device from nthreads threads, each with its own
 * descriptor: every read() returns 1..size bytes and changes nothing
 * after them.
 */

int fstl_rand(FAR const char *path, size_t size, int count, int nthreads)
{
  struct fstl_reader_s readers[FSTL_MAXREADERS];
  size_t total = 0;
  int errcode = 0;
  int i;

  if (nthreads < 1 || nthreads > FSTL_MAXREADERS || size == 0 || count < 1)
    {
      printf("fstl: FAIL rand step=setup\n");
      return -1;
    }

  memset(readers, 0, sizeof(readers));
  for (i = 0; i < nthreads; i++)
    {
      readers[i].path  = path;
      readers[i].size  = size;
      readers[i].count = count;
      readers[i].id    = i;
    }

  for (i = 1; i < nthreads; i++)
    {
      if (pthread_create(&readers[i].thread, NULL, fstl_reader,
                         &readers[i]) != 0)
        {
          printf("fstl: FAIL rand step=thread\n");
          nthreads = i;
          errcode  = EAGAIN;
          break;
        }
    }

  fstl_reader(&readers[0]);

  for (i = 0; i < nthreads; i++)
    {
      if (i > 0)
        {
          pthread_join(readers[i].thread, NULL);
        }

      if (readers[i].errcode != 0 && errcode == 0)
        {
          errcode = readers[i].errcode;
        }

      total += readers[i].total;
    }

  printf("fstl: %s rand bytes=%zu errno=%s\n",
         errcode == 0 ? "PASS" : "FAIL", total, fstl_errname(errcode));
  return errcode == 0 ? OK : -1;
}
