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

"""YMODEM file transfer with ``rb`` and ``sb`` against the host.

The node's serial device and the host's ``/dev/ttyTL1`` are the two ends
of one serial line (``testenv/modbus-rtu.sh``); the host plays the other
side of the transfer.  Protocol: XMODEM/YMODEM Protocol Reference
(Forsberg, 1988): batch transfer with a block 0 holding the file name
and length, 16-bit CRC, an empty block 0 ends the session.
"""

import binascii
import re
import time
from typing import Any, Iterator, Tuple

import pytest
import serial

pytestmark = pytest.mark.cmd_check("rb_main")

HOST_DEV = "/dev/ttyTL1"

#: The node's end of the serial line, by CONFIG_ARCH
NODE_DEV = {
    "sim": "/dev/ttyTL0",
    "x86_64": "/dev/ttyS1",
    "risc-v": "/dev/ttyS1",
    "arm64": "/dev/ttyS2",
}

TMP = "/tmp"
SOH = 0x01
STX = 0x02
EOT = 0x04
ACK = 0x06
NAK = 0x15
CAN = 0x18
CRC = 0x43

YMODEM_RECV_BUG = (
    "apps system/ymodem/ymodem.c ymodem_recv(): VMIN 255 with VTIME; the "
    "read() of a 1 KiB block fails after 255 bytes and rb answers every "
    "STX block with NAK"
)
YMODEM_SEND_BUG = (
    "apps system/ymodem/ymodem.c ymodem_send(): keeps VMIN 0, VTIME 0 of "
    "the port, read() never times out and sb waits forever for a silent "
    "receiver"
)

#: Exit code of a node command, printed after it
RC_RE = r"tl-rc=(-?\d+)"

#: Seconds a transfer may take
XFER_TIMEOUT = 120

#: Host send rate, the rate of a 115200 baud 8N1 line: QEMU's UART
#: models take bytes without line pacing and drop what overflows them
LINE_RATE = 11520

#: Host chunk size
CHUNK = 64


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def _node_dev() -> str:
    """Return the node's end of the serial line.

    :return: device path on the node
    """
    return NODE_DEV[str(_core().conf.kv_check("CONFIG_ARCH"))]


ALNUM = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _pattern(n: int) -> bytes:
    """Return file content the node shell can echo.

    :param n: length
    :return: letters and digits
    """
    return bytes(ALNUM[(i * 7) % len(ALNUM)] for i in range(n))


def _block(seq: int, data: bytes, size: int) -> bytes:
    """Return one CRC block.

    :param seq: block number
    :param data: payload, padded to ``size``
    :param size: 128 (SOH) or 1024 (STX)
    :return: block bytes
    """
    pad = 0x00 if seq == 0 else 0x1A
    data = data.ljust(size, bytes([pad]))
    crc = binascii.crc_hqx(data, 0)
    head = SOH if size == 128 else STX
    return (
        bytes([head, seq & 0xFF, 0xFF - (seq & 0xFF)])
        + data
        + bytes([crc >> 8, crc & 0xFF])
    )


def _write(port: serial.Serial, data: bytes) -> None:
    """Write at :data:`LINE_RATE` in :data:`CHUNK` byte pieces.

    :param port: host end
    :param data: bytes to send
    """
    for off in range(0, len(data), CHUNK):
        port.write(data[off : off + CHUNK])
        port.flush()
        time.sleep(CHUNK / LINE_RATE)


def _expect(port: serial.Serial, want: int, timeout: float = 10) -> None:
    """Read until the byte ``want`` arrives.

    :param port: host end
    :param want: expected control byte
    :param timeout: seconds
    """
    end = time.monotonic() + timeout
    seen = b""
    while time.monotonic() < end:
        b = port.read(1)
        if b and b[0] == want:
            return
        seen += b
    raise AssertionError(f"no 0x{want:02x}, got {seen[-32:]!r}")


def host_send(port: serial.Serial, name: str, data: bytes) -> None:
    """Send one file in a YMODEM batch, then end the session.

    :param port: host end
    :param name: file name in block 0
    :param data: file content
    """
    _expect(port, CRC, 30)
    _write(
        port, _block(0, name.encode() + b"\0" + str(len(data)).encode(), 128)
    )
    _expect(port, ACK)
    _expect(port, CRC)
    for seq, off in enumerate(range(0, len(data), 1024), start=1):
        _write(port, _block(seq, data[off : off + 1024], 1024))
        _expect(port, ACK)
    port.write(bytes([EOT]))
    _expect(port, ACK)
    _expect(port, CRC)
    _write(port, _block(0, b"", 128))
    _expect(port, ACK)


def _read_block(port: serial.Serial) -> Tuple[int, int, bytes]:
    """Read one block or EOT.

    :param port: host end
    :return: (header, block number, payload); payload empty for EOT
    """
    head = port.read(1)
    assert head, "no block"
    if head[0] == EOT:
        return EOT, 0, b""
    assert head[0] in (SOH, STX), f"bad header {head!r}"
    size = 128 if head[0] == SOH else 1024
    rest = port.read(2 + size + 2)
    assert len(rest) == 2 + size + 2, f"short block {len(rest)}"
    assert rest[0] + rest[1] == 0xFF, "bad block number"
    payload = rest[2 : 2 + size]
    crc = (rest[-2] << 8) | rest[-1]
    assert binascii.crc_hqx(payload, 0) == crc, "bad CRC"
    return head[0], rest[0], payload


