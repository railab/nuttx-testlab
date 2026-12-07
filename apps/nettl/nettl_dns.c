/****************************************************************************
 * apps/nettl/nettl_dns.c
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

/* Name resolution checks.
 *
 * POSIX getaddrinfo(): "A value of AF_UNSPEC for ai_family means that
 * the caller shall accept any address family."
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
#include <errno.h>
#include <netdb.h>

#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#include <nuttx/net/dns.h>

#include "nettl.h"

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Parse a numeric IPv4 or IPv6 address, return its length or 0 */

static socklen_t nettl_dns_addr(FAR const char *addr,
                                FAR struct sockaddr_storage *ss)
{
#ifdef CONFIG_NET_IPv6
  FAR struct sockaddr_in6 *sa6 = (FAR struct sockaddr_in6 *)ss;
#endif
#ifdef CONFIG_NET_IPv4
  FAR struct sockaddr_in *sa = (FAR struct sockaddr_in *)ss;
#endif

  memset(ss, 0, sizeof(*ss));

#ifdef CONFIG_NET_IPv6
  if (inet_pton(AF_INET6, addr, &sa6->sin6_addr) == 1)
    {
      sa6->sin6_family = AF_INET6;
      return sizeof(*sa6);
    }
#endif

#ifdef CONFIG_NET_IPv4
  if (inet_pton(AF_INET, addr, &sa->sin_addr) == 1)
    {
      sa->sin_family = AF_INET;
      return sizeof(*sa);
    }
#endif

  return 0;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: nettl_dns_lookup
 *
 * Description:
 *   Resolve 'name' with getaddrinfo(AF_UNSPEC) and print every address.
 *   'ns', if given, is added to the name servers for this lookup only.
 *
 ****************************************************************************/

int nettl_dns_lookup(FAR const char *name, FAR const char *ns)
{
  struct sockaddr_storage nsaddr;
  FAR struct addrinfo *res = NULL;
  FAR struct addrinfo *ai;
  struct addrinfo hints;
  socklen_t nslen = 0;
  char text[INET6_ADDRSTRLEN];
  int naddr = 0;
  int ret;

  if (ns != NULL)
    {
      nslen = nettl_dns_addr(ns, &nsaddr);
      ret   = -EINVAL;
      if (nslen != 0)
        {
          ret = dns_add_nameserver((FAR struct sockaddr *)&nsaddr, nslen);
        }

      if (ret < 0)
        {
          printf("nettl: name server %s failed %d\n", ns, ret);
          printf("nettl: FAIL tx=0 rx=0 err=1 gai=0\n");
          return EXIT_FAILURE;
        }
    }

  memset(&hints, 0, sizeof(hints));
  hints.ai_family   = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;

  ret = getaddrinfo(name, NULL, &hints, &res);
  if (ret == 0)
    {
      for (ai = res; ai != NULL; ai = ai->ai_next)
        {
          if (getnameinfo(ai->ai_addr, ai->ai_addrlen, text, sizeof(text),
                          NULL, 0, NI_NUMERICHOST) == 0)
            {
              printf("nettl: addr %s\n", text);
              naddr++;
            }
        }

      freeaddrinfo(res);
    }

  if (ns != NULL)
    {
      dns_del_nameserver((FAR struct sockaddr *)&nsaddr, nslen);
    }

  printf("nettl: %s tx=0 rx=%d err=%d gai=%d\n",
         naddr > 0 ? "PASS" : "FAIL", naddr, naddr > 0 ? 0 : 1, ret);
  return naddr > 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: nettl_dns_reverse
 *
 * Description:
 *   Print the host name of the numeric address 'addr' (getnameinfo() with
 *   NI_NAMEREQD).
 *
 ****************************************************************************/

int nettl_dns_reverse(FAR const char *addr)
{
  struct sockaddr_storage ss;
  socklen_t salen;
  char host[NI_MAXHOST];
  int ret;

  salen = nettl_dns_addr(addr, &ss);
  if (salen == 0)
    {
      printf("nettl: bad address %s\n", addr);
      printf("nettl: FAIL tx=0 rx=0 err=1 gai=0\n");
      return EXIT_FAILURE;
    }

  ret = getnameinfo((FAR struct sockaddr *)&ss, salen, host, sizeof(host),
                    NULL, 0, NI_NAMEREQD);
  if (ret == 0)
    {
      printf("nettl: name %s\n", host);
    }

  printf("nettl: %s tx=0 rx=%d err=%d gai=%d\n", ret == 0 ? "PASS" : "FAIL",
         ret == 0 ? 1 : 0, ret == 0 ? 0 : 1, ret);
  return ret == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}
