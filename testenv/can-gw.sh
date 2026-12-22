#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/can-gw.sh -- second host vcan interface for the can-gw scenario.
#
# Usage: testenv/can-gw.sh {start|stop|status}
#
# The gateway node's first CAN interface joins can0 (testenv/can-bus.sh),
# its second one joins can1, a separate bus.

set -eu

TL_CAN="${TL_CANGW:-can1}"

SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"

run() {
  if [ -n "$SUDO" ]; then
    "$SUDO" "$@"
  else
    "$@"
  fi
}

start() {
  ip link show "$TL_CAN" >/dev/null 2>&1 ||
    run ip link add dev "$TL_CAN" type vcan
  run ip link set "$TL_CAN" up
}

stop() {
  run ip link del "$TL_CAN" 2>/dev/null || true
}

status() {
  ip -br link show "$TL_CAN" 2>/dev/null || echo "$TL_CAN: missing"
}

case "${1:-}" in
  start)  start; status ;;
  stop)   stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
