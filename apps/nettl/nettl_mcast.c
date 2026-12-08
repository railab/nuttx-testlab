/****************************************************************************
 * apps/nettl/nettl_mcast.c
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

/* Multicast socket driven by its peer.
 *
 * One UDP socket bound to the wildcard address executes the commands it
 * receives, one datagram each, and answers the sender:
 *
 *   J<group>  join the group on the interface   "J ok" or "J err <errno>"
 *   L<group>  leave the group                   "L ok" or "L err <errno>"
 *   O<0|1>    set IP(V6)_MULTICAST_LOOP         "O ok" or "O err <errno>"
 *   S<group>  send the probe "P" to the group   "S ok" or "S err <errno>"
 *   C         report the probes received        "C <count>"
 *   E<data>   echo the datagram                 the datagram
 *   Q         close the socket and exit         "Q ok"
 *
 * A received probe "P" is counted and not answered.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>

#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <net/if.h>

#include "nettl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NETTL_MCAST_BUFSIZE  128

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct nettl_mcast_s
{
  int              sd;
  bool             ipv6;
  uint16_t         port;
  unsigned int     ifindex;
  struct in_addr   ifaddr;
  unsigned int     probes;
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Join (or leave) a group; returns 0 or the errno of setsockopt() */

static int nettl_mcast_member(FAR const struct nettl_mcast_s *mc,
                              FAR const char *group, bool join)
{
#ifdef CONFIG_NET_MLD
  if (mc->ipv6)
    {
      struct ipv6_mreq mreq6;

      memset(&mreq6, 0, sizeof(mreq6));
      if (inet_pton(AF_INET6, group, &mreq6.ipv6mr_multiaddr) != 1)
        {
          return EINVAL;
        }

      mreq6.ipv6mr_interface = mc->ifindex;
      return setsockopt(mc->sd, IPPROTO_IPV6,
                        join ? IPV6_JOIN_GROUP : IPV6_LEAVE_GROUP,
                        &mreq6, sizeof(mreq6)) < 0 ? errno : 0;
    }
#endif

#ifdef CONFIG_NET_IGMP
  if (!mc->ipv6)
    {
      struct ip_mreq mreq;

      memset(&mreq, 0, sizeof(mreq));
      if (inet_pton(AF_INET, group, &mreq.imr_multiaddr) != 1)
        {
          return EINVAL;
        }

      mreq.imr_interface = mc->ifaddr;
      return setsockopt(mc->sd, IPPROTO_IP,
                        join ? IP_ADD_MEMBERSHIP : IP_DROP_MEMBERSHIP,
                        &mreq, sizeof(mreq)) < 0 ? errno : 0;
    }
#endif

  return ENOSYS;
}

/* Set the multicast loop option; returns 0 or the errno of setsockopt() */

static int nettl_mcast_loop(FAR const struct nettl_mcast_s *mc, int on)
{
#ifdef CONFIG_NET_MLD
  if (mc->ipv6)
    {
      return setsockopt(mc->sd, IPPROTO_IPV6, IPV6_MULTICAST_LOOP,
                        &on, sizeof(on)) < 0 ? errno : 0;
    }
#endif

#ifdef CONFIG_NET_IGMP
  if (!mc->ipv6)
    {
      return setsockopt(mc->sd, IPPROTO_IP, IP_MULTICAST_LOOP,
                        &on, sizeof(on)) < 0 ? errno : 0;
    }
#endif

  return ENOSYS;
}

/* Send the probe to a group; returns 0 or the errno of sendto() */

static int nettl_mcast_probe(FAR const struct nettl_mcast_s *mc,
                             FAR const char *group)
{
  struct sockaddr_storage ss;
  socklen_t               len;

  memset(&ss, 0, sizeof(ss));

#ifdef CONFIG_NET_IPv6
  if (mc->ipv6)
    {
      FAR struct sockaddr_in6 *sa6 = (FAR struct sockaddr_in6 *)&ss;

      sa6->sin6_family   = AF_INET6;
      sa6->sin6_port     = htons(mc->port);
      sa6->sin6_scope_id = mc->ifindex;
      if (inet_pton(AF_INET6, group, &sa6->sin6_addr) != 1)
        {
          return EINVAL;
        }

      len = sizeof(*sa6);
    }
  else
#endif
    {
      FAR struct sockaddr_in *sa = (FAR struct sockaddr_in *)&ss;

      sa->sin_family = AF_INET;
      sa->sin_port   = htons(mc->port);
      if (inet_pton(AF_INET, group, &sa->sin_addr) != 1)
        {
          return EINVAL;
        }

      len = sizeof(*sa);
    }

  return sendto(mc->sd, "P", 1, 0, (FAR struct sockaddr *)&ss, len) < 0 ?
         errno : 0;
}

/* Open the socket, bound to the wildcard address */

