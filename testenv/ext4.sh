#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/ext4.sh -- disk image and console log (ext4 scenario).
#
# Usage: testenv/ext4.sh {start|stop|status}
#
# For each ntfc/configs/<target>/ext4 that gives QEMU a disk:
# build/ext4/<target>-ext4/ with disk0.img, a 64 MiB raw image for
# virtio-blk; QEMU also writes its console log there.  QEMU refuses to
# start if the image is missing.  The tests make the file system with
# mke2fs.

set -eu

root="$(cd "$(dirname "$0")/.." && pwd -P)"
base="$root/build/ext4"

names() {
  for conf in "$root"/ntfc/configs/*/ext4; do
    [ -d "$conf" ] || continue
    grep -q disk0.img "$conf/config.yaml" || continue
    target="${conf%/*}"
    echo "${target##*/}-ext4"
  done
}

start() {
  for name in $(names); do
    mkdir -p "$base/$name"
    truncate -s 64M "$base/$name/disk0.img"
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
