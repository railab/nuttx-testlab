/****************************************************************************
 * apps/cangwtl/cangwtl_main.c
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
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>

#include <net/if.h>
#include <netpacket/cangw.h>
#include <netpacket/netlink.h>
#include <netpacket/rtnetlink.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define ATTR_SPACE 256
#define REPLY_SIZE 1024

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct gwreq_s
{
  struct nlmsghdr hdr;
  struct rtcanmsg can;
  uint8_t attr[ATTR_SPACE];
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static uint32_t g_reply[REPLY_SIZE / sizeof(uint32_t)];

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void usage(void)
{
  printf("usage: cangwtl add|del|replace [-s if] [-d if] [-F flags]\n"
         "               [-f id:mask|id~mask] [-g gwtype] [-m hexdata]\n"
         "       cangwtl flush|list\n");
}

static void add_attr(struct gwreq_s *req, int type, const void *data,
                     size_t len)
{
  struct rtattr *rta;

  rta = (struct rtattr *)((char *)req +
                          NLMSG_ALIGN(req->hdr.nlmsg_len));
  rta->rta_type = type;
  rta->rta_len  = RTA_LENGTH(len);
  memcpy(RTA_DATA(rta), data, len);
  req->hdr.nlmsg_len = NLMSG_ALIGN(req->hdr.nlmsg_len) +
                       RTA_ALIGN(RTA_LENGTH(len));
}

/* An interface name, or a number that is passed as the index unchecked */

static int ifindex(const char *arg, uint32_t *index)
{
  char *end;

  *index = strtoul(arg, &end, 10);
  if (end != arg && *end == '\0')
    {
      return 0;
    }

  *index = if_nametoindex(arg);
  return *index != 0 ? 0 : -1;
}

static int parse_filter(const char *arg, struct can_filter *filter)
{
  char *end;

  filter->can_id = strtoul(arg, &end, 16);
  if (*end != ':' && *end != '~')
    {
      return -1;
    }

  if (*end == '~')
    {
      filter->can_id |= CAN_INV_FILTER;
    }

  filter->can_mask = strtoul(end + 1, &end, 16);
  return *end == '\0' ? 0 : -1;
}

/* Modification "set data": the given bytes replace the frame data */

static int parse_mod(const char *arg, struct cgw_frame_mod *mod)
{
  unsigned int byte;
  int i;

  memset(mod, 0, sizeof(*mod));
  if (strlen(arg) != 2 * CAN_MAX_DLEN)
    {
      return -1;
    }

  for (i = 0; i < CAN_MAX_DLEN; i++)
    {
      if (sscanf(arg + 2 * i, "%2x", &byte) != 1)
        {
          return -1;
        }

      mod->cf.data[i] = byte;
    }

  mod->modtype = CGW_MOD_DATA;
  return 0;
}

/* Send the request and open the socket.  Returns the socket or a negated
 * errno value.
 */

static int gw_send(struct gwreq_s *req)
{
  struct sockaddr_nl addr;
  int sd;
  int ret;

  sd = socket(AF_NETLINK, SOCK_RAW, NETLINK_ROUTE);
  if (sd < 0)
    {
      return -errno;
    }

  memset(&addr, 0, sizeof(addr));
  addr.nl_family = AF_NETLINK;

  if (sendto(sd, req, req->hdr.nlmsg_len, 0, (struct sockaddr *)&addr,
             sizeof(addr)) < 0)
    {
      ret = -errno;
      close(sd);
      return ret;
    }

  return sd;
}

/* Return the error of the NLMSG_ERROR answer, 0 for an ACK */

static int gw_request(struct gwreq_s *req)
{
  struct nlmsghdr *hdr = (struct nlmsghdr *)g_reply;
  struct nlmsgerr *err;
  ssize_t len;
  int sd;
  int ret = -EPROTO;

  req->hdr.nlmsg_flags |= NLM_F_REQUEST | NLM_F_ACK;
  sd = gw_send(req);
  if (sd < 0)
    {
      return sd;
    }

  len = recv(sd, g_reply, sizeof(g_reply), 0);
  if (len < 0)
    {
      ret = -errno;
    }
  else if (NLMSG_OK(hdr, len) && hdr->nlmsg_type == NLMSG_ERROR)
    {
      err = (struct nlmsgerr *)NLMSG_DATA(hdr);
      ret = err->error;
    }

  close(sd);
  return ret;
}

static void print_rule(const struct nlmsghdr *hdr)
{
  const struct rtcanmsg *can = (const struct rtcanmsg *)NLMSG_DATA(hdr);
  const struct rtattr *rta;
  struct can_filter filter;
  uint32_t src = 0;
  uint32_t dst = 0;
  uint32_t handled = 0;
  int len;

  memset(&filter, 0, sizeof(filter));
  len = hdr->nlmsg_len - NLMSG_LENGTH(sizeof(*can));
  rta = (const struct rtattr *)((const char *)can +
                                NLMSG_ALIGN(sizeof(*can)));

  for (; RTA_OK(rta, len); rta = RTA_NEXT(rta, len))
    {
      switch (rta->rta_type)
        {
          case CGW_SRC_IF:
            memcpy(&src, RTA_DATA(rta), sizeof(src));
            break;

          case CGW_DST_IF:
            memcpy(&dst, RTA_DATA(rta), sizeof(dst));
            break;

          case CGW_HANDLED:
            memcpy(&handled, RTA_DATA(rta), sizeof(handled));
            break;

          case CGW_FILTER:
            memcpy(&filter, RTA_DATA(rta), sizeof(filter));
            break;
        }
    }

  printf("cangwtl: rule src=%u dst=%u id=%08x mask=%08x handled=%u\n",
         (unsigned int)src, (unsigned int)dst,
         (unsigned int)filter.can_id, (unsigned int)filter.can_mask,
         (unsigned int)handled);
}

