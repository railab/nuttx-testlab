#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/ppp.sh -- host end of the PPP link of the ppp scenario.
#
# Usage: testenv/ppp.sh {start|stop|status}
#
# TL_PPP_DEV is a persistent TUN interface: the PPP peer of the tests
# (ntfc/tests/_ppp_peer.py) passes IP datagrams between it and the serial
# line of testenv/modbus-rtu.sh.  Its MTU is the CONFIG_NET_TUN_PKTSIZE of
# the node.

set -eu

TL_PPP_DEV="${TL_PPP_DEV:-tl-ppp0}"
TL_PPP_HOST_IP="${TL_PPP_HOST_IP:-10.64.64.1}"
TL_PPP_NODE_IP="${TL_PPP_NODE_IP:-10.64.64.2}"
TL_PPP_MTU="${TL_PPP_MTU:-296}"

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
  if [ ! -e /dev/net/tun ]; then
    run mkdir -p /dev/net
    run mknod /dev/net/tun c 10 200
  fi

  ip link show "$TL_PPP_DEV" >/dev/null 2>&1 ||
    run ip tuntap add dev "$TL_PPP_DEV" mode tun user "$(id -un)"
  run ip link set "$TL_PPP_DEV" mtu "$TL_PPP_MTU"
  run ip addr replace "$TL_PPP_HOST_IP" peer "$TL_PPP_NODE_IP" \
    dev "$TL_PPP_DEV"
  run ip link set "$TL_PPP_DEV" up
}

stop() {
  run ip link del "$TL_PPP_DEV" 2>/dev/null || true
}

status() {
  ip -br addr show "$TL_PPP_DEV" 2>/dev/null || echo "$TL_PPP_DEV: missing"
}

case "${1:-}" in
  start)  start; status ;;
  stop)   stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
