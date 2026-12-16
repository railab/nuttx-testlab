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
"""virtio entropy device tests on ``/dev/random`` and ``/dev/random1``.

Each of the two devices takes its bytes from a host file
(``-object rng-random,filename=``, ``testenv/virtio-blk-rng.sh``), so
the bytes the device gave are known: every ``read()`` on the node must
return a run of its file.  One device is rate limited (``max-bytes``
per ``period``): it fills less than the buffer it is given.

``fstl rand`` prints, for every ``read()``, the length, a checksum and
the first bytes, and whether the buffer behind the returned bytes was
left alone.  Expectations come from the VIRTIO 1.2 entropy device
section and POSIX ``read()``.
"""

import re
from typing import Dict, List, NamedTuple, Optional

import pytest
from _fs_common import core
from _virtio_common import crc32, host_file

pytestmark = [
    pytest.mark.dep_config("CONFIG_DRIVERS_VIRTIO_RNG"),
    pytest.mark.cmd_check("fstl_main"),
]

DEVICES = ("/dev/random", "/dev/random1")
FREE = "rng0.bin"  # entropy file of the device without a rate limit
LIMITED = "rng1.bin"  # entropy file of the rate limited device
HEAD = 16
VERDICT_RE = r"fstl: (PASS|FAIL) rand [^\r\n]*(?=[\r\n])"
READ_RE = (
    r"fstl: rand t=(\d+) i=(\d+) ret=(\d+) crc=([0-9a-f]{8}) "
    r"head=([0-9a-f]+) tail=(\d)"
)

_NODES: Dict[str, str] = {}
_STREAMS: Dict[str, bytes] = {}


class Read(NamedTuple):
    """One ``read()`` call of ``fstl rand``."""

    thread: int
    length: int
    crc: int
    head: bytes
    tail_kept: bool


def _stream(name: str) -> bytes:
    """Return the content of an entropy file.

    :param name: ``FREE`` or ``LIMITED``
    :return: the bytes the device hands out, in order
    """
    if name not in _STREAMS:
        _STREAMS[name] = host_file(name).read_bytes()
    return _STREAMS[name]


def _rand(dev: str, size: int, count: int = 1, threads: int = 1) -> List[Read]:
    """Run ``fstl rand`` and return its ``read()`` calls.

    :param dev: device node
    :param size: bytes asked for by each ``read()``
    :param count: ``read()`` calls of each thread
    :param threads: reading threads
    :return: the calls, in the order they were printed
    """
    ret = core().sendCommandReadUntilPattern(
        f"fstl rand {dev} {size} {count} -n {threads}",
        pattern=VERDICT_RE,
        timeout=60,
    )
    out = str(ret.output)
    verdict = re.search(VERDICT_RE, out)
    assert verdict and verdict.group(1) == "PASS", out
    reads = [
        Read(int(t), int(n), int(crc, 16), bytes.fromhex(head), tail == "1")
        for t, _, n, crc, head, tail in re.findall(READ_RE, out)
    ]
    assert len(reads) == count * threads, out
    for read in reads:
        assert 1 <= read.length <= size, read
        assert read.tail_kept, read
    return reads


def _locate(name: str, read: Read, start: int = 0) -> Optional[int]:
    """Find the bytes of one ``read()`` in an entropy file.

    :param name: ``FREE`` or ``LIMITED``
    :param read: the call
    :param start: offset to search from
    :return: offset of the run, None if the file does not hold it
    """
    stream = _stream(name)
    assert read.length >= HEAD, read
    offset = stream.find(read.head, start)
    while offset >= 0:
        if crc32(stream[offset : offset + read.length]) == read.crc:
            return offset
        offset = stream.find(read.head, offset + 1)
    return None


@pytest.fixture(scope="module")
def nodes() -> Dict[str, str]:
    """Find which device node reads which entropy file.

    :return: device node by entropy file name
    """
    if not _NODES:
        for dev in DEVICES:
            read = _rand(dev, 64)[0]
            for name in (FREE, LIMITED):
                if read.length >= HEAD and _locate(name, read) is not None:
                    _NODES[name] = dev
    assert set(_NODES) == {FREE, LIMITED}, _NODES
    return _NODES


def _max_bytes() -> int:
    """Return the rate limit of the limited device.

    :return: ``max-bytes`` of the QEMU arguments
    """
    found = re.search(r"max-bytes=(\d+)", str(core().conf.exec_args))
    assert found
    return int(found.group(1))


@pytest.mark.parametrize("size", [1, 7, 16, 512, 4096, 65536])
def test_virtio_rng_read_sizes(nodes: Dict[str, str], size: int) -> None:
    """``read()`` returns bytes of the device, at most as many as asked.

    VIRTIO 1.2, 5.4.6.2: "The device MUST place one or more random bytes
    into the buffer, but it MAY use less than the entire buffer length."
    5.4.6.1: "The driver MUST examine the length written by the device
    to determine how many random bytes were received."  POSIX
    ``read()``: "Upon successful completion, these functions shall
    return a non-negative integer indicating the number of bytes
    actually read."  The returned bytes are a run of the entropy file;
    the buffer behind them is not changed.

    :param nodes: device node by entropy file name
    :param size: bytes to ask for
    """
    read = _rand(nodes[FREE], size)[0]
    if read.length >= HEAD:
        assert _locate(FREE, read) is not None, read


def test_virtio_rng_partial_buffer(nodes: Dict[str, str]) -> None:
    """A buffer the device fills only in part gives a short ``read()``.

    VIRTIO 1.2, 5.4.6.2: the device "MAY use less than the entire buffer
    length."  5.4.6.1: "The driver MUST examine the length written by
    the device to determine how many random bytes were received."  The
    rate limited device writes at most ``max-bytes`` into one buffer:
    ``read()`` returns that many bytes, a run of the entropy file, and
    later calls return later runs.

    :param nodes: device node by entropy file name
    """
    reads = _rand(nodes[LIMITED], 1024, count=4)
    end = 0
    for read in reads:
        assert read.length <= _max_bytes(), read
        offset = _locate(LIMITED, read, end)
        assert offset is not None, (read, end)
        end = offset + read.length


def test_virtio_rng_two_readers(nodes: Dict[str, str]) -> None:
    """Two threads reading at once each get their own device bytes.

    VIRTIO 1.2, 5.4.6: "When the driver requires random bytes, it places
    the descriptor of one or more buffers in the queue."  5.4.6.1: "The
    driver MUST examine the length written by the device to determine
    how many random bytes were received."  Every ``read()`` of both
    threads returns a run of the entropy file with its own length; no
    two calls return the same bytes and each thread gets later runs
    with later calls.

    :param nodes: device node by entropy file name
    """
    reads = _rand(nodes[LIMITED], 256, count=6, threads=2)
    assert {read.thread for read in reads} == {0, 1}, reads
    runs = []
    last = {0: 0, 1: 0}
    for read in reads:
        assert read.length >= HEAD, read
        offset = _locate(LIMITED, read, last[read.thread])
        assert offset is not None, (read, last)
        last[read.thread] = offset + read.length
        runs.append((offset, offset + read.length))
    runs.sort()
    for (_, end), (start, _) in zip(runs, runs[1:]):
        assert end <= start, runs
