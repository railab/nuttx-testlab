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


"""virtio I2C device (vhost) tests between two NuttX nodes.

Node 1 is the virtio device: ``DRIVERS_VHOST_I2C`` exports its
``/dev/i2c0`` over rptun on shared memory. Node 0 is the driver side
with the standard virtio I2C driver. Node 1's ``/dev/i2c0`` is in turn
the emulated adapter of ``_vhost_user.py`` (EEPROMs at 7-bit address
0x50 and 10-bit 0x2a5), whose request log shows what reached the bus.
``i2ctl`` runs on node 0.

Expectations come from the VIRTIO 1.4 I2C adapter device section.
"""

import re
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from _rpmsg_common import core
from _vhost_user import VhostCtl

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_I2CTL"),
    pytest.mark.cmd_check("i2ctl_main"),
]

TIMEOUT = 20
VERDICT_RE = r"i2ctl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"

EEPROM = 0x50
ABSENT = 0x51
EEPROM10 = 0x2A5

FLAGS_M_RD = 1 << 1


@pytest.fixture
def ctl() -> Iterator[VhostCtl]:
    """Connect to node 1's device back-end with an empty request log.

    :return: control client
    """
    client = VhostCtl(1)
    client("clear")
    yield client
    client.close()


def _i2ctl(args: str) -> Tuple[str, List[str]]:
    """Run ``i2ctl`` on node 0 and return its verdict and the bytes read.

    :param args: i2ctl arguments
    :return: verdict line, one hex string per read message
    """
    ret = core(0).sendCommandReadUntilPattern(
        f"i2ctl {args}", pattern=VERDICT_RE, timeout=TIMEOUT
    )
    out = str(ret.output)
    found = re.search(VERDICT_RE, out)
    assert found, out
    return found.group(0), re.findall(r"i2ctl: rx=([0-9a-f]*)", out)


def _bus(log: List[Dict[str, Any]]) -> List[Tuple[int, int, int, str]]:
    """Reduce the request log to what was on the bus.

    :param log: device request log
    :return: address field, direction bit, length and data per request
    """
    return [
        (r["addr"], r["flags"] & FLAGS_M_RD, r["len"], r["data"]) for r in log
    ]


def test_vhost_i2c_registered() -> None:
    """The exported adapter appears on the driver node.

    VIRTIO 1.4, I2C Adapter Device: "virtio-i2c is a virtual I2C adapter
    device." Node 0 has no other I2C bus, so ``/dev/i2c0`` is node 1's.
    """
    ret = core(0).sendCommandReadUntilPattern(
        "ls /dev", pattern=r"nsh> ", timeout=TIMEOUT
    )
    out = str(ret.output)
    assert re.search(r"\bi2c0\b", out), out


@pytest.mark.parametrize("length", [1, 4, 63])
def test_vhost_i2c_write(ctl: VhostCtl, length: int) -> None:
    """A write reaches the bus with its address and data.

    VIRTIO 1.4: "A driver, for a write request, puts the data to be
    written to the device into the buf"; "A device MUST not change the
    value of the buf for a write request."

    :param ctl: control client of node 1
    :param length: data bytes after the EEPROM word address
    """
    data = bytes((i * 5 + length) & 0xFF for i in range(length))
    verdict, _ = _i2ctl(f"-a {EEPROM:#x} -w 10{data.hex()}")
    assert verdict == "i2ctl: PASS"
    want = (EEPROM << 1, 0, length + 1, "10" + data.hex())
    assert _bus(ctl("log")) == [want]
    rom = bytes.fromhex(ctl("mem", addr=EEPROM))
    assert rom[0x10 : 0x10 + length] == data


