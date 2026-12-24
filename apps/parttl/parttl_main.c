/****************************************************************************
 * apps/parttl/parttl_main.c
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

/* parttl list <dev>
 *   parse_block_partition() with a handler that prints each partition:
 *   "parttl: part index= first= n= bs= name=<rest of the line>"
 * parttl reg <dev> <dir>
 *   parse_block_partition() with its own handler, which registers the
 *   named partitions in <dir>
 * parttl nodes <dev> <prefix>
 *   the same with a handler that registers <prefix><index>
 * parttl info <node>
 *   BIOC_PARTINFO
 * parttl rd|wr <node> <sector> <count>
 *   one read or write call of the block driver
 *
 * Verdict: "parttl: PASS|FAIL <command> ..."
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/types.h>

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <malloc.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <nuttx/crc32.h>
#include <nuttx/fs/fs.h>
#include <nuttx/fs/ioctl.h>
#include <nuttx/fs/partition.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define PARTTL_MAXPARTS  512   /* More handler calls than any test disk */
#define PARTTL_FILLER    0xa5  /* Buffer content before a read */
#define PARTTL_PATTERN   0x5a  /* Data that wr writes */

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct parttl_state_s
{
  FAR const char *cmd;
  FAR const char *dev;
  FAR const char *prefix;  /* NULL: print only */
  int             count;
  int             errcode; /* First registration error */
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Partition handler: print or register one partition.  The parser cannot
 * be stopped by its handler, so a parser that does not end is left with
 * exit().
 */

static void parttl_handler(FAR struct partition_s *part, FAR void *arg)
{
  FAR struct parttl_state_s *state = arg;
  char path[PATH_MAX];
  int ret;

  if (++state->count > PARTTL_MAXPARTS)
    {
      printf("parttl: FAIL %s endless n=%d\n", state->cmd, state->count);
      fflush(stdout);
      exit(EXIT_FAILURE);
    }

  if (state->prefix == NULL)
    {
      printf("parttl: part index=%zu first=%zu n=%zu bs=%zu name=%s\n",
             part->index, part->firstblock, part->nblocks,
             part->blocksize, part->name);
      return;
    }

  snprintf(path, sizeof(path), "%s%zu", state->prefix, part->index);
  ret = register_blockpartition(path, 0660, state->dev, part->firstblock,
                                part->nblocks);
  if (ret < 0 && state->errcode == 0)
    {
      state->errcode = -ret;
    }
}

static int parttl_parse(FAR const char *cmd, FAR const char *dev,
                        FAR const char *prefix)
{
  struct parttl_state_s state;
  bool pass;
  int ret;

  memset(&state, 0, sizeof(state));
  state.cmd    = cmd;
  state.dev    = dev;
  state.prefix = prefix;

  ret  = parse_block_partition(dev, parttl_handler, &state);
  pass = ret >= 0 && state.errcode == 0;
  printf("parttl: %s %s ret=%d n=%d errno=%d\n", pass ? "PASS" : "FAIL",
         cmd, ret, state.count, state.errcode);
  return pass ? OK : -1;
}

static int parttl_reg(FAR const char *dev, FAR char *dir)
{
  int ret = parse_block_partition(dev, NULL, dir);

  printf("parttl: %s reg ret=%d\n", ret >= 0 ? "PASS" : "FAIL", ret);
  return ret >= 0 ? OK : -1;
}

static int parttl_info(FAR const char *node)
{
  struct partition_info_s info;
  int errcode = 0;
  int fd;

  memset(&info, 0, sizeof(info));
  fd = open(node, O_RDONLY);
  if (fd < 0)
    {
      printf("parttl: FAIL info step=open errno=%d\n", errno);
      return -1;
    }

  if (ioctl(fd, BIOC_PARTINFO, (unsigned long)((uintptr_t)&info)) < 0)
    {
      errcode = errno;
    }

  close(fd);
  printf("parttl: %s info start=%jd n=%zu bs=%zu parent=%s errno=%d\n",
         errcode == 0 ? "PASS" : "FAIL", (intmax_t)info.startsector,
         info.numsectors, info.sectorsize, info.parent, errcode);
  return errcode == 0 ? OK : -1;
}

/* One call of the block driver's read or write method, the interface that
 * file systems use.  Prints its return value and, for a read, how many
 * bytes of the buffer it changed and their checksum.
 */

static int parttl_rdwr(FAR const char *node, blkcnt_t sector,
                       unsigned int count, bool wr)
{
  FAR struct inode *inode;
  struct geometry geo;
  FAR uint8_t *buf;
  ssize_t nsectors;
  size_t changed;
  size_t len;
  int ret;

  ret = open_blockdriver(node, wr ? 0 : MS_RDONLY, &inode);
  if (ret < 0)
    {
      printf("parttl: FAIL %s step=open ret=%d\n", wr ? "wr" : "rd", ret);
      return -1;
    }

  ret = inode->u.i_bops->geometry(inode, &geo);
  len = ret < 0 ? 0 : count * geo.geo_sectorsize;
  buf = len > 0 ? memalign(64, len) : NULL;
  if (buf == NULL)
    {
      printf("parttl: FAIL %s step=setup ret=%d\n", wr ? "wr" : "rd", ret);
      close_blockdriver(inode);
      return -1;
    }

  memset(buf, wr ? PARTTL_PATTERN : PARTTL_FILLER, len);
  if (wr)
    {
      nsectors = inode->u.i_bops->write(inode, buf, sector, count);
    }
  else
    {
      nsectors = inode->u.i_bops->read(inode, buf, sector, count);
    }

  close_blockdriver(inode);

  changed = wr ? 0 : len;
  while (changed > 0 && buf[changed - 1] == PARTTL_FILLER)
    {
      changed--;
    }

  printf("parttl: PASS %s ret=%zd changed=%zu crc=%08" PRIx32 "\n",
         wr ? "wr" : "rd", nsectors, changed, crc32(buf, changed));
  free(buf);
  return OK;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const char *cmd = argc > 1 ? argv[1] : "";
  int ret;

  if (strcmp(cmd, "list") == 0 && argc == 3)
    {
      ret = parttl_parse(cmd, argv[2], NULL);
    }
  else if (strcmp(cmd, "reg") == 0 && argc == 4)
    {
      ret = parttl_reg(argv[2], argv[3]);
    }
  else if (strcmp(cmd, "nodes") == 0 && argc == 4)
    {
      ret = parttl_parse(cmd, argv[2], argv[3]);
    }
  else if (strcmp(cmd, "info") == 0 && argc == 3)
    {
      ret = parttl_info(argv[2]);
    }
  else if ((strcmp(cmd, "rd") == 0 || strcmp(cmd, "wr") == 0) && argc == 5)
    {
      ret = parttl_rdwr(argv[2], strtoul(argv[3], NULL, 0),
                        strtoul(argv[4], NULL, 0), cmd[0] == 'w');
    }
  else
    {
      printf("usage: parttl list <dev> | reg <dev> <dir> |\n"
             "       nodes <dev> <prefix> | info <node> |\n"
             "       rd|wr <node> <sector> <count>\n");
      return EXIT_FAILURE;
    }

  return ret < 0 ? EXIT_FAILURE : EXIT_SUCCESS;
}
