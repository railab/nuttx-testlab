############################################################################
# apps/elftl/Makefile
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

PROGNAME  = $(CONFIG_TESTLAB_ELFTL_PROGNAME) elfsym
PRIORITY  = $(CONFIG_TESTLAB_ELFTL_PRIORITY) SCHED_PRIORITY_DEFAULT
STACKSIZE = $(CONFIG_TESTLAB_ELFTL_STACKSIZE) $(CONFIG_DEFAULT_TASK_STACKSIZE)
MODULE    = $(CONFIG_TESTLAB_ELFTL)

MAINSRC = elftl_main.c elfsym_main.c

# elfproc needs waitpid() and pipe2()

ifeq ($(CONFIG_SCHED_WAITPID)$(CONFIG_PIPES),yy)
PROGNAME  += elfproc
PRIORITY  += SCHED_PRIORITY_DEFAULT
STACKSIZE += $(CONFIG_TESTLAB_ELFTL_STACKSIZE)
MAINSRC   += elfproc_main.c
endif

include $(APPDIR)/Application.mk
