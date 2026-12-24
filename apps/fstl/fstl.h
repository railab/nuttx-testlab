/****************************************************************************
 * apps/fstl/fstl.h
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

#ifndef __APPS_FSTL_FSTL_H
#define __APPS_FSTL_FSTL_H

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* Version n of a power loss file holds FSTL_PL_SIZE(base, n) bytes */

#define FSTL_PL_STEP    100
#define FSTL_PL_SIZE(base, n) ((off_t)(base) + ((n) % 8) * FSTL_PL_STEP)

/* Buffer of fstl_putall() and fstl_getall() */

#define FSTL_PL_BUFSIZE 512

/****************************************************************************
 * Public Types
 ****************************************************************************/

/* Options shared by the data checks */

struct fstl_opts_s
{
  uint32_t seed;     /* Pattern seed (-s) */
  size_t   bufsize;  /* I/O buffer size (-b) */
  bool     append;   /* Open with O_APPEND (-a) */
  bool     quiet;    /* No per-entry lines (-q) */
  bool     follow;   /* stat() entries, not lstat() (-L) */
  long     count;    /* Expected entry count, -1: any (-n) */
};

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

/* Pattern helpers (fstl_main.c) */

void fstl_fill(FAR uint8_t *buf, size_t len, uint32_t offset,
               uint32_t seed);
size_t fstl_check(FAR const uint8_t *buf, size_t len, uint32_t offset,
                  uint32_t seed);
FAR const char *fstl_errname(int errcode);
int fstl_errparse(FAR const char *name);

/* Data checks (fstl_io.c) */

int fstl_write(FAR const char *path, off_t size,
               FAR const struct fstl_opts_s *opts);
int fstl_verify(FAR const char *path, off_t size,
                FAR const struct fstl_opts_s *opts);
int fstl_pio(FAR const char *path);
int fstl_twofd(FAR const char *path);
int fstl_trunc(FAR const char *path);
int fstl_append(FAR const char *path);
int fstl_sync(FAR const char *path);
int fstl_conc(FAR const char *dir, int nthreads, off_t size);
int fstl_extend(FAR const char *path);
int fstl_iov(FAR const char *path);
int fstl_offs(FAR const char *path);

/* Name space checks (fstl_dir.c) */

int fstl_expect(FAR const char *check, FAR const char *op, int errcode,
                FAR const char *expect);
int fstl_ls(FAR const char *dir, FAR const struct fstl_opts_s *opts);
int fstl_stat(FAR const char *path);
int fstl_statfs(FAR const char *path);
int fstl_chmod(FAR const char *path, FAR const char *mode);
int fstl_utime(FAR const char *path, FAR const char *sec);
int fstl_deep(FAR const char *dir, int depth);
int fstl_fillrm(FAR const char *dir, int count);
int fstl_err(int argc, FAR char *argv[]);
int fstl_path(FAR const char *path);
int fstl_mount(FAR const char *source, FAR const char *fstype,
               FAR const char *target, FAR const char *data,
               FAR const char *expect);
int fstl_umount(FAR const char *target, FAR const char *expect);
int fstl_exec(int argc, FAR char *argv[]);

/* Memory mapping checks (fstl_mm.c) */

int fstl_anonunmap(void);
int fstl_mapshrink(FAR const char *path);
int fstl_mapgrow(FAR const char *path);
int fstl_msyncro(FAR const char *path);
#ifdef CONFIG_FS_SHMFS
int fstl_shmgrow(FAR const char *name);
int fstl_shmchild(FAR const char *name);
int fstl_shmexit(FAR const char *name, int rounds);
#endif

/* Checks with child tasks and the current directory (fstl_task.c) */

int fstl_child(int argc, FAR char *argv[]);
pid_t fstl_spawn(FAR char *args[]);
int fstl_refs(FAR const char *path);
int fstl_procrd(int argc, FAR char *argv[]);
int fstl_cwdexec(int argc, FAR char *argv[]);
int fstl_cwdmv(FAR const char *dir);
int fstl_cwdumount(FAR const char *mnt);
int fstl_fdkeep(FAR const char *op, FAR const char *path,
                FAR const char *path2);

