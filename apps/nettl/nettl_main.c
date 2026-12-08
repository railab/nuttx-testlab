/****************************************************************************
 * apps/nettl/nettl_main.c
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

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <errno.h>

#include <sys/epoll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <net/if.h>

#ifdef CONFIG_NET_VSOCK
#  include <sys/vm_sockets.h>
#endif

#include "nettl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NETTL_PORT_DEFAULT     5001
#define NETTL_TCP_BYTES        65536
#define NETTL_UDP_COUNT        100
#define NETTL_UDP_LEN          512
#define NETTL_TIMEOUT          10
#define NETTL_UDP_END          0xffffffffu
#define NETTL_UDP_COUNT_MAX    0xfffffffeu
#define NETTL_UDP_HDR          4
#define NETTL_BUFSIZE          CONFIG_TESTLAB_NETTL_BUFSIZE
#define NETTL_IOBUFSIZE        (NETTL_BUFSIZE + NETTL_UDP_HDR)
#define NETTL_UDP_LEN_DEFAULT  (NETTL_UDP_LEN < NETTL_BUFSIZE ? \
                                 NETTL_UDP_LEN : NETTL_BUFSIZE)
#define NETTL_REUSE_MAX        4
#define NETTL_CONN_MAX         8

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct nettl_args_s
{
  bool        server;
  bool        udp;
  bool        write_only;
  bool        ipv6;
  bool        vsock;
  bool        reuseaddr;
  bool        noreuse;
  bool        epoll;
  FAR char   *addr;
  FAR char   *group;
  FAR char   *ifname;
  uint16_t    port;
  size_t      count;
  size_t      len;
  size_t      reuse;
  size_t      conns;
  int         timeout;
  int         delay;
  int         keepidle;
  bool        keeppoll;
  bool        flood;
  bool        duplex;
  bool        nbconnect;
  bool        peerclosed;
  bool        iovcheck;
  bool        msgsize;
  bool        refused;
  bool        sink;
  int         rate;
  int         rcvbuf;
  FAR uint8_t *txbuf;
  FAR uint8_t *rxbuf;
  FAR char   *bindcase;
  FAR char   *dnsname;
  FAR char   *dnsaddr;
  FAR char   *dnsserver;
  FAR char   *pktcase;
  FAR char   *pktif;
  FAR char   *mcastif;
  int         churn;
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

static volatile sig_atomic_t g_nettl_sigpipe;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static uint8_t nettl_pattern(size_t offset)
{
  return (uint8_t)(offset * 31 + 7);
}

static void nettl_fill(FAR uint8_t *buf, size_t offset, size_t len)
{
  size_t i;

  for (i = 0; i < len; i++)
    {
      buf[i] = nettl_pattern(offset + i);
    }
}

static size_t nettl_check(FAR const uint8_t *buf, size_t offset,
                          size_t len)
{
  size_t err = 0;
  size_t i;

  for (i = 0; i < len; i++)
    {
      if (buf[i] != nettl_pattern(offset + i))
        {
          err++;
        }
    }

  return err;
}

static int nettl_sendall(int sd, FAR const uint8_t *buf, size_t len)
{
  size_t sent = 0;
  ssize_t ret;

  while (sent < len)
    {
      ret = send(sd, buf + sent, len - sent, 0);
      if (ret < 0)
        {
          if (errno == EINTR)
            {
              continue;
            }

          return -1;
        }

      sent += (size_t)ret;
    }

  return 0;
}

static bool nettl_parse_uint(FAR const char *arg, unsigned long minval,
                             unsigned long maxval, FAR unsigned long *val)
{
  FAR char *end;
  unsigned long parsed;

  if (arg == NULL || arg[0] == '\0' || arg[0] == '-')
    {
      return false;
    }

  errno = 0;
  parsed = strtoul(arg, &end, 10);
  if (errno != 0 || *end != '\0' || parsed < minval || parsed > maxval)
    {
      return false;
    }

  *val = parsed;
  return true;
}

static int nettl_settimeout(int sd, int timeout)
{
  struct timeval tv;

  tv.tv_sec  = timeout;
  tv.tv_usec = 0;
  if (setsockopt(sd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv)) < 0)
    {
      printf("nettl: setsockopt SO_RCVTIMEO failed %d\n", errno);
      return -1;
    }

  return 0;
}

/* Fill the socket address for the server (any address) or the client
 * (args->addr) and return its length, 0 on a bad address.
 */

static socklen_t nettl_sockaddr(FAR const struct nettl_args_s *args,
                                FAR struct sockaddr_storage *ss)
{
  FAR struct sockaddr_in *sa = (FAR struct sockaddr_in *)ss;
#ifdef CONFIG_NET_IPv6
  FAR struct sockaddr_in6 *sa6 = (FAR struct sockaddr_in6 *)ss;
#endif

  memset(ss, 0, sizeof(*ss));

#ifdef CONFIG_NET_VSOCK
  if (args->vsock)
    {
      FAR struct sockaddr_vm *svm = (FAR struct sockaddr_vm *)ss;
      unsigned long cid = VMADDR_CID_ANY;

      if (!args->server &&
          !nettl_parse_uint(args->addr, 0, UINT32_MAX, &cid))
        {
          return 0;
        }

      svm->svm_family = AF_VSOCK;
      svm->svm_port   = args->port;
      svm->svm_cid    = (unsigned int)cid;
      return sizeof(*svm);
    }
#endif

#ifdef CONFIG_NET_IPv6
  if (args->ipv6)
    {
      sa6->sin6_family = AF_INET6;
      sa6->sin6_port   = htons(args->port);
      if (!args->server &&
          inet_pton(AF_INET6, args->addr, &sa6->sin6_addr) != 1)
        {
          return 0;
        }

      return sizeof(*sa6);
    }
#endif

  sa->sin_family = AF_INET;
  sa->sin_port   = htons(args->port);
  if (args->server)
    {
      sa->sin_addr.s_addr = htonl(INADDR_ANY);
    }
  else if (inet_pton(AF_INET, args->addr, &sa->sin_addr) != 1)
    {
      return 0;
    }

  return sizeof(*sa);
}

/* Join the multicast group args->group on the default device */

static int nettl_join(int sd, FAR const struct nettl_args_s *args)
{
#ifdef CONFIG_NET_MLD
  if (args->ipv6)
    {
      struct ipv6_mreq mreq6;

      memset(&mreq6, 0, sizeof(mreq6));
      if (inet_pton(AF_INET6, args->group, &mreq6.ipv6mr_multiaddr) != 1)
        {
          errno = EINVAL;
          return -1;
        }

      return setsockopt(sd, IPPROTO_IPV6, IPV6_JOIN_GROUP, &mreq6,
                        sizeof(mreq6));
    }
#endif

#ifdef CONFIG_NET_IGMP
  if (!args->ipv6)
    {
      struct ip_mreq mreq;

      memset(&mreq, 0, sizeof(mreq));
      if (inet_pton(AF_INET, args->group, &mreq.imr_multiaddr) != 1)
        {
          errno = EINVAL;
          return -1;
        }

      mreq.imr_interface.s_addr = htonl(INADDR_ANY);
      return setsockopt(sd, IPPROTO_IP, IP_ADD_MEMBERSHIP, &mreq,
                        sizeof(mreq));
    }
#endif

  errno = ENOSYS;
  return -1;
}

