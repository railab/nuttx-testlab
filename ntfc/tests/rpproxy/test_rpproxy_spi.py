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

"""RPMsg SPI proxy tests.

Node 1 sends ``SPIIOC_TRANSFER`` (``spitl``) to ``/dev/spi0``, the proxy
of node 0's VirtIO SPI controller, whose MISO is wired to MOSI
(``_vhost_user.py``); the device logs every transfer head.

``Documentation/os/drivers/special/spi.rst``, RPMsg SPI: the client is a
normal ``struct spi_dev_s`` over the server's controller, so chip select,
mode, word size and frequency of ``spi_transfer.h`` reach the device as
the VIRTIO 1.3 SPI controller section encodes them.
"""

import re
from typing import Iterator, List, Tuple

import pytest
from _rpmsg_common import run
from _vhost_user import VhostCtl

VERDICT_RE = r"spitl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"


@pytest.fixture
def ctl(proxies: None) -> Iterator[VhostCtl]:
    """Connect to the SPI device back-end with an empty request log.

    :param proxies: proxies registered
    :return: control client
    """
    client = VhostCtl(device="spi")
    client("clear")
    yield client
    client.close()


def _spitl(args: str) -> Tuple[str, List[str]]:
    """Run ``spitl`` on node 1.

    :param args: spitl arguments
    :return: verdict line, one hex string per transfer that read
    """
    out = run(1, f"spitl {args}")
    found = re.search(VERDICT_RE, out)
    assert found, out
    return found.group(0), re.findall(r"spitl: rx\d=([0-9a-f]*)", out)


def test_rpproxy_spi_full_duplex(ctl: VhostCtl) -> None:
    """Exchange 64 bytes from the other core.

    ``spi.h``, ``SPI_EXCHANGE``: "Exchange a block of data on SPI".
    """
    data = bytes((i * 11 + 1) & 0xFF for i in range(64))
    verdict, rx = _spitl(f"-x {data.hex()}")
    assert verdict == "spitl: PASS"
    assert rx == [data.hex()]
    (head,) = ctl("log")
    assert head["tx"] == data.hex() and head["rxlen"] == 64


def test_rpproxy_spi_half_duplex_write(ctl: VhostCtl) -> None:
    """Send three bytes without reading.

    ``spi_transfer.h``, ``struct spi_trans_s``: a NULL ``rxbuffer``
    receives nothing.
    """
    verdict, rx = _spitl("-w 5a5b5c")
    assert verdict == "spitl: PASS" and rx == []
    (head,) = ctl("log")
    assert head["tx"] == "5a5b5c" and head["rxlen"] == 0


def test_rpproxy_spi_half_duplex_read(ctl: VhostCtl) -> None:
    """Read four bytes without sending.

    ``spi_transfer.h``, ``struct spi_trans_s``: a NULL ``txbuffer`` sends
    nothing; the device answers a read with ``i * 7 + 1``.
    """
    verdict, rx = _spitl("-r 4")
    assert verdict == "spitl: PASS"
    assert rx == [bytes((i * 7 + 1) & 0xFF for i in range(4)).hex()]
    (head,) = ctl("log")
    assert head["tx"] == "" and head["rxlen"] == 4


def test_rpproxy_spi_transfer_params(ctl: VhostCtl) -> None:
    """Use chip select 1, mode 3, 16-bit words at 2 MHz.

    VIRTIO 1.3 transfer head: ``chip_select_id``, ``bits_per_word``,
    ``mode`` (bit 0 CPHA, bit 1 CPOL) and ``freq``; ``spi.h``:
    SPIDEV_MODE3 is "CPOL=1 CPHA=1".
    """
    verdict, rx = _spitl("-c 1 -m 3 -b 16 -f 2000000 -x 11223344")
    assert verdict == "spitl: PASS" and rx == ["11223344"]
    (head,) = ctl("log")
    assert head["cs"] == 1
    assert head["bits"] == 16
    assert head["mode"] & 3 == 3
    assert head["freq"] == 2000000


def test_rpproxy_spi_sequence(ctl: VhostCtl) -> None:
    """Run a sequence of a write, a full-duplex and a read transfer.

    ``spi_transfer.h``: ``struct spi_sequence_s`` is "a sequence of SPI
    transfers", each with its own buffers, and ``deselect`` is
    "De-select after transfer".
    """
    verdict, rx = _spitl("-w a1a2 -x b1b2b3 -r 2")
    assert verdict == "spitl: PASS"
    assert rx == ["b1b2b3", "0108"]
    heads = ctl("log")
    assert [h["tx"] for h in heads] == ["a1a2", "b1b2b3", ""]
    assert [h["cs_change"] for h in heads[:2]] == [1, 1]
