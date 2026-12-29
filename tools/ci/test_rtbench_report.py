############################################################################
#
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License"); you
# may not use this file except in compliance with the License.  You
# may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
# License for the specific language governing permissions and limitations
# under the License.
#
############################################################################

"""Host unit tests of ``tools/hw/rtbench_report.py``."""

import json
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hw"))

from rtbench_report import load, table  # noqa: E402

PREFIX = {
    "schema": "rtbench.v2",
    "mode": "periodic",
    "cpu": 2,
    "prio": 90,
    "interval_ns": 1000000,
    "deadline_ns": 1000000,
    "warmup": 100,
    "count": 1000,
    "scenario": "idle",
    "product": "nuc-hw-rtbench",
    "image": "abc",
    "system": "NuttX",
}

DONE = dict(
    PREFIX,
    run_id="p1",
    lat_max_ns=9000,
    lat_sum_ns=2000000,
    misses=0,
    skips=0,
    status="PASS",
)

#: Output of a run that ended with an error before it measured
ERROR = dict(PREFIX, run_id="p2", error="sched_fifo", errno=1, status="FAIL")


def _write(root: Path, run: Dict[str, Any]) -> None:
    """Write a run as the test of the session saves it.

    :param root: NTFC result directory
    :param run: saved summary
    """
    path = root / "session" / "rtbench"
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{run['run_id']}.json").write_text(json.dumps(run))


def test_error_run(tmp_path: Path) -> None:
    """A run that ended with an error has no cycles, but failed."""
    _write(tmp_path, DONE)
    _write(tmp_path, ERROR)
    row = table(load(tmp_path))[1].split()
    assert row[3:] == ["2", "2.00", "9.00", "9.00", "0", "1"]


def test_only_error_runs(tmp_path: Path) -> None:
    """A group without a measured run has no latencies."""
    _write(tmp_path, ERROR)
    row = table(load(tmp_path))[1].split()
    assert row[3:] == ["1", "-", "-", "-", "0", "1"]
