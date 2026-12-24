# ##############################################################################
# apps/aiotl/CMakeLists.txt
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

if(CONFIG_TESTLAB_AIOTL)
  set(SRCS aiotl_main.c aiotl_data.c aiotl_notify.c aiotl_wait.c aiotl_cancel.c
           aiotl_task.c)
  if(CONFIG_NET_TCP)
    list(APPEND SRCS aiotl_net.c)
  endif()
  nuttx_add_application(
    NAME
    ${CONFIG_TESTLAB_AIOTL_PROGNAME}
    SRCS
    ${SRCS}
    STACKSIZE
    ${CONFIG_TESTLAB_AIOTL_STACKSIZE}
    PRIORITY
    ${CONFIG_TESTLAB_AIOTL_PRIORITY})
endif()
