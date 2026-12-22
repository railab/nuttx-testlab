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

"""Cyphal/CAN: ``cyphaltl`` (libopencyphal) against pycyphal on vcan.

``cyphaltl`` is node 42: without ``-e`` it publishes pattern messages on
subject 1000, with ``-e`` it republishes what it receives on subject 1001
on subject 1002.  Raw frame expectations are quoted from the Cyphal
Specification, chapter Cyphal/CAN.
"""

import asyncio
import binascii
import re
import struct
from typing import Any, Awaitable, Callable, List, Tuple

import pytest
from _can_common import host_can_socket
from pycyphal.transport import (
    InputSessionSpecifier,
    MessageDataSpecifier,
    OutputSessionSpecifier,
    PayloadMetadata,
    Priority,
    Timestamp,
    Transfer,
)
from pycyphal.transport.can import CANTransport
from pycyphal.transport.can.media.socketcan import SocketCANMedia

pytestmark = [pytest.mark.dep_config("CONFIG_TESTLAB_CYPHALTL")]

NODE_ID = 42
HOST_ID = 100
PUB_PORT = 1000
SUB_PORT = 1001
ECHO_PORT = 1002
VERDICT_RE = r"cyphaltl: (PASS|FAIL) [^\r\n]*[\r\n]"

# Payload sizes around the single/multi frame limit of each MTU

SIZES = {False: [1, 7, 8, 47, 1000], True: [8, 63, 64, 47, 1000]}
CASES = [(fd, size) for fd in (False, True) for size in SIZES[fd]]


def _ids(cases: List[Tuple[bool, int]]) -> List[str]:
    """Name the (CAN FD, payload size) cases.

    :param cases: cases
    :return: test IDs
    """
    return [f"{'fd' if fd else 'classic'}-{size}" for fd, size in cases]