static int nettl_mcast_socket(FAR struct nettl_mcast_s *mc,
                              FAR const char *ifname, int timeout)
{
  struct sockaddr_storage ss;
  struct timeval          tv;
  struct ifreq            req;
  socklen_t               len;
  int                     on = 1;

  mc->ifindex = if_nametoindex(ifname);
  if (mc->ifindex == 0)
    {
      printf("nettl: no interface %s\n", ifname);
      return -1;
    }

  memset(&ss, 0, sizeof(ss));

#ifdef CONFIG_NET_IPv6
  if (mc->ipv6)
    {
      FAR struct sockaddr_in6 *sa6 = (FAR struct sockaddr_in6 *)&ss;

      sa6->sin6_family = AF_INET6;
      sa6->sin6_port   = htons(mc->port);
      len              = sizeof(*sa6);
    }
  else
#endif
    {
      FAR struct sockaddr_in *sa = (FAR struct sockaddr_in *)&ss;

      sa->sin_family      = AF_INET;
      sa->sin_port        = htons(mc->port);
      sa->sin_addr.s_addr = htonl(INADDR_ANY);
      len                 = sizeof(*sa);
    }

  mc->sd = socket(ss.ss_family, SOCK_DGRAM, 0);
  if (mc->sd < 0)
    {
      printf("nettl: socket failed %d\n", errno);
      return -1;
    }

  if (!mc->ipv6)
    {
      memset(&req, 0, sizeof(req));
      strlcpy(req.ifr_name, ifname, sizeof(req.ifr_name));
      if (ioctl(mc->sd, SIOCGIFADDR, (unsigned long)&req) < 0)
        {
          printf("nettl: SIOCGIFADDR failed %d\n", errno);
          goto errout;
        }

      mc->ifaddr = ((FAR struct sockaddr_in *)&req.ifr_addr)->sin_addr;
    }

  tv.tv_sec  = timeout;
  tv.tv_usec = 0;

  if (setsockopt(mc->sd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on)) < 0 ||
      setsockopt(mc->sd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv)) < 0)
    {
      printf("nettl: setsockopt failed %d\n", errno);
      goto errout;
    }

  if (bind(mc->sd, (FAR struct sockaddr *)&ss, len) < 0)
    {
      printf("nettl: bind failed %d\n", errno);
      goto errout;
    }

  return 0;

errout:
  close(mc->sd);
  return -1;
}

/* Execute one command; the answer is written to buf.  Returns the length
 * of the answer, 0 for no answer.
 */

static size_t nettl_mcast_command(FAR struct nettl_mcast_s *mc,
                                  FAR char *buf, size_t len)
{
  char cmd = buf[0];
  int  err;

  switch (cmd)
    {
      case 'J':
      case 'L':
        err = nettl_mcast_member(mc, &buf[1], cmd == 'J');
        break;

      case 'O':
        err = nettl_mcast_loop(mc, buf[1] != '0');
        break;

      case 'S':
        err = nettl_mcast_probe(mc, &buf[1]);
        break;

      case 'P':
        mc->probes++;
        return 0;

      case 'C':
        return snprintf(buf, NETTL_MCAST_BUFSIZE, "C %u", mc->probes);

      case 'E':
        return len;

      case 'Q':
        err = 0;
        break;

      default:
        err = EINVAL;
        break;
    }

  if (err != 0)
    {
      return snprintf(buf, NETTL_MCAST_BUFSIZE, "%c err %d", cmd, err);
    }

  return snprintf(buf, NETTL_MCAST_BUFSIZE, "%c ok", cmd);
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int nettl_mcast_ctrl(FAR const char *ifname, bool ipv6, uint16_t port,
                     int timeout)
{
  struct nettl_mcast_s    mc;
  struct sockaddr_storage peer;
  socklen_t               peerlen;
  unsigned int            cmds = 0;
  ssize_t                 nrecv;
  size_t                  nsend;
  bool                    quit = false;
  char                    buf[NETTL_MCAST_BUFSIZE];

  memset(&mc, 0, sizeof(mc));
  mc.ipv6 = ipv6;
  mc.port = port;

  if (nettl_mcast_socket(&mc, ifname, timeout) < 0)
    {
      printf("nettl: FAIL mcast setup\n");
      return EXIT_FAILURE;
    }

  printf("nettl: mcast listening on port %u\n", port);

  while (!quit)
    {
      peerlen = sizeof(peer);
      nrecv   = recvfrom(mc.sd, buf, sizeof(buf) - 1, 0,
                         (FAR struct sockaddr *)&peer, &peerlen);
      if (nrecv <= 0)
        {
          printf("nettl: FAIL mcast recvfrom %d cmds=%u\n",
                 nrecv < 0 ? errno : 0, cmds);
          close(mc.sd);
          return EXIT_FAILURE;
        }

      buf[nrecv] = '\0';
      quit       = buf[0] == 'Q';
      nsend      = nettl_mcast_command(&mc, buf, nrecv);
      cmds++;

      if (nsend > 0 &&
          sendto(mc.sd, buf, nsend, 0, (FAR struct sockaddr *)&peer,
                 peerlen) < 0)
        {
          printf("nettl: FAIL mcast sendto %d cmds=%u\n", errno, cmds);
          close(mc.sd);
          return EXIT_FAILURE;
        }
    }

  close(mc.sd);
  printf("nettl: PASS mcast cmds=%u probes=%u\n", cmds, mc.probes);
  return EXIT_SUCCESS;
}
