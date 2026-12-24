#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# testenv/partition.sh -- disk images (partition scenario).
#
# Usage: testenv/partition.sh {start|stop|status}
#
# For each ntfc/configs/<target>/partition that gives QEMU disks:
# build/partition/<target>-partition/ with two sparse raw images of
# 8 MiB for virtio-blk.  The tests write the partition tables.  QEMU
# refuses to start if a file is missing.

set -eu

root="$(cd "$(dirname "$0")/.." && pwd -P)"
base="$root/build/partition"
images="disk.img blk4k.img"

names() {
  for conf in "$root"/ntfc/configs/*/partition; do
    grep -q 'build/partition/.*\.img' "$conf/config.yaml" || continue
    target="${conf%/*}"
    echo "${target##*/}-partition"
  done
}

start() {
  for name in $(names); do
    mkdir -p "$base/$name"
    for image in $images; do
      truncate -s 0 "$base/$name/$image"
      truncate -s 8M "$base/$name/$image"
    done
  done
}

stop() {
  rm -rf "${base:?}"
}

status() {
  for name in $(names); do
    for image in $images; do
      if [ -e "$base/$name/$image" ]; then
        echo "$base/$name/$image"
      else
        echo "$base/$name/$image: missing"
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
