#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/virtio-blk-rng.sh -- disk images and entropy files
# (virtio-blk-rng scenario).
#
# Usage: testenv/virtio-blk-rng.sh {start|stop|status}
#
# For each ntfc/configs/<target>/virtio-blk-rng:
# build/virtio-blk-rng/<target>-virtio-blk-rng/ with four sparse raw
# images for virtio-blk and two files of random bytes, the entropy
# sources of the two virtio-rng devices.  The first bytes of an image are
# its label, "TLBLK:<name>".  QEMU refuses to start if a file is missing.

set -eu

root="$(cd "$(dirname "$0")/.." && pwd -P)"
base="$root/build/virtio-blk-rng"

# name:size of the images

images="data:8M ro:4M err:16M blk4k:6M"
entropy="rng0.bin rng1.bin"

names() {
  for conf in "$root"/ntfc/configs/*/virtio-blk-rng; do
    [ -d "$conf" ] || continue
    target="${conf%/*}"
    echo "${target##*/}-virtio-blk-rng"
  done
}

start() {
  for name in $(names); do
    mkdir -p "$base/$name"
    for image in $images; do
      file="$base/$name/${image%:*}.img"
      rm -f "$file"
      truncate -s "${image#*:}" "$file"
      printf 'TLBLK:%s' "${image%:*}" |
        dd of="$file" conv=notrunc status=none
    done
    for file in $entropy; do
      head -c 4194304 /dev/urandom > "$base/$name/$file"
    done
  done
}

stop() {
  rm -rf "$base"
}

status() {
  for name in $(names); do
    for image in $images; do
      file="$base/$name/${image%:*}.img"
      if [ -e "$file" ]; then
        echo "$file"
      else
        echo "$file: missing"
      fi
    done
    for file in $entropy; do
      if [ -e "$base/$name/$file" ]; then
        echo "$base/$name/$file"
      else
        echo "$base/$name/$file: missing"
      fi
    done
  done
}

case "${1:-}" in
  start)  start; status ;;
  stop)   stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
