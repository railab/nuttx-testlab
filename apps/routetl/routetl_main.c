/****************************************************************************
 * apps/routetl/routetl_main.c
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

#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netinet/ip_mroute.h>
#include <netinet6/ip6_mroute.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define FIFO_PATH "/dev/routetl"
#define MAXARGS   6
#define LINELEN   128

/****************************************************************************
 * Private Data
 ****************************************************************************/

static bool g_ipv6;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/****************************************************************************
 * Name: errname
 ****************************************************************************/

static const char *errname(int err)
{
  switch (err)
    {
      case EACCES:
        return "EACCES";
      case EADDRINUSE:
        return "EADDRINUSE";
      case EADDRNOTAVAIL:
        return "EADDRNOTAVAIL";
      case EINVAL:
        return "EINVAL";
      case ENFILE:
        return "ENFILE";
      case ENOENT:
        return "ENOENT";
      case ENOPROTOOPT:
        return "ENOPROTOOPT";
      case EOPNOTSUPP:
        return "EOPNOTSUPP";
      default:
        return strerror(err);
    }
}

/****************************************************************************
 * Name: mroute_socket
 ****************************************************************************/

static int mroute_socket(void)
{
  return socket(g_ipv6 ? AF_INET6 : AF_INET, SOCK_RAW,
                g_ipv6 ? IPPROTO_ICMPV6 : IPPROTO_IGMP);
}

/****************************************************************************
 * Name: mroute_set
 ****************************************************************************/

static int mroute_set(int sd, int opt4, int opt6, const void *value,
                      socklen_t len)
{
  return setsockopt(sd, g_ipv6 ? IPPROTO_IPV6 : IPPROTO_IP,
                    g_ipv6 ? opt6 : opt4, value, len);
}

/****************************************************************************
 * Name: mroute_vif
 *
 * Description:
 *   addvif <vif> <ifname|#index> or delvif <vif>
 *
 ****************************************************************************/

static int mroute_vif(int sd, bool add, int vif, const char *ifname)
{
  unsigned int ifindex = 0;

  if (add)
    {
      ifindex = ifname[0] == '#' ? (unsigned int)atoi(&ifname[1])
                                 : if_nametoindex(ifname);
    }

  if (g_ipv6)
    {
      struct mif6ctl mif;
      mifi_t mifi = vif;

      if (!add)
        {
          return mroute_set(sd, 0, MRT6_DEL_MIF, &mifi, sizeof(mifi));
        }

      memset(&mif, 0, sizeof(mif));
      mif.mif6c_mifi = vif;
      mif.mif6c_pifi = ifindex;
      return mroute_set(sd, 0, MRT6_ADD_MIF, &mif, sizeof(mif));
    }
  else
    {
      struct vifctl ctl;

      memset(&ctl, 0, sizeof(ctl));
      ctl.vifc_vifi        = vif;
      ctl.vifc_flags       = VIFF_USE_IFINDEX;
      ctl.vifc_lcl_ifindex = ifindex;
      return mroute_set(sd, add ? MRT_ADD_VIF : MRT_DEL_VIF, 0, &ctl,
                        sizeof(ctl));
    }
}

/****************************************************************************
 * Name: mroute_mfc
 *
 * Description:
 *   addmfc <group> <parent> <ttl of vif 0>,<ttl of vif 1>... [source]
 *   delmfc <group> <parent>
 *
 ****************************************************************************/

