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

import hashlib
import json
import re
import subprocess
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest
from _hw_net import board_ip, host_ip, nsh
from _rtbench import RtbenchRun, parse_rtbench

from ntfc.device.common import CmdStatus

pytestmark = pytest.mark.cmd_check("rtbench_main")

#: Measured and warm-up cycles, period and deadline (us) of a latency run
CYCLES = 60000
WARMUP = 1000
PERIOD_US = 1000

#: Clock reads, length (s) of the clock test and largest difference (ppm) to
#: the clock of the host
CLOCK_READS = 1000
CLOCK_SECS = 20
CLOCK_PPM = 2000

#: UDP cycles, port, payload (bytes) and reply timeout (ms)
UDP_CYCLES = 10000
UDP_PORT = 8888
UDP_LEN = 64
UDP_TIMEOUT_MS = 50

#: Largest difference of the averages of rtbench and cyclictest, as a part
#: of the smaller one. Runs of one tool differ by up to 0.2 with the load
CYCLICTEST_TOL = 0.25

#: Output that ends a run early
CRASH = ["Assertion failed", "Kernel panic - not syncing"]

#: Hash of the tested image and its uname, see tested_system()
_SYSTEM: Dict[str, str] = {}


def _settings() -> Dict[str, Any]:
    """Return the ``rtbench`` block of the session config."""
    return dict(pytest.task["rtbench"])


def _run_id(name: str) -> str:
    """Return a new run id.

    :param name: start of the id
    :return: id, at most 32 characters
    """
    return f"{name}-{time.monotonic_ns():x}"


@pytest.fixture(scope="module", autouse=True)
def tested_system() -> Iterator[None]:
    """Identify the tested image, for the saved results."""
    elf = Path(str(pytest.product.core(0).conf.elf_path))
    found = re.search(r"^(NuttX|Linux) .*", nsh("uname -srv"), re.MULTILINE)
    assert found, "no answer to uname"
    _SYSTEM["image"] = hashlib.sha256(elf.read_bytes()).hexdigest()[:12]
    _SYSTEM["system"] = found.group(0).strip()
    yield
    _SYSTEM.clear()


def _save(run: RtbenchRun, scenario: str) -> None:
    """Write the summary of a run to ``rtbench/`` in the result directory.

    A run that ended with an error has no measurements: it fails here.

    :param run: finished run
    :param scenario: name of the scenario
    """
    path = Path(pytest.result_dir) / "rtbench"
    path.mkdir(parents=True, exist_ok=True)
    record = {"product": pytest.task["name"], "scenario": scenario}
    record.update(_SYSTEM)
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


def _periodic(scenario: str) -> Dict[str, Any]:
    """Measure the wake-up latency; no deadline may be missed.

    :param scenario: name of the scenario
    :return: summary of the run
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
    return got


@contextmanager
def _load(cpu: int, scenario: str) -> Iterator[List[str]]:
    """Run a load of lower priority; it must outlast the body.

    A body that can read the end of the load itself adds its output,
    without its own lines, to the yielded list.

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
    output = [start.output]
    try:
        yield output
    finally:
        if not re.search(end, "".join(output)):
            rest = core.readUntilPattern(end, timeout=secs + 15)
            output.append(rest.output)

    # The end of a load that ends too early is only in the output of the body

    load = parse_rtbench("".join(output), run_id, "load")
    _save(load, scenario)
    assert load.status == "PASS", load.summary


@pytest.fixture
def linux() -> str:
    """Return the Linux variant (plain or rt), skip on NuttX."""
    variant = _settings().get("linux")
    if variant is None:
        pytest.skip("Linux only")
    return str(variant)


def test_linux_rt_setup(linux: str) -> None:
    """The kernel runs with the real-time settings of the comparison.

    :param linux: Linux variant
    """
    cpu = str(_settings()["cpu"])
    devs = "/sys/devices/system/cpu"
    expected = {
        "cat /proc/sys/kernel/sched_rt_runtime_us": "-1",
        "cat /proc/sys/kernel/timer_migration": "0",
        "grep -c idle=poll /proc/cmdline": "1",
        f"cat {devs}/nohz_full": cpu,
        f"cat {devs}/isolated": cpu,
        f"cat {devs}/cpu*/cpufreq/scaling_governor | sort -u": "performance",
        "uname -v | grep -c PREEMPT_RT": "1" if linux == "rt" else "0",
    }
    for cmd, value in expected.items():
        out = nsh(f'echo "is=$({cmd})="')
        found = re.search(r"is=([^$=]*)=", out)  # not the echoed command
        assert found and found.group(1) == value, f"{cmd}: {out}"


