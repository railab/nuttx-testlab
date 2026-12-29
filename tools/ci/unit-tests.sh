#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Host unit tests of the rtbench metrics, of the parser of its output and
# of the report.
#
# Usage: tools/ci/unit-tests.sh
#
# Needs gcc and pytest.

set -eu

cd "$(dirname "$0")/../.."

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

gcc -Wall -Wno-unused-function -DRTBENCH_NO_MAIN -pthread \
  -o "$tmp/rtbench_test" apps/rtbench/test/rtbench_test.c
"$tmp/rtbench_test"

python3 -m pytest -q -c /dev/null -p no:cacheprovider \
  tools/ci/test_rtbench_parser.py tools/ci/test_rtbench_report.py
