############################################################################
# apps/webtl/Makefile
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

PRIORITY  = $(CONFIG_TESTLAB_WEBTL_PRIORITY)
STACKSIZE = $(CONFIG_TESTLAB_WEBTL_STACKSIZE)
MODULE    = $(CONFIG_TESTLAB_WEBTL)

ifeq ($(CONFIG_NETUTILS_WEBSERVER),y)
PROGNAME += webtl
MAINSRC  += webtl_main.c

# The pre-processed files are those of apps/examples/webserver

ifeq ($(CONFIG_NETUTILS_HTTPD_CLASSIC),y)
WEBTL_EXAMPLE = $(APPDIR)/examples/webserver
CSRCS += cgi.c httpd_fsdata.c
VPATH += :$(WEBTL_EXAMPLE)

httpd_fsdata.c: $(wildcard $(WEBTL_EXAMPLE)/httpd-fs/*)
	$(Q) rm -rf httpd-fs
	$(Q) cp -r $(WEBTL_EXAMPLE)/httpd-fs httpd-fs
	$(Q) $(TOPDIR)/tools/mkfsdata.pl

clean::
	$(call DELFILE, httpd_fsdata.c)
	$(Q) rm -rf httpd-fs
endif
endif

ifeq ($(CONFIG_NETUTILS_THTTPD),y)
PROGNAME += webcgi
MAINSRC  += webcgi_main.c
endif

include $(APPDIR)/Application.mk