def _cyclictest(output: List[str]) -> Dict[str, float]:
    """Run ``cyclictest`` like the ``periodic`` mode of ``rtbench``.

    Its thread gives up the real-time priority when it is done: with a load
    on its CPU, the result can come after the end of the load.

    :param output: list that gets the output of the load
    :return: average and largest latency in us
    """
    conf = _settings()
    out = nsh(
        f"cyclictest -q -m -N -t1 -a{int(conf['cpu'])} "
        f"-p{int(conf['priority'])} -i{PERIOD_US} -l{CYCLES}",
        pattern=r"Max:\s*\d+\s*[\r\n]",
        timeout=CYCLES * PERIOD_US // 1000000 + 30,
    )
    own = r"^.*(?:cyclictest -|WARN: |T: 0 ).*\n"
    output.append(re.sub(own, "", out, flags=re.MULTILINE))
    found = re.search(r"Avg:\s*(\d+)\s+Max:\s*(\d+)", out)
    assert found, out
    return {
        "avg": int(found.group(1)) / 1000,
        "max": int(found.group(2)) / 1000,
    }


@pytest.mark.parametrize("loaded", [False, True], ids=["idle", "same-core"])
def test_linux_cyclictest(linux: str, loaded: bool) -> None:
    """``cyclictest`` measures the same average latency as ``rtbench``.

    The maxima do not decide the verdict: they are single cycles, and
    ``cyclictest`` has no warm-up.

    :param linux: Linux variant
    :param loaded: with the load on the CPU of the thread
    """
    cpu = int(_settings()["cpu"])
    name = "cyclictest-same-core" if loaded else "cyclictest-idle"
    with _load(cpu, name) if loaded else nullcontext():
        got = _periodic(name)
    with _load(cpu, name) if loaded else nullcontext([]) as output:
        ref = _cyclictest(output)
    avg = got["lat_sum_ns"] / CYCLES / 1000
    top = got["lat_max_ns"] / 1000
    print(
        f"{name}: avg rtbench {avg:.2f} cyclictest {ref['avg']:.2f} us, "
        f"max rtbench {top:.2f} cyclictest {ref['max']:.2f} us"
    )
    assert abs(avg - ref["avg"]) <= CYCLICTEST_TOL * min(avg, ref["avg"])


def test_rtbench_clock() -> None:
    """CLOCK_MONOTONIC does not go back and is as fast as the host clock."""
    core = pytest.product.core(0)
    run_id = _run_id("clock")
    out = nsh(
        f"rtbench clock -r {run_id} -n {CLOCK_READS} -T {CLOCK_SECS}",
        pattern=rf"RTBENCH_BEGIN {run_id}[\r\n]+",
    )
    start = time.monotonic_ns()
    limit = CLOCK_SECS + 15
    out += core.readUntilPattern(r"\{", timeout=limit).output
    host_ns = time.monotonic_ns() - start

    # The end may have come in the same read as the summary

    end = rf"RTBENCH_END {run_id} (PASS|FAIL)"
    if not re.search(end, out):
        out += core.readUntilPattern(end, timeout=limit).output
    run = parse_rtbench(out, run_id, "clock")
    _save(run, "clock")
    got = run.summary
    ppm = (got["elapsed_ns"] - host_ns) * 1e6 / host_ns
    print(f"clock: {ppm:.0f} ppm to the host")
    assert run.status == "PASS", got
    assert got["backwards"] == 0 and got["errors"] == 0, got
    assert abs(ppm) <= CLOCK_PPM, got
    freq = _settings().get("timer_hz")
    if freq is not None:
        assert got["freq_hz"] == int(freq), got


def test_rtbench_periodic_idle() -> None:
    """1 kHz SCHED_FIFO thread on an idle system: no missed deadline."""
    _periodic("idle")


def test_rtbench_periodic_same_core() -> None:
    """The same with a lower priority load on the CPU of the thread."""
    with _load(int(_settings()["cpu"]), "same-core"):
        _periodic("same-core")


def test_rtbench_periodic_other_core() -> None:
    """The same with the load on another CPU: shared cache and memory."""
    with _load(int(_settings()["load_cpu"]), "other-core"):
        _periodic("other-core")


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
