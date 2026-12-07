/****************************************************************************
 * apps/fstl/fstl_mm.c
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

#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "fstl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FSTL_ANON_PAGES   3
#define FSTL_GROW_MAP     4096
#define FSTL_GROW_SIZE    65536
#define FSTL_GROW_WRITE   32768
#define FSTL_SHM_SIZE     65536

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int fstl_mm_fail(FAR const char *check, int step)
{
  printf("fstl: FAIL %s step=%d errno=%s\n", check, step,
         fstl_errname(errno));
  return -1;
}

static off_t fstl_mm_size(int fd)
{
  struct stat st;

  return fstat(fd, &st) < 0 ? -1 : st.st_size;
}

/* Create path with len bytes of the pattern and open it read/write */

static int fstl_mm_create(FAR const char *path, size_t len, uint32_t seed)
{
  FAR uint8_t *buf;
  int fd;

  buf = malloc(len);
  if (buf == NULL)
    {
      errno = ENOMEM;
      return -1;
    }

  fstl_fill(buf, len, 0, seed);
  fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0644);
  if (fd >= 0 && write(fd, buf, len) != (ssize_t)len)
    {
      close(fd);
      fd = -1;
    }

  free(buf);
  return fd;
}

/* Tell whether len bytes of fd at offset hold the pattern */

