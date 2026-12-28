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
"""``parse_block_partition()`` on disks with a legacy MBR.

The images come from ``_part_images.py`` or ``mpartition``; ``partx`` on
the host has to find the same partitions.  Expectations are quoted from
the UEFI Specification 2.10, 5.2.1 (MBR), and Microsoft, "How Basic
Disks and Volumes Work" (extended partitions).
"""

import subprocess
from pathlib import Path
from typing import List, Tuple

import pytest
from _part_images import (
    DISK_SIZE,
    Part,
    add_ebr,
    blank,
    boot_record,
    mbr_image,
    record,
)
from _partition_common import (
    KnownBugError,
    get_disk,
    host_parts,
    node_parts,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_MBR_PARTITION"),
    pytest.mark.cmd_check("parttl_main"),
]

SECTORS = DISK_SIZE // 512
EXT = 4096  # First sector of the extended partition
EXT_SIZE = 8192
GAP = 63  # Sectors from an EBR to its logical drive
LINK_BACK = 0x100000000 - GAP  # Added to EXT + GAP in 32 bits: EXT

CHAIN_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() adds the start of the "
    "second EBR entry to the start of the logical drive, not to the "
    "start of the extended partition"
)
ENDLESS_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() follows EBR links "
    "without a limit and without checking them against the extended "
    "partition: a link that leads back never ends"
)
RANGE_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() does not compare a "
    "partition with the size of the device"
)
OVERLAP_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() does not check the "
    "partition records for overlap"
)
RETURN_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() returns the block "
    "count of its last read"
)
BLOCK_BUG = (
    "fs/partition/fs_mbr.c: MBR_LBA_TO_BLOCK() takes StartingLBA and "
    "SizeInLBA as 512-byte units, not as logical blocks"
)


def _known(bug: str) -> pytest.MarkDecorator:
    """Return the xfail mark of a known bug.

    :param bug: reason
    :return: mark
    """
    return pytest.mark.xfail(strict=True, reason=bug, raises=KnownBugError)


def _check(image: bytes, parts: List[Part]) -> None:
    """Require the same partitions from the node and from the host.

    :param image: image with 512-byte blocks
    :param parts: partitions of the image, without extended ones
    """
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == sorted(parts)
    found = node_parts(disk)
    assert found.good(sorted(parts)), found


PRIMARY = {
    "one": [(1, SECTORS - 1)],
    "four": [(63, 1), (64, 2000), (2064, 5000), (9000, SECTORS - 9000)],
    "unordered": [(9000, 1000), (0, 0), (2048, 4096), (0, 0)],
    "last-record": [(0, 0), (0, 0), (0, 0), (2048, 2048)],
}


@pytest.mark.parametrize("name", list(PRIMARY))
def test_mbr_primary(name: str) -> None:
    """Every primary partition is found with its start and size.

    StartingLBA: "Starting LBA of the partition on the disk."
    SizeInLBA: "Size of the partition in LBA units of logical blocks."
    "A Partition Record that contains an OSType value of zero or a
    SizeInLBA value of zero may be ignored."  The tables use up to the
    first and the last sector a partition can have.

    :param name: entry of ``PRIMARY``
    """
    table = PRIMARY[name]
    records = [record(*row) if row[1] else bytes(16) for row in table]
    _check(mbr_image(records), [Part(*row) for row in table if row[1]])


def test_mbr_empty() -> None:
    """A valid MBR with four empty records reports no partition.

    "The Signature must be 0xaa55"; "A Partition Record that contains an
    OSType value of zero or a SizeInLBA value of zero may be ignored."
    """
    _check(mbr_image([]), [])


@_known(RETURN_BUG)
def test_mbr_return_value() -> None:
    """parse_block_partition() returns zero for a valid MBR.

    ``include/nuttx/fs/partition.h``: "Zero on success; A negated errno
    value is returned on a failure".
    """
    disk = get_disk()
    disk.load(mbr_image([record(2048, 4096)]))
    found = node_parts(disk)
    assert found.parts == [Part(2048, 4096)]
    if found.ret > 0:
        raise KnownBugError(found)
    assert found.ret == 0


