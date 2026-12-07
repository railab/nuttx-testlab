/****************************************************************************
 * apps/nettl/nettl_pkt.c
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

/* Raw packet socket checks, packet(7):
 *
 * "SOCK_RAW packets are passed to and from the device driver without any
 * changes in the packet data.  When receiving a packet, the address is
 * still parsed and passed in a standard sockaddr_ll address structure.
 * When transmitting a packet, the user-supplied buffer should contain the
 * physical-layer header.  That packet is then queued unmodified to the
 * network driver of the interface defined by the destination address."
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
#include <poll.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#include <errno.h>

#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netpacket/packet.h>

#include "nettl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NETTL_PKT_ETHERTYPE  0x88b5  /* IEEE 802 local experimental 1 */
#define NETTL_PKT_MACLEN     6
#define NETTL_PKT_HDRLEN     14
#define NETTL_PKT_PAYLOAD    100
#define NETTL_PKT_FRAMELEN   (NETTL_PKT_HDRLEN + NETTL_PKT_PAYLOAD)
#define NETTL_PKT_BUFSIZE    256
#define NETTL_PKT_RCVTIMEO   500     /* SO_RCVTIMEO of the rcvtimeo case, ms */
#define NETTL_PKT_SLACK      500     /* Latest return after the timeout, ms */
#define NETTL_PKT_TICK       10      /* Clock resolution allowance, ms */
#define NETTL_PKT_BINDDELAY  300000  /* poll() to bind(), us */
#define NETTL_PKT_BADIFINDEX 64      /* First index tried as unused */

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct nettl_pktbind_s
{
  int sd;
  int ifindex;
  int err;      /* errno of bind(), 0: success */
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static uint8_t nettl_pkt_pattern(size_t offset)
{
  return (uint8_t)(offset * 31 + 7);
}

static void nettl_pkt_addr(FAR struct sockaddr_ll *sll, int ifindex)
{
  memset(sll, 0, sizeof(*sll));
  sll->sll_family   = AF_PACKET;
  sll->sll_protocol = htons(NETTL_PKT_ETHERTYPE);
  sll->sll_ifindex  = ifindex;
}

static int nettl_pkt_bind(int sd, int ifindex)
{
  struct sockaddr_ll sll;

  nettl_pkt_addr(&sll, ifindex);
  return bind(sd, (FAR struct sockaddr *)&sll, sizeof(sll)) < 0 ? errno : 0;
}

/* Bind the socket while the main thread waits in poll() */

static FAR void *nettl_pkt_bindthread(FAR void *arg)
{
  FAR struct nettl_pktbind_s *pb = arg;

  usleep(NETTL_PKT_BINDDELAY);
  pb->err = nettl_pkt_bind(pb->sd, pb->ifindex);
  printf("nettl: bound %d\n", pb->err);
  return NULL;
}

static int nettl_pkt_elapsed_ms(FAR const struct timespec *start)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (int)((now.tv_sec - start->tv_sec) * 1000 +
               (now.tv_nsec - start->tv_nsec) / 1000000);
}

/* sendto() of one frame on an unbound socket.  The destination address
 * selects the device: 'ifindex', or an index that no device has ('badif',
 * packet(7): "ENODEV Unknown device name or interface index specified in
 * interface address.").
 */