def host_receive(port: serial.Serial) -> Tuple[str, bytes]:
    """Receive one file of a YMODEM batch and the session end.

    :param port: host end
    :return: (file name, content cut to the length of block 0)
    """
    port.timeout = 10
    port.write(bytes([CRC]))
    _, seq, info = _read_block(port)
    assert seq == 0, "no block 0"
    name, rest = info.split(b"\0", 1)
    length = int(rest.split(b"\0", 1)[0].split(b" ")[0])
    port.write(bytes([ACK, CRC]))
    data = b""
    want = 1
    while True:
        head, seq, payload = _read_block(port)
        if head == EOT:
            port.write(bytes([ACK, CRC]))
            break
        assert seq == want & 0xFF, f"block {seq}, want {want}"
        data += payload
        want += 1
        port.write(bytes([ACK]))
    _, seq, last = _read_block(port)
    assert seq == 0 and last[0] == 0, "no empty block 0"
    port.write(bytes([ACK]))
    return name.decode(), data[:length]


def node_rc() -> int:
    """Return the exit code of the last node command.

    :return: ``$?`` of the shell
    """
    ret = _core().sendCommandReadUntilPattern(
        "echo tl-rc=$?", pattern=RC_RE, timeout=10
    )
    found = re.search(RC_RE, str(ret.output))
    assert found, str(ret.output)
    return int(found.group(1))


def node_start(cmd: str) -> None:
    """Start a node command and return once the shell took it.

    :param cmd: shell command
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=re.escape(cmd[-12:]), timeout=10
    )
    assert re.search(re.escape(cmd[-12:]), str(ret.output)), cmd


def node_end(timeout: float) -> bool:
    """Wait for the shell prompt after a started command.

    :param timeout: seconds
    :return: True if the command ended in time
    """
    ret = _core().readUntilPattern(b"nsh> ", timeout=timeout)
    return "nsh> " in str(ret.output)


def node_stop(port: serial.Serial) -> None:
    """End a started command that still waits for the host.

    Ctrl-C, then bytes that are no valid answer until the shell prompt
    returns: the program gives up after its retries.

    :param port: host end
    """
    _core().sendCtrlCmd("C")
    for _ in range(30):
        port.write(bytes([CAN, CAN, 0x55]))
        if node_end(2):
            return
    raise AssertionError("shell does not answer")


@pytest.fixture(scope="module", autouse=True)
def node_tmp() -> None:
    """Mount a tmpfs at :data:`TMP` and check the node's line end."""
    core = _core()
    dev = _node_dev()
    assert core.sendCommand(f"ls {dev}", dev.split("/")[-1]) == 0
    ret = core.sendCommandReadUntilPattern("mount", pattern=r"nsh>")
    if f"{TMP} type tmpfs" not in str(ret.output):
        core.sendCommand(f"mount -t tmpfs {TMP}")


@pytest.fixture()
def port() -> Iterator[serial.Serial]:
    """Open the host end once nothing more arrives."""
    with serial.Serial(HOST_DEV, 115200, timeout=0.3) as p:
        while p.read(4096):
            pass
        yield p


@pytest.mark.xfail(strict=True, reason=YMODEM_RECV_BUG)
def test_ymodem_receive(port: serial.Serial) -> None:
    """``rb`` receives a file of 3000 bytes from the host.

    The receiver starts with "C", ACKs each block, ACKs EOT and ends the
    session with an empty block 0; the file has the length of block 0
    and the content sent.
    """
    data = _pattern(3000)
    _core().sendCommand(f"rm -f {TMP}/yrx.txt")
    node_start(f"rb -d {_node_dev()} -f {TMP}")
    try:
        host_send(port, "yrx.txt", data)
    finally:
        ended = node_end(XFER_TIMEOUT)
        if not ended:
            node_stop(port)
    assert ended, "rb did not end"
    assert node_rc() == 0
    ret = _core().sendCommandReadUntilPattern(
        f"cat {TMP}/yrx.txt", pattern=r"nsh> ", timeout=30
    )
    out = str(ret.output).replace("\r", "").replace("\n", "")
    assert data.decode() in out


def test_ymodem_send(port: serial.Serial) -> None:
    """``sb`` sends a file of 300 bytes to the host.

    Block 0 holds the name and length, the content follows in CRC
    blocks, EOT and an empty block 0 end the session.
    """
    data = _pattern(300)
    text = data.decode()
    _core().sendCommand(f"rm -f {TMP}/ytx.txt")
    for off in range(0, len(text), 60):
        _core().sendCommand(f"echo -n {text[off : off + 60]} >> {TMP}/ytx.txt")
    node_start(f"sb -d {_node_dev()} {TMP}/ytx.txt")
    try:
        name, got = host_receive(port)
    finally:
        ended = node_end(XFER_TIMEOUT)
        if not ended:
            node_stop(port)
    assert ended, "sb did not end"
    assert node_rc() == 0
    assert name.endswith("ytx.txt"), name
    assert got == data


@pytest.mark.parametrize("prog", ["rb", "sb"])
def test_ymodem_silent_peer(
    request: pytest.FixtureRequest, port: serial.Serial, prog: str
) -> None:
    """``rb`` and ``sb`` give up when the host never answers.

    Interval 5, retry 3: "Waiting interval for transmitting data ...
    unit: 100 milliseconds" and "Will try <retry> times"; with no answer
    the program ends with a failure within a bounded time instead of
    waiting forever.

    :param request: pytest request, to mark the sb case
    :param prog: ``rb`` or ``sb``
    """
    if prog == "sb":
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=YMODEM_SEND_BUG)
        )
    args = f"-d {_node_dev()} --interval 5 --retry 3"
    if prog == "rb":
        cmd = f"rb {args} -f {TMP}"
    else:
        _core().sendCommand(f"echo -n x > {TMP}/ysil.txt")
        cmd = f"sb {args} {TMP}/ysil.txt"
    node_start(cmd)
    ended = node_end(60)
    if not ended:
        node_stop(port)
    assert ended, f"{prog} still waits after 60 s"
    assert node_rc() != 0
