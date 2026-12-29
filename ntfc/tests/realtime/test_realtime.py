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

"""Real-time latency with ``rtbench`` (``apps/rtbench``).

How it is measured and what may be concluded: Documentation/realtime.rst.
The CPUs and priorities are in the ``rtbench`` block of the session config.
"""

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
from _hw_net import board_ip, host_ip
from _rtbench import RtbenchRun, parse_rtbench

from ntfc.device.common import CmdStatus

pytestmark = pytest.mark.cmd_check("rtbench_main")

#: Measured and warm-up cycles, period and deadline (us) of a latency run
CYCLES = 60000
WARMUP = 1000
PERIOD_US = 1000

#: Clock reads and length (s) of the clock test
CLOCK_READS = 1000
CLOCK_SECS = 10

#: UDP cycles, port, payload (bytes) and reply timeout (ms)
UDP_CYCLES = 10000
UDP_PORT = 8888
UDP_LEN = 64
UDP_TIMEOUT_MS = 50

#: Output that ends a run early
CRASH = ["Assertion failed", "Kernel panic - not syncing"]


def _settings() -> Dict[str, Any]:
    """Return the ``rtbench`` block of the session config."""
    return dict(pytest.task["rtbench"])


def _run_id(name: str) -> str:
    """Return a new run id.

    :param name: start of the id
    :return: id, at most 32 characters
    """
    return f"{name}-{time.monotonic_ns():x}"


def _save(run: RtbenchRun, scenario: str) -> None:
    """Write the summary of a run to ``rtbench/`` in the result directory.

    A run that ended with an error has no measurements: it fails here.

    :param run: finished run
    :param scenario: name of the scenario
    """
    path = Path(pytest.result_dir) / "rtbench"
    path.mkdir(parents=True, exist_ok=True)
    record = {"product": pytest.task["name"], "scenario": scenario}
    record.update(run.summary, status=run.status)
    text = json.dumps(record, sort_keys=True, indent=2)
    (path / f"{run.run_id}.json").write_text(text + "\n")
    assert "error" not in run.summary, run.summary


def _rt_args() -> str:
    """Return the CPU and priority options of the measured thread."""
    conf = _settings()
    return f"-c {int(conf['cpu'])} -p {int(conf['priority'])}"


def _rtbench(mode: str, args: str, secs: float, scenario: str) -> RtbenchRun:
    """Run ``rtbench`` on the board to its end.

    :param mode: ``rtbench`` mode
    :param args: more options
    :param secs: planned run time in seconds
    :param scenario: name of the scenario
    :return: finished run
    """
    run_id = _run_id(mode)
    ret = pytest.product.core(0).sendCommandReadUntilPattern(
        f"rtbench {mode} -r {run_id} {args}",
        pattern=rf"RTBENCH_END {run_id} (PASS|FAIL)",
        timeout=int(secs) + 30,
        fail_pattern=CRASH,
    )
    assert ret.status == CmdStatus.SUCCESS, ret.output
    run = parse_rtbench(ret.output, run_id, mode)
    _save(run, scenario)
    return run


def _periodic(scenario: str) -> None:
    """Measure the wake-up latency; no deadline may be missed.

    :param scenario: name of the scenario
    """
    args = f"{_rt_args()} -n {CYCLES} -w {WARMUP} -i {PERIOD_US}"
    secs = (CYCLES + WARMUP) * PERIOD_US / 1e6
    run = _rtbench("periodic", f"{args} -d {PERIOD_US}", secs, scenario)
    got = run.summary
    print(
        f"{scenario}: avg {got['lat_sum_ns'] / CYCLES / 1000:.2f} us "
        f"max {got['lat_max_ns'] / 1000:.2f} us misses {got['misses']}"
    )
    assert run.status == "PASS", got
    assert got["count"] == CYCLES, got
    assert got["misses"] == 0 and got["skips"] == 0, got


