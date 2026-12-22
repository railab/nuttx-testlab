/****************************************************************************
 * apps/fusetl/fusetl_srv.c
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
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "fusetl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FUSETL_DATAMAX   65536
#define FUSETL_REPMAX    FUSE_MIN_READ_BUFFER

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void fusetl_attr(FAR struct fusetl_srv_s *srv, uint64_t ino,
                        FAR struct fuse_attr *attr)
{
  FAR struct fusetl_node_s *node = &srv->node[ino - 1];

  memset(attr, 0, sizeof(*attr));
  attr->ino     = ino;
  attr->mode    = node->mode;
  attr->nlink   = node->nlink;
  attr->size    = node->size;
  attr->blocks  = (node->size + 511) / 512;
  attr->blksize = 4096;
}

static FAR struct fusetl_dent_s *fusetl_dent(FAR struct fusetl_srv_s *srv,
                                             uint64_t parent,
                                             FAR const char *name)
{
  int i;

  for (i = 0; i < FUSETL_NDENTS; i++)
    {
      if (srv->dent[i].parent == parent &&
          strcmp(srv->dent[i].name, name) == 0)
        {
          return &srv->dent[i];
        }
    }

  return NULL;
}

static int fusetl_link(FAR struct fusetl_srv_s *srv, uint64_t parent,
                       FAR const char *name, uint64_t ino)
{
  int i;

  if (strlen(name) > FUSETL_NAMELEN)
    {
      return -ENAMETOOLONG;
    }

  if (fusetl_dent(srv, parent, name) != NULL)
    {
      return -EEXIST;
    }

  for (i = 0; i < FUSETL_NDENTS; i++)
    {
      if (srv->dent[i].parent == 0)
        {
          srv->dent[i].parent = parent;
          srv->dent[i].ino    = ino;
          strlcpy(srv->dent[i].name, name, sizeof(srv->dent[i].name));
          srv->node[ino - 1].nlink++;
          return 0;
        }
    }

  return -ENOSPC;
}

static int fusetl_mknode(FAR struct fusetl_srv_s *srv, uint64_t parent,
                         FAR const char *name, uint32_t mode,
                         FAR uint64_t *ino)
{
  int ret;
  int i;

  for (i = 0; i < FUSETL_NNODES; i++)
    {
      if (srv->node[i].mode == 0)
        {
          memset(&srv->node[i], 0, sizeof(srv->node[i]));
          srv->node[i].mode = mode;
          ret = fusetl_link(srv, parent, name, i + 1);
          if (ret < 0)
            {
              srv->node[i].mode = 0;
              return ret;
            }

          *ino = i + 1;
          return 0;
        }
    }

  return -ENOSPC;
}

static int fusetl_resize(FAR struct fusetl_node_s *node, size_t size)
{
  FAR uint8_t *data;

  if (size > FUSETL_DATAMAX)
    {
      return -EFBIG;
    }

  if (size > node->alloc)
    {
      data = realloc(node->data, size);
      if (data == NULL)
        {
          return -ENOMEM;
        }

      node->data  = data;
      node->alloc = size;
    }

  if (size > node->size)
    {
      memset(node->data + node->size, 0, size - node->size);
    }

  node->size = size;
  return 0;
}

static int fusetl_remove(FAR struct fusetl_srv_s *srv, uint64_t parent,
                         FAR const char *name, bool dir)
{
  FAR struct fusetl_dent_s *dent = fusetl_dent(srv, parent, name);
  FAR struct fusetl_node_s *node;
  int i;

  if (dent == NULL)
    {
      return -ENOENT;
    }

  node = &srv->node[dent->ino - 1];
  if (dir && !S_ISDIR(node->mode))
    {
      return -ENOTDIR;
    }

  if (!dir && S_ISDIR(node->mode))
    {
      return -EISDIR;
    }

  if (dir)
    {
      for (i = 0; i < FUSETL_NDENTS; i++)
        {
          if (srv->dent[i].parent == dent->ino)
            {
              return -ENOTEMPTY;
            }
        }
    }

  /* The node itself stays: the client may still use its node id */

  node->nlink--;
  dent->parent = 0;
  return 0;
}

