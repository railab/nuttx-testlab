#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Copy an image to the TFTP root and make GRUB boot it.
#
# Usage: tools/hw/pxe/stage.sh <image>
#
# <image> is a NuttX ELF file or a Linux bzImage. Images that were staged
# more than a day ago are removed.
#
# Environment:
#   PXE_TFTP  TFTP root, writable (default: /srv/tftp)

set -eu

if [ $# -ne 1 ]; then
  sed -n '4,12p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
fi

image="$1"
tftp="${PXE_TFTP:-/srv/tftp}"

[ -f "$image" ] || { echo "pxe: no image $image" >&2; exit 1; }

# Linux boot protocol: "HdrS" at offset 0x202

if [ "$(dd if="$image" bs=1 skip=514 count=4 2>/dev/null \
        | tr -d '\000')" = HdrS ]; then
  os=linux
  boot="linux"
else
  os=nuttx
  boot="multiboot2"
fi

mkdir -p "$tftp/boot/grub"

# GRUB network images, only if missing: a board may be loading them now

for target in x86_64-efi/core.efi i386-pc/core.0; do
  [ -f "$tftp/boot/grub/$target" ] \
    || grub-mknetdir --net-directory="$tftp" --subdir=boot/grub \
         -d "/usr/lib/grub/${target%/*}"
done

# The hash in the name keeps the image of a running transfer unchanged

name="$os-$(sha256sum "$image" | cut -c1-16)"
install -m 0644 "$image" "$tftp/boot/.$name.new"
mv -f "$tftp/boot/.$name.new" "$tftp/boot/$name"

cat > "$tftp/boot/grub/.grub.cfg.new" <<EOF
set timeout=0
set default=0
menuentry "$name" {
  insmod all_video
  $boot /boot/$name
  boot
}
EOF
mv -f "$tftp/boot/grub/.grub.cfg.new" "$tftp/boot/grub/grub.cfg"

find "$tftp/boot" -maxdepth 1 -type f -mmin +1440 \
  \( -name 'nuttx-????????????????' -o -name 'linux-????????????????' \) \
  -exec rm -f {} +

echo "pxe: staged $name"
