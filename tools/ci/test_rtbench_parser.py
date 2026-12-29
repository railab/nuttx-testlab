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

"""Host unit tests of ``ntfc/tests/_rtbench.py``."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ntfc/tests"))

from _rtbench import parse_rtbench  # noqa: E402

JSON = '{"schema":"rtbench.v2","mode":"load","run_id":"r1","misses":0}\n'
READY = "RTBENCH_READY r1 load\n"
END = "RTBENCH_END r1 PASS\n"
FRAME = "nsh> RTBENCH_BEGIN r1\n" + READY + JSON + END


@pytest.mark.parametrize("prompt", ["", "nsh> ", "linux# "])
def test_frame(prompt: str) -> None:
    """A complete run, with and without a prompt before the summary."""
    run = parse_rtbench(FRAME.replace("{", prompt + "{"), "r1", "load")
    assert run.status == "PASS"
    assert run.summary["misses"] == 0


@pytest.mark.parametrize(
    "bad, match",
    [
        (FRAME.replace(JSON, JSON + JSON), "found 2"),
        (FRAME.replace(JSON, ""), "found 0"),
        (FRAME.replace(READY, "text\n"), "not a JSON object"),
        (FRAME.replace("rtbench.v2", "rtbench.v1"), "schema"),
        (FRAME.replace('"load"', '"udp"'), "mode"),
        (FRAME.replace('"r1"', '"r2"'), "run_id"),
        (FRAME.replace(END, ""), "RTBENCH_END"),
        (FRAME.replace("PASS", "PASSED"), "status"),
        (FRAME + FRAME, "RTBENCH_BEGIN"),
    ],
)
def test_bad_frame(bad: str, match: str) -> None:
    """Output that is not one complete run is refused."""
    with pytest.raises(ValueError, match=match):
        parse_rtbench(bad, "r1", "load")