static int nettl_socket(FAR const struct nettl_args_s *args,
                        FAR struct sockaddr_storage *ss,
                        FAR socklen_t *salen)
{
  int sd;

  *salen = nettl_sockaddr(args, ss);
  if (*salen == 0)
    {
      printf("nettl: bad address %s\n", args->addr);
      return -1;
    }

  sd = socket(ss->ss_family, args->udp ? SOCK_DGRAM : SOCK_STREAM, 0);
  if (sd < 0)
    {
      printf("nettl: socket failed %d\n", errno);
      return -1;
    }

  if (args->server)
    {
      int on = 1;

      /* IP servers allow address reuse unless -U is given; a vsock
       * server only with -A.
       */

      if (!args->noreuse && (!args->vsock || args->reuseaddr) &&
          setsockopt(sd, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on)) < 0 &&
          args->reuseaddr)
        {
          printf("nettl: setsockopt SO_REUSEADDR failed %d\n", errno);
          close(sd);
          return -1;
        }

      if (bind(sd, (FAR struct sockaddr *)ss, *salen) < 0)
        {
          printf("nettl: bind failed %d\n", errno);
          close(sd);
          return -1;
        }

      if (args->group != NULL && nettl_join(sd, args) < 0)
        {
          printf("nettl: join %s failed %d\n", args->group, errno);
          close(sd);
          return -1;
        }
    }

  if (nettl_settimeout(sd, args->timeout) < 0)
    {
      close(sd);
      return -1;
    }

  return sd;
}

