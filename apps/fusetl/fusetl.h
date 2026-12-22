/****************************************************************************
 * apps/fusetl/fusetl.h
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

#ifndef __APPS_FUSETL_FUSETL_H
#define __APPS_FUSETL_FUSETL_H

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <nuttx/fuse.h>

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FUSETL_NOPS      64
#define FUSETL_NNODES    48
#define FUSETL_NDENTS    64
#define FUSETL_NAMELEN   32
#define FUSETL_HANG      "hang"

/* Ioctl commands of the server: add one to every word of the argument */

#define FUSETL_IOC_TYPE  0xfa

struct fusetl_ioc_s
{
  uint32_t word[4];
};

#define FUSETL_IOCWR     _IOWR(FUSETL_IOC_TYPE, 1, struct fusetl_ioc_s)
#define FUSETL_IOCW      _IOW(FUSETL_IOC_TYPE, 2, struct fusetl_ioc_s)
#define FUSETL_IOCR      _IOR(FUSETL_IOC_TYPE, 3, struct fusetl_ioc_s)

/****************************************************************************
 * Public Types
 ****************************************************************************/

struct fusetl_node_s
{
  uint32_t     mode;       /* 0: free */
  uint32_t     nlink;
  uint32_t     lookups;    /* Lookup count not yet forgotten */
  uint32_t     forgotten;  /* Sum of the nlookup of the FORGETs */
  size_t       size;
  size_t       alloc;
  FAR uint8_t *data;
};

struct fusetl_dent_s
{
  uint64_t parent;         /* 0: free */
  uint64_t ino;
  char     name[FUSETL_NAMELEN + 1];
};

struct fusetl_srv_s
{
  int       fd;            /* /dev/fuse */
  pthread_t thread;

  /* Behaviour, set before the server starts */

  int       fail_op;       /* Opcode answered with fail_errno */
  int       fail_errno;
  int       init_minor;    /* Minor version of the INIT reply */
  int       init_delay;    /* Milliseconds before the INIT reply */
  bool      badlen;        /* GETATTR: first reply with a wrong length */

  /* Observations */

  int       count[FUSETL_NOPS];
  int       first_op;
  int       init_major;
  int       early;         /* A request was queued before the INIT reply */
  int       badlen_errno;  /* Result of the wrong-length reply, 0: taken */
  int       len_bad;       /* Header length differs from the read size */
  uint32_t  pid;           /* Of the last request */
  uint32_t  uid;
  uint32_t  gid;
  uint32_t  in_size;       /* Of the last IOCTL */
  uint32_t  out_size;
  volatile uint32_t ready; /* Events POLL reports */
  volatile uint64_t kh;    /* Poll handle of the last POLL */

  /* File system */

  struct fusetl_node_s node[FUSETL_NNODES];
  struct fusetl_dent_s dent[FUSETL_NDENTS];
  uint8_t   req[FUSE_MIN_READ_BUFFER];
  uint8_t   rep[sizeof(struct fuse_out_header) + FUSE_MIN_READ_BUFFER];
};

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

/* The in-memory server (fusetl_srv.c) */

FAR struct fusetl_srv_s *fusetl_srv_new(void);
void fusetl_srv_free(FAR struct fusetl_srv_s *srv);
int fusetl_srv_start(FAR struct fusetl_srv_s *srv);
FAR struct fusetl_node_s *fusetl_srv_find(FAR struct fusetl_srv_s *srv,
                                          uint64_t parent,
                                          FAR const char *name,
                                          FAR uint64_t *ino);
int fusetl_srv_notify(FAR struct fusetl_srv_s *srv, int code,
                      FAR const void *data, size_t len);

#endif /* __APPS_FUSETL_FUSETL_H */
