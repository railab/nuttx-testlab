#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Reboot a board from its serial console.
#
# Usage: tools/hw/pxe/reboot.sh <port>
#
# Sends the "reboot" command, then the force-panic character for a shell
# that does not run (needs CONFIG_TTY_FORCE_PANIC=y and
# CONFIG_BOARD_RESET_ON_ASSERT=2). Only writes to the port, so NTFC can
# have it open. A board that takes no serial interrupts needs a power
# cycle.

set -eu

if [ $# -ne 1 ]; then
  sed -n '4,12p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi

exec 3<>"$1"
stty -F "$1" 115200 cs8 -cstopb -parenb -crtscts raw -echo
printf '\r\n' >&3
sleep 1
printf 'reboot\r\n' >&3
sleep 1

# CONFIG_TTY_FORCE_PANIC_CHAR, ignored by a board that is in reset

printf '\037' >&3
sleep 1