def test_mbr_no_signature() -> None:
    """Without the signature the records are not used.

    "The following test must be performed to determine if a legacy MBR is
    valid: The Signature must be 0xaa55".  parse_block_partition():
    "Zero on success; A negated errno value is returned on a failure".
    """
    disk = get_disk()
    image = mbr_image([record(2048, 4096)])
    image[510:512] = b"\xaa\x55"
    disk.load(image)
    found = node_parts(disk)
    assert found.parts == []
    assert found.ret < 0


def test_mbr_host_tool(tmp_path: Path) -> None:
    """The node reads a table written by ``mpartition``.

    :param tmp_path: directory for the mtools configuration
    """
    disk = get_disk()
    disk.load(blank())
    conf = tmp_path / "mtoolsrc"
    drives = [
        f'drive {name}: file="{disk.path}" partition={number}\n'
        for number, name in enumerate("pqr", 1)
    ]
    conf.write_text("mtools_skip_check=1\n" + "".join(drives))
    env = {"MTOOLSRC": str(conf), "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
    geometry = ["-t", "16", "-h", "16", "-s", "64"]
    for args in (
        ["-I", *geometry, "p:"],
        ["-c", *geometry, "-b", "64", "-l", "2048", "p:"],
        ["-c", *geometry, "-b", "3072", "-l", "4096", "q:"],
        ["-c", *geometry, "-b", "8192", "-l", "8192", "r:"],
    ):
        subprocess.run(["mpartition", *args], check=True, env=env)
    parts = host_parts(disk)
    assert len(parts) == 3, parts
    found = node_parts(disk)
    assert found.good(parts), found


# Extended partitions


def _chain(
    drives: List[Tuple[int, int]], kind: int = 5
) -> Tuple[bytearray, List[Part]]:
    """Return an MBR disk with logical drives.

    :param drives: start (from the extended partition) of the EBR and
        sectors of each logical drive
    :param kind: OSType of the extended partition
    :return: image and its partitions
    """
    image = mbr_image([record(100, 1000), record(EXT, EXT_SIZE, kind)])
    parts = [Part(100, 1000)]
    ends = [*drives[1:], (0, 0)]
    for (start, count), (link, size) in zip(drives, ends):
        area = size + GAP if size else 0
        add_ebr(image, EXT + start, GAP, count, (link, area))
        parts.append(Part(EXT + start + GAP, count))
    return image, parts


@pytest.mark.parametrize("kind", [0x05, 0x0F, 0x85])
def test_mbr_extended(kind: int) -> None:
    """The logical drive of an extended partition is found.

    "An extended boot record (EBR), which consists of an extended
    partition table and the signature word for the sector, exists for
    each logical drive in the extended partition."  "The first entry in
    an extended partition table for the first logical drive points to
    its own boot sector."

    :param kind: OSType of the extended partition
    """
    image, parts = _chain([(0, 3000)], kind)
    _check(image, parts)


@pytest.mark.parametrize("count", [2, 5])
@_known(CHAIN_BUG)
def test_mbr_logical(count: int) -> None:
    """All logical drives of an extended partition are found.

    "the EBRs of the logical drives in the extended partition are a
    linked list"; "The second entry points to the EBR of the next
    logical drive."; "The Relative Sectors field in an extended
    partition table entry shows the number of bytes that are offset from
    the beginning of the extended partition to the first sector in the
    logical drive."

    :param count: number of logical drives
    """
    image, parts = _chain([(1200 * i, 900 + i) for i in range(count)])
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == parts
    found = node_parts(disk)
    if found.parts[:2] == parts[:2] and found.parts != parts:
        raise KnownBugError(found)
    assert found.good(parts), found


def test_mbr_ebr_no_signature() -> None:
    """An EBR without signature ends the list; primaries are reported.

    "A signature word also marks the end of an extended boot record
    (EBR) and the boot sector."
    """
    image, parts = _chain([(0, 3000)])
    image[EXT * 512 + 510 : EXT * 512 + 512] = bytes(2)
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == parts[:1]
    assert node_parts(disk).parts == parts[:1]


@pytest.mark.parametrize(
    "link",
    [
        pytest.param(0, id="itself"),
        pytest.param(LINK_BACK, id="outside", marks=_known(ENDLESS_BUG)),
    ],
)
def test_mbr_ebr_bad_link(link: int) -> None:
    """A damaged link to the next EBR does not keep the parser busy.

    "The second entry points to the EBR of the next logical drive."  The
    link of the only logical drive leads to its own EBR or outside the
    disk.  parse_block_partition() returns and reports the partitions
    that exist.

    :param link: start of the second entry
    """
    image, parts = _chain([(0, 3000)])
    add_ebr(image, EXT, GAP, 3000, (link, 1000))
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == parts
    found = node_parts(disk)
    if found.endless:
        raise KnownBugError(found.parts[:5])
    assert found.parts == parts


@_known(CHAIN_BUG)
def test_mbr_ebr_loop() -> None:
    """A loop of links between the EBRs does not keep the parser busy.

    "The second entry points to the EBR of the next logical drive."  The
    link of the third logical drive leads back to the second one.
    parse_block_partition() returns and reports all partitions that
    exist and no other.
    """
    image, parts = _chain([(1200 * i, 900) for i in range(3)])
    add_ebr(image, EXT + 2400, GAP, 900, (1200, 900 + GAP))
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == parts
    found = node_parts(disk)
    assert not found.endless, found.parts[:5]
    if found.parts == parts[:2]:
        raise KnownBugError(found)
    assert all(part in found.parts for part in parts), found
    assert all(part in parts for part in found.parts), found


# Tables that do not fit


@pytest.mark.parametrize("name", ["start", "end"])
@_known(RANGE_BUG)
def test_mbr_after_disk(name: str) -> None:
    """No partition reaches past the end of the disk.

    "The partition defined by each MBR Partition Record must physically
    reside on the disk (i.e., not exceed the capacity of the disk)."

    :param name: what is after the end
    """
    first = SECTORS + 100 if name == "start" else SECTORS - 100
    disk = get_disk()
    disk.load(mbr_image([record(2048, 4096), record(first, 1000)]))
    found = node_parts(disk)
    if Part(first, 1000) in found.parts:
        raise KnownBugError(found)
    assert all(p.first + p.count <= SECTORS for p in found.parts), found


@_known(OVERLAP_BUG)
def test_mbr_overlap() -> None:
    """An MBR with overlapping partitions is not valid.

    "The following test must be performed to determine if a legacy MBR is
    valid: ... Each partition must not overlap with other partitions."
    """
    parts = [Part(2048, 4096), Part(4096, 4096)]
    disk = get_disk()
    disk.load(mbr_image([record(p.first, p.count) for p in parts]))
    found = node_parts(disk)
    if found.parts == parts:
        raise KnownBugError(found)
    assert found.parts == []


@_known(BLOCK_BUG)
def test_mbr_4k() -> None:
    """A disk with 4096-byte logical blocks: LBAs count 4096 bytes.

    SizeInLBA: "Size of the partition in LBA units of logical blocks."
    """
    disk = get_disk(4096)
    image = blank()
    image[:512] = boot_record([record(16, 100), record(512, 1024)])
    disk.load(image)
    parts = [Part(16, 100), Part(512, 1024)]
    assert host_parts(disk) == parts
    found = node_parts(disk)
    if found.parts == [Part(2, 13), Part(64, 128)]:
        raise KnownBugError(found)
    assert found.good(parts), found
