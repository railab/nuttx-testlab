/****************************************************************************
 * apps/fstl/fstl_cromfs.c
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

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/compiler.h>

#include "fstl.h"

/****************************************************************************
 * Public Data
 ****************************************************************************/

/* The CROMFS image of the build.  The file system only ever has this one
 * (extern const in fs/cromfs/fs_cromfs.c); here it is RAM, so that one
 * build can mount many images.
 */

uint8_t g_cromfs_image[CONFIG_TESTLAB_FSTL_CROMFS_SIZE] aligned_data(8);

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/* cromload <file>: make a gencromfs image the CROMFS image of the build.
 * CROMFS must not be mounted.
 */

int fstl_cromload(FAR const char *path)
{
  size_t size = 0;
  ssize_t ret;
  int fd;

  fd = open(path, O_RDONLY);
  if (fd < 0)
    {
      printf("fstl: FAIL cromload open errno=%s\n", fstl_errname(errno));
      return -1;
    }

  memset(g_cromfs_image, 0, sizeof(g_cromfs_image));
  while ((ret = read(fd, &g_cromfs_image[size],
                     sizeof(g_cromfs_image) - size)) > 0)
    {
      size += ret;
    }

  close(fd);
  if (ret < 0 || size == sizeof(g_cromfs_image))
    {
      printf("fstl: FAIL cromload size=%zu max=%zu errno=%s\n", size,
             sizeof(g_cromfs_image) - 1, fstl_errname(errno));
      return -1;
    }

  printf("fstl: PASS cromload size=%zu\n", size);
  return OK;
}
