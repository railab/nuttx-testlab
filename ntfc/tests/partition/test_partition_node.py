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
"""Partition nodes: the block devices registered for partitions.

``parse_block_partition()`` registers the named partitions of a GPT in
``/dev/tl``; the tests read and write the nodes and compare with the
image on the host.  Expectations come from POSIX (pubs.opengroup.org)
and ``struct partition_info_s`` (``include/nuttx/fs/ioctl.h``).
"""

import subprocess
from pathlib import Path
from typing import Dict, Iterator

import pytest
from _fs_common import fields, fstl, fstl_pass, kv, pattern, run
from _part_images import Gpt, Part, mbr_image, record
from _partition_common import (
    NODE_DIR,
    Disk,
    KnownBugError,
    NodeDownError,
    get_disk,
    parttl,
    verdict,
)
from _virtio_common import crc32

pytestmark = [
    pytest.mark.dep_config("CONFIG_GPT_PARTITION", "CONFIG_FS_FAT"),
    pytest.mark.cmd_check("parttl_main"),
]

PARTS = {
    "a": Part(2048, 4096, "a"),
    "b": Part(2048 + 4096, 4096, "b"),
    "c": Part(12000, 7, "c"),
}

UNDERFLOW_BUG = (
    "fs/driver/fs_blockpartition.c: part_read() and part_write() limit "
    "the count to nsectors - start_sector, which wraps when the start is "
    "after the end: the parent gets about 2^32 sectors to transfer"
)


@pytest.fixture
def disk() -> Iterator[Disk]:
    """Load a GPT with ``PARTS`` and register its partitions.

    :return: disk
    """
    dev = get_disk()
    dev.load(Gpt(list(PARTS.values())).image())
    verdict(f"reg {dev.dev} {NODE_DIR}")
    yield dev
    run("umount /mnt/a")
    run("umount /mnt/b")
    for name in PARTS:
        run(f"rm {NODE_DIR}/{name}")


def _others(image: bytes, part: Part) -> bytes:
    """Return the image without one partition.

    :param image: image
    :param part: partition to leave out
    :return: everything before and after it
    """
    end = (part.first + part.count) * 512
    return image[: part.first * 512] + image[end:]


def test_partition_info(disk: Disk) -> None:
    """Each node tells its place and size.

    ``partition_info_s``: "Number of sectors in the partition", "Size in
    bytes of a single sector", "Offset to the first section/block of the
    managed sub-region", "the name of the parent node of the partition".

    :param disk: disk with registered partitions
    """
    for name, part in PARTS.items():
        info = verdict(f"info {NODE_DIR}/{name}")
        assert int(info["start"]) == part.first, info
        assert int(info["n"]) == part.count, info
        assert int(info["bs"]) == 512, info
        assert f"/dev/{info['parent']}" == disk.dev
        geo = fstl_pass(f"geom {NODE_DIR}/{name}")
        assert int(geo["nsectors"]) == part.count, geo


def test_partition_mbr_nodes() -> None:
    """MBR partitions, which have no name, are registered by index."""
    disk = get_disk()
    image = disk.load(mbr_image([record(3000, 50), record(4000, 60)]))
    verdict(f"nodes {disk.dev} /dev/tlm")
    try:
        for i, (first, count) in enumerate([(3000, 50), (4000, 60)]):
            got = fstl_pass(f"devrd /dev/tlm{i} 0 {(count + 1) * 512} OK")
            data = image[first * 512 : (first + count) * 512]
            assert int(got["ret"]) == len(data), got
            assert int(got["crc"], 16) == crc32(data), got
    finally:
        run("rm /dev/tlm0")
        run("rm /dev/tlm1")


