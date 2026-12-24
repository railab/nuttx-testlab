############################################################################
# apps/fstl/Makefile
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

PROGNAME  = $(CONFIG_TESTLAB_FSTL_PROGNAME)
PRIORITY  = $(CONFIG_TESTLAB_FSTL_PRIORITY)
STACKSIZE = $(CONFIG_TESTLAB_FSTL_STACKSIZE)
MODULE    = $(CONFIG_TESTLAB_FSTL)

CSRCS   = fstl_io.c fstl_dir.c fstl_lock.c fstl_dev.c fstl_media.c
CSRCS  += fstl_flash.c fstl_mm.c fstl_ro.c fstl_task.c
MAINSRC = fstl_main.c

ifeq ($(CONFIG_TESTLAB_FSTL_CROMFS),y)
CSRCS  += fstl_cromfs.c
endif

include $(APPDIR)/Application.mk
