#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/littlefs.sh -- disk image and console log (littlefs scenario).
#
# Usage: testenv/littlefs.sh {start|stop|status}
#
# For each ntfc/configs/<target>/littlefs* that gives QEMU a disk:
# build/littlefs/<target>-<scenario>/ with disk0.img, a 4 MiB sparse raw
# image for virtio-blk; QEMU also writes its console log there.  QEMU
# refuses to start if the image is missing.  The tests format the disk.

set -eu

root="$(cd "$(dirname "$0")/.." && pwd -P)"
base="$root/build/littlefs"

names() {
  for conf in "$root"/ntfc/configs/*/littlefs*; do
    [ -d "$conf" ] || continue
    grep -q disk0.img "$conf/config.yaml" || continue
    scenario="${conf##*/}"
    target="${conf%/*}"
    echo "${target##*/}-$scenario"
  done
}

start() {
  for name in $(names); do
    mkdir -p "$base/$name"
    truncate -s 4M "$base/$name/disk0.img"
  done
}

stop() {
  rm -rf "$base"
}

status() {
  for name in $(names); do
    if [ -e "$base/$name/disk0.img" ]; then
      echo "$base/$name/disk0.img"
    else
      echo "$base/$name/disk0.img: missing"
    fi
  done
}

case "${1:-}" in
  start)  start; status ;;
  stop)   stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