static int fusetl_entry(FAR struct fusetl_srv_s *srv, uint64_t ino,
                        FAR void *out)
{
  FAR struct fuse_entry_out *entry = out;

  memset(entry, 0, sizeof(*entry));
  entry->nodeid = ino;
  fusetl_attr(srv, ino, &entry->attr);
  srv->node[ino - 1].lookups++;
  return sizeof(*entry);
}

static int fusetl_readdir(FAR struct fusetl_srv_s *srv, uint64_t dir,
                          FAR const struct fuse_read_in *in,
                          FAR uint8_t *out)
{
  FAR struct fuse_dirent *de;
  size_t len = 0;
  size_t max = in->size < FUSETL_REPMAX ? in->size : FUSETL_REPMAX;
  size_t rec;
  int i;

  for (i = in->offset; i < FUSETL_NDENTS; i++)
    {
      if (srv->dent[i].parent != dir)
        {
          continue;
        }

      rec = FUSE_DIRENT_ALIGN(FUSE_NAME_OFFSET +
                              strlen(srv->dent[i].name));
      if (len + rec > max)
        {
          break;
        }

      de = (FAR struct fuse_dirent *)(out + len);
      memset(de, 0, rec);
      de->ino     = srv->dent[i].ino;
      de->off     = i + 1;
      de->namelen = strlen(srv->dent[i].name);
      de->type    = (srv->node[de->ino - 1].mode & S_IFMT) >> 12;
      memcpy(de->name, srv->dent[i].name, de->namelen);
      len += rec;
    }

  return len;
}

/* Handle one request.  Returns the reply length or a negated errno. */