static bool fstl_mm_filehas(int fd, off_t offset, size_t len, uint32_t seed)
{
  FAR uint8_t *buf;
  bool ok;

  buf = malloc(len);
  if (buf == NULL)
    {
      return false;
    }

  ok = pread(fd, buf, len, offset) == (ssize_t)len &&
       fstl_check(buf, len, (uint32_t)offset, seed) == len;
  free(buf);
  return ok;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* An anonymous private mapping of three pages: munmap() of the last page
 * keeps the first two, then they are unmapped as well.
 */

int fstl_anonunmap(void)
{
  long pagesize = sysconf(_SC_PAGESIZE);
  size_t len = FSTL_ANON_PAGES * (size_t)pagesize;
  FAR uint8_t *map;
  int step = 0;

  /* 1: map and fill the pages */

  step++;
  map = mmap(NULL, len, PROT_READ | PROT_WRITE,
             MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (pagesize <= 0 || map == MAP_FAILED)
    {
      return fstl_mm_fail("anonunmap", step);
    }

  fstl_fill(map, len, 0, 1);

  /* 2: unmap the last page */

  step++;
  if (munmap(map + len - pagesize, pagesize) != 0)
    {
      return fstl_mm_fail("anonunmap", step);
    }

  /* 3: the first two pages still hold the pattern */

  step++;
  if (fstl_check(map, len - pagesize, 0, 1) != len - pagesize)
    {
      return fstl_mm_fail("anonunmap", step);
    }

  /* 4: unmap them */

  step++;
  if (munmap(map, len - pagesize) != 0)
    {
      return fstl_mm_fail("anonunmap", step);
    }

  printf("fstl: PASS anonunmap pagesize=%ld\n", pagesize);
  return OK;
}

/* A shared mapping of a two-page file: munmap() of the second page keeps
 * the file size and the first page of the mapping.
 */

int fstl_mapshrink(FAR const char *path)
{
  long pagesize = sysconf(_SC_PAGESIZE);
  size_t len = 2 * (size_t)pagesize;
  FAR uint8_t *map = MAP_FAILED;
  int step = 0;
  int fd;

  /* 1: a two-page file, mapped shared */

  step++;
  fd = fstl_mm_create(path, len, 2);
  if (fd < 0)
    {
      return fstl_mm_fail("mapshrink", step);
    }

  map = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (map == MAP_FAILED)
    {
      goto fail;
    }

  /* 2: unmap the second page; the file keeps its size */

  step++;
  if (munmap(map + pagesize, pagesize) != 0 ||
      fstl_mm_size(fd) != (off_t)len)
    {
      goto fail;
    }

  /* 3: the first page of the mapping is intact */

  step++;
  if (fstl_check(map, pagesize, 0, 2) != (size_t)pagesize)
    {
      goto fail;
    }

  /* 4: unmap the first page; the file keeps its size and its data */

  step++;
  if (munmap(map, pagesize) != 0)
    {
      map = MAP_FAILED;
      goto fail;
    }

  map = MAP_FAILED;
  if (fstl_mm_size(fd) != (off_t)len || !fstl_mm_filehas(fd, 0, len, 2))
    {
      goto fail;
    }

  close(fd);
  printf("fstl: PASS mapshrink size=%zu\n", len);
  return OK;

fail:
  fstl_mm_fail("mapshrink", step);
  if (map != MAP_FAILED)
    {
      munmap(map, pagesize);
    }

  close(fd);
  return -1;
}

/* A file with a 4 KiB shared mapping grows with ftruncate() and pwrite();
 * the mapping and read() see the same bytes.
 */

int fstl_mapgrow(FAR const char *path)
{
  FAR uint8_t *map = MAP_FAILED;
  FAR uint8_t *buf;
  int step = 0;
  int fd;

  buf = malloc(FSTL_GROW_MAP);
  if (buf == NULL)
    {
      printf("fstl: FAIL mapgrow malloc\n");
      return -1;
    }

  /* 1: a 4 KiB file, mapped shared */

  step++;
  fd = fstl_mm_create(path, FSTL_GROW_MAP, 3);
  if (fd < 0)
    {
      free(buf);
      return fstl_mm_fail("mapgrow", step);
    }

  map = mmap(NULL, FSTL_GROW_MAP, PROT_READ | PROT_WRITE, MAP_SHARED,
             fd, 0);
  if (map == MAP_FAILED)
    {
      goto fail;
    }

  /* 2: ftruncate() grows the file */

  step++;
  if (ftruncate(fd, FSTL_GROW_SIZE) != 0 ||
      fstl_mm_size(fd) != FSTL_GROW_SIZE)
    {
      goto fail;
    }

  /* 3: pwrite() into the grown part */

  step++;
  fstl_fill(buf, FSTL_GROW_MAP, FSTL_GROW_WRITE, 4);
  if (pwrite(fd, buf, FSTL_GROW_MAP, FSTL_GROW_WRITE) != FSTL_GROW_MAP ||
      fstl_mm_size(fd) != FSTL_GROW_SIZE)
    {
      goto fail;
    }

  /* 4: the mapping still shows the file data */

  step++;
  if (fstl_check(map, FSTL_GROW_MAP, 0, 3) != FSTL_GROW_MAP)
    {
      goto fail;
    }

  /* 5: a store through the mapping is what read() returns */

  step++;
  fstl_fill(map, FSTL_GROW_MAP, 0, 5);
  if (!fstl_mm_filehas(fd, 0, FSTL_GROW_MAP, 5) ||
      !fstl_mm_filehas(fd, FSTL_GROW_WRITE, FSTL_GROW_MAP, 4))
    {
      goto fail;
    }

  /* 6: the extended area between them reads as zeros */

  step++;
  memset(buf, 0xff, FSTL_GROW_MAP);
  if (pread(fd, buf, FSTL_GROW_MAP, FSTL_GROW_MAP) != FSTL_GROW_MAP ||
      buf[0] != 0 || memcmp(buf, buf + 1, FSTL_GROW_MAP - 1) != 0)
    {
      goto fail;
    }

  step++;
  if (munmap(map, FSTL_GROW_MAP) != 0)
    {
      map = MAP_FAILED;
      goto fail;
    }

  close(fd);
  free(buf);
  printf("fstl: PASS mapgrow size=%d\n", FSTL_GROW_SIZE);
  return OK;

fail:
  fstl_mm_fail("mapgrow", step);
  if (map != MAP_FAILED)
    {
      munmap(map, FSTL_GROW_MAP);
    }

  close(fd);
  free(buf);
  return -1;
}

/* msync(MS_SYNC) of a read-only shared mapping of a file opened for
 * reading only.  The file holds the pattern (seed 0).
 */

int fstl_msyncro(FAR const char *path)
{
  FAR uint8_t *map;
  off_t size;
  int step = 0;
  int fd;

  /* 1: open for reading, map the whole file */

  step++;
  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      return fstl_mm_fail("msyncro", step);
    }

  size = fstl_mm_size(fd);
  map = size > 0 ? mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0) :
                   MAP_FAILED;
  if (map == MAP_FAILED)
    {
      fstl_mm_fail("msyncro", step);
      close(fd);
      return -1;
    }

  /* 2: the mapping holds the file data */

  step++;
  if (fstl_check(map, size, 0, 0) != (size_t)size)
    {
      goto fail;
    }

  /* 3: msync() succeeds */

  step++;
  if (msync(map, size, MS_SYNC) != 0)
    {
      goto fail;
    }

  /* 4: munmap() succeeds, the file is unchanged */

  step++;
  if (munmap(map, size) != 0)
    {
      fstl_mm_fail("msyncro", step);
      close(fd);
      return -1;
    }

  if (fstl_mm_size(fd) != size || !fstl_mm_filehas(fd, 0, size, 0))
    {
      fstl_mm_fail("msyncro", step);
      close(fd);
      return -1;
    }

  close(fd);
  printf("fstl: PASS msyncro size=%lld\n", (long long)size);
  return OK;

fail:
  fstl_mm_fail("msyncro", step);
  munmap(map, size);
  close(fd);
  return -1;
}

