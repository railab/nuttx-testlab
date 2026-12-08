############################################################################
# apps/nettl/Makefile
#
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License"); you
# may not use this file except in compliance with the License.  You
# may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
# License for the specific language governing permissions and limitations
# under the License.
#
############################################################################

include $(APPDIR)/Make.defs

PROGNAME  = $(CONFIG_TESTLAB_NETTL_PROGNAME)
PRIORITY  = $(CONFIG_TESTLAB_NETTL_PRIORITY)
STACKSIZE = $(CONFIG_TESTLAB_NETTL_STACKSIZE)
MODULE    = $(CONFIG_TESTLAB_NETTL)

MAINSRC = nettl_main.c

ifeq ($(CONFIG_NET_IPv4)$(CONFIG_NET_IPv6),yy)
CSRCS += nettl_bind.c
endif

ifeq ($(CONFIG_NETDB_DNSCLIENT),y)
CSRCS += nettl_dns.c
endif

ifeq ($(CONFIG_NET_PKT),y)
CSRCS += nettl_pkt.c
endif

ifeq ($(CONFIG_NET_UDP)$(CONFIG_NETDEV_IFINDEX),yy)
CSRCS += nettl_mcast.c
endif

ifeq ($(CONFIG_NET_TCP)$(CONFIG_NET_IPv4)$(CONFIG_DISABLE_PTHREAD),yy)
CSRCS += nettl_churn.c
endif

include $(APPDIR)/Application.mk