static int nettl_tcp_server_write(int cd,
                                   FAR const struct nettl_args_s *args)
{
  size_t tx  = 0;
  size_t err = 0;
  size_t chunk;

  while (tx < args->count)
    {
      chunk = args->count - tx;
      if (chunk > NETTL_BUFSIZE)
        {
          chunk = NETTL_BUFSIZE;
        }

      nettl_fill(args->txbuf, tx, chunk);
      if (nettl_sendall(cd, args->txbuf, chunk) < 0)
        {
          err++;
          break;
        }

      tx += chunk;
    }

  close(cd);
  printf("nettl: %s rx=0 err=%zu\n", err == 0 ? "PASS" : "FAIL", err);
  return err == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

static int nettl_tcp_server(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  size_t rx  = 0;
  size_t err = 0;
  ssize_t ret;
  int sd;
  int cd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0 || listen(sd, 1) < 0)
    {
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  printf("nettl: listening tcp %u\n", args->port);

  if (args->delay > 0)
    {
      sleep(args->delay);
    }

  cd = accept(sd, NULL, NULL);
  close(sd);
  if (cd < 0)
    {
      printf("nettl: accept failed %d\n", errno);
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  if (nettl_settimeout(cd, args->timeout) < 0)
    {
      close(cd);
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  if (args->write_only)
    {
      return nettl_tcp_server_write(cd, args);
    }

  while ((ret = recv(cd, args->rxbuf, NETTL_BUFSIZE, 0)) > 0)
    {
      err += nettl_check(args->rxbuf, rx, ret);
      rx  += ret;
      if (nettl_sendall(cd, args->rxbuf, (size_t)ret) < 0)
        {
          err++;
          break;
        }
    }

  if (ret < 0)
    {
      printf("nettl: recv failed %d\n", errno);
      err++;
    }

  close(cd);
  printf("nettl: %s rx=%zu err=%zu\n", err == 0 ? "PASS" : "FAIL", rx, err);
  return err == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Echo args->conns TCP connections at once, verifying each stream */

static int nettl_tcp_server_multi(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct pollfd fds[NETTL_CONN_MAX + 1];
  size_t rx[NETTL_CONN_MAX];
  size_t accepted = 0;
  size_t done     = 0;
  size_t total    = 0;
  size_t err      = 0;
  socklen_t salen;
  ssize_t ret;
  size_t i;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0 || listen(sd, args->conns) < 0)
    {
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  printf("nettl: listening tcp %u\n", args->port);

  fds[0].fd     = sd;
  fds[0].events = POLLIN;
  for (i = 0; i < args->conns; i++)
    {
      fds[i + 1].fd     = -1;
      fds[i + 1].events = POLLIN;
      rx[i]             = 0;
    }

  while (done < args->conns)
    {
      if (poll(fds, args->conns + 1, args->timeout * 1000) <= 0)
        {
          printf("nettl: poll timeout or error %d\n", errno);
          err++;
          break;
        }

      if ((fds[0].revents & POLLIN) != 0)
        {
          int cd = accept(sd, NULL, NULL);

          if (cd < 0)
            {
              printf("nettl: accept failed %d\n", errno);
              err++;
              break;
            }

          fds[++accepted].fd = cd;
          if (accepted == args->conns)
            {
              fds[0].fd = -1;  /* Stop polling the listener */
            }
        }

      for (i = 1; i <= accepted; i++)
        {
          if (fds[i].fd < 0 ||
              (fds[i].revents & (POLLIN | POLLHUP | POLLERR)) == 0)
            {
              continue;
            }

          ret = recv(fds[i].fd, args->rxbuf, NETTL_BUFSIZE, 0);
          if (ret > 0)
            {
              err      += nettl_check(args->rxbuf, rx[i - 1], ret);
              rx[i - 1] += ret;
              total    += ret;
              if (nettl_sendall(fds[i].fd, args->rxbuf, (size_t)ret) < 0)
                {
                  err++;
                }

              continue;
            }

          if (ret < 0)
            {
              printf("nettl: recv failed %d\n", errno);
              err++;
            }

          close(fds[i].fd);
          fds[i].fd = -1;
          done++;
        }
    }

  for (i = 1; i <= accepted; i++)
    {
      if (fds[i].fd >= 0)
        {
          close(fds[i].fd);
        }
    }

  close(sd);
  err += args->conns - done;
  printf("nettl: %s rx=%zu err=%zu\n", err == 0 ? "PASS" : "FAIL",
         total, err);
  return err == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Enable TCP keep-alive (idle seconds, 1 s interval, 3 probes) and wait
 * idle in recv() (or in poll() with -P) for args->timeout seconds.  A
 * timeout means the peer is alive; any other result fails the client.
 */

static int nettl_keepalive_idle(int sd, FAR const struct nettl_args_s *args)
{
#ifdef CONFIG_NET_TCP_KEEPALIVE
  struct pollfd pfd;
  struct timeval idle;
  struct timeval intvl;
  socklen_t len;
  int soerr;
  int on  = 1;
  int cnt = 3;
  ssize_t ret;

  /* NuttX takes the keep-alive times as struct timeval (an int argument
   * is in deciseconds).
   */

  idle.tv_sec   = args->keepidle;
  idle.tv_usec  = 0;
  intvl.tv_sec  = 1;
  intvl.tv_usec = 0;

  if (setsockopt(sd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof(on)) < 0 ||
      setsockopt(sd, IPPROTO_TCP, TCP_KEEPIDLE, &idle,
                 sizeof(idle)) < 0 ||
      setsockopt(sd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl,
                 sizeof(intvl)) < 0 ||
      setsockopt(sd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt)) < 0)
    {
      printf("nettl: keepalive setsockopt failed %d\n", errno);
      return -1;
    }

  if (args->keeppoll)
    {
      pfd.fd      = sd;
      pfd.events  = POLLIN;
      pfd.revents = 0;

      ret = poll(&pfd, 1, args->timeout * 1000);
      if (ret == 0)
        {
          printf("nettl: idle ok\n");
          return 0;
        }

      soerr = 0;
      len   = sizeof(soerr);
      if (getsockopt(sd, SOL_SOCKET, SO_ERROR, &soerr, &len) < 0)
        {
          soerr = -errno;
        }

      printf("nettl: poll revents 0x%x so_error %d\n",
             ret < 0 ? 0 : pfd.revents, soerr);
      return -1;
    }

  ret = recv(sd, args->rxbuf, NETTL_BUFSIZE, 0);
  if (ret < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
    {
      printf("nettl: idle ok\n");
      return 0;
    }

  printf("nettl: recv failed %d\n", ret < 0 ? errno : 0);
  return -1;
#else
  printf("nettl: no keepalive support\n");
  return -1;
#endif
}

static int nettl_tcp_duplex(int sd, FAR const struct nettl_args_s *args);

/* Connect on a nonblocking socket and report the connect() result and,
 * after poll(POLLOUT), the SO_ERROR of the connection attempt.
 */

/****************************************************************************
 * Name: nettl_iov_overflow
 *
 * Description:
 *   sendmsg() with iov_len values whose sum overflows an ssize_t must
 *   fail with EINVAL and send nothing.
 *
 ****************************************************************************/

static int nettl_iov_overflow(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct msghdr msg;
  struct iovec iov[2];
  socklen_t salen;
  ssize_t ret;
  int err;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL tx=0 rx=0 lost=0 err=1 iov=0\n");
      return EXIT_FAILURE;
    }

  iov[0].iov_base = args->txbuf;
  iov[0].iov_len  = SSIZE_MAX;
  iov[1].iov_base = args->txbuf;
  iov[1].iov_len  = 16;

  memset(&msg, 0, sizeof(msg));
  msg.msg_name    = &sa;
  msg.msg_namelen = salen;
  msg.msg_iov     = iov;
  msg.msg_iovlen  = 2;

  ret = sendmsg(sd, &msg, 0);
  err = ret < 0 ? errno : 0;
  close(sd);

  printf("nettl: %s tx=0 rx=0 lost=0 err=%d iov=%d ret=%zd\n",
         ret < 0 && err == EINVAL ? "PASS" : "FAIL",
         ret < 0 && err == EINVAL ? 0 : 1, err, ret);
  return ret < 0 && err == EINVAL ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* An interface ioctl on req, named ifname */

static int nettl_ifioctl(int sd, int cmd, FAR struct ifreq *req,
                         FAR const char *ifname)
{
  memset(req, 0, sizeof(*req));
  strlcpy(req->ifr_name, ifname, IFNAMSIZ);
  return ioctl(sd, cmd, (unsigned long)req);
}

/****************************************************************************
 * Name: nettl_ifbrd
 *
 * Description:
 *   SIOCGIFBRDADDR of an interface with IFF_BROADCAST gives its address
 *   with all host bits set (address | ~netmask).
 *
 ****************************************************************************/

static int nettl_ifbrd(FAR const char *ifname)
{
  char saddr[INET_ADDRSTRLEN];
  char smask[INET_ADDRSTRLEN];
  char sbrd[INET_ADDRSTRLEN];
  struct ifreq req;
  struct in_addr addr;
  struct in_addr mask;
  struct in_addr brd;
  bool pass;
  int flags;
  int err = 0;
  int sd;

  sd = socket(AF_INET, SOCK_DGRAM, 0);
  if (sd < 0)
    {
      printf("nettl: FAIL tx=0 rx=0 lost=0 err=1 socket errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  if (nettl_ifioctl(sd, SIOCGIFFLAGS, &req, ifname) < 0)
    {
      err = errno;
    }

  flags = req.ifr_flags;

  if (err == 0 && nettl_ifioctl(sd, SIOCGIFADDR, &req, ifname) < 0)
    {
      err = errno;
    }

  addr = ((FAR struct sockaddr_in *)&req.ifr_addr)->sin_addr;

  if (err == 0 && nettl_ifioctl(sd, SIOCGIFNETMASK, &req, ifname) < 0)
    {
      err = errno;
    }

  mask = ((FAR struct sockaddr_in *)&req.ifr_netmask)->sin_addr;

  if (err == 0 && nettl_ifioctl(sd, SIOCGIFBRDADDR, &req, ifname) < 0)
    {
      err = errno;
    }

  brd = ((FAR struct sockaddr_in *)&req.ifr_broadaddr)->sin_addr;
  close(sd);

  inet_ntop(AF_INET, &addr, saddr, sizeof(saddr));
  inet_ntop(AF_INET, &mask, smask, sizeof(smask));
  inet_ntop(AF_INET, &brd, sbrd, sizeof(sbrd));

  pass = err == 0 && (flags & IFF_BROADCAST) != 0 &&
         brd.s_addr == (addr.s_addr | ~mask.s_addr);

  printf("nettl: %s tx=0 rx=0 lost=0 err=%d if=%s addr=%s mask=%s brd=%s "
         "bcast=%d errno=%d\n", pass ? "PASS" : "FAIL", pass ? 0 : 1,
         ifname, saddr, smask, sbrd, (flags & IFF_BROADCAST) != 0, err);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

static int nettl_tcp_nbconnect(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct pollfd pfd;
  socklen_t salen;
  socklen_t len;
  int soerr = 0;
  int ret;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: connect failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  fcntl(sd, F_SETFL, fcntl(sd, F_GETFL, 0) | O_NONBLOCK);
  ret = connect(sd, (FAR struct sockaddr *)&sa, salen);
  printf("nettl: connect returned %d errno %d\n", ret, ret < 0 ? errno : 0);

  if (ret < 0 && errno == EINPROGRESS)
    {
      pfd.fd     = sd;
      pfd.events = POLLOUT;
      ret = poll(&pfd, 1, args->timeout * 1000);
      len = sizeof(soerr);
      getsockopt(sd, SOL_SOCKET, SO_ERROR, &soerr, &len);
      printf("nettl: connect poll %d revents 0x%x so_error %d\n", ret,
             ret > 0 ? pfd.revents : 0, soerr);
      ret = (ret > 0 && soerr == 0) ? 0 : -1;
    }

  close(sd);
  printf("nettl: %s tx=0 rx=0 err=%d\n", ret == 0 ? "PASS" : "FAIL",
         ret == 0 ? 0 : 1);
  return ret == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: nettl_tcp_peerclosed
 *
 * Description:
 *   Send on a connection that the peer has closed.  The client waits for
 *   the peer's FIN, then sends one byte at a time until a send fails: the
 *   peer answers the data with a reset, so the first failure is EPIPE or
 *   ECONNRESET.  Every send after it must fail with EPIPE, and a send
 *   without MSG_NOSIGNAL must also raise SIGPIPE.
 *
 ****************************************************************************/

static void nettl_sigpipe(int signo)
{
  g_nettl_sigpipe++;
}

static int nettl_tcp_peerclosed(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct sigaction act;
  socklen_t salen;
  ssize_t ret;
  bool pass;
  int first = 0;
  int again;
  int sig;
  int tx = 0;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0 ||
      connect(sd, (FAR struct sockaddr *)&sa, salen) < 0)
    {
      printf("nettl: connect failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  /* The peer closes at once: recv() returns 0 at its FIN */

  ret = recv(sd, args->rxbuf, NETTL_IOBUFSIZE, 0);
  if (ret != 0)
    {
      printf("nettl: no FIN, recv %zd errno %d\n", ret,
             ret < 0 ? errno : 0);
      close(sd);
      printf("nettl: FAIL tx=0 rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  while (first == 0 && tx < args->timeout * 10)
    {
      if (send(sd, args->txbuf, 1, MSG_NOSIGNAL) < 0)
        {
          first = errno;
        }
      else
        {
          tx++;
          usleep(100000);
        }
    }

  again = send(sd, args->txbuf, 1, MSG_NOSIGNAL) < 0 ? errno : 0;

  memset(&act, 0, sizeof(act));
  act.sa_handler = nettl_sigpipe;
  sigemptyset(&act.sa_mask);
  sigaction(SIGPIPE, &act, NULL);

  g_nettl_sigpipe = 0;
  sig = send(sd, args->txbuf, 1, 0) < 0 ? errno : 0;
  close(sd);

  pass = (first == EPIPE || first == ECONNRESET) && again == EPIPE &&
         sig == EPIPE && g_nettl_sigpipe == 1;
  printf("nettl: %s tx=%d rx=0 err=%d first=%d again=%d sig=%d "
         "sigpipe=%d\n", pass ? "PASS" : "FAIL", tx, pass ? 0 : 1, first,
         again, sig, (int)g_nettl_sigpipe);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

static int nettl_tcp_client(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  size_t tx  = 0;
  size_t rx  = 0;
  size_t err = 0;
  ssize_t ret;
  size_t chunk;
  size_t got;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0 ||
      connect(sd, (FAR struct sockaddr *)&sa, salen) < 0)
    {
      printf("nettl: connect failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  if (args->keepidle > 0 && nettl_keepalive_idle(sd, args) < 0)
    {
      err++;
    }

  if (args->duplex)
    {
      return nettl_tcp_duplex(sd, args);
    }

  while (tx < args->count && err == 0)
    {
      chunk = args->count - tx;
      if (chunk > NETTL_BUFSIZE)
        {
          chunk = NETTL_BUFSIZE;
        }

      nettl_fill(args->txbuf, tx, chunk);
      if (nettl_sendall(sd, args->txbuf, chunk) < 0)
        {
          printf("nettl: send failed %d\n", errno);
          err++;
          break;
        }

      tx += chunk;

      /* Lock-step echo: read back exactly what was sent */

      for (got = 0; got < chunk; got += ret)
        {
          ret = recv(sd, args->rxbuf + got, chunk - got, 0);
          if (ret <= 0)
            {
              printf("nettl: recv failed %d\n", ret < 0 ? errno : 0);
              err++;
              break;
            }
        }

      err += nettl_check(args->rxbuf, rx, got);
      rx  += got;
    }

  close(sd);
  printf("nettl: %s tx=%zu rx=%zu err=%zu\n",
         (err == 0 && rx == args->count) ? "PASS" : "FAIL", tx, rx, err);
  return (err == 0 && rx == args->count) ? EXIT_SUCCESS : EXIT_FAILURE;
}

static void nettl_put32(FAR uint8_t *buf, uint32_t val)
{
  buf[0] = (uint8_t)(val >> 24);
  buf[1] = (uint8_t)(val >> 16);
  buf[2] = (uint8_t)(val >> 8);
  buf[3] = (uint8_t)val;
}

static uint32_t nettl_get32(FAR const uint8_t *buf)
{
  return ((uint32_t)buf[0] << 24) | ((uint32_t)buf[1] << 16) |
         ((uint32_t)buf[2] << 8) | (uint32_t)buf[3];
}

static int nettl_udp_server(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct sockaddr_storage from;
  socklen_t salen;
  socklen_t fromlen;
  size_t rx  = 0;
  size_t err = 0;
  ssize_t ret;
  uint32_t seq;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  printf("nettl: listening udp %u\n", args->port);

  for (; ; )
    {
      /* recvfrom() never stores more than NETTL_IOBUFSIZE bytes, i.e.
       * NETTL_BUFSIZE + NETTL_UDP_HDR, so a datagram longer than that
       * cannot be observed here; no MSG_TRUNC-style check is needed.
       */

      fromlen = sizeof(from);
      ret = recvfrom(sd, args->rxbuf, NETTL_IOBUFSIZE, 0,
                     (FAR struct sockaddr *)&from, &fromlen);
      if (ret < NETTL_UDP_HDR)
        {
          printf("nettl: recvfrom failed %d\n", ret < 0 ? errno : 0);
          err++;
          break;
        }

      seq = nettl_get32(args->rxbuf);
      if (seq == NETTL_UDP_END)
        {
          break;
        }

      err += nettl_check(args->rxbuf + NETTL_UDP_HDR,
                         (size_t)seq * (ret - NETTL_UDP_HDR),
                         ret - NETTL_UDP_HDR);
      rx++;
      if (sendto(sd, args->rxbuf, ret, 0, (FAR struct sockaddr *)&from,
                 fromlen) != ret)
        {
          printf("nettl: sendto failed %d\n", errno);
          err++;
        }
    }

  close(sd);
  printf("nettl: %s rx=%zu err=%zu\n", err == 0 ? "PASS" : "FAIL", rx, err);
  return err == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Receive-only UDP server: set SO_RCVBUF to args->rcvbuf, wait
 * args->delay seconds so that datagrams queue up in the socket, then
 * read and verify them until the end marker or a recv() timeout.
 */

static int nettl_udp_sink(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  size_t rx  = 0;
  size_t err = 0;
  ssize_t ret;
  uint32_t seq;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  if (args->rcvbuf > 0 &&
      setsockopt(sd, SOL_SOCKET, SO_RCVBUF, &args->rcvbuf,
                 sizeof(args->rcvbuf)) < 0)
    {
      printf("nettl: SO_RCVBUF failed %d\n", errno);
      close(sd);
      printf("nettl: FAIL rx=0 err=1\n");
      return EXIT_FAILURE;
    }

  printf("nettl: listening udp %u\n", args->port);

  if (args->delay > 0)
    {
      sleep(args->delay);
    }

  for (; ; )
    {
      ret = recv(sd, args->rxbuf, NETTL_IOBUFSIZE, 0);
      if (ret < 0 && (errno == EAGAIN || errno == EWOULDBLOCK))
        {
          break;
        }

      if (ret < NETTL_UDP_HDR)
        {
          printf("nettl: recv failed %d\n", ret < 0 ? errno : 0);
          err++;
          break;
        }

      seq = nettl_get32(args->rxbuf);
      if (seq == NETTL_UDP_END)
        {
          break;
        }

      err += nettl_check(args->rxbuf + NETTL_UDP_HDR,
                         (size_t)seq * (ret - NETTL_UDP_HDR),
                         ret - NETTL_UDP_HDR);
      rx++;
    }

  close(sd);
  printf("nettl: %s rx=%zu err=%zu\n",
         (rx > 0 && err == 0) ? "PASS" : "FAIL", rx, err);
  return (rx > 0 && err == 0) ? EXIT_SUCCESS : EXIT_FAILURE;
}

static int nettl_elapsed_ms(FAR const struct timespec *start)
{
  struct timespec now;

  clock_gettime(CLOCK_MONOTONIC, &now);
  return (int)((now.tv_sec - start->tv_sec) * 1000 +
               (now.tv_nsec - start->tv_nsec) / 1000000);
}

/* Send args->count datagrams without waiting for echoes, paced to
 * args->rate datagrams per second (0: as fast as possible), then the end
 * marker.  POSIX sendto() may fail with ENOBUFS ("Insufficient resources
 * were available in the system to perform the operation") or ENOMEM
 * ("Insufficient memory was available to fulfill the request"): such a
 * datagram is counted as busy.  Any other failure, including EAGAIN on
 * this blocking socket, is an error, and so is a run that sent nothing.
 */

static int nettl_udp_flood(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  struct timespec start;
  socklen_t salen;
  size_t tx   = 0;
  size_t busy = 0;
  size_t err  = 0;
  uint32_t seq;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL tx=0 rx=0 busy=0 err=1\n");
      return EXIT_FAILURE;
    }

  clock_gettime(CLOCK_MONOTONIC, &start);

  for (seq = 0; seq < args->count; seq++)
    {
      while (args->rate > 0 &&
             (uint64_t)nettl_elapsed_ms(&start) * args->rate <
             (uint64_t)seq * 1000)
        {
          usleep(1000);
        }

      nettl_put32(args->txbuf, seq);
      nettl_fill(args->txbuf + NETTL_UDP_HDR, (size_t)seq * args->len,
                 args->len);
      if (sendto(sd, args->txbuf, args->len + NETTL_UDP_HDR, 0,
                 (FAR struct sockaddr *)&sa, salen) < 0)
        {
          if (errno == ENOMEM || errno == ENOBUFS)
            {
              busy++;
            }
          else
            {
              printf("nettl: sendto failed %d\n", errno);
              err++;
            }

          continue;
        }

      tx++;
    }

  nettl_put32(args->txbuf, NETTL_UDP_END);
  if (sendto(sd, args->txbuf, NETTL_UDP_HDR, 0,
             (FAR struct sockaddr *)&sa, salen) < 0)
    {
      printf("nettl: end marker sendto failed %d\n", errno);
      err++;
    }

  close(sd);
  printf("nettl: %s tx=%zu rx=0 busy=%zu err=%zu\n",
         (tx > 0 && err == 0) ? "PASS" : "FAIL", tx, busy, err);
  return (tx > 0 && err == 0) ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Send and receive on one TCP connection at the same time, verifying
 * the echoed stream.
 */

static int nettl_tcp_duplex(int sd, FAR const struct nettl_args_s *args)
{
  struct pollfd pfd;
  struct timespec start;
  size_t tx  = 0;
  size_t rx  = 0;
  size_t err = 0;
  size_t chunk;
  ssize_t ret;
  int remain_ms;

  fcntl(sd, F_SETFL, fcntl(sd, F_GETFL, 0) | O_NONBLOCK);
  clock_gettime(CLOCK_MONOTONIC, &start);

  while (rx < args->count && err == 0)
    {
      remain_ms = args->timeout * 1000 - nettl_elapsed_ms(&start);
      if (remain_ms <= 0)
        {
          printf("nettl: duplex timeout\n");
          err++;
          break;
        }

      pfd.fd      = sd;
      pfd.events  = POLLIN | (tx < args->count ? POLLOUT : 0);
      pfd.revents = 0;
      if (poll(&pfd, 1, remain_ms) <= 0)
        {
          continue;
        }

      if ((pfd.revents & POLLOUT) != 0 && tx < args->count)
        {
          chunk = args->count - tx;
          if (chunk > NETTL_BUFSIZE)
            {
              chunk = NETTL_BUFSIZE;
            }

          nettl_fill(args->txbuf, tx, chunk);
          ret = send(sd, args->txbuf, chunk, 0);
          if (ret > 0)
            {
              tx += (size_t)ret;
            }
          else if (ret < 0 && errno != EAGAIN && errno != EINTR)
            {
              printf("nettl: send failed %d\n", errno);
              err++;
            }
        }

      if ((pfd.revents & (POLLIN | POLLHUP | POLLERR)) != 0)
        {
          ret = recv(sd, args->rxbuf, NETTL_BUFSIZE, 0);
          if (ret > 0)
            {
              err += nettl_check(args->rxbuf, rx, (size_t)ret);
              rx  += (size_t)ret;
            }
          else if (ret == 0 || (errno != EAGAIN && errno != EINTR))
            {
              printf("nettl: recv failed %d\n", ret < 0 ? errno : 0);
              err++;
            }
        }
    }

  close(sd);
  printf("nettl: %s tx=%zu rx=%zu err=%zu\n",
         (err == 0 && rx == args->count) ? "PASS" : "FAIL", tx, rx, err);
  return (err == 0 && rx == args->count) ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Wait until a socket of fds[] is readable: poll(), or epoll_wait() on
 * epfd if epfd >= 0.  Returns the poll()/epoll_wait() result and sets
 * fds[].revents.
 */

static int nettl_wait(FAR struct pollfd *fds, size_t nfds, int epfd,
                      int timeout_ms)
{
  struct epoll_event evs[NETTL_REUSE_MAX];
  int nready;
  int i;

  if (epfd < 0)
    {
      return poll(fds, nfds, timeout_ms);
    }

  nready = epoll_wait(epfd, evs, nfds, timeout_ms);
  for (i = 0; i < nready; i++)
    {
      fds[evs[i].data.u32].revents = POLLIN;
    }

  return nready;
}

static int nettl_udp_server_reuse(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  struct pollfd fds[NETTL_REUSE_MAX];
  size_t got[NETTL_REUSE_MAX];
  int sds[NETTL_REUSE_MAX];
  struct timespec start;
  size_t expected;
  size_t done = 0;
  size_t rx   = 0;
  size_t err  = 0;
  size_t i;
  int epfd = -1;

  memset(got, 0, sizeof(got));

  for (i = 0; i < args->reuse; i++)
    {
      sds[i] = nettl_socket(args, &sa, &salen);
      if (sds[i] < 0)
        {
          while (i-- > 0)
            {
              close(sds[i]);
            }

          printf("nettl: FAIL rx=0 err=1\n");
          return EXIT_FAILURE;
        }
    }

  if (args->epoll)
    {
      epfd = epoll_create1(0);
      for (i = 0; epfd >= 0 && i < args->reuse; i++)
        {
          struct epoll_event ev;

          ev.events   = EPOLLIN;
          ev.data.u32 = i;
          if (epoll_ctl(epfd, EPOLL_CTL_ADD, sds[i], &ev) < 0)
            {
              close(epfd);
              epfd = -1;
            }
        }

      if (epfd < 0)
        {
          printf("nettl: epoll failed %d\n", errno);
          for (i = 0; i < args->reuse; i++)
            {
              close(sds[i]);
            }

          printf("nettl: FAIL rx=0 err=1\n");
          return EXIT_FAILURE;
        }
    }

  printf("nettl: listening udp %u\n", args->port);
  clock_gettime(CLOCK_MONOTONIC, &start);

  while (done < args->reuse)
    {
      int remain_ms = args->timeout * 1000 - nettl_elapsed_ms(&start);
      int nready;

      if (remain_ms <= 0)
        {
          break;
        }

      for (i = 0; i < args->reuse; i++)
        {
          fds[i].fd      = sds[i];
          fds[i].events  = POLLIN;
          fds[i].revents = 0;
        }

      nready = nettl_wait(fds, args->reuse, epfd, remain_ms);
      if (nready <= 0)
        {
          break;
        }

      for (i = 0; i < args->reuse; i++)
        {
          ssize_t ret;
          uint32_t seq;

          if (!(fds[i].revents & POLLIN) || got[i] >= args->count)
            {
              continue;
            }

          ret = recv(sds[i], args->rxbuf, NETTL_IOBUFSIZE, 0);
          if (ret < NETTL_UDP_HDR)
            {
              err++;
              continue;
            }

          seq = nettl_get32(args->rxbuf);
          if (seq == NETTL_UDP_END)
            {
              continue;
            }

          if ((size_t)ret != args->len + NETTL_UDP_HDR)
            {
              err++;
            }
          else
            {
              err += nettl_check(args->rxbuf + NETTL_UDP_HDR,
                                 (size_t)seq * args->len, args->len);
            }

          rx++;
          if (++got[i] == args->count)
            {
              done++;
            }
        }
    }

  if (epfd >= 0)
    {
      close(epfd);
    }

  for (i = 0; i < args->reuse; i++)
    {
      close(sds[i]);
    }

  expected = args->reuse * args->count;
  err += expected > rx ? expected - rx : 0;

  printf("nettl: %s rx=%zu err=%zu\n", err == 0 ? "PASS" : "FAIL", rx, err);
  return err == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: nettl_msgsize
 *
 * Description:
 *   One sendto() of a datagram that the socket cannot send all at once
 *   must fail with EMSGSIZE.
 *
 ****************************************************************************/

static int nettl_msgsize(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  ssize_t ret;
  bool pass;
  int err;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL tx=0 rx=0 lost=0 err=1 msgsize=0\n");
      return EXIT_FAILURE;
    }

  nettl_put32(args->txbuf, 0);
  nettl_fill(args->txbuf + NETTL_UDP_HDR, 0, args->len);
  ret = sendto(sd, args->txbuf, args->len + NETTL_UDP_HDR, 0,
               (FAR struct sockaddr *)&sa, salen);
  err = ret < 0 ? errno : 0;
  close(sd);

  pass = ret < 0 && err == EMSGSIZE;
  printf("nettl: %s tx=%d rx=0 lost=0 err=%d msgsize=%d ret=%zd\n",
         pass ? "PASS" : "FAIL", ret < 0 ? 0 : 1, pass ? 0 : 1, err, ret);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: nettl_udp_refused
 *
 * Description:
 *   A datagram of a connected UDP socket to a port without a receiver
 *   makes the peer answer with an ICMP Port Unreachable message.  RFC
 *   1122 4.1.3.3: "UDP MUST pass to the application layer all ICMP error
 *   messages that it receives from the IP layer."  The error is
 *   ECONNREFUSED (Linux udp(7): "No receiver was associated with the
 *   destination address.  This might be caused by a previous packet sent
 *   over the socket."), returned by the recv() or by the send() that
 *   follows the datagram.
 *
 ****************************************************************************/

static int nettl_udp_refused(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  ssize_t first;
  ssize_t ret;
  bool pass;
  int rcverr;
  int snderr;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0 || nettl_settimeout(sd, args->timeout) < 0 ||
      connect(sd, (FAR struct sockaddr *)&sa, salen) < 0)
    {
      printf("nettl: socket or connect failed %d\n", errno);
      printf("nettl: FAIL tx=0 rx=0 lost=0 err=1\n");
      if (sd >= 0)
        {
          close(sd);
        }

      return EXIT_FAILURE;
    }

  nettl_put32(args->txbuf, 0);
  nettl_fill(args->txbuf + NETTL_UDP_HDR, 0, args->len);
  first  = send(sd, args->txbuf, args->len + NETTL_UDP_HDR, 0);
  ret    = recv(sd, args->rxbuf, NETTL_IOBUFSIZE, 0);
  rcverr = ret < 0 ? errno : 0;
  ret    = send(sd, args->txbuf, args->len + NETTL_UDP_HDR, 0);
  snderr = ret < 0 ? errno : 0;
  close(sd);

  pass = first > 0 && (rcverr == ECONNREFUSED || snderr == ECONNREFUSED);
  printf("nettl: %s tx=%d rx=0 lost=0 err=%d recv=%d send=%d\n",
         pass ? "PASS" : "FAIL", first > 0 ? 1 : 0, pass ? 0 : 1, rcverr,
         snderr);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/* Send args->count datagrams, each one once, and wait for the echo of
 * each before sending the next.  An echo that does not arrive within the
 * receive timeout is lost; a failed sendto() or recv() and any datagram
 * other than the awaited echo (a duplicate or a late echo) is an error.
 */

static int nettl_udp_client(FAR const struct nettl_args_s *args)
{
  struct sockaddr_storage sa;
  socklen_t salen;
  size_t tx   = 0;
  size_t rx   = 0;
  size_t lost = 0;
  size_t err  = 0;
  ssize_t ret;
  size_t seq;
  int sd;

  sd = nettl_socket(args, &sa, &salen);
  if (sd < 0)
    {
      printf("nettl: FAIL tx=0 rx=0 lost=0 err=1\n");
      return EXIT_FAILURE;
    }

  for (seq = 0; seq < args->count; seq++)
    {
      nettl_put32(args->txbuf, seq);
      nettl_fill(args->txbuf + NETTL_UDP_HDR, seq * args->len, args->len);

      if (sendto(sd, args->txbuf, args->len + NETTL_UDP_HDR, 0,
                 (FAR struct sockaddr *)&sa, salen) < 0)
        {
          printf("nettl: sendto %zu failed %d\n", seq, errno);
          err++;
          continue;
        }

      tx++;

      for (; ; )
        {
          ret = recv(sd, args->rxbuf, NETTL_IOBUFSIZE, 0);
          if (ret < 0)
            {
              if (errno == EAGAIN || errno == EWOULDBLOCK)
                {
                  lost++;
                }
              else
                {
                  printf("nettl: recv %zu failed %d\n", seq, errno);
                  err++;
                }

              break;
            }

          if ((size_t)ret < NETTL_UDP_HDR ||
              nettl_get32(args->rxbuf) != seq)
            {
              printf("nettl: unexpected datagram while waiting for %zu\n",
                     seq);
              err++;
              continue;
            }

          if ((size_t)ret != args->len + NETTL_UDP_HDR)
            {
              err++;
            }
          else
            {
              err += nettl_check(args->rxbuf + NETTL_UDP_HDR,
                                 seq * args->len, args->len);
            }

          rx++;
          break;
        }
    }

  nettl_put32(args->txbuf, NETTL_UDP_END);
  if (sendto(sd, args->txbuf, NETTL_UDP_HDR, 0,
             (FAR struct sockaddr *)&sa, salen) < 0)
    {
      printf("nettl: end marker sendto failed %d\n", errno);
      err++;
    }

  close(sd);
  printf("nettl: %s tx=%zu rx=%zu lost=%zu err=%zu\n",
         (lost == 0 && err == 0) ? "PASS" : "FAIL", tx, rx, lost, err);
  return (lost == 0 && err == 0) ? EXIT_SUCCESS : EXIT_FAILURE;
}

static void nettl_usage(FAR const char *progname)
{
  printf("Usage: %s -s [-6] [-u] [-U] [-g group] [-p port] [-n count] "
         "[-l len] [-t sec] [-w] [-D sec] [-L n [-E]] [-C n] "
         "[-S [-R bytes]]\n", progname);
  printf("       %s -c addr [-6] [-u] [-p port] [-n count] [-l len] "
         "[-t sec] [-k idle [-P]] [-r pps] [-d] [-N] [-X] [-I] [-M] "
         "[-x]\n", progname);
  printf("       %s -B ifname\n", progname);
#ifdef CONFIG_NET_VSOCK
  printf("       %s -V -s [-A] [-p port] [-n count] [-t sec] [-w]\n",
         progname);
  printf("       %s -V -c cid [-p port] [-n count] [-t sec] [-d]\n",
         progname);
#endif
  printf("       %s -b case [-c addr] [-6] [-p port]\n", progname);
#ifdef CONFIG_NETDB_DNSCLIENT
  printf("       %s -q name [-a nameserver]\n", progname);
  printf("       %s -Q addr\n", progname);
#endif
#ifdef CONFIG_NET_PKT
  printf("       %s -K case -i ifname [-t sec]\n", progname);
#endif
#if defined(CONFIG_NET_UDP) && defined(CONFIG_NETDEV_IFINDEX)
  printf("       %s -G ifname [-6] [-p port] [-t sec]\n", progname);
#endif
#ifdef NETTL_HAVE_CHURN
  printf("       %s -Z conns -c addr [-p port] [-t sec]\n", progname);
#endif
}

/* Run the selected mode; the I/O buffers belong to this run, so two
 * nettl instances of one flat build do not share them
 */

static int nettl_run(FAR struct nettl_args_s *args)
{
  if (args->server)
    {
      if (args->udp)
        {
          if (args->sink)
            {
              return nettl_udp_sink(args);
            }

          return args->reuse > 0 ? nettl_udp_server_reuse(args) :
                                    nettl_udp_server(args);
        }

      return args->conns > 1 ? nettl_tcp_server_multi(args) :
                               nettl_tcp_server(args);
    }

  if (args->udp)
    {
      if (args->iovcheck)
        {
          return nettl_iov_overflow(args);
        }

      if (args->msgsize)
        {
          return nettl_msgsize(args);
        }

      if (args->refused)
        {
          return nettl_udp_refused(args);
        }

      return args->flood ? nettl_udp_flood(args) : nettl_udp_client(args);
    }

  if (args->peerclosed)
    {
      return nettl_tcp_peerclosed(args);
    }

  return args->nbconnect ? nettl_tcp_nbconnect(args) :
                           nettl_tcp_client(args);
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  struct nettl_args_s args;
  int opt;
  int ret;

  memset(&args, 0, sizeof(args));
  args.port    = NETTL_PORT_DEFAULT;
  args.len     = NETTL_UDP_LEN_DEFAULT;
  args.timeout = NETTL_TIMEOUT;

  while ((opt = getopt(argc, argv,
                       "sc:6uUg:p:n:l:t:wD:L:EC:k:Pr:dNXSR:IMB:VAb:xq:Q:a:"
                       "K:i:G:Z:"))
         != ERROR)
    {
      unsigned long val;

      switch (opt)
        {
          case 's':
            args.server = true;
            break;
          case 'c':
            args.addr = optarg;
            break;
#ifdef CONFIG_NET_IPv6
          case '6':
            args.ipv6 = true;
            break;
#endif
          case 'u':
            args.udp = true;
            break;
          case 'U':
            args.noreuse = true;
            break;
#ifdef CONFIG_NET_VSOCK
          case 'V':
            args.vsock = true;
            break;
          case 'A':
            args.reuseaddr = true;
            break;
#endif
          case 'g':
            args.group = optarg;
            break;
          case 'B':
            args.ifname = optarg;
            break;
#if defined(CONFIG_NET_UDP) && defined(CONFIG_NETDEV_IFINDEX)
          case 'G':
            args.mcastif = optarg;
            break;
#endif
#ifdef NETTL_HAVE_CHURN
          case 'Z':
            args.churn = atoi(optarg);
            break;
#endif
#if defined(CONFIG_NET_IPv4) && defined(CONFIG_NET_IPv6)
          case 'b':
            args.bindcase = optarg;
            break;
#endif
          case 'w':
            args.write_only = true;
            break;
          case 'D':
            if (!nettl_parse_uint(optarg, 0, INT_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.delay = (int)val;
            break;

          case 'k':
            if (!nettl_parse_uint(optarg, 1, INT_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.keepidle = (int)val;
            break;
          case 'P':
            args.keeppoll = true;
            break;
          case 'r':
            if (!nettl_parse_uint(optarg, 0, INT_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.flood = true;
            args.rate  = (int)val;
            break;
          case 'd':
            args.duplex = true;
            break;
          case 'N':
            args.nbconnect = true;
            break;
          case 'X':
            args.peerclosed = true;
            break;
          case 'I':
            args.iovcheck = true;
            break;
          case 'M':
            args.msgsize = true;
            break;
          case 'x':
            args.refused = true;
            break;
#ifdef CONFIG_NETDB_DNSCLIENT
          case 'q':
            args.dnsname = optarg;
            break;
          case 'Q':
            args.dnsaddr = optarg;
            break;
          case 'a':
            args.dnsserver = optarg;
            break;
#endif
#ifdef CONFIG_NET_PKT
          case 'K':
            args.pktcase = optarg;
            break;
          case 'i':
            args.pktif = optarg;
            break;
#endif
          case 'S':
            args.sink = true;
            break;
          case 'R':
            if (!nettl_parse_uint(optarg, 1, INT_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.rcvbuf = (int)val;
            break;
          case 'L':
            if (!nettl_parse_uint(optarg, 1, NETTL_REUSE_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.reuse = (size_t)val;
            break;
          case 'E':
            args.epoll = true;
            break;
          case 'C':
            if (!nettl_parse_uint(optarg, 1, NETTL_CONN_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.conns = (size_t)val;
            break;
          case 'p':
            if (!nettl_parse_uint(optarg, 1, 65535, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.port = (uint16_t)val;
            break;
          case 'n':
            if (!nettl_parse_uint(optarg, 1, ULONG_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.count = (size_t)val;
            break;
          case 'l':
            if (!nettl_parse_uint(optarg, 1, NETTL_BUFSIZE, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.len = (size_t)val;
            break;
          case 't':
            if (!nettl_parse_uint(optarg, 1, INT_MAX, &val))
              {
                nettl_usage(argv[0]);
                return EXIT_FAILURE;
              }

            args.timeout = (int)val;
            break;
          default:
            nettl_usage(argv[0]);
            return EXIT_FAILURE;
        }
    }

  /* -B is a mode of its own */

  if (args.ifname != NULL)
    {
      if (args.server || args.addr != NULL)
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return nettl_ifbrd(args.ifname);
    }

#if defined(CONFIG_NET_IPv4) && defined(CONFIG_NET_IPv6)
  /* -b is a mode of its own, -c gives the address it uses */

  if (args.bindcase != NULL)
    {
      if (args.server || args.udp || args.vsock)
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return nettl_bind_check(args.bindcase, args.addr, args.ipv6,
                              args.port);
    }
#endif

#ifdef CONFIG_NETDB_DNSCLIENT
  /* -q and -Q are modes of their own, -a is a -q option */

  if (args.dnsname != NULL || args.dnsaddr != NULL ||
      args.dnsserver != NULL)
    {
      if (args.server || args.addr != NULL ||
          (args.dnsname != NULL) == (args.dnsaddr != NULL) ||
          (args.dnsserver != NULL && args.dnsname == NULL))
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return args.dnsname != NULL ?
             nettl_dns_lookup(args.dnsname, args.dnsserver) :
             nettl_dns_reverse(args.dnsaddr);
    }
#endif

#ifdef CONFIG_NET_PKT
  /* -K is a mode of its own, -i gives the device it uses */

  if (args.pktcase != NULL || args.pktif != NULL)
    {
      if (args.server || args.addr != NULL || args.pktcase == NULL ||
          args.pktif == NULL)
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return nettl_pkt_check(args.pktcase, args.pktif, args.timeout);
    }
#endif

#if defined(CONFIG_NET_UDP) && defined(CONFIG_NETDEV_IFINDEX)
  /* -G is a mode of its own */

  if (args.mcastif != NULL)
    {
      if (args.server || args.addr != NULL || args.udp || args.vsock)
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return nettl_mcast_ctrl(args.mcastif, args.ipv6, args.port,
                              args.timeout);
    }
#endif

#ifdef NETTL_HAVE_CHURN
  /* -Z is a mode of its own, with the peer of -c */

  if (args.churn != 0)
    {
      if (args.server || args.addr == NULL || args.udp || args.vsock ||
          args.ipv6)
        {
          nettl_usage(argv[0]);
          return EXIT_FAILURE;
        }

      return nettl_churn(args.addr, args.port, args.churn, args.timeout);
    }
#endif

  if (args.server == (args.addr != NULL))
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  /* -V is a stream transport of its own: no UDP, IPv6, multicast, TCP
   * keepalive or multi-connection options; -A is a -V server option, -U
   * an IP server option.
   */

  if ((args.vsock && (args.udp || args.ipv6 || args.group != NULL ||
                      args.keepidle > 0 || args.conns > 0 ||
                      args.nbconnect || args.peerclosed)) ||
      (args.reuseaddr && (!args.vsock || !args.server)) ||
      (args.noreuse && (args.vsock || !args.server)))
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  if (args.udp && (args.len == 0 || args.len > NETTL_BUFSIZE))
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  /* UDP sequence numbers are uint32_t and 0xffffffff is reserved as the
   * end-of-stream marker, so the datagram count must leave room for it.
   */

  if (args.udp && args.count > NETTL_UDP_COUNT_MAX)
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  /* -w and -C are TCP server options; -L and -g are UDP server options;
   * -E needs -L.
   */

  if (((args.write_only || args.conns > 0) && (!args.server || args.udp)) ||
      ((args.reuse > 0 || args.group != NULL) &&
       (!args.server || !args.udp)) ||
      (args.epoll && args.reuse == 0))
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  /* -r and -x are UDP client options, -d, -N and -X are TCP client
   * options; -S is a UDP server option without -L, -R needs -S.
   */

  if ((args.flood && (args.server || !args.udp)) ||
      (args.duplex && (args.server || args.udp)) ||
      (args.nbconnect && (args.server || args.udp)) ||
      (args.peerclosed && (args.server || args.udp)) ||
      (args.iovcheck && (args.server || !args.udp)) ||
      (args.msgsize && (args.server || !args.udp)) ||
      (args.refused && (args.server || !args.udp)) ||
      (args.sink && (!args.server || !args.udp || args.reuse > 0)) ||
      (args.rcvbuf > 0 && !args.sink))
    {
      nettl_usage(argv[0]);
      return EXIT_FAILURE;
    }

  if (args.count == 0)
    {
      args.count = args.udp ? NETTL_UDP_COUNT : NETTL_TCP_BYTES;
    }

  args.txbuf = malloc(NETTL_IOBUFSIZE);
  args.rxbuf = malloc(NETTL_IOBUFSIZE);
  if (args.txbuf == NULL || args.rxbuf == NULL)
    {
      printf("nettl: FAIL no memory\n");
      ret = EXIT_FAILURE;
    }
  else
    {
      ret = nettl_run(&args);
    }

  free(args.txbuf);
  free(args.rxbuf);
  return ret;
}
