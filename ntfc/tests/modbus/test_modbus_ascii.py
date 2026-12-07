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

"""Modbus ASCII over a serial line: NuttX against pymodbus on the host.

nxmodbus runs as ``nxmbserver -t ascii`` slave (unit 1) and
``nxmbclient -t ascii`` master at 19200 baud; serial line and register
maps: see ``_modbus_common``.

Source: MODBUS over Serial Line Specification and Implementation Guide
V1.02, section 2.5.2 (The ASCII Transmission Mode).
"""

import re
import struct
from typing import Iterator

import pytest
import serial
from _modbus_common import (
    BAUD,
    HOST_DEV,
    UNIT,
    HostSlave,
    NodeSlave,
    check_node_dev,
    flush_host,
    items,
    serial_client,
)
from pymodbus import FramerType
from pymodbus.client import ModbusSerialClient
from pymodbus.server import ModbusSerialServer

pytestmark = pytest.mark.dep_config("CONFIG_NXMODBUS_ASCII")


@pytest.fixture(scope="module", autouse=True)
def node_dev() -> None:
    """Check that the node end of the line exists."""
    check_node_dev()


def _lrc(data: bytes) -> int:
    """Return the LRC of a message.

    2.5.2.2: "The LRC is calculated by adding together successive 8-bit
    bytes of the message, discarding any carries, and then two's
    complementing the result."

    :param data: address, function code and data
    :return: LRC
    """
    return -sum(data) & 0xFF


def _frame(unit: int, pdu: bytes) -> bytes:
    """Build an ASCII frame.

    :param unit: slave address
    :param pdu: function code and data
    :return: frame from the colon to the CRLF
    """
    body = bytes([unit]) + pdu
    body += bytes([_lrc(body)])
    return b":" + body.hex().upper().encode() + b"\r\n"


def _raw(frame: bytes, wait: float = 1.0) -> bytes:
    """Send raw bytes from the host and read what the node sends back.

    :param frame: bytes to send
    :param wait: how long to wait for the first reply byte, in seconds
    :return: received bytes, empty if there are none
    """
    with serial.Serial(
        HOST_DEV, BAUD, timeout=wait, inter_byte_timeout=0.3
    ) as port:
        port.write(frame)
        return bytes(port.read(600))


def _reply_pdu(reply: bytes, unit: int) -> bytes:
    """Check the framing of one reply and return its PDU.

    2.5.2.1: "A message must start with a 'colon' ( : ) character (ASCII
    3A hex), and end with a 'carriage return - line feed' (CRLF) pair
    (ASCII 0D and 0A hex)." and "The allowable characters transmitted
    for all other fields are hexadecimal 0-9, A-F (ASCII coded)."

    2.5.2.2: "The resulting LRC is ASCII encoded into two bytes and
    placed at the end of the ASCII mode frame before the CRLF."

    :param reply: bytes received from the node
    :param unit: expected slave address
    :return: reply PDU (address and LRC checked and stripped)
    """
    found = re.fullmatch(rb":((?:[0-9A-F]{2}){3,})\r\n", reply)
    assert found, f"not one ASCII frame: {reply!r}"
    body = bytes.fromhex(found.group(1).decode())
    assert body[-1] == _lrc(body[:-1]), f"bad LRC in {reply!r}"
    assert body[0] == unit, f"reply from unit {body[0]}"
    return body[1:-1]


def _host_slave() -> HostSlave:
    """Return a pymodbus ASCII slave (unit 1) on the host end of the line.

    :return: slave, not yet started
    """
    flush_host()
    return HostSlave(
        lambda dev: ModbusSerialServer(
            dev, framer=FramerType.ASCII, port=HOST_DEV, baudrate=BAUD
        )
    )


@pytest.mark.cmd_check("nxmbclient_main")
def test_modbus_ascii_master() -> None:
    """The NuttX master reads and writes a host slave in ASCII mode.

    2.5.2: "each 8-bit byte in a message is sent as two ASCII
    characters"; the pymodbus slave accepts only frames with the framing
    and the LRC of 2.5.2.1 and 2.5.2.2.
    """
    with _host_slave() as slave:
        out = serial_client("ascii", "read-holding 10 5")
        assert items(out) == {i: 1000 + i for i in range(10, 15)}, out
        out = serial_client("ascii", "read-coils 0 12")
        assert items(out) == {i: int(i % 3 == 0) for i in range(12)}, out
        out = serial_client("ascii", "write-holdings 20 1 65535 0 32769")
        assert "OK" in out, out
        out = serial_client("ascii", "read-holding 20 4")
        assert items(out) == {20: 1, 21: 65535, 22: 0, 23: 32769}, out
    assert slave.writes == [(16, 20, [1, 65535, 0, 32769])]


@pytest.fixture(scope="module")
def node_slave() -> Iterator[NodeSlave]:
    """Run ``nxmbserver -t ascii`` on the node for the slave tests.

    The slave tests come last in this module: the server holds the
    node's serial line until the end of the module.
    """
    slave = NodeSlave("ascii")
    flush_host()
    slave.start()
    yield slave
    slave.stop()


