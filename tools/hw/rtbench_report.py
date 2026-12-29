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

"""Print the rtbench results of all sessions as one table.

Usage: python tools/hw/rtbench_report.py [result directory]
"""

import json
import sys
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Tuple

#: Runs of every scenario, session and image
Runs = Dict[Tuple[str, str, str], List[Dict[str, Any]]]


def load(root: Path) -> Runs:
    """Return the latency runs, grouped by scenario, session and image.

    :param root: NTFC result directory
    :return: runs
    """
    runs: Runs = {}
    for path in sorted(root.glob("*/rtbench/*.json")):
        run = json.loads(path.read_text())
        if run.get("mode") == "periodic":
            key = (run["scenario"], run["product"], run.get("image", "?"))
            runs.setdefault(key, []).append(run)
    return runs


def _latency(done: List[Dict[str, Any]]) -> Tuple[str, str, str]:
    """Return the average, median maximum and largest maximum.

    :param done: runs that measured
    :return: latencies in us, ``-`` without a run
    """
    if not done:
        return "-", "-", "-"
    cycles = sum(r["count"] for r in done)
    maxima = [r["lat_max_ns"] / 1000 for r in done]
    avg = sum(r["lat_sum_ns"] for r in done) / cycles / 1000
    return f"{avg:.2f}", f"{median(maxima):.2f}", f"{max(maxima):.2f}"


def table(runs: Runs) -> List[str]:
    """Return the lines of the table and of the list of images.

    :param runs: result of :func:`load`
    :return: lines, latencies in us
    """
    form = "{:<20} {:<26} {:<12} {:>4} {:>7} {:>7} {:>7} {:>6} {:>6}"
    head = ("scenario", "session", "image", "runs", "avg", "max", "worst")
    lines = [form.format(*head, "misses", "failed")]
    systems: Dict[str, str] = {}
    for (scenario, product, image), group in sorted(runs.items()):
        systems[image] = group[0].get("system", "?")

        # A run that ended with an error has no measurements

        done = [r for r in group if "error" not in r]
        lines.append(
            form.format(
                scenario,
                product,
                image,
                len(group),
                *_latency(done),
                sum(r["misses"] + r["skips"] for r in done),
                sum(r["status"] != "PASS" for r in group),
            )
        )
    lines.append("")
    lines += [f"{image:<12} {name}" for image, name in sorted(systems.items())]
    return lines


if __name__ == "__main__":
    where = Path(sys.argv[1] if len(sys.argv) > 1 else "result")
    print("\n".join(table(load(where))))
