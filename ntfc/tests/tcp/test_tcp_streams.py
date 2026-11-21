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

"""TCP echo streams on several connections at once, small IOB pool."""

import random
import re
import socket
import threading
from typing import Any, List, Tuple

import pytest
from _net_common import NODE_IPS, pattern

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_TCP"),
    pytest.mark.cmd_check("nettl_main"),
]

SERVER_VERDICT_RE = r"nettl: (PASS|FAIL) rx=\d+ err=\d+[\r\n]"


def _core() -> Any:
    """Return the NTFC core handler of node 0.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def _echo_stream(port: int, size: int, seed: int) -> Tuple[bool, str]:
    """Send a stream in random writes and check its echo at the same time.

    :param port: node echo port
    :param size: stream size in bytes
    :param seed: seed of the write sizes
    :return: (passed, detail)
    """
    rnd = random.Random(seed)
    sock = socket.create_connection((NODE_IPS[0], port), timeout=20)
    err: List[str] = []

    def sender() -> None:
        sent = 0
        try:
            while sent < size:
                n = min(rnd.randint(1, 4096), size - sent)
                sock.sendall(pattern(sent, n))
                sent += n
            sock.shutdown(socket.SHUT_WR)
        except OSError as e:
            err.append(f"send@{sent}: {e}")

    th = threading.Thread(target=sender, daemon=True)
    th.start()
    got = 0
    try:
        while got < size:
            data = sock.recv(65536)
            if not data:
                break
            if data != pattern(got, len(data)):
                err.append(f"bad data at {got}")
                break
            got += len(data)
    except OSError as e:
        err.append(f"recv@{got}: {e}")
    th.join(30)
    sock.close()
    return got == size and not err, f"seed {seed}: got {got} {err}"


def test_tcp_concurrent_streams() -> None:
    """4 connections echo 256 KiB each, sending and receiving at once.

    RFC 9293, 2.2: "TCP provides a reliable, in-order, byte-stream
    service to applications."  POSIX send(): "If space is not available
    at the sending socket to hold the message to be transmitted, and the
    socket file descriptor does not have O_NONBLOCK set, send() shall
    block until space is available."  A short buffer pool may slow the
    streams but must not lose or stall them.
    """
    conns, size, port = 4, 256 << 10, 5260
    ret = _core().sendCommand(
        f"nettl -s -C {conns} -p {port} -t 30 &", "listening", timeout=10
    )
    assert ret == 0
    results: List[Tuple[bool, str]] = []
    threads = [
        threading.Thread(
            target=lambda s=seed: results.append(_echo_stream(port, size, s)),
            daemon=True,
        )
        for seed in range(conns)
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join(90)
    out = _core().readUntilPattern(SERVER_VERDICT_RE, timeout=20).output
    verdict = re.search(SERVER_VERDICT_RE, out)
    assert len(results) == conns and all(r[0] for r in results), results
    assert verdict and verdict.group(1) == "PASS", out