static int mroute_mfc(int sd, bool add, const char *group, int parent,
                      char *ttls, const char *source)
{
  char *save = NULL;
  char *tok;
  int i = 0;

  if (g_ipv6)
    {
      struct mf6cctl mfc;

      memset(&mfc, 0, sizeof(mfc));
      mfc.mf6cc_origin.sin6_family   = AF_INET6;
      mfc.mf6cc_mcastgrp.sin6_family = AF_INET6;
      mfc.mf6cc_parent               = parent;
      inet_pton(AF_INET6, group, &mfc.mf6cc_mcastgrp.sin6_addr);
      if (source != NULL)
        {
          inet_pton(AF_INET6, source, &mfc.mf6cc_origin.sin6_addr);
        }

      for (tok = ttls ? strtok_r(ttls, ",", &save) : NULL; tok != NULL;
           tok = strtok_r(NULL, ",", &save), i++)
        {
          if (atoi(tok) != 0)
            {
              IF_SET(i, &mfc.mf6cc_ifset);
            }
        }

      return mroute_set(sd, 0, add ? MRT6_ADD_MFC : MRT6_DEL_MFC, &mfc,
                        sizeof(mfc));
    }
  else
    {
      struct mfcctl mfc;

      memset(&mfc, 0, sizeof(mfc));
      mfc.mfcc_parent = parent;
      inet_pton(AF_INET, group, &mfc.mfcc_mcastgrp);
      if (source != NULL)
        {
          inet_pton(AF_INET, source, &mfc.mfcc_origin);
        }

      for (tok = ttls ? strtok_r(ttls, ",", &save) : NULL;
           tok != NULL && i < MAXVIFS;
           tok = strtok_r(NULL, ",", &save), i++)
        {
          mfc.mfcc_ttls[i] = atoi(tok);
        }

      return mroute_set(sd, add ? MRT_ADD_MFC : MRT_DEL_MFC, 0, &mfc,
                        sizeof(mfc));
    }
}

/****************************************************************************
 * Name: mroute_op
 *
 * Description:
 *   Run one operation on the given socket.  Returns 0 or an errno value.
 *
 ****************************************************************************/

static int mroute_op(int sd, int argc, char **argv)
{
  int one = 1;
  int ret;

  if (strcmp(argv[0], "init") == 0)
    {
      ret = mroute_set(sd, MRT_INIT, MRT6_INIT, &one, sizeof(one));
    }
  else if (strcmp(argv[0], "done") == 0)
    {
      ret = mroute_set(sd, MRT_DONE, MRT6_DONE, &one, sizeof(one));
    }
  else if (strcmp(argv[0], "version") == 0)
    {
      int version = 0;
      socklen_t len = sizeof(version);

      ret = getsockopt(sd, g_ipv6 ? IPPROTO_IPV6 : IPPROTO_IP,
                       g_ipv6 ? MRT6_VERSION : MRT_VERSION, &version, &len);
      if (ret >= 0)
        {
          printf("routetl: version 0x%04x\n", version);
        }
    }
  else if (strcmp(argv[0], "flush") == 0 && argc == 2)
    {
      int flags;

      if (g_ipv6)
        {
          flags = strcmp(argv[1], "mfc") == 0 ? MRT6_FLUSH_MFC
                                              : MRT6_FLUSH_MIFS;
        }
      else
        {
          flags = strcmp(argv[1], "mfc") == 0 ? MRT_FLUSH_MFC
                                              : MRT_FLUSH_VIFS;
        }

      ret = mroute_set(sd, MRT_FLUSH, MRT6_FLUSH, &flags, sizeof(flags));
    }
  else if (strcmp(argv[0], "addvif") == 0 && argc == 3)
    {
      ret = mroute_vif(sd, true, atoi(argv[1]), argv[2]);
    }
  else if (strcmp(argv[0], "delvif") == 0 && argc == 2)
    {
      ret = mroute_vif(sd, false, atoi(argv[1]), NULL);
    }
  else if (strcmp(argv[0], "addmfc") == 0 && argc >= 4)
    {
      ret = mroute_mfc(sd, true, argv[1], atoi(argv[2]), argv[3],
                       argc > 4 ? argv[4] : NULL);
    }
  else if (strcmp(argv[0], "delmfc") == 0 && argc == 3)
    {
      ret = mroute_mfc(sd, false, argv[1], atoi(argv[2]), NULL, NULL);
    }
  else
    {
      return EINVAL;
    }

  return ret < 0 ? errno : 0;
}

/****************************************************************************
 * Name: print_igmp
 *
 * Description:
 *   Print an IGMP message that the routing socket received.
 *
 ****************************************************************************/

