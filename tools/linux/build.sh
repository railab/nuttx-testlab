#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Build the Linux image that rtbench is compared with.
#
# Usage: tools/linux/build.sh plain|rt
#
# plain has CONFIG_PREEMPT_NONE, rt has the PREEMPT_RT patch. Output in
# build/linux/<variant>/: bzImage (with the root file system and the command
# line), linux.config, bin/rtbench.
# The kernel and Buildroot are pinned here and in tools/linux/buildroot/.
#
# Environment:
#   LINUX_JOBS  parallel jobs (default: number of CPUs)

set -eu

case "${1:-}" in
  plain|rt) ;;
  *)
    sed -n '4,14p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
variant="$1"

br=buildroot-2026.05.1
br_url="https://buildroot.org/downloads/$br.tar.xz"
br_sha=ae7f706f087b9ae9083a10a587368dfbf53103c28bf81c2d690198dc4090cb58
rt_url=https://cdn.kernel.org/pub/linux/kernel/projects/rt/6.12
rt_url="$rt_url/patch-6.12.100-rt20.patch.xz"

die() {
  echo "linux: $*" >&2
  exit 1
}

root="$(cd "$(dirname "$0")/../.." && pwd -P)"
ext="$root/tools/linux/buildroot"
base="$root/build/linux"
out="$base/$variant"
mkdir -p "$base/dl" "$out/bin" "$out/overlay/usr/bin"

for tool in bc cc cpio curl make rsync sha256sum unzip xz; do
  command -v "$tool" >/dev/null || die "$tool not found"
done

# Buildroot

if [ ! -d "$base/$br" ]; then
  tar="$base/dl/$br.tar.xz"
  [ -f "$tar" ] || curl -fL --retry 3 -o "$tar" "$br_url"
  echo "$br_sha  $tar" | sha256sum -c - >/dev/null || die "bad hash of $tar"
  mkdir -p "$base/unpack"
  tar -xf "$tar" -C "$base/unpack"
  mv "$base/unpack/$br" "$base/$br"
fi

# The same rtbench source as on NuttX

cc -O2 -Wall -Wextra -Werror -pthread -static -o "$out/bin/rtbench" \
  "$root/apps/rtbench/rtbench.c"
cp "$out/bin/rtbench" "$out/overlay/usr/bin/rtbench"

# Common defconfig and the options of the variant

fragments="$ext/linux.config $ext/linux-$variant.config"
{
  cat "$ext/configs/testlab_x86_64_defconfig"
  echo "BR2_ROOTFS_OVERLAY=\"$ext/overlay $out/overlay\""
  echo "BR2_LINUX_KERNEL_CONFIG_FRAGMENT_FILES=\"$fragments\""
  [ "$variant" = plain ] || echo "BR2_LINUX_KERNEL_PATCH=\"$rt_url\""
} > "$out/defconfig"

br_make() {
  make -C "$base/$br" O="$out/output" BR2_EXTERNAL="$ext" \
    BR2_DL_DIR="$base/dl" "$@"
}

br_make BR2_DEFCONFIG="$out/defconfig" defconfig
br_make -j"${LINUX_JOBS:-$(nproc)}"

# An option that the kernel config dropped is not an error in Buildroot

config="$out/output/build/linux-6.12.100/.config"
cat "$ext/linux.config" "$ext/linux-$variant.config" > "$out/fragments"
while IFS= read -r line; do
  sym="${line#\# }"
  sym="${sym% is not set}"
  case "$line" in
    CONFIG_*) grep -qxF -- "$line" "$config" || die "missing: $line" ;;
    *) if grep -q "^$sym=" "$config"; then die "still set: $sym"; fi ;;
  esac
done < "$out/fragments"

cp "$config" "$out/linux.config"

# Last: run.sh takes it as a finished build

cp "$out/output/images/bzImage" "$out/bzImage"
echo "linux: built $out/bzImage"