class _PacedMedia(SocketCANMedia):  # type: ignore[misc]
    """SocketCAN media that sends frames at the pace of a real bus.

    vcan has no bit rate: a transfer arrives as one burst, which overruns
    the RX FIFO of the node's controller.
    """

    async def send(self, frames: Any, monotonic_deadline: float) -> int:
        """Send the frames 1 ms apart.

        :param frames: frames
        :param monotonic_deadline: event loop time limit
        :return: frames sent
        """
        sent = 0
        for frame in frames:
            sent += await super().send([frame], monotonic_deadline)
            await asyncio.sleep(0.001)
        return sent


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` of the only product
    """
    return pytest.products[0].core(0)


@pytest.fixture(autouse=True)
def can_up() -> None:
    """Bring the node's CAN interface up."""
    assert _core().sendCommand("ifup can0", "OK", timeout=10) == 0


def _pattern(msg: int, size: int) -> bytes:
    """Return the payload of message ``msg``.

    :param msg: message number
    :param size: payload size
    :return: payload
    """
    return bytes((msg * 31 + i) & 0xFF for i in range(size))


def _publish(fd: bool, count: int, size: int) -> None:
    """Run the publisher to its verdict.

    :param fd: CAN FD
    :param count: messages
    :param size: payload size
    """
    flag = "-f " if fd else ""
    ret = _core().sendCommandReadUntilPattern(
        f"cyphaltl {flag}-c {count} -s {size}",
        pattern=VERDICT_RE,
        timeout=30,
    )
    assert f"cyphaltl: PASS tx={count}" in ret.output, ret.output


def _echo_start(fd: bool, count: int) -> None:
    """Start the echo node in the background.

    :param fd: CAN FD
    :param count: transfers after which it exits
    """
    flag = "-f " if fd else ""
    ret = _core().sendCommandReadUntilPattern(
        f"cyphaltl {flag}-e -c {count} &",
        pattern=r"cyphaltl: ready",
        timeout=10,
    )
    assert "cyphaltl: ready" in ret.output, ret.output


def _echo_verdict() -> str:
    """Wait for the echo node to exit.

    :return: verdict line
    """
    ret = _core().readUntilPattern(VERDICT_RE, timeout=20)
    found = re.search(VERDICT_RE, ret.output)
    assert found, ret.output
    return found.group(0).strip()


def _host(fd: bool, body: Callable[..., Awaitable[Any]]) -> Any:
    """Run a coroutine with a pycyphal node on the bus.

    :param fd: CAN FD
    :param body: coroutine function of (input session of a subject,
     output session of the node's subscription)
    :return: its result
    """

    async def run() -> Any:
        transport = CANTransport(_PacedMedia("can0", 64 if fd else 8), HOST_ID)
        meta = PayloadMetadata(4096)

        def listen(port: int) -> Any:
            spec = InputSessionSpecifier(MessageDataSpecifier(port), None)
            return transport.get_input_session(spec, meta)

        out = transport.get_output_session(
            OutputSessionSpecifier(MessageDataSpecifier(SUB_PORT), None), meta
        )
        try:
            return await body(listen, out)
        finally:
            transport.close()

    return asyncio.run(run())


async def _receive(session: Any, timeout: float = 10.0) -> Any:
    """Receive one transfer.

    :param session: input session
    :param timeout: seconds to wait
    :return: transfer or None
    """
    deadline = asyncio.get_running_loop().time() + timeout
    return await session.receive(deadline)


async def _send(out: Any, transfer_id: int, payload: bytes) -> None:
    """Send one transfer to the node.

    :param out: output session
    :param transfer_id: transfer-ID
    :param payload: payload
    """
    deadline = asyncio.get_running_loop().time() + 2.0
    transfer = Transfer(
        Timestamp.now(), Priority.NOMINAL, transfer_id, [memoryview(payload)]
    )
    assert await out.send(transfer, deadline)


def _check_payload(transfer: Any, payload: bytes, fd: bool) -> None:
    """Compare a received payload, allowing CAN FD padding.

    "If the desired length of the CAN data field cannot be represented
    due to the granularity constraints, zero padding bytes are used."

    :param transfer: received transfer
    :param payload: payload sent
    :param fd: CAN FD
    """
    data = b"".join(bytes(f) for f in transfer.fragmented_payload)
    assert data[: len(payload)] == payload
    pad = data[len(payload) :]
    assert not any(pad) and (fd or not pad), pad


@pytest.mark.parametrize("fd,size", CASES, ids=_ids(CASES))
def test_cyphal_publish(fd: bool, size: int) -> None:
    """A pycyphal subscriber receives the node's messages in order.

    :param fd: CAN FD
    :param size: payload size
    """

    async def body(listen: Any, out: Any) -> List[Any]:
        session = listen(PUB_PORT)
        await asyncio.to_thread(_publish, fd, 3, size)
        return [await _receive(session) for _ in range(3)]

    for msg, transfer in enumerate(_host(fd, body)):
        assert transfer is not None, f"message {msg} missing"
        assert transfer.source_node_id == NODE_ID
        assert transfer.transfer_id == msg
        _check_payload(transfer, _pattern(msg, size), fd)


@pytest.mark.parametrize("fd,size", CASES, ids=_ids(CASES))
def test_cyphal_echo(fd: bool, size: int) -> None:
    """The node receives pycyphal's messages intact.

    :param fd: CAN FD
    :param size: payload size
    """
    _echo_start(fd, 3)

    async def body(listen: Any, out: Any) -> List[Any]:
        session = listen(ECHO_PORT)
        got = []
        for msg in range(3):
            await _send(out, msg, _pattern(msg, size))
            got.append(await _receive(session))
        return got

    received = _host(fd, body)
    assert _echo_verdict() == "cyphaltl: PASS rx=3"
    for msg, transfer in enumerate(received):
        assert transfer is not None, f"echo {msg} missing"
        _check_payload(transfer, _pattern(msg, size), fd)


def _capture(fd: bool, count: int, size: int) -> List[Tuple[int, bytes]]:
    """Record the raw frames of a publisher run.

    :param fd: CAN FD
    :param count: messages
    :param size: payload size
    :return: (CAN ID with flags, data) per frame
    """
    frames = []
    with host_can_socket(fd=fd, timeout=2.0) as sock:
        _publish(fd, count, size)
        try:
            while True:
                raw = sock.recv(72)
                can_id, length = struct.unpack_from("=IB", raw)
                frames.append((can_id, raw[8 : 8 + length]))
        except TimeoutError:
            return frames


def test_cyphal_can_id() -> None:
    """CAN ID layout of a message.

    Bit 25 "Always zero for message transfers.", bit 24 zero for a
    non-anonymous one, bit 23 zero, bits 22 and 21 "Transmit 1", subject-ID
    in bits 20-8, bit 7 zero, source node-ID in bits 6-0.  The frame is a
    29-bit data frame.
    """
    frames = _capture(False, 1, 1)
    assert len(frames) == 1
    priority = 4  # nominal
    assert frames[0][0] == (
        0x80000000 | priority << 26 | 3 << 21 | PUB_PORT << 8 | NODE_ID
    )


def test_cyphal_transfer_id_wrap() -> None:
    """The transfer-ID is cyclic.

    "Modulo 32 (range [0, 31])"; single frames have start, end and toggle
    bits "Always 1".
    """
    frames = _capture(False, 40, 1)
    assert [data[-1] for _, data in frames] == [
        0xE0 | (msg % 32) for msg in range(40)
    ]


@pytest.mark.parametrize("fd", [False, True], ids=["classic", "fd"])
def test_cyphal_multi_frame(fd: bool) -> None:
    """Frames of a multi-frame transfer.

    "All transport frames of a multi-frame transfer except the last one
    shall fully utilize the available data field capacity"; start and end
    bits mark the first and last frame, the toggle bit is 1 first "then
    alternates", and the CRC-16/CCITT-FALSE of the payload and padding is
    appended "in the big-endian byte order".

    :param fd: CAN FD
    """
    size = 200
    mtu = 64 if fd else 8
    frames = _capture(fd, 1, size)
    assert len(frames) > 1
    assert all(len(data) == mtu for _, data in frames[:-1])
    assert len({can_id for can_id, _ in frames}) == 1
    for i, (_, data) in enumerate(frames):
        first = 0x80 if i == 0 else 0
        last = 0x40 if i == len(frames) - 1 else 0
        toggle = 0x20 if i % 2 == 0 else 0
        assert data[-1] == first | last | toggle, f"frame {i}"
    body = b"".join(data[:-1] for _, data in frames)
    assert body[:size] == _pattern(0, size)
    assert not any(body[size:-2])
    crc = binascii.crc_hqx(body[:-2], 0xFFFF)
    assert body[-2:] == crc.to_bytes(2, "big")


def _frames(can_id: int, payload: bytes, crc_xor: int = 0) -> List[bytes]:
    """Build the classic CAN frames of a transfer with transfer-ID 0.

    :param can_id: 29-bit CAN ID
    :param payload: payload
    :param crc_xor: value to corrupt the transfer CRC with
    :return: raw ``can_frame`` structures
    """
    if len(payload) <= 7:
        parts = [payload]
    else:
        crc = binascii.crc_hqx(payload, 0xFFFF) ^ crc_xor
        body = payload + crc.to_bytes(2, "big")
        parts = [body[i : i + 7] for i in range(0, len(body), 7)]
    frames = []
    for i, part in enumerate(parts):
        tail = 0x80 * (i == 0) | 0x40 * (i == len(parts) - 1)
        data = part + bytes([tail | (0x20 if i % 2 == 0 else 0)])
        frames.append(
            struct.pack(
                "=IB3x8s", can_id | 0x80000000, len(data), data.ljust(8, b"\0")
            )
        )
    return frames


def _message_id(source: int) -> int:
    """Return the CAN ID of a nominal message to the node.

    :param source: source node-ID
    :return: 29-bit CAN ID
    """
    return 4 << 26 | 3 << 21 | SUB_PORT << 8 | source


def _echoed(frames: List[bytes], count: int) -> List[bytes]:
    """Send raw frames to the echo node and collect what it republishes.

    :param frames: raw frames
    :param count: transfers the node is expected to accept
    :return: payloads the node republished
    """
    _echo_start(False, count)

    async def body(listen: Any, out: Any) -> List[bytes]:
        session = listen(ECHO_PORT)
        with host_can_socket() as sock:
            for frame in frames:
                sock.send(frame)
                await asyncio.sleep(0.01)
        got = []
        while (transfer := await _receive(session, 3.0)) is not None:
            got.append(b"".join(bytes(f) for f in transfer.fragmented_payload))
        return got

    received = _host(False, body)
    assert _echo_verdict() == f"cyphaltl: PASS rx={count}"
    return received


@pytest.mark.parametrize(
    "bad",
    [
        _frames(_message_id(10), b"0123456789abcdef", crc_xor=1),
        _frames(_message_id(10) | 1 << 23, b"bit23"),
        _frames(_message_id(10) | 1 << 7, b"bit7"),
    ],
    ids=["crc", "reserved-bit-23", "reserved-bit-7"],
)
def test_cyphal_discard(bad: List[bytes]) -> None:
    """A bad transfer is dropped, the next good one is received.

    The transfer CRC "shall be validated"; for the reserved bits 23 and 7
    "Discard frame if this field has a different value."

    :param bad: frames of the bad transfer
    """
    good = _frames(_message_id(11), b"good")
    assert _echoed(bad + good, 1) == [b"good"]


def test_cyphal_reserved_bits_ignored() -> None:
    """Reserved bits 22 and 21 are not checked on reception.

    "Transmit 1; ignore (do not check) when receiving."
    """
    can_id = _message_id(12) & ~(3 << 21)
    assert _echoed(_frames(can_id, b"zeros"), 1) == [b"zeros"]


def test_cyphal_duplicate() -> None:
    """A repeated transfer is received once.

    "For a given session specifier, every unique transfer shall be
    received at most once"
    """
    once = _frames(_message_id(13), b"once")
    last = _frames(_message_id(14), b"last")
    assert _echoed(once + once + last, 2) == [b"once", b"last"]