static void print_igmp(int sd)
{
  uint8_t buf[256];
  char src[INET_ADDRSTRLEN];
  char dst[INET_ADDRSTRLEN];
  ssize_t len = recv(sd, buf, sizeof(buf), 0);
  int hlen;

  if (g_ipv6 || len < 20)
    {
      return;
    }

  hlen = (buf[0] & 0x0f) * 4;
  if (len < hlen + 8)
    {
      return;
    }

  inet_ntop(AF_INET, &buf[12], src, sizeof(src));
  inet_ntop(AF_INET, &buf[16], dst, sizeof(dst));

  /* In an IGMPv3 report the first group record starts at offset 8 */

  if (buf[hlen] == 0x22 && len >= hlen + 16)
    {
      inet_ntop(AF_INET, &buf[hlen + 12], dst, sizeof(dst));
    }

  printf("routetl: igmp type 0x%02x from %s group %s\n",
         buf[hlen], src, dst);
}

/****************************************************************************
 * Name: mrd
 *
 * Description:
 *   Multicast routing daemon: run the operations written to the FIFO, one
 *   per line, and print a verdict line for each.  "other <op>" runs <op> on
 *   a second routing socket, "udp <op>" on a UDP socket.  "dup" replaces
 *   the socket with a duplicate of it, "reopen" closes it and opens a new
 *   one.  "quit" ends the daemon without MRT_DONE.
 *
 ****************************************************************************/