/* Dump the rules.  Returns their number or a negated errno value. */

static int gw_list(struct gwreq_s *req)
{
  struct nlmsghdr *hdr;
  struct nlmsgerr *err;
  ssize_t len;
  int count = 0;
  int sd;
  int ret;

  req->hdr.nlmsg_type  = RTM_GETROUTE;
  req->hdr.nlmsg_flags = NLM_F_REQUEST | NLM_F_DUMP;
  sd = gw_send(req);
  if (sd < 0)
    {
      return sd;
    }

  for (; ; )
    {
      len = recv(sd, g_reply, sizeof(g_reply), 0);
      if (len <= 0)
        {
          ret = len < 0 ? -errno : -EPROTO;
          break;
        }

      for (hdr = (struct nlmsghdr *)g_reply; NLMSG_OK(hdr, len);
           hdr = NLMSG_NEXT(hdr, len))
        {
          if (hdr->nlmsg_type == NLMSG_DONE)
            {
              ret = count;
              goto out;
            }

          if (hdr->nlmsg_type == NLMSG_ERROR)
            {
              err = (struct nlmsgerr *)NLMSG_DATA(hdr);
              ret = err->error;
              goto out;
            }

          print_rule(hdr);
          count++;
        }
    }

out:
  close(sd);
  return ret;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  static struct gwreq_s req;
  struct cgw_frame_mod mod;
  struct can_filter filter;
  const char *cmd;
  uint32_t index;
  int ret;
  int opt;

  if (argc < 2)
    {
      usage();
      return EXIT_FAILURE;
    }

  cmd = argv[1];
  memset(&req, 0, sizeof(req));
  req.hdr.nlmsg_len = NLMSG_LENGTH(sizeof(struct rtcanmsg));
  req.can.can_family = AF_CAN;
  req.can.gwtype = CGW_TYPE_CAN_CAN;

  if (strcmp(cmd, "add") == 0)
    {
      req.hdr.nlmsg_type = RTM_NEWROUTE;
    }
  else if (strcmp(cmd, "replace") == 0)
    {
      req.hdr.nlmsg_type = RTM_NEWROUTE;
      req.hdr.nlmsg_flags = NLM_F_REPLACE;
    }
  else if (strcmp(cmd, "del") == 0 || strcmp(cmd, "flush") == 0)
    {
      req.hdr.nlmsg_type = RTM_DELROUTE;
    }
  else if (strcmp(cmd, "list") != 0)
    {
      usage();
      return EXIT_FAILURE;
    }

  /* The command takes the place of argv[0] */

  while ((opt = getopt(argc - 1, argv + 1, "s:d:f:F:g:m:")) != ERROR)
    {
      switch (opt)
        {
          case 's':
          case 'd':
            if (ifindex(optarg, &index) < 0)
              {
                goto badarg;
              }

            add_attr(&req, opt == 's' ? CGW_SRC_IF : CGW_DST_IF, &index,
                     sizeof(index));
            break;

          case 'f':
            if (parse_filter(optarg, &filter) < 0)
              {
                goto badarg;
              }

            add_attr(&req, CGW_FILTER, &filter, sizeof(filter));
            break;

          case 'F':
            req.can.flags = strtoul(optarg, NULL, 0);
            break;

          case 'g':
            req.can.gwtype = strtoul(optarg, NULL, 0);
            break;

          case 'm':
            if (parse_mod(optarg, &mod) < 0)
              {
                goto badarg;
              }

            add_attr(&req, CGW_MOD_SET, &mod, sizeof(mod));
            break;

          default:
            goto badarg;
        }
    }

  if (strcmp(cmd, "list") == 0)
    {
      ret = gw_list(&req);
    }
  else
    {
      if (strcmp(cmd, "flush") == 0)
        {
          /* As "cangw -F": both interface indices are zero */

          index = 0;
          add_attr(&req, CGW_SRC_IF, &index, sizeof(index));
          add_attr(&req, CGW_DST_IF, &index, sizeof(index));
        }

      ret = gw_request(&req);
    }

  if (ret < 0)
    {
      printf("cangwtl: FAIL %s errno=%d\n", cmd, -ret);
      return EXIT_FAILURE;
    }

  printf("cangwtl: PASS %s n=%d\n", cmd, ret);
  return EXIT_SUCCESS;

badarg:
  printf("cangwtl: FAIL %s errno=%d\n", cmd, EINVAL);
  usage();
  return EXIT_FAILURE;
}
