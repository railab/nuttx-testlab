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


"""virtio SPI device (vhost) tests between two NuttX nodes.

Node 1 is the virtio device: ``DRIVERS_VHOST_SPI`` exports its
``/dev/spi0`` over rptun on shared memory. Node 0 is the driver side
with the standard virtio SPI driver. Node 1's ``/dev/spi0`` is in turn
the emulated controller of ``_vhost_user.py`` (two chip selects, 8 and
16 bit words, MISO wired to MOSI), whose log shows what reached the
bus. ``spitl`` runs on node 0.

Expectations come from the VIRTIO 1.4 SPI controller device section.
"""

import re
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from _rpmsg_common import core
from _vhost_user import VhostCtl

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_SPITL"),
    pytest.mark.cmd_check("spitl_main"),
]

TIMEOUT = 20
VERDICT_RE = r"spitl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"
TRANS_ERR = 2

CS_BUG = (
    "drivers/vhost/vhost-spi.c: virtio_spi_decode() does not check "
    "chip_select_id and the config rptun_ivshmem.c publishes is all zero; "
    "chip select 3 of a 2-chip-select bus is run on the previous chip "
    "select (virtio-spi.c virtio_spi_select() ignores it) and returns OK"
)
BITS_BUG = (
    "drivers/vhost/vhost-spi.c: virtio_spi_decode() does not check "
    "bits_per_word and the published bits_per_word_mask is 0; 12-bit "
    "words on an 8/16-bit bus are clocked with the previous size, half "
    "the bytes are sent and the result is OK"
)


class KnownBugError(Exception):
    """A result matched the signature of a known upstream bug."""


@pytest.fixture
def ctl() -> Iterator[VhostCtl]:
    """Connect to node 1's device back-end with an empty request log.

    :return: control client
    """
    client = VhostCtl(1)
    client("clear")
    yield client
    client.close()


def _spitl(args: str) -> Tuple[str, List[str]]:
    """Run ``spitl`` on node 0 and return its verdict and the bytes read.

    :param args: spitl arguments
    :return: verdict line, one hex string per transfer that read
    """
    ret = core(0).sendCommandReadUntilPattern(
        f"spitl {args}", pattern=VERDICT_RE, timeout=TIMEOUT
    )
    out = str(ret.output)
    found = re.search(VERDICT_RE, out)
    assert found, out
    return found.group(0), re.findall(r"spitl: rx\d=([0-9a-f]*)", out)