/* Device node checks (fstl_dev.c) */

int fstl_geom(FAR const char *path);
int fstl_devrd(FAR const char *path, off_t offset, size_t len,
               FAR const char *expect);
int fstl_devwr(FAR const char *path, off_t offset, size_t len,
               FAR const char *expstage, FAR const char *expect,
               bool sync, FAR const struct fstl_opts_s *opts);
int fstl_rand(FAR const char *path, size_t size, int count, int nthreads);

/* Record lock checks (fstl_lock.c) */

int fstl_lock(FAR const char *check, FAR const char *path);

/* Storage media checks (fstl_media.c) */

void fstl_report(FAR const char *what, long long value);
int fstl_putall(int fd, FAR uint8_t *buf, off_t offset, off_t len,
                uint32_t seed);
off_t fstl_getall(int fd, FAR uint8_t *buf, off_t len, uint32_t seed);
int fstl_dirents(FAR const char *dir, FAR const struct fstl_opts_s *opts);
int fstl_oflag(FAR const char *how, FAR const char *path,
               FAR const char *expect);
int fstl_plrename(FAR const char *dir, off_t base);
int fstl_plwhole(FAR const char *path, off_t base);
int fstl_plappend(FAR const char *path, off_t chunk,
                  FAR const struct fstl_opts_s *opts);
int fstl_plprefix(FAR const char *path, off_t min,
                  FAR const struct fstl_opts_s *opts);

/* Flash file system checks (fstl_flash.c) */

#ifdef CONFIG_FS_NXFFS
int fstl_nxinit(FAR const char *mtd);
#endif
int fstl_volctl(FAR const char *path, FAR const char *cmd,
                unsigned long arg, FAR const char *expect);
int fstl_patch(FAR const char *path, off_t size, off_t offset, off_t len,
               FAR const struct fstl_opts_s *opts);
int fstl_gap(FAR const char *path, off_t size, off_t gap,
             FAR const struct fstl_opts_s *opts);
int fstl_resize(FAR const char *path, off_t old, off_t new,
                FAR const struct fstl_opts_s *opts);
int fstl_seekcur(FAR const char *path, off_t size,
                 FAR const struct fstl_opts_s *opts);
int fstl_unlopen(FAR const char *path);
int fstl_renopen(FAR const char *old, FAR const char *new);
int fstl_fillvol(FAR const char *dir, off_t size,
                 FAR const struct fstl_opts_s *opts);
int fstl_chkvol(FAR const char *dir, off_t size,
                FAR const struct fstl_opts_s *opts);
int fstl_fillone(FAR const char *path, FAR const struct fstl_opts_s *opts);
int fstl_rewrite(FAR const char *path, off_t size, int count);
int fstl_twowr(FAR const char *path1, FAR const char *path2, off_t size);
int fstl_dupwr(FAR const char *path);
int fstl_packrd(FAR const char *path, off_t size,
                FAR const struct fstl_opts_s *opts);
int fstl_umbusy(FAR const char *path, FAR const char *mnt);
int fstl_plnew(FAR const char *dir, off_t base);
int fstl_flash(FAR const char *check, int nargs, FAR char *args[],
               FAR const struct fstl_opts_s *opts);

/* Checks of files that are only read (fstl_ro.c) */

int fstl_crc(FAR const char *path, FAR const struct fstl_opts_s *opts);
int fstl_rdpos(FAR const char *check, FAR const char *path, off_t size,
               FAR const struct fstl_opts_s *opts);
int fstl_rdconc(FAR const char *path, off_t size,
                FAR const struct fstl_opts_s *opts);
int fstl_busy(FAR const char *mnt, FAR const char *path, off_t size,
              FAR const struct fstl_opts_s *opts);

/* CROMFS image of the build (fstl_cromfs.c) */

#ifdef CONFIG_TESTLAB_FSTL_CROMFS
int fstl_cromload(FAR const char *path);
#endif

#endif /* __APPS_FSTL_FSTL_H */
