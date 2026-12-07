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
"""virtio block device tests on raw ``/dev/virtblk<n>`` nodes.

Four disks (``testenv/virtio-blk-rng.sh``), each labelled in its first
bytes: ``data`` (plain), ``ro`` (``readonly=on``), ``err`` (QEMU blkdebug
fails reads of sector 100, writes of sector 200 and every flush with
EIO) and ``blk4k`` (4096-byte logical blocks).  ``fstl`` does the I/O on
the node; the test reads and writes the image files on the host.

Expectations come from the VIRTIO 1.2 block device section, POSIX
``read()``, ``write()``, ``close()`` and ``fsync()``, and the NuttX
``struct geometry`` (``include/nuttx/fs/ioctl.h``).
"""

from typing import Dict

import pytest
from _fs_common import fields, fstl, fstl_pass, pattern
from _virtio_common import crc32, host_file

pytestmark = [
    pytest.mark.dep_config("CONFIG_DRIVERS_VIRTIO_BLK"),
    pytest.mark.cmd_check("fstl_main"),
]

SECTOR = 512
LABEL = b"TLBLK:"
IMAGES = ("data", "ro", "err", "blk4k")
READ_BAD = 100  # inject-error.0.sector of the err disk
WRITE_BAD = 200  # inject-error.1.sector of the err disk

CAPACITY_BUG = (
    "drivers/virtio/virtio-blk.c:507: virtio_blk_geometry() gives the "
    "config capacity, a count of 512-byte sectors, as geo_nsectors next "
    "to geo_sectorsize = blk_size: a device with 4096-byte blocks is "
    "reported eight times its size"
)
READ_ONLY_BUG = (
    "drivers/virtio/virtio-blk.c:506: virtio_blk_geometry() sets "
    "geo_writeenabled although the device offers VIRTIO_BLK_F_RO: the "
    "device opens for writing and only the write fails (EPERM)"
)

_DISKS: Dict[str, str] = {}


class KnownBugError(Exception):
    """A result matched the signature of a known upstream bug."""


@pytest.fixture(scope="module")
def disks() -> Dict[str, str]:
    """Find the device node of every disk by its label.

    :return: device node by image name
    """
    if not _DISKS:
        for minor in range(len(IMAGES)):
            dev = f"/dev/virtblk{minor}"
            got = fstl_pass(f"devrd {dev} 0 {SECTOR} OK")
            head = bytes.fromhex(got["head"])
            assert head.startswith(LABEL), (dev, head)
            _DISKS[head[len(LABEL) :].rstrip(b"\0").decode()] = dev
    assert set(_DISKS) == set(IMAGES), _DISKS
    return _DISKS


def _image_read(name: str, offset: int, length: int) -> bytes:
    """Read from a disk image on the host.

    :param name: image name
    :param offset: byte offset
    :param length: number of bytes
    :return: image content
    """
    with open(host_file(f"{name}.img"), "rb") as image:
        image.seek(offset)
        return image.read(length)


def _image_write(name: str, offset: int, data: bytes) -> None:
    """Write to a disk image on the host.

    :param name: image name
    :param offset: byte offset
    :param data: bytes to write
    """
    with open(host_file(f"{name}.img"), "r+b") as image:
        image.seek(offset)
        image.write(data)


def _read_ok(dev: str, name: str, offset: int, length: int) -> None:
    """Read from the node and compare with the host image.

    :param dev: device node
    :param name: image name
    :param offset: byte offset
    :param length: number of bytes
    """
    got = fstl_pass(f"devrd {dev} {offset} {length} OK")
    assert int(got["ret"]) == length, got
    want = _image_read(name, offset, length)
    assert int(got["crc"], 16) == crc32(want), got


