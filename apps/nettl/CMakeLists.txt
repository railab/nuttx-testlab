# ##############################################################################
# apps/nettl/CMakeLists.txt
#
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License.  You may obtain a copy of
# the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
# License for the specific language governing permissions and limitations under
# the License.
#
# ##############################################################################

if(CONFIG_TESTLAB_NETTL)
  set(SRCS nettl_main.c)
  if(CONFIG_NET_IPv4 AND CONFIG_NET_IPv6)
    list(APPEND SRCS nettl_bind.c)
  endif()
  if(CONFIG_NETDB_DNSCLIENT)
    list(APPEND SRCS nettl_dns.c)
  endif()
  if(CONFIG_NET_PKT)
    list(APPEND SRCS nettl_pkt.c)
  endif()
  if(CONFIG_NET_UDP AND CONFIG_NETDEV_IFINDEX)
    list(APPEND SRCS nettl_mcast.c)
  endif()
  if(CONFIG_NET_TCP
     AND CONFIG_NET_IPv4
     AND NOT CONFIG_DISABLE_PTHREAD)
    list(APPEND SRCS nettl_churn.c)
  endif()
  nuttx_add_application(
    NAME
    ${CONFIG_TESTLAB_NETTL_PROGNAME}
    SRCS
    ${SRCS}
    STACKSIZE
    ${CONFIG_TESTLAB_NETTL_STACKSIZE}
    PRIORITY
    ${CONFIG_TESTLAB_NETTL_PRIORITY})
endif()
