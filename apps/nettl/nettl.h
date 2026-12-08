/****************************************************************************
 * apps/nettl/nettl.h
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

#ifndef __APPS_NETTL_NETTL_H
#define __APPS_NETTL_NETTL_H

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdbool.h>
#include <stdint.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#if defined(CONFIG_NET_TCP) && defined(CONFIG_NET_IPv4) && \
    !defined(CONFIG_DISABLE_PTHREAD)
#  define NETTL_HAVE_CHURN 1
#endif

/****************************************************************************
 * Public Function Prototypes
 ****************************************************************************/

/* UDP bind() and TCP bind() in use checks, nettl_bind.c */

int nettl_bind_check(FAR const char *name, FAR const char *addr,
                     bool ipv6, uint16_t port);

/* Name resolution checks, nettl_dns.c */

int nettl_dns_lookup(FAR const char *name, FAR const char *ns);
int nettl_dns_reverse(FAR const char *addr);

/* Raw packet socket checks, nettl_pkt.c */

int nettl_pkt_check(FAR const char *name, FAR const char *ifname,
                    int timeout);

/* Multicast socket driven by its peer, nettl_mcast.c */

int nettl_mcast_ctrl(FAR const char *ifname, bool ipv6, uint16_t port,
                     int timeout);

/* TCP socket churn, nettl_churn.c */

int nettl_churn(FAR const char *addr, uint16_t port, int nconns,
                int seconds);

#endif /* __APPS_NETTL_NETTL_H */
