#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# DHCP and TFTP server for boards that boot over PXE, in the foreground.
#
# Usage: sudo PXE_IF=<nic> tools/hw/pxe/serve.sh
#
# Environment:
#   PXE_IF    host NIC cabled to the board (mandatory)
#   PXE_NET   first three bytes of the /24 network, the host is .1
#             (default: 10.0.1)
#   PXE_TFTP  TFTP root (default: /srv/tftp)
#   PXE_LOG   log file (default: the terminal)

set -eu

die() {
  echo "pxe: $*" >&2
  exit 1
}

[ -n "${PXE_IF:-}" ] || die "set PXE_IF to the NIC cabled to the board"
net="${PXE_NET:-10.0.1}"
tftp="${PXE_TFTP:-/srv/tftp}"

[ "$(id -u)" -eq 0 ] || die "run as root"
[ -e "/sys/class/net/$PXE_IF" ] || die "no network interface $PXE_IF"

# A network manager may set the address only when the board is on (link up):
# --bind-dynamic below serves it as soon as it is there

ip -4 addr show dev "$PXE_IF" | grep -qF "inet $net.1/" \
  || echo "pxe: waiting for the address $net.1 on $PXE_IF" >&2

# DHCP option 93 (client architecture) 7 and 9: UEFI x86-64. All others
# get the BIOS image.

exec dnsmasq --conf-file=/dev/null --no-daemon --user="${SUDO_USER:-root}" \
  --interface="$PXE_IF" --bind-dynamic --port=0 \
  --dhcp-range="$net.50,$net.99,255.255.255.0,12h" \
  --dhcp-option="option:router,$net.1" \
  --enable-tftp --tftp-root="$tftp" \
  --dhcp-match=set:efi64,option:client-arch,7 \
  --dhcp-match=set:efi64,option:client-arch,9 \
  --dhcp-boot=tag:efi64,boot/grub/x86_64-efi/core.efi \
  --dhcp-boot='tag:!efi64,boot/grub/i386-pc/core.0' \
  --log-dhcp ${PXE_LOG:+--log-facility="$PXE_LOG"}