def test_partition_read(disk: Disk) -> None:
    """Reads give the data of the partition and stop at its end.

    POSIX ``read()``: "No data transfer shall occur past the current
    end-of-file. If the starting position is at or after the
    end-of-file, 0 shall be returned."

    :param disk: disk with registered partitions
    """
    image = disk.content()
    for name, part in PARTS.items():
        size = part.count * 512
        data = image[part.first * 512 : part.first * 512 + size]
        cases = [(0, 512), (size - 512, 512), (size - 700, 5000)]
        cases += [(size, 512), (size + 512, 512)]
        for offset, length in cases:
            got = fstl_pass(f"devrd {NODE_DIR}/{name} {offset} {length} OK")
            want = data[offset : offset + length]
            assert int(got["ret"]) == len(want), (name, offset, got)
            assert int(got["crc"], 16) == crc32(want), (name, offset, got)


def test_partition_write(disk: Disk) -> None:
    """Writes change only blocks of the partition.

    POSIX ``write()``: "If a write() requests that more bytes be written
    than there is room for (for example, the file size limit of the
    process or the physical end of a medium), only as many bytes as
    there is room for shall be written."

    :param disk: disk with registered partitions
    """
    part = PARTS["a"]
    node, size = f"{NODE_DIR}/a", part.count * 512
    before = disk.content()
    for offset in (0, size - 512):
        fstl_pass(f"devwr {node} {offset} 512 done OK -s 9")
    data = bytearray(before)
    base = part.first * 512
    data[base : base + 512] = pattern(0, 512, 9)
    data[base + size - 512 : base + size] = pattern(size - 512, 512, 9)
    assert disk.content() == bytes(data)
    for offset, length in ((size, 512), (size - 512, 1024), (size + 512, 512)):
        got = fields(fstl(f"devwr {node} {offset} {length} write EIO -s 10"))
        assert got["stage"] != "done", (offset, length, got)
        assert _others(disk.content(), part) == _others(before, part)


def _driver_call(disk: Disk, cmd: str, sector: int, count: int) -> None:
    """Call the block driver of a partition across or after its end.

    :param disk: disk with registered partitions
    :param cmd: ``rd`` or ``wr``
    :param sector: first sector
    :param count: number of sectors
    """
    part, before = PARTS["a"], disk.content()
    room = max(part.count - sector, 0)
    try:
        got = verdict(f"{cmd} {NODE_DIR}/a {sector} {count}")
    except NodeDownError as down:
        raise KnownBugError(str(down)) from down
    after = disk.content()
    leaked = int(got["changed"]) > room * 512
    if room == 0 and (leaked or _others(after, part) != _others(before, part)):
        raise KnownBugError(got)
    assert not leaked, got
    assert _others(after, part) == _others(before, part)
    assert int(got["ret"]) <= room, got
    again = verdict(f"rd {NODE_DIR}/a 0 1")
    data = after[part.first * 512 : (part.first + 1) * 512]
    assert int(again["crc"], 16) == crc32(data), again


@pytest.mark.parametrize("cmd", ["rd", "wr"])
@pytest.mark.parametrize("place", ["across", "at-end", "after"])
def test_partition_driver_end(
    request: pytest.FixtureRequest, disk: Disk, cmd: str, place: str
) -> None:
    """The block driver of a partition gives no access past its end.

    ``register_blockpartition()``: "nsectors - The number of sectors in
    the partition".  File systems call the driver directly, without the
    checks of ``read()`` and ``write()``: the call may fail or transfer
    less, must not touch other sectors, and the node works afterwards.

    :param request: pytest request
    :param disk: disk with registered partitions
    :param cmd: ``rd`` or ``wr``
    :param place: where the four sectors are
    """
    if place == "after" and not kv("CONFIG_SIM_HOSTFS"):
        # The loop device of the simulator refuses the wrong request
        request.node.add_marker(
            pytest.mark.xfail(
                strict=True, reason=UNDERFLOW_BUG, raises=KnownBugError
            )
        )
    count = PARTS["a"].count
    sector = {"across": count - 2, "at-end": count, "after": count + 1}
    _driver_call(disk, cmd, sector[place], 4)


# File systems


