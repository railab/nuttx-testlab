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

"""DroneCAN: ``dronecantl`` (libdronecan) against pydronecan on vcan.

``dronecantl`` is node 42 on ``/dev/can0``: it publishes NodeStatus,
answers GetNodeInfo and republishes KeyValue messages.  Expected values
are those of the DSDL definitions.
"""

import re
import time
from typing import Any, Iterator, List

import dronecan
import pytest
from dronecan.driver.socketcan import SocketCAN

pytestmark = [pytest.mark.dep_config("CONFIG_TESTLAB_DRONECANTL")]

NODE_ID = 42
HOST_ID = 100
RX_BUG = (
    "libcanard 21f2a73 pinned by apps/canutils/libdronecan: canard.c:514 "
    "asserts when the received payload exactly fills the last buffer "
    "block; fixed in libcanard since"
)
VERDICT_RE = r"dronecantl: (PASS|FAIL) [^\r\n]*[\r\n]"


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` of the only product
    """
    return pytest.products[0].core(0)


@pytest.fixture
def host() -> Iterator[Any]:
    """Run a pydronecan node on the host."""
    # make_node() picks the python-can driver, which fails with python-can 4
    node = dronecan.node.Node(SocketCAN("can0"), node_id=HOST_ID)
    try:
        yield node
    finally:
        node.close()


def _start(args: str) -> None:
    """Start the node in the background.

    :param args: dronecantl arguments
    """
    ret = _core().sendCommandReadUntilPattern(
        f"dronecantl {args} &", pattern=r"dronecantl: ready", timeout=10
    )
    assert "dronecantl: ready" in ret.output, ret.output


def _verdict(timeout: int = 30) -> str:
    """Wait for the node to exit.

    :param timeout: seconds to wait
    :return: verdict line
    """
    ret = _core().readUntilPattern(VERDICT_RE, timeout=timeout)
    found = re.search(VERDICT_RE, ret.output)
    assert found, ret.output
    return found.group(0).strip()


def _spin(node: Any, done: Any, timeout: float = 10.0) -> None:
    """Run the host node until a condition holds.

    :param node: host node
    :param done: condition
    :param timeout: seconds to wait
    """
    end = time.monotonic() + timeout
    while not done() and time.monotonic() < end:
        node.spin(0.05)


def test_dronecan_node_status(host: Any) -> None:
    """The NodeStatus period stays within the allowed one.

    NodeStatus: "All UAVCAN nodes are required to publish this message
    periodically.", MAX_BROADCASTING_PERIOD_MS = 1000, "Uptime counter
    should never overflow."
    """
    got: List[Any] = []

    def status(event: Any) -> None:
        if event.transfer.source_node_id == NODE_ID:
            got.append((time.monotonic(), event.transfer))

    host.add_handler(dronecan.uavcan.protocol.NodeStatus, status)
    _start("-t 6")
    _spin(host, lambda: len(got) >= 4)
    _verdict()
    assert len(got) >= 4
    msgs = [t.payload for _, t in got]
    assert [m.uptime_sec for m in msgs] == list(
        range(msgs[0].uptime_sec, msgs[0].uptime_sec + len(msgs))
    )
    assert [t.transfer_id for _, t in got] == list(range(len(got)))
    assert all(m.health == m.HEALTH_OK for m in msgs)
    assert all(m.mode == m.MODE_OPERATIONAL for m in msgs)
    assert all(m.vendor_specific_status_code == 0x1234 for m in msgs)
    gaps = [b - a for (a, _), (b, _) in zip(got, got[1:])]
    assert max(gaps) < 1.2, gaps


def test_dronecan_get_node_info(host: Any) -> None:
    """Every request returns the information of the node.

    The response is a multi-frame transfer: the host checks its CRC with
    the data type signature.
    """
    got: List[Any] = []
    _start("-t 8")
    for _ in range(3):
        count = len(got)
        host.request(
            dronecan.uavcan.protocol.GetNodeInfo.Request(),
            NODE_ID,
            got.append,
        )
        _spin(host, lambda n=count: len(got) > n, 3.0)
    _verdict()
    assert len(got) == 3 and all(got), got
    for event in got:
        info = event.response
        assert bytes(info.name) == b"org.nuttx.testlab.dronecantl"
        assert info.status.vendor_specific_status_code == 0x1234
        software = info.software_version
        assert (software.major, software.minor) == (1, 2)
        assert software.vcs_commit == 0x01234567
        hardware = info.hardware_version
        assert (hardware.major, hardware.minor) == (3, 4)
        assert bytes(hardware.unique_id) == bytes(range(16))


def _echo(node: Any, keys: List[str], gap: float) -> List[Any]:
    """Send KeyValue messages and collect what the node republishes.

    :param node: host node
    :param keys: keys to send
    :param gap: seconds between two messages
    :return: (value, key) received
    """
    got: List[Any] = []

    def keyvalue(event: Any) -> None:
        if event.transfer.source_node_id == NODE_ID:
            msg = event.message
            got.append((msg.value, bytes(msg.key).decode()))

    node.add_handler(dronecan.uavcan.protocol.debug.KeyValue, keyvalue)
    _start(f"-c {len(keys)} -t 8")
    for i, key in enumerate(keys):
        node.broadcast(
            dronecan.uavcan.protocol.debug.KeyValue(value=i + 0.5, key=key)
        )
        node.spin(gap)
    _spin(node, lambda: len(got) >= len(keys), 5.0)
    return got


@pytest.mark.parametrize(
    "length",
    [
        0,
        3,
        4,
        20,
        pytest.param(58, marks=pytest.mark.skip(reason=RX_BUG)),
    ],
)
def test_dronecan_key_value(host: Any, length: int) -> None:
    """Single and multi-frame messages arrive intact, both ways.

    KeyValue: "if key length does not exceed 3 characters, the whole
    message can fit into one CAN frame"; uint8[<=58] key.

    :param length: key length
    """
    keys = ["k" * length] * 3
    got = _echo(host, keys, 0.1)
    assert _verdict() == "dronecantl: PASS rx=3"
    assert got == [(i + 0.5, key) for i, key in enumerate(keys)]


def test_dronecan_key_value_burst(host: Any) -> None:
    """Short messages sent back to back are all received."""
    keys = [f"{i:02}" for i in range(20)]
    got = _echo(host, keys, 0)
    assert _verdict() == "dronecantl: PASS rx=20"
    assert got == [(i + 0.5, key) for i, key in enumerate(keys)]