#ifdef CONFIG_FS_SHMFS
/* A mapped shared memory object grows with ftruncate() */

int fstl_shmgrow(FAR const char *name)
{
  FAR uint8_t *map = MAP_FAILED;
  int step = 0;
  int fd;

  /* 1: a new object of FSTL_SHM_SIZE bytes, mapped shared and filled */

  step++;
  shm_unlink(name);
  fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
  if (fd < 0)
    {
      return fstl_mm_fail("shmgrow", step);
    }

  if (ftruncate(fd, FSTL_SHM_SIZE) != 0)
    {
      goto fail;
    }

  map = mmap(NULL, FSTL_SHM_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED,
             fd, 0);
  if (map == MAP_FAILED)
    {
      goto fail;
    }

  fstl_fill(map, FSTL_SHM_SIZE, 0, 6);

  /* 2: ftruncate() to twice the size succeeds and sets the size */

  step++;
  if (ftruncate(fd, 2 * FSTL_SHM_SIZE) != 0 ||
      fstl_mm_size(fd) != 2 * FSTL_SHM_SIZE)
    {
      goto fail;
    }

  /* 3: the mapping keeps its data */

  step++;
  if (fstl_check(map, FSTL_SHM_SIZE, 0, 6) != FSTL_SHM_SIZE)
    {
      goto fail;
    }

  munmap(map, FSTL_SHM_SIZE);
  close(fd);
  shm_unlink(name);
  printf("fstl: PASS shmgrow size=%d\n", 2 * FSTL_SHM_SIZE);
  return OK;

fail:
  fstl_mm_fail("shmgrow", step);
  if (map != MAP_FAILED)
    {
      munmap(map, FSTL_SHM_SIZE);
    }

  close(fd);
  shm_unlink(name);
  return -1;
}

/* Child of shmexit: a new object of FSTL_SHM_SIZE bytes, mapped and
 * unlinked; the child exits without munmap() and close().
 */

int fstl_shmchild(FAR const char *name)
{
  FAR uint8_t *map;
  int fd;

  fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
  if (fd < 0)
    {
      printf("fstl child: shm_open errno=%s\n", fstl_errname(errno));
      return EXIT_FAILURE;
    }

  if (ftruncate(fd, FSTL_SHM_SIZE) != 0)
    {
      printf("fstl child: ftruncate errno=%s\n", fstl_errname(errno));
      shm_unlink(name);
      return EXIT_FAILURE;
    }

  map = mmap(NULL, FSTL_SHM_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED,
             fd, 0);
  if (map == MAP_FAILED)
    {
      printf("fstl child: mmap errno=%s\n", fstl_errname(errno));
      shm_unlink(name);
      return EXIT_FAILURE;
    }

  memset(map, 0x5a, FSTL_SHM_SIZE);
  if (shm_unlink(name) != 0)
    {
      printf("fstl child: shm_unlink errno=%s\n", fstl_errname(errno));
      return EXIT_FAILURE;
    }

  return EXIT_SUCCESS;
}

/* rounds children, one after the other, run fstl_shmchild() */

int fstl_shmexit(FAR const char *name, int rounds)
{
  FAR char *args[4];
  pid_t pid;
  int status;
  int i;

  shm_unlink(name);
  for (i = 0; i < rounds; i++)
    {
      args[0] = "child";
      args[1] = "shm";
      args[2] = (FAR char *)name;
      args[3] = NULL;

      pid = fstl_spawn(args);
      if (pid < 0)
        {
          printf("fstl: FAIL shmexit round=%d spawn errno=%s\n", i,
                 fstl_errname(-pid));
          return -1;
        }

      if (waitpid(pid, &status, 0) != pid)
        {
          printf("fstl: FAIL shmexit round=%d waitpid errno=%s\n", i,
                 fstl_errname(errno));
          return -1;
        }

      if (!WIFEXITED(status) || WEXITSTATUS(status) != EXIT_SUCCESS)
        {
          printf("fstl: FAIL shmexit round=%d status=0x%x\n", i, status);
          return -1;
        }
    }

  printf("fstl: PASS shmexit rounds=%d size=%d\n", rounds, FSTL_SHM_SIZE);
  return OK;
}
#endif /* CONFIG_FS_SHMFS */
