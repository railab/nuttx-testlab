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

"""Ethernet MAC driver of a board on the host LAN.

The board gets its address by DHCP on the same LAN as the host.  The host
side is Python (no iperf2): it pings the board, and it is the TCP/UDP peer
of ``netutils/iperf`` on the board.
"""

import re
import socket
import statistics
import subprocess
import threading
import time
from typing import Any, Dict, Optional, Tuple

import pytest
from _hw_rig import board
from _netleak import iob_free_core

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_TCP", "CONFIG_NET_UDP"),
    pytest.mark.cmd_check("iperf_main"),
]

#: Minimum rates (Mbit/s) per board.  TCP: 95 % of the medians of the old
#: (``netdev_register``) drivers with their upstream IOB pool.  UDP
#: overload varies by tens of percent between boots: its floor is half of
#: the old driver and only catches a collapse.
FLOORS: Dict[str, Dict[str, float]] = {
    "nucleo-f429zi": {
        "tcp_node_to_host": 15.36,
        "tcp_host_to_node": 10.36,
        "udp_overload": 4.77,
    },
    "stm32h573i-dk": {
        "tcp_node_to_host": 17.72,
        "tcp_host_to_node": 12.05,
        "udp_overload": 9.64,
    },
}

#: iperf measurement window (seconds) and runs per direction.
WINDOW = 10
RUNS = 3

#: UDP host -> board below the link capacity: offered rate (Mbit/s),
#: datagram size and duration.  The board must receive all of it.
UDP_RATE = 15.0
UDP_LEN = 1470
UDP_SECS = 5

REPORT_RE = re.compile(
    r"0\.00-\s*([\d.]+) sec\s+(\d+) Bytes\s+([\d.]+) Mbits/sec"
)


def _core() -> Any:
    """Return the NTFC core of the board."""
    return pytest.product.core(0)


def _nsh(cmd: str, pattern: str = r"nsh> ", timeout: int = 10) -> str:
    """Run an NSH command and return its output up to ``pattern``."""
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=pattern, timeout=timeout
    )
    return str(ret.output)


def _board_ip() -> str:
    """Return the DHCP address of eth0, waiting for it.

    A build without ``CONFIG_NETINIT_DHCPC`` asks for it here, when the link
    is up: the DHCP client gives up at once if it is not.
    """
    renew = not _core().conf.kv_check("CONFIG_NETINIT_DHCPC")
    for _ in range(30):
        out = _nsh("ifconfig eth0")
        found = re.search(r"inet addr:(\d+\.\d+\.\d+\.\d+)", out)
        if found and found.group(1) != "0.0.0.0":
            return found.group(1)
        if renew and "RUNNING" in out:
            _nsh("renew eth0", timeout=30)
        time.sleep(1)
    pytest.fail("eth0 has no address")
    return ""


def _host_ip(board_ip: str) -> str:
    """Return the host address on the route to the board."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((board_ip, 9))
        return str(s.getsockname()[0])
    finally:
        s.close()


@pytest.fixture(scope="module")
def addrs() -> Tuple[str, str]:
    """Return (board, host) addresses."""
    ip = _board_ip()
    return ip, _host_ip(ip)


def _ping(ip: str, *args: str, count: int = 1) -> str:
    """Run the host ping and return its output."""
    return subprocess.run(
        ["ping", "-q", "-c", str(count), *args, ip],
        capture_output=True,
        text=True,
        timeout=60 + count,
    ).stdout


def _floor(name: str) -> Optional[float]:
    """Return the floor of a measurement for the board, if any."""
    return FLOORS.get(board(), {}).get(name)


def _report(text: str) -> Optional[float]:
    """Return the final iperf rate in Mbit/s."""
    found = REPORT_RE.findall(text)
    return float(found[-1][2]) if found else None


def _server(cmd: str) -> None:
    """Start a background iperf server on the board."""
    out = _nsh(cmd, pattern=r"mode=(tcp|udp)-server", timeout=5)
    assert re.search(r"mode=(tcp|udp)-server", out), out


def _tcp_node_to_host(ip: str, host: str, port: int) -> Optional[float]:
    """Board iperf client to a host TCP sink."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    srv.settimeout(WINDOW + 20)

    def sink() -> None:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        while conn.recv(65536):
            pass
        conn.close()

    th = threading.Thread(target=sink, daemon=True)
    th.start()
    out = _nsh(
        f"iperf -c {host} -p {port} -t {WINDOW} -i {WINDOW}",
        pattern=r"iperf exit",
        timeout=WINDOW + 20,
    )
    th.join(5)
    srv.close()
    return _report(out)


def _tcp_host_to_node(ip: str, port: int) -> Optional[float]:
    """Host TCP source to the board iperf server."""
    _server(f"iperf -s -p {port} -t {WINDOW} -i {WINDOW} &")
    s = socket.create_connection((ip, port), timeout=5)
    data = b"\xa5" * 65536
    end = time.monotonic() + WINDOW + 3
    try:
        while time.monotonic() < end:
            s.sendall(data)
    except OSError:
        pass
    s.close()
    out = str(_core().readUntilPattern(r"iperf exit", timeout=10).output)
    return _report(out)


