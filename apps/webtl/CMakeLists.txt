# ##############################################################################
# apps/webtl/CMakeLists.txt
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

if(CONFIG_TESTLAB_WEBTL)

  if(CONFIG_NETUTILS_WEBSERVER)
    set(WEBTL_SRCS webtl_main.c)

    # The pre-processed files are those of apps/examples/webserver

    if(CONFIG_NETUTILS_HTTPD_CLASSIC)
      set(WEBTL_EXAMPLE ${NUTTX_APPS_DIR}/examples/webserver)
      file(GLOB WEBTL_FILES ${WEBTL_EXAMPLE}/httpd-fs/*)
      add_custom_command(
        OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/httpd_fsdata.c
        COMMAND ${CMAKE_COMMAND} -E copy_directory ${WEBTL_EXAMPLE}/httpd-fs
                ${CMAKE_CURRENT_BINARY_DIR}/httpd-fs
        COMMAND ${NUTTX_DIR}/tools/mkfsdata.pl
        WORKING_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}
        DEPENDS ${WEBTL_FILES} ${NUTTX_DIR}/tools/mkfsdata.pl)
      list(APPEND WEBTL_SRCS ${WEBTL_EXAMPLE}/cgi.c
           ${CMAKE_CURRENT_BINARY_DIR}/httpd_fsdata.c)
    endif()

    nuttx_add_application(
      NAME
      webtl
      SRCS
      ${WEBTL_SRCS}
      STACKSIZE
      ${CONFIG_TESTLAB_WEBTL_STACKSIZE}
      PRIORITY
      ${CONFIG_TESTLAB_WEBTL_PRIORITY})
  endif()

  if(CONFIG_NETUTILS_THTTPD)
    nuttx_add_application(
      NAME
      webcgi
      SRCS
      webcgi_main.c
      STACKSIZE
      ${CONFIG_TESTLAB_WEBTL_STACKSIZE}
      PRIORITY
      ${CONFIG_TESTLAB_WEBTL_PRIORITY})

    # netutils/thttpd/CMakeLists.txt registers the "thttpd" program but names no
    # sources; the Makefile of the library lists these

    file(READ ${NUTTX_APPS_DIR}/netutils/thttpd/CMakeLists.txt WEBTL_THTTPD)
    if(NOT WEBTL_THTTPD MATCHES "libhttpd\\.c")
      set(WEBTL_THTTPD_SRCS
          libhttpd.c
          thttpd_cgi.c
          thttpd_alloc.c
          thttpd_strings.c
          timers.c
          fdwatch.c
          tdate_parse.c
          thttpd.c)
      list(TRANSFORM WEBTL_THTTPD_SRCS
           PREPEND ${NUTTX_APPS_DIR}/netutils/thttpd/)
      target_sources(apps PRIVATE ${WEBTL_THTTPD_SRCS})
    endif()
  endif()

endif()
