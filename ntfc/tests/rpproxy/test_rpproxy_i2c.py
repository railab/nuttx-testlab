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

"""RPMsg I2C proxy tests.

Node 1 sends ``I2CIOC_TRANSFER`` (``i2ctl``) to ``/dev/i2c0``, the proxy
of node 0's VirtIO I2C bus; the device behind it (``_vhost_user.py``)
logs what arrives.

``Documentation/os/drivers/special/i2c.rst``, RPMsg I2C: the client is "a
normal struct i2c_master_s instance", and transfers carry "each NuttX
struct i2c_msg_s with its address, flags, and frequency"; the VIRTIO 1.3
I2C adapter section defines what the device sees of them.
"""

import errno
import re
from typing import Iterator, List, Tuple

import pytest
from _rpmsg_common import run
from _vhost_user import VhostCtl

VERDICT_RE = r"i2ctl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"

EEPROM = 0x50
ABSENT = 0x51
EEPROM10 = 0x2A5
FLAGS_FAIL_NEXT = 1 << 0
FLAGS_M_RD = 1 << 1


@pytest.fixture
def ctl(proxies: None) -> Iterator[VhostCtl]:
    """Connect to the I2C device back-end with an empty request log.

    :param proxies: proxies registered
    :return: control client
    """
    client = VhostCtl(device="i2c")
    client("clear")
    yield client
    client.close()


def _i2ctl(node: int, args: str) -> Tuple[str, List[str]]:
    """Run ``i2ctl`` on a node.

    :param node: product index
    :param args: i2ctl arguments
    :return: verdict line, one hex string per read message
    """
    out = run(node, f"i2ctl {args}")
    found = re.search(VERDICT_RE, out)
    assert found, out
    return found.group(0), re.findall(r"i2ctl: rx=([0-9a-f]*)", out)


def test_rpproxy_i2c_write(ctl: VhostCtl) -> None:
    """Write 63 bytes into the EEPROM from the other core.

    ``i2c_master.h``, ``I2C_TRANSFER``: "Perform a sequence of I2C
    transfers"; the one write message reaches the device unchanged.
    """
    data = bytes([0x10]) + bytes(range(100, 162))
    verdict, _ = _i2ctl(1, f"-a {EEPROM:#x} -w {data.hex()}")
    assert verdict == "i2ctl: PASS"
    (req,) = ctl("log")
    assert req["addr"] == EEPROM << 1
    assert req["flags"] == 0
    assert req["data"] == data.hex()
    rom = bytes.fromhex(ctl("mem", addr=EEPROM))
    assert rom[0x10:0x4E] == data[1:]


def test_rpproxy_i2c_write_read(ctl: VhostCtl) -> None:
    """Read 64 EEPROM bytes with one write-read transfer.

    Both messages stay one transfer: the device gets them grouped with
    VIRTIO_I2C_FLAGS_FAIL_NEXT (VIRTIO 1.3, "write-read requests").
    """
    rom = bytes((i * 5 + 3) & 0xFF for i in range(256))
    ctl("setmem", addr=EEPROM, data=rom.hex())
    verdict, rx = _i2ctl(1, f"-a {EEPROM:#x} -w 40 -r 64")
    assert verdict == "i2ctl: PASS"
    assert rx == [rom[0x40:0x80].hex()]
    write, read = ctl("log")
    assert write["flags"] == FLAGS_FAIL_NEXT
    assert read["flags"] == FLAGS_M_RD
    assert read["len"] == 64


def test_rpproxy_i2c_ten_bit_address(ctl: VhostCtl) -> None:
    """Read from the 10-bit EEPROM, ``I2C_M_TEN`` set.

    VIRTIO 1.3, 10-bit ``addr``: A7 ... A0 in bits 15 ... 8, 1 1 1 1 0
    in bits 7 ... 3, A9 A8 in bits 2 ... 1.
    """
    rom = bytes((i * 3) & 0xFF for i in range(256))
    ctl("setmem", addr=0x8000 | EEPROM10, data=rom.hex())
    verdict, rx = _i2ctl(1, f"-a {EEPROM10:#x} -T -w 20 -r 2")
    assert verdict == "i2ctl: PASS"
    assert rx == [rom[0x20:0x22].hex()]
    field = (EEPROM10 & 0xFF) << 8 | 0xF0 | (EEPROM10 >> 8) << 1
    assert [r["addr"] for r in ctl("log")] == [field, field]


def test_rpproxy_i2c_absent_device(ctl: VhostCtl) -> None:
    """Write to an address no device answers.

    ``i2c_master.h``, ``I2C_TRANSFER``: "a negated errno value on
    failure". The proxy is "a normal struct i2c_master_s", so the caller
    gets the errno it gets on the core that owns the bus, and the next
    transfer works.
    """
    local, _ = _i2ctl(0, f"-a {ABSENT:#x} -w 0001")
    remote, _ = _i2ctl(1, f"-a {ABSENT:#x} -w 0001")
    assert local.startswith("i2ctl: FAIL errno="), local
    assert remote == local
    assert remote != f"i2ctl: FAIL errno={errno.ETIMEDOUT}"
    verdict, _ = _i2ctl(1, f"-a {EEPROM:#x} -w 00")
    assert verdict == "i2ctl: PASS"