def _udp_host_to_node(
    ip: str, port: int, rate: float, secs: int
) -> Tuple[Optional[float], int]:
    """Host UDP source at ``rate`` Mbit/s to the board iperf server.

    :return: board rate and number of datagrams sent in the board window
    """
    _server(f"iperf -s -u -p {port} -t {secs} -i {secs} &")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = b"\x5a" * UDP_LEN
    gap = UDP_LEN * 8 / (rate * 1e6)
    start = time.monotonic()
    nxt = start
    sent = 0
    while time.monotonic() - start < secs:
        s.sendto(payload, (ip, port))
        sent += 1
        nxt += gap
        delay = nxt - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    s.close()
    out = str(
        _core().readUntilPattern(r"iperf exit", timeout=secs + 10).output
    )
    return _report(out), sent


def _iob_free() -> int:
    """Return the free IOBs, see :func:`_netleak.iob_free_core`."""
    return iob_free_core(_core())


def test_hw_eth_ping_sizes(addrs: Tuple[str, str]) -> None:
    """Every ICMP payload size 1..1472 is echoed back intact.

    Frames of all lengths cross every RX/TX DMA buffer boundary; the host
    ping checks the echoed payload (``-p`` pattern).
    """
    ip, _ = addrs
    _ping(ip, "-W", "1")
    lost, bad = [], []
    for size in range(1, 1473):
        for pat in ("a5", "5a0f"):
            out = _ping(ip, "-W", "1", "-p", pat, "-s", str(size))
            if " 0% packet loss" not in out:
                lost.append(size)
            if "wrong data" in out or "DUP" in out:
                bad.append(size)
    assert not lost and not bad, f"lost {lost[:20]} bad {bad[:20]}"


@pytest.mark.parametrize("size", [56, 1472])
def test_hw_eth_ping_burst(addrs: Tuple[str, str], size: int) -> None:
    """500 pings 10 ms apart, no loss."""
    ip, _ = addrs
    out = _ping(ip, "-i", "0.01", "-s", str(size), count=500)
    assert " 0% packet loss" in out, out


@pytest.mark.parametrize("direction", ["node_to_host", "host_to_node"])
def test_hw_eth_tcp_throughput(addrs: Tuple[str, str], direction: str) -> None:
    """TCP iperf median of RUNS runs is not below the board floor."""
    ip, host = addrs
    rates = []
    for run in range(RUNS):
        if direction == "node_to_host":
            rate = _tcp_node_to_host(ip, host, 5801 + run)
        else:
            rate = _tcp_host_to_node(ip, 5811 + run)
        assert rate is not None, f"run {run}: no iperf report"
        rates.append(rate)
    median = statistics.median(rates)
    floor = _floor("tcp_" + direction)
    print(f"tcp {direction}: {rates} median {median:.2f} floor {floor}")
    if floor is not None:
        assert median >= floor, f"{median:.2f} < {floor}"


def test_hw_eth_udp_lossless(addrs: Tuple[str, str]) -> None:
    """UDP below the link capacity: the board receives every datagram."""
    ip, _ = addrs
    rate, sent = _udp_host_to_node(ip, 5821, UDP_RATE, UDP_SECS)
    assert rate is not None, "no iperf report"
    got = rate * 1e6 * UDP_SECS / 8 / UDP_LEN
    print(f"udp {UDP_RATE} Mbit/s: sent {sent} received {got:.0f}")
    assert got >= 0.99 * sent * (UDP_SECS - 0.1) / UDP_SECS


def test_hw_eth_udp_overload(addrs: Tuple[str, str]) -> None:
    """UDP above the link capacity: the board stays up and keeps a share."""
    ip, _ = addrs
    rate, _ = _udp_host_to_node(ip, 5831, 50.0, UDP_SECS)
    assert rate is not None, "no iperf report"
    floor = _floor("udp_overload")
    print(f"udp 50 Mbit/s offered: {rate} Mbit/s floor {floor}")
    if floor is not None:
        assert rate >= floor, f"{rate} < {floor}"
    out = _ping(ip, "-W", "1", count=3)
    assert " 0% packet loss" in out, out


def test_hw_eth_ifdown_ifup(addrs: Tuple[str, str]) -> None:
    """Down/up cycles keep the link working and leak no IOB."""
    ip, _ = addrs
    _ping(ip, "-W", "1")
    before = _iob_free()
    for cycle in range(5):
        _nsh("ifdown eth0")
        _nsh("ifup eth0", timeout=15)

        # ifup resets the PHY: wait for autonegotiation

        deadline = time.monotonic() + 15
        out = ""
        while time.monotonic() < deadline:
            out = _ping(ip, "-W", "1")
            if " 0% packet loss" in out:
                break
        assert " 0% packet loss" in out, f"cycle {cycle}: {out}"
    time.sleep(1)
    assert _iob_free() == before


def test_hw_eth_console_under_load(addrs: Tuple[str, str]) -> None:
    """The serial console stays intact while the MAC moves frames."""
    ip, host = addrs
    stop = threading.Event()

    def flood() -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while not stop.is_set():
            s.sendto(b"\x00" * UDP_LEN, (ip, 9999))
            time.sleep(0.0005)

    th = threading.Thread(target=flood, daemon=True)
    th.start()
    bad = []
    try:
        for n in range(300):
            tok = f"tok{n:05d}"
            out = _nsh(f"echo {tok}", pattern=tok + r"\r?\n", timeout=3)
            if not re.search(r"(^|\n)" + tok + r"\r?\n", out):
                bad.append(n)
    finally:
        stop.set()
        th.join(2)
    assert not bad, f"corrupted echo replies: {bad[:20]}"