static int nettl_pkt_sendto(FAR const char *name, int sd,
                            FAR const char *ifname, int ifindex, bool badif)
{
  uint8_t frame[NETTL_PKT_FRAMELEN];
  char unused[IF_NAMESIZE];
  struct sockaddr_ll sll;
  struct ifreq req;
  ssize_t ret;
  bool pass;
  size_t i;
  int err;

  memset(&req, 0, sizeof(req));
  strlcpy(req.ifr_name, ifname, sizeof(req.ifr_name));
  if (ioctl(sd, SIOCGIFHWADDR, (unsigned long)&req) < 0)
    {
      printf("nettl: SIOCGIFHWADDR failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 err=1 case=%s\n", name);
      return EXIT_FAILURE;
    }

  memset(frame, 0xff, NETTL_PKT_MACLEN);
  memcpy(frame + NETTL_PKT_MACLEN, req.ifr_hwaddr.sa_data, NETTL_PKT_MACLEN);
  frame[12] = NETTL_PKT_ETHERTYPE >> 8;
  frame[13] = NETTL_PKT_ETHERTYPE & 0xff;
  for (i = 0; i < NETTL_PKT_PAYLOAD; i++)
    {
      frame[NETTL_PKT_HDRLEN + i] = nettl_pkt_pattern(i);
    }

  if (badif)
    {
      ifindex = NETTL_PKT_BADIFINDEX;
      while (if_indextoname(ifindex, unused) != NULL)
        {
          ifindex++;
        }
    }

  nettl_pkt_addr(&sll, ifindex);
  sll.sll_halen = NETTL_PKT_MACLEN;
  memset(sll.sll_addr, 0xff, NETTL_PKT_MACLEN);

  ret = sendto(sd, frame, sizeof(frame), 0, (FAR struct sockaddr *)&sll,
               sizeof(sll));
  err = ret < 0 ? errno : 0;

  pass = badif ? (ret < 0 && err == ENODEV) :
                 ret == (ssize_t)sizeof(frame);
  printf("nettl: %s tx=%d rx=0 err=%d case=%s ret=%zd errno=%d "
         "ifindex=%d\n", pass ? "PASS" : "FAIL", ret < 0 ? 0 : 1,
         pass ? 0 : 1, name, ret, err, ifindex);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* recv() on a bound socket that gets no frame must fail with EAGAIN when
 * SO_RCVTIMEO runs out.
 */

static int nettl_pkt_rcvtimeo(FAR const char *name, int sd, int ifindex)
{
  uint8_t buf[NETTL_PKT_BUFSIZE];
  struct timespec start;
  struct timeval tv;
  ssize_t ret;
  bool pass;
  int err;
  int ms;

  tv.tv_sec  = 0;
  tv.tv_usec = NETTL_PKT_RCVTIMEO * 1000;
  err = nettl_pkt_bind(sd, ifindex);
  if (err != 0 ||
      setsockopt(sd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv)) < 0)
    {
      printf("nettl: bind %d or SO_RCVTIMEO failed %d\n", err, errno);
      printf("nettl: FAIL tx=0 rx=0 err=1 case=%s\n", name);
      return EXIT_FAILURE;
    }

  clock_gettime(CLOCK_MONOTONIC, &start);
  ret = recv(sd, buf, sizeof(buf), 0);
  err = ret < 0 ? errno : 0;
  ms  = nettl_pkt_elapsed_ms(&start);

  pass = ret < 0 && (err == EAGAIN || err == EWOULDBLOCK) &&
         ms >= NETTL_PKT_RCVTIMEO - NETTL_PKT_TICK &&
         ms <= NETTL_PKT_RCVTIMEO + NETTL_PKT_SLACK;
  printf("nettl: %s tx=0 rx=0 err=%d case=%s ret=%zd errno=%d ms=%d\n",
         pass ? "PASS" : "FAIL", pass ? 0 : 1, name, ret, err, ms);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Receive one frame of the test ethertype, check its first
 * NETTL_PKT_FRAMELEN bytes and print its length ('ret=') and its source
 * address.  With 'pollfirst' the socket is bound while poll(POLLIN)
 * already waits on it.
 */

static int nettl_pkt_recvfrom(FAR const char *name, int sd, int ifindex,
                              int timeout, bool pollfirst)
{
  uint8_t buf[NETTL_PKT_BUFSIZE];
  struct nettl_pktbind_s pb;
  struct sockaddr_ll from;
  struct pollfd pfd;
  struct timeval tv;
  socklen_t fromlen = sizeof(from);
  pthread_t thread;
  ssize_t ret;
  bool pass;
  size_t i;
  int nready = 0;
  int bad = 0;
  int err;

  pfd.fd      = sd;
  pfd.events  = POLLIN;
  pfd.revents = 0;
  pb.sd       = sd;
  pb.ifindex  = ifindex;
  pb.err      = 0;

  if (pollfirst)
    {
      err = pthread_create(&thread, NULL, nettl_pkt_bindthread, &pb);
      if (err != 0)
        {
          printf("nettl: pthread_create failed %d\n", err);
          printf("nettl: FAIL tx=0 rx=0 err=1 case=%s\n", name);
          return EXIT_FAILURE;
        }

      nready = poll(&pfd, 1, timeout * 1000);
      pthread_join(thread, NULL);
    }
  else
    {
      tv.tv_sec  = timeout;
      tv.tv_usec = 0;
      setsockopt(sd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
      pb.err = nettl_pkt_bind(sd, ifindex);
      printf("nettl: bound %d\n", pb.err);
    }

  memset(&from, 0, sizeof(from));
  ret = -1;
  err = 0;
  if (pb.err == 0 && (!pollfirst || nready == 1))
    {
      ret = recvfrom(sd, buf, sizeof(buf), pollfirst ? MSG_DONTWAIT : 0,
                     (FAR struct sockaddr *)&from, &fromlen);
      err = ret < 0 ? errno : 0;
    }

  if (ret >= NETTL_PKT_FRAMELEN)
    {
      bad += buf[12] != (NETTL_PKT_ETHERTYPE >> 8);
      bad += buf[13] != (NETTL_PKT_ETHERTYPE & 0xff);
      for (i = 0; i < NETTL_PKT_PAYLOAD; i++)
        {
          bad += buf[NETTL_PKT_HDRLEN + i] != nettl_pkt_pattern(i);
        }
    }

  pass = ret >= NETTL_PKT_FRAMELEN && bad == 0 &&
         (!pollfirst || (pfd.revents & POLLIN) != 0);
  printf("nettl: %s tx=0 rx=%d err=%d case=%s ret=%zd errno=%d poll=%d "
         "revents=0x%x halen=%u from=%02x:%02x:%02x:%02x:%02x:%02x "
         "ifindex=%d proto=0x%04x\n", pass ? "PASS" : "FAIL",
         ret < 0 ? 0 : 1, pass ? 0 : 1, name, ret, err, nready,
         (unsigned int)pfd.revents, (unsigned int)from.sll_halen,
         from.sll_addr[0], from.sll_addr[1], from.sll_addr[2],
         from.sll_addr[3], from.sll_addr[4], from.sll_addr[5],
         from.sll_ifindex, (unsigned int)ntohs(from.sll_protocol));
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: nettl_pkt_check
 *
 * Description:
 *   Run the packet socket case 'name' on the device 'ifname'.  'timeout'
 *   is the wait for a frame in seconds.
 *
 ****************************************************************************/

int nettl_pkt_check(FAR const char *name, FAR const char *ifname,
                    int timeout)
{
  int ifindex;
  int ret;
  int sd;

  ifindex = ifname != NULL ? if_nametoindex(ifname) : 0;
  sd      = socket(AF_PACKET, SOCK_RAW, htons(NETTL_PKT_ETHERTYPE));
  if (ifindex == 0 || sd < 0)
    {
      printf("nettl: no device or socket failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 err=1 case=%s\n", name);
      ret = EXIT_FAILURE;
    }
  else if (strcmp(name, "sendto") == 0)
    {
      ret = nettl_pkt_sendto(name, sd, ifname, ifindex, false);
    }
  else if (strcmp(name, "badif") == 0)
    {
      ret = nettl_pkt_sendto(name, sd, ifname, ifindex, true);
    }
  else if (strcmp(name, "rcvtimeo") == 0)
    {
      ret = nettl_pkt_rcvtimeo(name, sd, ifindex);
    }
  else if (strcmp(name, "recvfrom") == 0)
    {
      ret = nettl_pkt_recvfrom(name, sd, ifindex, timeout, false);
    }
  else if (strcmp(name, "pollbind") == 0)
    {
      ret = nettl_pkt_recvfrom(name, sd, ifindex, timeout, true);
    }
  else
    {
      printf("nettl: unknown case %s\n", name);
      printf("nettl: FAIL tx=0 rx=0 err=1 case=%s\n", name);
      ret = EXIT_FAILURE;
    }

  if (sd >= 0)
    {
      close(sd);
    }

  return ret;
}