def _bus(log: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
    """Reduce the request log to the data of each transfer.

    :param log: device request log
    :return: bytes sent and number of bytes received per transfer
    """
    return [(h["tx"], h["rxlen"]) for h in log]


def test_vhost_spi_registered() -> None:
    """The exported controller appears on the driver node.

    VIRTIO 1.4: "The Virtio SPI (Serial Peripheral Interface) device is a
    virtual SPI controller". Node 0 has no other SPI bus, so
    ``/dev/spi0`` is node 1's.
    """
    ret = core(0).sendCommandReadUntilPattern(
        "ls /dev", pattern=r"nsh> ", timeout=TIMEOUT
    )
    out = str(ret.output)
    assert re.search(r"\bspi0\b", out), out


@pytest.mark.parametrize("length", [1, 5, 64])
def test_vhost_spi_full_duplex(ctl: VhostCtl, length: int) -> None:
    """A full-duplex transfer sends and returns the same number of bytes.

    VIRTIO 1.4: "The Virtio SPI device MUST NOT change the data in
    tx_buf."; "For half-duplex read and full-duplex transfer, rx_buf is
    filled by the Virtio SPI device".

    :param ctl: control client of node 1
    :param length: transfer length in bytes
    """
    data = bytes((i * 11 + length) & 0xFF for i in range(length)).hex()
    verdict, rx = _spitl(f"-x {data}")
    assert verdict == "spitl: PASS"
    assert rx == [data]
    assert _bus(ctl("log")) == [(data, length)]


def test_vhost_spi_half_duplex(ctl: VhostCtl) -> None:
    """A write only sends and a read only receives.

    VIRTIO 1.4: "virtio-spi supports three transfer types: half-duplex
    read; half-duplex write; full-duplex transfer."

    :param ctl: control client of node 1
    """
    verdict, rx = _spitl("-w 5a5b5c")
    assert verdict == "spitl: PASS" and rx == []
    verdict, rx = _spitl("-r 4")
    assert verdict == "spitl: PASS"
    assert rx == [bytes((i * 7 + 1) & 0xFF for i in range(4)).hex()]
    assert _bus(ctl("log")) == [("5a5b5c", 0), ("", 4)]


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_vhost_spi_mode(ctl: VhostCtl, mode: int) -> None:
    """The clock mode, chip select, rate and word size reach the bus.

    VIRTIO 1.4 transfer head: ``chip_select_id`` "indicates the
    chipselect index to use", ``bits_per_word`` "the number of bits in
    each SPI transfer word", ``mode`` "bit 0: CPHA", "bit 1: CPOL",
    ``freq`` "the SPI transfer speed in Hz". SPI mode numbers are
    CPOL * 2 + CPHA.

    :param ctl: control client of node 1
    :param mode: SPI mode
    """
    verdict, rx = _spitl(f"-c 1 -m {mode} -b 16 -f 2000000 -x 11223344")
    assert verdict == "spitl: PASS" and rx == ["11223344"]
    (head,) = ctl("log")
    assert head["cs"] == 1
    assert head["bits"] == 16
    assert head["mode"] & 3 == (mode >> 1) << 1 | (mode & 1)
    assert head["freq"] == 2000000


def test_vhost_spi_two_transfers(ctl: VhostCtl) -> None:
    """Two transfers of one sequence reach the bus in order.

    VIRTIO 1.4: ``cs_change`` "1 means chipselect deasserted then
    asserted again".

    :param ctl: control client of node 1
    """
    verdict, rx = _spitl("-x 0102 -x 0304")
    assert verdict == "spitl: PASS" and rx == ["0102", "0304"]
    log = ctl("log")
    assert _bus(log) == [("0102", 2), ("0304", 2)]
    assert log[0]["cs_change"] == 1


def test_vhost_spi_transfer_error(ctl: VhostCtl) -> None:
    """A failed transfer on the exported bus fails on the driver node.

    VIRTIO 1.4: "VIRTIO_SPI_TRANS_ERR indicates a transfer error, which
    means that the parameters are all valid but the transfer process
    failed." The next transfer works.

    :param ctl: control client of node 1
    """
    ctl("fail", result=TRANS_ERR)
    verdict, rx = _spitl("-x 0102")
    assert verdict.startswith("spitl: FAIL errno="), verdict
    assert rx == []
    verdict, rx = _spitl("-x 0304")
    assert verdict == "spitl: PASS" and rx == ["0304"]


@pytest.mark.xfail(strict=True, reason=CS_BUG, raises=KnownBugError)
def test_vhost_spi_bad_chip_select(ctl: VhostCtl) -> None:
    """A transfer to a chip select the bus lacks fails.

    VIRTIO 1.4: "The Virtio SPI device MUST verify the parameters in
    struct virtio_spi_transfer_head after receiving the request, and MUST
    set struct virtio_spi_transfer_result as VIRTIO_SPI_PARAM_ERR if not
    all parameters are valid". The exported bus has chip selects 0 and 1.

    :param ctl: control client of node 1
    """
    assert _spitl("-c 1 -x 00")[0] == "spitl: PASS"
    ctl("clear")
    verdict, _ = _spitl("-c 3 -x aabb")
    log = ctl("log")
    if verdict == "spitl: PASS" and [h["cs"] for h in log] == [1]:
        raise KnownBugError(log)
    assert verdict.startswith("spitl: FAIL"), (verdict, log)
    assert log == []


@pytest.mark.xfail(strict=True, reason=BITS_BUG, raises=KnownBugError)
def test_vhost_spi_bad_word_size(ctl: VhostCtl) -> None:
    """A word size the bus lacks fails instead of sending other data.

    VIRTIO 1.4: the device "MUST set struct virtio_spi_transfer_result as
    VIRTIO_SPI_PARAM_ERR if not all parameters are valid or some device
    unsupported features are set". The exported bus has 8 and 16 bit
    words.

    :param ctl: control client of node 1
    """
    assert _spitl("-b 8 -x 00")[0] == "spitl: PASS"
    ctl("clear")
    verdict, _ = _spitl("-b 12 -x 11223344")
    log = ctl("log")
    sent = [(h["bits"], h["tx"]) for h in log]
    if verdict == "spitl: PASS" and sent == [(8, "1122")]:
        raise KnownBugError(log)
    assert verdict.startswith("spitl: FAIL"), (verdict, log)
    assert log == []