@pytest.mark.parametrize("length", [1, 3, 64])
def test_vhost_i2c_write_read(ctl: VhostCtl, length: int) -> None:
    """A write-read returns the device's data to the driver node.

    VIRTIO 1.4: "A device MUST place one I2C segment of the ``length of
    buf'', for the read request, into the buf according the driver's
    request."; "A device MUST guarantee the requests in the virtqueue
    being processed in order".

    :param ctl: control client of node 1
    :param length: bytes to read
    """
    rom = bytes((i * 7 + 3) & 0xFF for i in range(256))
    ctl("setmem", addr=EEPROM, data=rom.hex())
    verdict, rx = _i2ctl(f"-a {EEPROM:#x} -w 40 -r {length}")
    assert verdict == "i2ctl: PASS"
    assert rx == [rom[0x40 : 0x40 + length].hex()]
    assert _bus(ctl("log")) == [
        (EEPROM << 1, 0, 1, "40"),
        (EEPROM << 1, FLAGS_M_RD, length, ""),
    ]


def test_vhost_i2c_zero_length(ctl: VhostCtl) -> None:
    """A zero-length write reaches the bus without a data buffer.

    VIRTIO 1.4: "The buf is optional and will not be present for a
    zero-length request, like the SMBus "Quick" command."; "A device
    MUST offer the VIRTIO_I2C_F_ZERO_LENGTH_REQUEST feature".

    :param ctl: control client of node 1
    """
    verdict, _ = _i2ctl(f"-a {EEPROM:#x} -z")
    assert verdict == "i2ctl: PASS"
    log = ctl("log")
    assert _bus(log) == [(EEPROM << 1, 0, 0, "")]
    assert (log[0]["readable"], log[0]["writable"]) == (1, 1)


def test_vhost_i2c_ten_bit_address(ctl: VhostCtl) -> None:
    """A 10-bit address keeps its encoding across the bridge.

    VIRTIO 1.4, ``addr`` for the 10-bit address mode: A7 ... A0 in bits
    15 ... 8, 1 1 1 1 0 in bits 7 ... 3, A9 A8 in bits 2 ... 1, bit 0
    zero; "A device MUST NOT change the value of addr, and reserved bits of
    flags."

    :param ctl: control client of node 1
    """
    rom = bytes((i * 3) & 0xFF for i in range(256))
    ctl("setmem", addr=0x8000 | EEPROM10, data=rom.hex())
    verdict, rx = _i2ctl(f"-a {EEPROM10:#x} -T -w 20 -r 2")
    assert verdict == "i2ctl: PASS"
    assert rx == [rom[0x20:0x22].hex()]
    field = (EEPROM10 & 0xFF) << 8 | 0xF0 | (EEPROM10 >> 8) << 1
    assert [r["addr"] for r in ctl("log")] == [field, field]


@pytest.mark.parametrize("args", ["-w 0001", "-r 4", "-w 00 -r 1", "-z"])
def test_vhost_i2c_error(ctl: VhostCtl, args: str) -> None:
    """An error on the exported bus fails the driver node's transfer.

    VIRTIO 1.4: the device writes "either VIRTIO_I2C_MSG_OK for success
    or VIRTIO_I2C_MSG_ERR for error"; "a device MUST set the status of
    the first failed request to be VIRTIO_I2C_MSG_ERR". No device
    answers the address; the next transfer works.

    :param ctl: control client of node 1
    :param args: i2ctl messages
    """
    verdict, rx = _i2ctl(f"-a {ABSENT:#x} {args}")
    assert verdict.startswith("i2ctl: FAIL errno="), verdict
    assert rx == []
    assert ctl("log")[0]["addr"] == ABSENT << 1
    verdict, _ = _i2ctl(f"-a {EEPROM:#x} -w 00 -r 1")
    assert verdict == "i2ctl: PASS"


def test_vhost_i2c_many_requests(ctl: VhostCtl) -> None:
    """More requests than the queue holds are all processed in order.

    VIRTIO 1.4: "The requests in the virtqueue are both queued and
    processed in order." The queue has 8 entries.

    :param ctl: control client of node 1
    """
    for i in range(12):
        verdict, rx = _i2ctl(f"-a {EEPROM:#x} -w {i:02x}{i + 0x60:02x}")
        assert verdict == "i2ctl: PASS"
        verdict, rx = _i2ctl(f"-a {EEPROM:#x} -w {i:02x} -r 1")
        assert verdict == "i2ctl: PASS"
        assert rx == [f"{i + 0x60:02x}"]
    assert len(ctl("log")) == 36
