#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Copy a NuttX image to the TFTP root and make GRUB boot it.
#
# Usage: tools/hw/pxe/stage.sh <nuttx-elf>
#
# Environment:
#   PXE_TFTP  TFTP root, writable (default: /srv/tftp)

set -eu

if [ $# -ne 1 ]; then
  sed -n '4,9p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi

image="$1"
tftp="${PXE_TFTP:-/srv/tftp}"

[ -f "$image" ] || { echo "pxe: no image $image" >&2; exit 1; }

mkdir -p "$tftp/boot/grub"

# GRUB network images, only if missing: a board may be loading them now

for target in x86_64-efi/core.efi i386-pc/core.0; do
  [ -f "$tftp/boot/grub/$target" ] \
    || grub-mknetdir --net-directory="$tftp" --subdir=boot/grub \
         -d "/usr/lib/grub/${target%/*}"
done

# The hash in the name keeps the image of a running transfer unchanged

name="nuttx-$(sha256sum "$image" | cut -c1-16).elf"
install -m 0644 "$image" "$tftp/boot/.$name.new"
mv -f "$tftp/boot/.$name.new" "$tftp/boot/$name"

cat > "$tftp/boot/grub/.grub.cfg.new" <<EOF
set timeout=0
set default=0
menuentry "NuttX" {
  insmod all_video
  multiboot2 /boot/$name
  boot
}
EOF
mv -f "$tftp/boot/grub/.grub.cfg.new" "$tftp/boot/grub/grub.cfg"

echo "pxe: staged $name"