def _periodic_loaded(cpu: int, scenario: str) -> None:
    """Measure the wake-up latency with a load of lower priority.

    :param cpu: CPU of the load
    :param scenario: name of the scenario
    """
    core = pytest.product.core(0)
    run_id = _run_id("load")
    secs = (CYCLES + WARMUP) * PERIOD_US // 1000000 + 10
    prio = int(_settings()["load_priority"])
    end = rf"RTBENCH_END {run_id} (PASS|FAIL)"
    start = core.sendCommandReadUntilPattern(
        f"rtbench load -r {run_id} -T {secs} -c {cpu} -p {prio} &",
        pattern=rf"RTBENCH_READY {run_id} load[\r\n]+",
        timeout=15,
        fail_pattern=[end, *CRASH],
    )
    assert start.status == CmdStatus.SUCCESS, start.output
    try:
        _periodic(scenario)
    finally:
        rest = core.readUntilPattern(end, timeout=secs + 15)

    # The load must have run during the whole measurement

    load = parse_rtbench(start.output + rest.output, run_id, "load")
    _save(load, scenario)
    assert load.status == "PASS", load.summary


def test_rtbench_clock() -> None:
    """CLOCK_MONOTONIC does not go back and has the expected frequency."""
    args = f"-n {CLOCK_READS} -T {CLOCK_SECS}"
    run = _rtbench("clock", args, CLOCK_SECS, "clock")
    assert run.status == "PASS", run.summary
    assert run.summary["backwards"] == 0, run.summary
    assert run.summary["errors"] == 0, run.summary
    freq = _settings().get("timer_hz")
    if freq is not None:
        assert run.summary["freq_hz"] == int(freq), run.summary


def test_rtbench_periodic_idle() -> None:
    """1 kHz SCHED_FIFO thread on an idle system: no missed deadline."""
    _periodic("idle")


def test_rtbench_periodic_same_core() -> None:
    """The same with a lower priority load on the CPU of the thread."""
    _periodic_loaded(int(_settings()["cpu"]), "same-core")


def test_rtbench_periodic_other_core() -> None:
    """The same with the load on another CPU: shared cache and memory."""
    _periodic_loaded(int(_settings()["load_cpu"]), "other-core")


@pytest.fixture(scope="module")
def echo_bin(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Build ``rtbench`` for the host, the UDP peer of the board."""
    src = Path(__file__).resolve().parents[3] / "apps/rtbench/rtbench.c"
    out = tmp_path_factory.mktemp("rtbench") / "rtbench"
    cmd = ["gcc", "-O2", "-pthread", "-o", str(out), str(src)]
    subprocess.run(cmd, check=True)
    return str(out)


@pytest.fixture
def echo_peer(echo_bin: str) -> Iterator[str]:
    """Run the UDP echo peer and return the host address."""
    addr = host_ip(board_ip())
    run_id = _run_id("echo")
    args = f"-r {run_id} -n {UDP_CYCLES + WARMUP} -P {UDP_PORT} -t 15000"
    peer = subprocess.Popen(
        [echo_bin, "echo", *args.split()], stdout=subprocess.PIPE, text=True
    )
    assert peer.stdout is not None
    try:
        for line in peer.stdout:
            if line.startswith(f"RTBENCH_READY {run_id}"):
                break
            assert not line.startswith("RTBENCH_END"), "echo peer failed"
        yield addr
    finally:
        peer.kill()
        peer.wait()
        peer.stdout.close()


def test_rtbench_udp(echo_peer: str) -> None:
    """Every UDP request of a 1 kHz thread gets its reply.

    The latency includes the host, which is not real-time: it is printed
    and saved, but does not decide the verdict.

    :param echo_peer: address of the UDP peer
    """
    ping = pytest.product.core(0).sendCommandReadUntilPattern(
        f"ping -c 3 {echo_peer}", pattern=r"\d+% packet loss", timeout=15
    )
    assert re.search(r"\b0% packet loss", ping.output), ping.output
    args = (
        f"{_rt_args()} -n {UDP_CYCLES} -w {WARMUP} -i {PERIOD_US} "
        f"-d {PERIOD_US} -t {UDP_TIMEOUT_MS} -b {UDP_LEN} "
        f"-P {UDP_PORT} -H {echo_peer}"
    )
    secs = 3 * (UDP_CYCLES + WARMUP) * PERIOD_US / 1e6
    run = _rtbench("udp", args, secs, "udp")
    got = run.summary
    print(
        f"udp: wake-up max {got['wake_max_ns'] / 1000:.2f} us, with the host "
        f"min {got['rt_min_ns'] / 1000:.0f} max {got['rt_max_ns'] / 1000:.0f} "
        f"us, {got['misses']} late"
    )
    assert run.status == "PASS", got
    assert got["received"] == UDP_CYCLES, got
