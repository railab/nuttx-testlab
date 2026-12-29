#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# repo_init.sh -- fetch NuttX and NTFC sources into external/ and link
# testlab apps.
#
# Usage: ./repo_init.sh [-f|--force] [--ntfc-testing] [-h|--help]
#
# --ntfc-testing adds the upstream NTFC tests to an external/ that exists;
# only the hardware sessions that run them need it.
#
# Sources come from sources.env; each value can be overridden with an
# environment variable (NUTTX_REPO, NUTTX_REF, APPS_REPO, APPS_REF,
# NTFC_REPO, NTFC_REF, NTFC_TESTING_REPO, NTFC_TESTING_REF).

set -eu

FORCE=0
NTFC_TESTING=0

usage() {
  sed -n '4,14p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    -f|--force) FORCE=1; shift ;;
    --ntfc-testing) NTFC_TESTING=1; shift ;;
    -h|--help)  usage 0 ;;
    *) echo "repo_init.sh: unknown option $1" >&2; usage 2 ;;
  esac
done

if [ ! -f sources.env ] || [ ! -f repo_init.sh ]; then
  echo "repo_init.sh: run from the nuttx-testlab root" >&2
  exit 1
fi

# shellcheck disable=SC1091
. ./sources.env

# fetch REPO REF DIR -- shallow fetch that works for branch, tag or SHA

fetch() {
  git init -q "$3"
  git -C "$3" remote add origin "$1"
  git -C "$3" fetch -q --depth 1 origin "$2"
  git -C "$3" checkout -q FETCH_HEAD
}

if [ "$NTFC_TESTING" -eq 1 ]; then
  if [ ! -f external/sources.txt ]; then
    echo "repo_init.sh: no external/, run without --ntfc-testing first" >&2
    exit 1
  fi

  # Remains of a fetch that failed are not in sources.txt

  if grep -q '^ntfc-testing ' external/sources.txt; then
    echo "repo_init.sh: external/nuttx-ntfc-testing exists, use --force" >&2
    exit 1
  fi
  rm -rf external/nuttx-ntfc-testing
  fetch "$NTFC_TESTING_REPO" "$NTFC_TESTING_REF" external/nuttx-ntfc-testing
  echo "ntfc-testing $NTFC_TESTING_REPO $NTFC_TESTING_REF" \
    "$(git -C external/nuttx-ntfc-testing rev-parse HEAD)" \
    >> external/sources.txt
  exit 0
fi

if [ -d external ]; then
  if [ "$FORCE" -eq 1 ]; then
    rm -rf external
  else
    echo "repo_init.sh: external/ exists, use --force" >&2
    exit 1
  fi
fi

mkdir -p external

fetch "$NUTTX_REPO" "$NUTTX_REF" external/nuttx
fetch "$APPS_REPO" "$APPS_REF" external/apps
fetch "$NTFC_REPO" "$NTFC_REF" external/nuttx-ntfc

ln -s "$(pwd -P)/apps" external/apps/external

{
  echo "nuttx $NUTTX_REPO $NUTTX_REF $(git -C external/nuttx rev-parse HEAD)"
  echo "apps $APPS_REPO $APPS_REF $(git -C external/apps rev-parse HEAD)"
  echo "ntfc $NTFC_REPO $NTFC_REF $(git -C external/nuttx-ntfc rev-parse HEAD)"
} > external/sources.txt

cat external/sources.txt