static int fusetl_handle(FAR struct fusetl_srv_s *srv,
                         FAR const struct fuse_in_header *h,
                         FAR const void *arg, FAR uint8_t *out)
{
  FAR struct fusetl_node_s *node = &srv->node[h->nodeid - 1];
  FAR const char *name = arg;
  FAR struct fusetl_dent_s *dent;
  uint64_t ino;
  int ret;

  switch (h->opcode)
    {
      case FUSE_LOOKUP:
        dent = fusetl_dent(srv, h->nodeid, name);
        return dent ? fusetl_entry(srv, dent->ino, out) : -ENOENT;

      case FUSE_GETATTR:
        {
          FAR struct fuse_attr_out *a = (FAR void *)out;

          memset(a, 0, sizeof(*a));
          fusetl_attr(srv, h->nodeid, &a->attr);
          return sizeof(*a);
        }

      case FUSE_SETATTR:
        {
          FAR const struct fuse_setattr_in *in = arg;
          FAR struct fuse_attr_out *a = (FAR void *)out;

          if ((in->valid & FATTR_SIZE) != 0)
            {
              ret = fusetl_resize(node, in->size);
              if (ret < 0)
                {
                  return ret;
                }
            }

          if ((in->valid & FATTR_MODE) != 0)
            {
              node->mode = (node->mode & S_IFMT) | (in->mode & 07777);
            }

          memset(a, 0, sizeof(*a));
          fusetl_attr(srv, h->nodeid, &a->attr);
          return sizeof(*a);
        }

      case FUSE_MKNOD:
        {
          FAR const struct fuse_mknod_in *in = arg;

          ret = fusetl_mknode(srv, h->nodeid, (FAR const char *)(in + 1),
                              S_IFREG | (in->mode & 07777), &ino);
          return ret < 0 ? ret : fusetl_entry(srv, ino, out);
        }

      case FUSE_MKDIR:
        {
          FAR const struct fuse_mkdir_in *in = arg;

          ret = fusetl_mknode(srv, h->nodeid, (FAR const char *)(in + 1),
                              S_IFDIR | (in->mode & 07777), &ino);
          return ret < 0 ? ret : fusetl_entry(srv, ino, out);
        }

      case FUSE_SYMLINK:
        {
          FAR const char *target = name + strlen(name) + 1;

          ret = fusetl_mknode(srv, h->nodeid, name, S_IFLNK | 0777, &ino);
          if (ret >= 0)
            {
              ret = fusetl_resize(&srv->node[ino - 1], strlen(target));
            }

          if (ret < 0)
            {
              return ret;
            }

          memcpy(srv->node[ino - 1].data, target, strlen(target));
          return fusetl_entry(srv, ino, out);
        }

      case FUSE_READLINK:
        memcpy(out, node->data, node->size);
        return node->size;

      case FUSE_LINK:
        {
          FAR const struct fuse_link_in *in = arg;

          ret = fusetl_link(srv, h->nodeid, (FAR const char *)(in + 1),
                            in->oldnodeid);
          return ret < 0 ? ret : fusetl_entry(srv, in->oldnodeid, out);
        }

      case FUSE_UNLINK:
        return fusetl_remove(srv, h->nodeid, name, false);

      case FUSE_RMDIR:
        return fusetl_remove(srv, h->nodeid, name, true);

      case FUSE_RENAME:
        {
          FAR const struct fuse_rename_in *in = arg;
          FAR const char *from = (FAR const char *)(in + 1);
          FAR const char *to = from + strlen(from) + 1;
          FAR struct fusetl_dent_s *old;

          dent = fusetl_dent(srv, h->nodeid, from);
          if (dent == NULL)
            {
              return -ENOENT;
            }

          old = fusetl_dent(srv, in->newdir, to);
          if (old != NULL && old != dent)
            {
              ret = fusetl_remove(srv, in->newdir, to,
                                  S_ISDIR(srv->node[old->ino - 1].mode));
              if (ret < 0)
                {
                  return ret;
                }
            }

          dent->parent = in->newdir;
          strlcpy(dent->name, to, sizeof(dent->name));
          return 0;
        }

      case FUSE_CREATE:
        {
          FAR const struct fuse_create_in *in = arg;
          FAR const char *cname = (FAR const char *)(in + 1);
          FAR struct fuse_open_out *o;

          dent = fusetl_dent(srv, h->nodeid, cname);
          if (dent != NULL)
            {
              if ((in->flags & O_EXCL) != 0)
                {
                  return -EEXIST;
                }

              ino = dent->ino;
            }
          else
            {
              ret = fusetl_mknode(srv, h->nodeid, cname,
                                  S_IFREG | (in->mode & 07777), &ino);
              if (ret < 0)
                {
                  return ret;
                }
            }

          ret = fusetl_entry(srv, ino, out);
          o = (FAR void *)(out + ret);
          memset(o, 0, sizeof(*o));
          o->fh = ino;
          return ret + sizeof(*o);
        }

      /* O_TRUNC in the flags is ignored:  FUSE_ATOMIC_O_TRUNC is not set
       * in the INIT reply, so the client must truncate with SETATTR.
       */

      case FUSE_OPEN:
      case FUSE_OPENDIR:
        {
          FAR struct fuse_open_out *o = (FAR void *)out;

          memset(o, 0, sizeof(*o));
          o->fh = h->nodeid;
          return sizeof(*o);
        }

      case FUSE_READ:
        {
          FAR const struct fuse_read_in *in = arg;
          size_t len;

          if (in->offset >= node->size)
            {
              return 0;
            }

          len = node->size - in->offset;
          len = len > in->size ? in->size : len;
          len = len > FUSETL_REPMAX ? FUSETL_REPMAX : len;
          memcpy(out, node->data + in->offset, len);
          return len;
        }

      case FUSE_WRITE:
        {
          FAR const struct fuse_write_in *in = arg;
          FAR struct fuse_write_out *o = (FAR void *)out;

          if (in->offset + in->size > node->size)
            {
              ret = fusetl_resize(node, in->offset + in->size);
              if (ret < 0)
                {
                  return ret;
                }
            }

          memcpy(node->data + in->offset, in + 1, in->size);
          memset(o, 0, sizeof(*o));
          o->size = in->size;
          return sizeof(*o);
        }

      case FUSE_READDIR:
        return fusetl_readdir(srv, h->nodeid, arg, out);

      case FUSE_STATFS:
        {
          FAR struct fuse_statfs_out *s = (FAR void *)out;

          memset(s, 0, sizeof(*s));
          s->st.blocks  = 1000;
          s->st.bfree   = 600;
          s->st.bavail  = 500;
          s->st.files   = FUSETL_NNODES;
          s->st.ffree   = 7;
          s->st.bsize   = 4096;
          s->st.namelen = FUSETL_NAMELEN;
          return sizeof(*s);
        }

      case FUSE_POLL:
        {
          FAR const struct fuse_poll_in *in = arg;
          FAR struct fuse_poll_out *p = (FAR void *)out;

          srv->kh = in->kh;
          memset(p, 0, sizeof(*p));
          p->revents = srv->ready & (in->events | POLLERR | POLLHUP);
          return sizeof(*p);
        }

      case FUSE_IOCTL:
        {
          FAR const struct fuse_ioctl_in *in = arg;
          FAR struct fuse_ioctl_out *o = (FAR void *)out;
          struct fusetl_ioc_s ioc;
          int i;

          srv->in_size  = in->in_size;
          srv->out_size = in->out_size;

          memset(&ioc, 0, sizeof(ioc));
          if (in->in_size == sizeof(ioc))
            {
              memcpy(&ioc, in + 1, sizeof(ioc));
            }

          for (i = 0; i < 4; i++)
            {
              ioc.word[i]++;
            }

          memset(o, 0, sizeof(*o));
          if (in->out_size != sizeof(ioc))
            {
              return sizeof(*o);
            }

          memcpy(o + 1, &ioc, sizeof(ioc));
          return sizeof(*o) + sizeof(ioc);
        }

      case FUSE_RELEASE:
      case FUSE_RELEASEDIR:
      case FUSE_FLUSH:
      case FUSE_FSYNC:
      case FUSE_DESTROY:
      case FUSE_SYNCFS:
        return 0;

      default:
        return -ENOSYS;
    }
}