@pytest.fixture
def master(node_slave: NodeSlave) -> Iterator[ModbusSerialClient]:
    """Open a pymodbus ASCII master to the ``nxmbserver`` slave.

    :param node_slave: node slave fixture
    :return: connected client
    """
    client = ModbusSerialClient(
        HOST_DEV,
        framer=FramerType.ASCII,
        baudrate=BAUD,
        timeout=2,
        retries=0,
    )
    assert client.connect(), f"cannot open {HOST_DEV}"
    yield client
    client.close()


@pytest.mark.cmd_check("nxmbserver_main")
def test_modbus_ascii_slave_read(master: ModbusSerialClient) -> None:
    """A host ASCII master reads all four tables of the NuttX slave."""
    rsp = master.read_holding_registers(0, count=10, device_id=UNIT)
    assert not rsp.isError(), rsp
    assert rsp.registers == [i * 100 for i in range(10)]
    rsp = master.read_input_registers(90, count=10, device_id=UNIT)
    assert not rsp.isError(), rsp
    assert rsp.registers == [i * 10 for i in range(90, 100)]
    rsp = master.read_coils(0, count=20, device_id=UNIT)
    assert not rsp.isError(), rsp
    assert rsp.bits[:20] == [False] * 20
    rsp = master.read_discrete_inputs(80, count=20, device_id=UNIT)
    assert not rsp.isError(), rsp
    assert rsp.bits[:20] == [False] * 20


@pytest.mark.cmd_check("nxmbserver_main")
def test_modbus_ascii_slave_write(master: ModbusSerialClient) -> None:
    """Writes by a host ASCII master read back the same."""
    regs = [0x1234, 0xFFFF, 0, 0x8001]
    coils = [True, False, True, True, False, False, True, False, True]
    assert not master.write_register(7, 4242, device_id=UNIT).isError()
    assert not master.write_registers(20, regs, device_id=UNIT).isError()
    assert not master.write_coil(5, True, device_id=UNIT).isError()
    assert not master.write_coils(40, coils, device_id=UNIT).isError()
    rsp = master.read_holding_registers(7, count=1, device_id=UNIT)
    assert rsp.registers == [4242]
    rsp = master.read_holding_registers(20, count=4, device_id=UNIT)
    assert rsp.registers == regs
    assert master.read_coils(5, count=1, device_id=UNIT).bits[0] is True
    rsp = master.read_coils(40, count=9, device_id=UNIT)
    assert rsp.bits[:9] == coils


@pytest.mark.cmd_check("nxmbserver_main")
def test_modbus_ascii_slave_frame(node_slave: NodeSlave) -> None:
    """The reply is one ASCII frame: colon, hex pairs, LRC, CRLF.

    Framing and LRC of the reply: see :func:`_reply_pdu`.

    :param node_slave: node slave fixture
    """
    request = b":0104000C0002ED\r\n"
    assert _frame(UNIT, struct.pack(">BHH", 4, 12, 2)) == request
    expect = bytes([4, 4, 0, 120, 0, 130])
    assert _reply_pdu(_raw(request), UNIT) == expect


@pytest.mark.cmd_check("nxmbserver_main")
def test_modbus_ascii_slave_bad_lrc(node_slave: NodeSlave) -> None:
    """A frame with a bad LRC or for another unit gets no reply.

    2.5.2.2: "The device that receives calculates an LRC during receipt
    of the message, and compares the calculated value to the actual
    value it received in the LRC field. If the two values are not equal,
    an error results."

    2.6: "If the slave detects a transmission error, the message will
    not be acted upon. The slave will not construct a response to the
    master."

    2.5.2.1: "Afterwards the address field is analyzed to determine if
    the frame is for the device. If not the frame is discarded."

    :param node_slave: node slave fixture
    """
    value = struct.pack(">BHH", 6, 31, 0x1111)
    assert _reply_pdu(_raw(_frame(UNIT, value)), UNIT) == value

    write = struct.pack(">BHH", 6, 31, 0x5A5A)
    body = bytes([UNIT]) + write
    for lrc in (_lrc(body) ^ 0x01, _lrc(body) ^ 0x80, sum(body) & 0xFF):
        bad = b":" + (body + bytes([lrc])).hex().upper().encode() + b"\r\n"
        assert _raw(bad, wait=1.5) == b"", f"reply to bad LRC {bad!r}"
    assert _raw(_frame(UNIT + 1, write), wait=1.5) == b"", "reply to unit 2"

    read = struct.pack(">BHH", 3, 31, 1)
    expect = bytes([3, 2, 0x11, 0x11])
    assert _reply_pdu(_raw(_frame(UNIT, read)), UNIT) == expect


@pytest.mark.cmd_check("nxmbserver_main")
def test_modbus_ascii_slave_colon(node_slave: NodeSlave) -> None:
    """A colon inside a message starts a new message.

    2.5.2.1: "Each reception of a ":" character means a beginning of a
    new message. If a message was in process of reception while
    receiving such a character, the current message is declared
    incomplete and it is discarded."

    :param node_slave: node slave fixture
    """
    partial = _frame(UNIT, struct.pack(">BHH", 6, 32, 0x7777))[:-4]
    read = struct.pack(">BHH", 3, 32, 1)
    reply = _raw(partial + _frame(UNIT, read))
    assert _reply_pdu(reply, UNIT) == bytes([3, 2, 0x0C, 0x80])
