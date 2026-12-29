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

"""Parser of the output of ``rtbench`` (``apps/rtbench``).

Does not import NTFC: ``tools/ci/unit-tests.sh`` tests it on the host.
"""

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple


@dataclass(frozen=True)
class RtbenchRun:
    """One ``rtbench`` run: its verdict and its JSON summary."""

    run_id: str
    mode: str
    status: str
    summary: Dict[str, Any]


def _frame(lines: List[str], run_id: str) -> Tuple[List[str], str]:
    """Return the lines between BEGIN and END, and the verdict.

    :param lines: console output
    :param run_id: id of the run
    :return: lines of the frame, ``PASS`` or ``FAIL``
    """
    begin = [
        i for i, x in enumerate(lines) if x.endswith(f"RTBENCH_BEGIN {run_id}")
    ]
    if len(begin) != 1:
        raise ValueError(f"expected one RTBENCH_BEGIN {run_id}")
    mark = f"RTBENCH_END {run_id} "
    end = [i for i, x in enumerate(lines) if i > begin[0] and mark in x]
    if len(end) != 1:
        raise ValueError(f"expected one RTBENCH_END {run_id}")
    status = lines[end[0]].split(mark, 1)[1].strip()
    if status not in ("PASS", "FAIL"):
        raise ValueError(f"invalid rtbench status {status!r}")
    return lines[begin[0] + 1 : end[0]], status


def _summary(lines: List[str], run_id: str) -> Dict[str, Any]:
    """Return the only JSON object of a frame.

    A shell prompt before the object is accepted, all other text is not.

    :param lines: lines of the frame
    :param run_id: id of the run
    :return: the JSON object
    """
    found: List[Dict[str, Any]] = []
    for line in lines:
        if not line.strip() or f"RTBENCH_READY {run_id}" in line:
            continue
        brace = line.find("{")
        try:
            if brace < 0:
                raise ValueError("no JSON object")
            found.append(json.loads(line[brace:]))
        except ValueError as exc:
            raise ValueError(f"not a JSON object: {line!r}") from exc
    if len(found) != 1:
        raise ValueError(f"expected one JSON object, found {len(found)}")
    return found[0]


def parse_rtbench(output: str, run_id: str, mode: str) -> RtbenchRun:
    """Parse and check the output of one ``rtbench`` run.

    :param output: console output
    :param run_id: id of the run
    :param mode: ``rtbench`` mode
    :return: the run
    :raises ValueError: the output is not one complete run
    """
    lines = [x.rstrip("\r") for x in output.splitlines()]
    body, status = _frame(lines, run_id)
    summary = _summary(body, run_id)
    want = {"schema": "rtbench.v2", "run_id": run_id, "mode": mode}
    for key, value in want.items():
        if summary.get(key) != value:
            raise ValueError(f"{key} is {summary.get(key)!r}, not {value!r}")
    return RtbenchRun(run_id, mode, status, summary)