def _host(*args: str) -> str:
    """Run a host tool.

    :param args: command line
    :return: its output
    """
    done = subprocess.run(args, check=False, capture_output=True, text=True)
    assert done.returncode == 0, (args, done.stdout, done.stderr)
    return done.stdout


def _host_format(disk: Disk, tmp_path: Path) -> Dict[str, Path]:
    """Make a FAT file system with a file in partitions a and b.

    :param disk: disk with registered partitions
    :param tmp_path: work directory
    :return: files with the images of the partitions
    """
    images = {}
    for seed, name in enumerate("ab", 1):
        part = PARTS[name]
        images[name] = tmp_path / f"{name}.fat"
        images[name].write_bytes(bytes(part.count * 512))
        _host("mkfs.fat", "-F", "12", "-n", f"PART{seed}", str(images[name]))
        host = tmp_path / f"{name}.bin"
        host.write_bytes(pattern(0, 70001, seed))
        _host("mcopy", "-i", str(images[name]), str(host), "::/host.bin")
        with open(disk.path, "r+b") as image:
            image.seek(part.first * 512)
            image.write(images[name].read_bytes())
    return images


def test_partition_fat(disk: Disk, tmp_path: Path) -> None:
    """FAT file systems made on the host work in two partitions.

    Both adjacent partitions are mounted.  The node reads the host's
    files, writes its own and fills partition ``a`` until ``ENOSPC``;
    POSIX ``write()``: "[ENOSPC] There was no free space remaining on
    the device containing the file."  ``fsck.fat`` and ``mcopy`` on the
    host then check both; nothing outside the partitions changes.

    :param disk: disk with registered partitions
    :param tmp_path: work directory
    """
    images = _host_format(disk, tmp_path)
    before = disk.content()
    for seed, name in enumerate("ab", 1):
        out = run(f"mount -t vfat {NODE_DIR}/{name} /mnt/{name}")
        assert "failed" not in out, out
        fstl_pass(f"verify /mnt/{name}/host.bin 70001 -s {seed}")
        fstl_pass(f"write /mnt/{name}/node.bin 50003 -s {seed + 4}")
    full = fstl(f"write /mnt/a/full.bin {PARTS['a'].count * 512} -s 7")
    assert full.startswith("fstl: FAIL") and "ENOSPC" in full, full
    fstl_pass("verify /mnt/a/node.bin 50003 -s 5")
    fstl_pass("verify /mnt/b/node.bin 50003 -s 6")
    for name in "ab":
        out = run(f"umount /mnt/{name}")
        assert "failed" not in out, out
    after = disk.content()
    for seed, name in enumerate("ab", 1):
        part = PARTS[name]
        images[name].write_bytes(disk.blocks(part.first, part.count))
        _host("fsck.fat", "-n", str(images[name]))
        for file, size, key in (
            ("host", 70001, seed),
            ("node", 50003, seed + 4),
        ):
            copy = tmp_path / f"{name}-{file}"
            _host(
                "mcopy", "-i", str(images[name]), f"::/{file}.bin", str(copy)
            )
            assert copy.read_bytes() == pattern(0, size, key), (name, file)
    end = PARTS["b"].first + PARTS["b"].count
    assert after[: 2048 * 512] == before[: 2048 * 512]
    assert after[end * 512 :] == before[end * 512 :]


def test_partition_unregister(disk: Disk) -> None:
    """A node can be removed and registered again.

    POSIX ``unlink()``: "The unlink() function shall remove a link to a
    file."  The parent and the other partitions stay usable.

    :param disk: disk with registered partitions
    """
    run(f"rm {NODE_DIR}/a")
    assert "PASS" not in parttl(f"info {NODE_DIR}/a")
    assert int(verdict(f"info {NODE_DIR}/b")["start"]) == PARTS["b"].first
    fstl_pass(f"devrd {disk.dev} 0 512 OK")
    verdict(f"reg {disk.dev} {NODE_DIR}")
    assert int(verdict(f"info {NODE_DIR}/a")["start"]) == PARTS["a"].first