static int mrd(void)
{
  struct pollfd fds[2];
  char line[LINELEN];
  size_t used = 0;
  int other = -1;
  int udp = -1;
  int fifo;
  int sd;

  unlink(FIFO_PATH);
  if (mkfifo(FIFO_PATH, 0666) < 0)
    {
      printf("routetl: FAIL mkfifo %d\n", errno);
      return EXIT_FAILURE;
    }

  /* Read and write: no end of file when a writer closes */

  fifo = open(FIFO_PATH, O_RDWR);
  sd   = mroute_socket();
  if (fifo < 0 || sd < 0)
    {
      printf("routetl: FAIL open %d\n", errno);
      return EXIT_FAILURE;
    }

  printf("routetl: PASS ready\n");
  fflush(stdout);

  for (; ; )
    {
      char *argv[MAXARGS + 1];
      char text[LINELEN];
      char *save = NULL;
      char *tok;
      ssize_t len;
      int argc = 0;
      int target;
      int first = 0;
      int err = 0;

      fds[0].fd     = fifo;
      fds[0].events = POLLIN;
      fds[1].fd     = sd;
      fds[1].events = POLLIN;

      if (poll(fds, 2, -1) < 0)
        {
          continue;
        }

      if ((fds[1].revents & POLLIN) != 0)
        {
          print_igmp(sd);
          fflush(stdout);
        }

      if ((fds[0].revents & POLLIN) == 0)
        {
          continue;
        }

      /* The writer may write a line in pieces */

      len = read(fifo, &line[used], sizeof(line) - 1 - used);
      if (len <= 0)
        {
          continue;
        }

      used += len;
      line[used] = '\0';
      if (strchr(line, '\n') == NULL && used < sizeof(line) - 1)
        {
          continue;
        }

      used = 0;
      line[strcspn(line, "\r\n")] = '\0';
      strlcpy(text, line, sizeof(text));

      for (tok = strtok_r(line, " ", &save); tok != NULL && argc < MAXARGS;
           tok = strtok_r(NULL, " ", &save))
        {
          argv[argc++] = tok;
        }

      if (argc == 0)
        {
          continue;
        }

      target = sd;
      if (strcmp(argv[0], "quit") == 0)
        {
          break;
        }
      else if (strcmp(argv[0], "dup") == 0)
        {
          int copy = dup(sd);

          err = copy < 0 ? errno : 0;
          close(sd);
          sd = copy;
        }
      else if (strcmp(argv[0], "reopen") == 0)
        {
          close(sd);
          sd  = mroute_socket();
          err = sd < 0 ? errno : 0;
        }
      else
        {
          if (argc > 1 && strcmp(argv[0], "other") == 0)
            {
              if (other < 0)
                {
                  other = mroute_socket();
                }

              target = other;
              first  = 1;
            }
          else if (argc > 1 && strcmp(argv[0], "udp") == 0)
            {
              if (udp < 0)
                {
                  udp = socket(g_ipv6 ? AF_INET6 : AF_INET, SOCK_DGRAM, 0);
                }

              target = udp;
              first  = 1;
            }

          err = mroute_op(target, argc - first, &argv[first]);
        }

      if (err == 0)
        {
          printf("routetl: PASS %s\n", text);
        }
      else
        {
          printf("routetl: FAIL %s %s\n", text, errname(err));
        }

      fflush(stdout);
    }

  close(sd);
  close(fifo);
  if (other >= 0)
    {
      close(other);
    }

  if (udp >= 0)
    {
      close(udp);
    }

  unlink(FIFO_PATH);
  printf("routetl: PASS quit\n");
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: srcaddr
 *
 * Description:
 *   Print the source address that a UDP connect() selects.
 *
 ****************************************************************************/

static int srcaddr(const char *dst)
{
  struct sockaddr_in addr;
  socklen_t len = sizeof(addr);
  char text[INET_ADDRSTRLEN];
  int ret = EXIT_FAILURE;
  int sd;

  memset(&addr, 0, sizeof(addr));
  addr.sin_family = AF_INET;
  addr.sin_port   = htons(9);
  inet_pton(AF_INET, dst, &addr.sin_addr);

  sd = socket(AF_INET, SOCK_DGRAM, 0);
  if (sd >= 0 && connect(sd, (struct sockaddr *)&addr, sizeof(addr)) == 0 &&
      getsockname(sd, (struct sockaddr *)&addr, &len) == 0)
    {
      inet_ntop(AF_INET, &addr.sin_addr, text, sizeof(text));
      printf("routetl: PASS srcaddr %s\n", text);
      ret = EXIT_SUCCESS;
    }
  else
    {
      printf("routetl: FAIL srcaddr %s\n", errname(errno));
    }

  close(sd);
  return ret;
}

/****************************************************************************
 * Name: ifaddr
 *
 * Description:
 *   Get (SIOCGIFADDR) or delete (SIOCDIFADDR) the address of an interface
 *   or alias.
 *
 ****************************************************************************/

static int ifaddr(const char *ifname, bool del)
{
  struct ifreq req;
  char text[INET_ADDRSTRLEN];
  struct sockaddr_in *addr = (struct sockaddr_in *)&req.ifr_addr;
  const char *op = del ? "deladdr" : "ifaddr";
  int sd = socket(AF_INET, SOCK_DGRAM, 0);
  int ret;

  memset(&req, 0, sizeof(req));
  strlcpy(req.ifr_name, ifname, IFNAMSIZ);
  ret = ioctl(sd, del ? SIOCDIFADDR : SIOCGIFADDR, (unsigned long)&req);
  if (ret < 0)
    {
      printf("routetl: FAIL %s %s\n", op, errname(errno));
      close(sd);
      return EXIT_FAILURE;
    }

  inet_ntop(AF_INET, &addr->sin_addr, text, sizeof(text));
  printf("routetl: PASS %s %s\n", op, del ? ifname : text);
  close(sd);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  if (argc >= 2 && strcmp(argv[1], "mrd") == 0)
    {
      g_ipv6 = argc > 2 && strcmp(argv[2], "-6") == 0;
      return mrd();
    }

  if (argc == 3 && strcmp(argv[1], "srcaddr") == 0)
    {
      return srcaddr(argv[2]);
    }

  if (argc == 3 && strcmp(argv[1], "ifaddr") == 0)
    {
      return ifaddr(argv[2], false);
    }

  if (argc == 3 && strcmp(argv[1], "deladdr") == 0)
    {
      return ifaddr(argv[2], true);
    }

  printf("routetl: FAIL usage: mrd [-6] | srcaddr <ip> | ifaddr <if> | "
         "deladdr <if>\n");
  return EXIT_FAILURE;
}