@pytest.mark.parametrize(
    "name",
    [
        "data",
        pytest.param(
            "blk4k",
            marks=pytest.mark.xfail(
                strict=True, reason=CAPACITY_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_virtio_blk_capacity(disks: Dict[str, str], name: str) -> None:
    """The geometry gives the size of the host image.

    VIRTIO 1.2, 5.2.4: "The capacity of the device (expressed in 512-byte
    sectors) is always present."  5.2.5: "If the VIRTIO_BLK_F_BLK_SIZE
    feature is negotiated, blk_size can be read to determine the optimal
    sector size for the driver to use. This does not affect the units
    used in the protocol (always 512 bytes)".  NuttX ``struct geometry``:
    ``geo_nsectors`` "Number of sectors on the device",
    ``geo_sectorsize`` "Size of one sector".  The last 512 bytes of the
    device are the last 512 bytes of the image.

    :param disks: device node by image name
    :param name: ``data`` (512-byte blocks) or ``blk4k`` (4096-byte)
    """
    size = host_file(f"{name}.img").stat().st_size
    data = pattern(size - SECTOR, SECTOR, seed=11)
    _image_write(name, size - SECTOR, data)
    _read_ok(disks[name], name, size - SECTOR, SECTOR)
    geo = fstl_pass(f"geom {disks[name]}")
    nsectors, sectorsize = int(geo["nsectors"]), int(geo["sectorsize"])
    if sectorsize != SECTOR and nsectors * SECTOR == size:
        raise KnownBugError(geo)
    assert nsectors * sectorsize == size, geo


def test_virtio_blk_read_only_write(disks: Dict[str, str]) -> None:
    """A write to a read-only device fails and changes nothing.

    VIRTIO 1.2, 5.2.5: "If the VIRTIO_BLK_F_RO feature is set by the
    device, any write requests will fail."  5.2.6.2: "A device MUST set
    the status byte to VIRTIO_BLK_S_IOERR for a write request if the
    VIRTIO_BLK_F_RO feature if offered, and MUST NOT write any data."
    The write must not be reported as done; the device stays readable.

    :param disks: device node by image name
    """
    dev = disks["ro"]
    before = _image_read("ro", 0, 16 * SECTOR)
    got = fields(fstl(f"devwr {dev} {8 * SECTOR} {SECTOR} open EACCES -s 5"))
    assert got["stage"] != "done" and got["errno"] != "OK", got
    assert _image_read("ro", 0, 16 * SECTOR) == before
    _read_ok(dev, "ro", 0, SECTOR)


@pytest.mark.xfail(strict=True, reason=READ_ONLY_BUG, raises=KnownBugError)
def test_virtio_blk_read_only_geometry(disks: Dict[str, str]) -> None:
    """A read-only device is not write-enabled and not opened to write.

    VIRTIO 1.2, 5.2.6.1: "A driver SHOULD accept the VIRTIO_BLK_F_RO
    feature if offered."  NuttX ``struct geometry``: ``geo_writeenabled``
    "true: It is okay to write to this device"; ``open()`` of a block
    device that is not write-enabled fails with EACCES for writing.

    :param disks: device node by image name
    """
    dev = disks["ro"]
    assert int(fstl_pass(f"geom {disks['data']}")["writeenabled"]) == 1
    got = fields(fstl(f"devwr {dev} {8 * SECTOR} {SECTOR} open EACCES"))
    result = (got["stage"], got["errno"])
    enabled = int(fstl_pass(f"geom {dev}")["writeenabled"])
    if enabled == 1 and result == ("write", "EPERM"):
        raise KnownBugError(got)
    assert enabled == 0
    assert result == ("open", "EACCES"), got


def test_virtio_blk_read_error(disks: Dict[str, str]) -> None:
    """A read the device fails gives EIO; other sectors still read.

    VIRTIO 1.2, 5.2.6: "The final status byte is written by the device:
    either VIRTIO_BLK_S_OK for success, VIRTIO_BLK_S_IOERR for device or
    driver error or VIRTIO_BLK_S_UNSUPP for a request unsupported by
    device".  POSIX ``read()``: "[EIO] A physical I/O error has
    occurred."  A read that spans the bad sector gives EIO or only the
    bytes before it.

    :param disks: device node by image name
    """
    dev = disks["err"]
    first = READ_BAD - 4
    _image_write("err", first * SECTOR, pattern(first * SECTOR, 8 * SECTOR, 3))
    _read_ok(dev, "err", (READ_BAD - 1) * SECTOR, SECTOR)
    got = fstl_pass(f"devrd {dev} {READ_BAD * SECTOR} {SECTOR} EIO")
    assert int(got["ret"]) == 0, got
    _read_ok(dev, "err", (READ_BAD + 1) * SECTOR, SECTOR)
    span = fields(fstl(f"devrd {dev} {first * SECTOR} {8 * SECTOR} EIO"))
    if span["errno"] == "OK":
        length = int(span["ret"])
        assert 0 < length <= 4 * SECTOR, span
        want = _image_read("err", first * SECTOR, length)
        assert int(span["crc"], 16) == crc32(want), span
    else:
        assert span["errno"] == "EIO", span
    _read_ok(dev, "err", first * SECTOR, 4 * SECTOR)


def test_virtio_blk_write_error(disks: Dict[str, str]) -> None:
    """A write the device fails gives EIO; other sectors still write.

    VIRTIO 1.2, 5.2.6: the status byte is "VIRTIO_BLK_S_IOERR for device
    or driver error".  POSIX ``write()``: "[EIO] A physical I/O error
    has occurred."; ``close()``: "[EIO] An I/O error occurred while
    reading from or writing to the file system."  The failed sector
    keeps its content, the next sector takes the data.

    :param disks: device node by image name
    """
    dev = disks["err"]
    bad = WRITE_BAD * SECTOR
    before = _image_read("err", bad, SECTOR)
    got = fields(fstl(f"devwr {dev} {bad} {SECTOR} write EIO -s 7"))
    assert got["stage"] in ("write", "close"), got
    assert got["errno"] == "EIO", got
    assert _image_read("err", bad, SECTOR) == before
    fstl_pass(f"devwr {dev} {bad + SECTOR} {SECTOR} done OK -s 8")
    want = pattern(bad + SECTOR, SECTOR, seed=8)
    assert _image_read("err", bad + SECTOR, SECTOR) == want
    _read_ok(dev, "err", bad + SECTOR, SECTOR)


def test_virtio_blk_flush(disks: Dict[str, str]) -> None:
    """``fsync()`` flushes the device and reports a failed flush.

    VIRTIO 1.2, 5.2.5.1: "If VIRTIO_BLK_F_CONFIG_WCE was not negotiated
    but VIRTIO_BLK_F_FLUSH was, the driver SHOULD assume presence of a
    writeback cache."  POSIX ``fsync()``: "The fsync() function shall
    not return until the system has completed that action or until an
    error is detected." and "[EIO] An I/O error occurred while reading
    from or writing to the file system."  The ``err`` disk fails every
    VIRTIO_BLK_T_FLUSH request.

    :param disks: device node by image name
    """
    offset = 64 * SECTOR
    fstl_pass(f"devsync {disks['data']} {offset} {SECTOR} done OK -s 21")
    want = pattern(offset, SECTOR, seed=21)
    assert _image_read("data", offset, SECTOR) == want
    fstl_pass(f"devsync {disks['err']} {offset} {SECTOR} sync EIO -s 22")
    want = pattern(offset, SECTOR, seed=22)
    assert _image_read("err", offset, SECTOR) == want