static int fusetl_reply(FAR struct fusetl_srv_s *srv, uint64_t unique,
                        int error, size_t len)
{
  FAR struct fuse_out_header *out = (FAR void *)srv->rep;

  out->len    = sizeof(*out) + len;
  out->error  = error;
  out->unique = unique;
  return write(srv->fd, srv->rep, out->len) < 0 ? -errno : 0;
}

static FAR void *fusetl_server(FAR void *param)
{
  FAR struct fusetl_srv_s *srv = param;
  FAR struct fuse_in_header *h = (FAR void *)srv->req;
  FAR uint8_t *out = srv->rep + sizeof(struct fuse_out_header);
  FAR void *arg = h + 1;
  ssize_t n;
  int ret;

  for (; ; )
    {
      n = read(srv->fd, srv->req, sizeof(srv->req));
      if (n < 0 && errno == EINTR)
        {
          continue;
        }

      if (n < (ssize_t)sizeof(*h))
        {
          break;
        }

      if (srv->first_op == 0)
        {
          srv->first_op = h->opcode;
        }

      if (h->opcode < FUSETL_NOPS)
        {
          srv->count[h->opcode]++;
        }

      if (h->len != (uint32_t)n)
        {
          srv->len_bad++;
        }

      srv->pid = h->pid;
      srv->uid = h->uid;
      srv->gid = h->gid;

      /* One-way requests */

      if (h->opcode == FUSE_FORGET)
        {
          FAR const struct fuse_forget_in *in = arg;

          srv->node[h->nodeid - 1].forgotten += in->nlookup;
          continue;
        }

      if (h->opcode == FUSE_BATCH_FORGET)
        {
          FAR const struct fuse_batch_forget_in *in = arg;
          FAR const struct fuse_forget_one *one = (FAR void *)(in + 1);
          uint32_t i;

          for (i = 0; i < in->count; i++)
            {
              srv->node[one[i].nodeid - 1].forgotten += one[i].nlookup;
            }

          continue;
        }

      if (h->opcode == FUSE_INIT)
        {
          FAR const struct fuse_init_in *in = arg;
          FAR struct fuse_init_out *o = (FAR void *)out;
          size_t len = sizeof(*o);

          srv->init_major = in->major;
          if (srv->init_delay > 0)
            {
              struct pollfd fds;

              usleep(srv->init_delay * 1000);
              fds.fd     = srv->fd;
              fds.events = POLLIN;
              srv->early = poll(&fds, 1, 0);
            }

          memset(o, 0, sizeof(*o));
          o->major     = FUSE_KERNEL_VERSION;
          o->minor     = srv->init_minor;
          o->max_write = FUSE_MAX_WRITE_BUFFER;

          /* A 7.22 server knows only the first 24 bytes */

          if (srv->init_minor < 23)
            {
              len = FUSE_COMPAT_22_INIT_OUT_SIZE;
            }

          fusetl_reply(srv, h->unique, 0, len);
          continue;
        }

      /* Test hook:  die on a lookup of this name */

      if (h->opcode == FUSE_LOOKUP && strcmp(arg, FUSETL_HANG) == 0)
        {
          usleep(200000);
          close(srv->fd);
          srv->fd = -1;
          break;
        }

      if ((int)h->opcode == srv->fail_op)
        {
          fusetl_reply(srv, h->unique, -srv->fail_errno, 0);
          continue;
        }

      ret = fusetl_handle(srv, h, arg, out);

      if (h->opcode == FUSE_GETATTR && srv->badlen && ret > 0)
        {
          /* The header claims less than what is written */

          FAR struct fuse_out_header *hout = (FAR void *)srv->rep;

          srv->badlen   = false;
          hout->len     = sizeof(*hout);
          hout->error   = 0;
          hout->unique  = h->unique;
          if (write(srv->fd, srv->rep, sizeof(*hout) + ret) >= 0)
            {
              continue;
            }

          srv->badlen_errno = errno;
        }

      fusetl_reply(srv, h->unique, ret < 0 ? ret : 0, ret < 0 ? 0 : ret);
    }

  return NULL;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

FAR struct fusetl_srv_s *fusetl_srv_new(void)
{
  FAR struct fusetl_srv_s *srv = zalloc(sizeof(*srv));

  if (srv != NULL)
    {
      srv->fd           = -1;
      srv->init_minor   = FUSE_KERNEL_MINOR_VERSION;
      srv->node[0].mode = S_IFDIR | 0755;
      srv->node[0].nlink = 2;
    }

  return srv;
}

void fusetl_srv_free(FAR struct fusetl_srv_s *srv)
{
  int i;

  for (i = 0; i < FUSETL_NNODES; i++)
    {
      free(srv->node[i].data);
    }

  free(srv);
}

int fusetl_srv_start(FAR struct fusetl_srv_s *srv)
{
  return -pthread_create(&srv->thread, NULL, fusetl_server, srv);
}

FAR struct fusetl_node_s *fusetl_srv_find(FAR struct fusetl_srv_s *srv,
                                          uint64_t parent,
                                          FAR const char *name,
                                          FAR uint64_t *ino)
{
  FAR struct fusetl_dent_s *dent = fusetl_dent(srv, parent, name);

  if (dent == NULL)
    {
      return NULL;
    }

  if (ino != NULL)
    {
      *ino = dent->ino;
    }

  return &srv->node[dent->ino - 1];
}

int fusetl_srv_notify(FAR struct fusetl_srv_s *srv, int code,
                      FAR const void *data, size_t len)
{
  struct
  {
    struct fuse_out_header hout;
    uint8_t                data[64];
  } msg;

  msg.hout.len    = sizeof(msg.hout) + len;
  msg.hout.error  = code;
  msg.hout.unique = 0;
  memcpy(msg.data, data, len);
  return write(srv->fd, &msg, msg.hout.len) < 0 ? -errno : 0;
}
