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
"""``parse_block_partition()`` on GPT disks.

The images come from ``_part_images.py``; where the image is a valid
one, ``partx`` on the host has to find the same partitions.
Expectations are quoted from the UEFI Specification 2.10, chapter 5.
"""

from typing import Callable, Dict, List

import pytest
from _fs_common import kv
from _part_images import Gpt, Part, change_header, mbr_image, record
from _partition_common import (
    KnownBugError,
    NodeDownError,
    get_disk,
    host_parts,
    node_parts,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_GPT_PARTITION", "CONFIG_MBR_PARTITION"),
    pytest.mark.cmd_check("parttl_main"),
]

SOME = [Part(2048, 4096, "boot"), Part(8192, 100, "data")]
LAST = 16383
HEAD = 512  # Byte offset of the primary header
BACKUP = LAST * 512
PROTECTIVE = Part(1, LAST)

ENTRY_SIZE_BUG = (
    "fs/partition/fs_gpt.c: parse_gpt_partition() steps through the "
    "entry array in units of struct gpt_entry_s (128 bytes) and ignores "
    "SizeOfPartitionEntry: with larger entries it stops early"
)
BACKUP_BUG = (
    "fs/partition/fs_gpt.c: parse_gpt_partition() takes the place of the "
    "backup header from AlternateLBA of the corrupt primary header, not "
    "from the size of the device"
)
HEADER_SIZE_BUG = (
    "fs/partition/fs_gpt.c: gpt_header_is_valid() uses HeaderSize as the "
    "length of the CRC without checking it"
)
NUM_ENTRIES_BUG = (
    "fs/partition/fs_gpt.c: gpt_alloc_verify_entries() computes the size "
    "of the entry array in 32 bits; the product wraps, a small array is "
    "read and parse_gpt_partition() runs past it"
)
SMALL_ENTRY_BUG = (
    "fs/partition/fs_gpt.c: gpt_alloc_verify_entries() accepts entries "
    "smaller than struct gpt_entry_s; parse_gpt_partition() runs past the "
    "array"
)
PROTECTIVE_BUG = (
    "fs/partition/fs_mbr.c: parse_mbr_partition() reports a record of "
    "type 0xEE as a partition"
)
SLOT_BUG = (
    "fs/partition/fs_gpt.c: parse_gpt_partition() looks for type 0xEE in "
    "the first partition record only"
)
RANGE_BUG = (
    "fs/partition/fs_gpt.c: gpt_pte_is_valid() checks StartingLBA and "
    "EndingLBA against the last LBA only, not against the usable range "
    "and each other"
)
BLOCK_BUG = (
    "fs/partition/fs_gpt.c: GPT_BLOCK_SIZE is 512, the logical block "
    "size of the device is not used for LBAs"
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
    :param parts: partitions of the image
    """
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == sorted(parts)
    found = node_parts(disk)
    assert found.good(sorted(parts)), found


def test_gpt_partitions() -> None:
    """Every partition is found with its start, size and name.

    "The partition is defined as all the logical blocks inclusive of the
    StartingLBA and EndingLBA."  The table holds a one-block partition
    at FirstUsableLBA, one next to it with the longest name (35
    characters and the terminator) and one that ends at LastUsableLBA.
    """
    gpt = Gpt([])
    gpt.parts = [
        Part(gpt.first_usable, 1, "one"),
        Part(gpt.first_usable + 1, 4000, "n" * 35),
        Part(16000, gpt.last_usable - 16000 + 1, "end"),
    ]
    _check(gpt.image(), gpt.parts)


@pytest.mark.parametrize("num_entries", [4, 128, 256])
def test_gpt_entry_slots(num_entries: int) -> None:
    """Unused entries before and between used ones are skipped.

    PartitionTypeGUID: "A value of zero defines that this partition
    entry is not being used."  NumberOfPartitionEntries gives the size
    of the array; the last entry is in use.

    :param num_entries: NumberOfPartitionEntries
    """
    slots = {1: SOME[0], num_entries - 1: SOME[1]}
    gpt = Gpt([], num_entries=num_entries, slots=slots)
    _check(gpt.image(), SOME)


def test_gpt_all_entries() -> None:
    """All 128 entries of an array are in use."""
    parts = [Part(100 + 20 * i, 10 + i % 10, f"p{i}") for i in range(128)]
    _check(Gpt(parts).image(), parts)


@pytest.mark.parametrize("entry_size", [256, 512])
@_known(ENTRY_SIZE_BUG)
def test_gpt_entry_size(entry_size: int) -> None:
    """Entries larger than 128 bytes are read at their own distance.

    SizeOfPartitionEntry: "This field shall be set to a value of 128 x
    2^n where n is an integer greater than or equal to zero (e.g., 128,
    256, 512, etc.)."  "The SizeOfPartitionEntry variable in the GPT
    Header defines the size of each GUID Partition Entry."

    :param entry_size: SizeOfPartitionEntry
    """
    slots = {0: SOME[0], 100: SOME[1]}
    disk = get_disk()
    disk.load(Gpt([], entry_size=entry_size, slots=slots).image())
    found = node_parts(disk)
    if found.good(SOME[:1]):
        raise KnownBugError(found)
    assert found.good(SOME), found


def test_gpt_empty() -> None:
    """A valid table without partitions reports none.

    "Zero or more GPT Partition Entries may be in use in the GPT
    Partition Entry Array."
    """
    _check(Gpt([]).image(), [])


def test_gpt_header_size_block() -> None:
    """A header as large as the logical block is valid.

    HeaderSize: "must be greater than or equal to 92 and must be less
    than or equal to the logical block size."  The HeaderCRC32 is
    computed over "HeaderSize bytes".
    """
    _check(Gpt(SOME, header_size=512).image(), SOME)


# Damage


def _flip(offset: int) -> Callable[[bytearray], None]:
    """Return a function that inverts one byte.

    :param offset: byte offset in the image
    :return: function that changes an image
    """

    def damage(image: bytearray) -> None:
        image[offset] ^= 0xFF

    return damage


def _wipe(offset: int, size: int = 512) -> Callable[[bytearray], None]:
    """Return a function that zeroes a range.

    :param offset: byte offset in the image
    :param size: number of bytes
    :return: function that changes an image
    """

    def damage(image: bytearray) -> None:
        image[offset : offset + size] = bytes(size)

    return damage


def _head(
    offset: int = HEAD, reseal: bool = True, **values: int
) -> Callable[[bytearray], None]:
    """Return a function that changes header fields.

    :param offset: byte offset of the header
    :param reseal: compute the header CRC again
    :param values: new values by field name
    :return: function that changes an image
    """

    def damage(image: bytearray) -> None:
        change_header(image, offset, reseal, **values)

    return damage


DAMAGES: Dict[str, Callable[[bytearray], None]] = {
    "signature": _flip(HEAD),
    "header-crc": _flip(HEAD + 16),
    "disk-guid": _flip(HEAD + 60),
    "my-lba": _head(my_lba=2),
    "entry": _flip(2 * 512 + 32),
    "entry-unused": _flip(2 * 512 + 100 * 128 + 5),
    "entry-crc": _head(entry_crc=0x12345678),
    "entry-array-wiped": _wipe(2 * 512, 16384),
    "header-size-88": _head(header_size=88),
}


@pytest.mark.parametrize("name", list(DAMAGES))
def test_gpt_backup(name: str) -> None:
    """A damaged primary table is replaced by the backup.

    "The following test must be performed to determine if a GPT is
    valid: Check the Signature; Check the Header CRC; Check that the
    MyLBA entry points to the LBA that contains the GUID Partition
    Table; Check the CRC of the GUID Partition Entry Array".  "If the
    primary GPT is invalid, the backup GPT is used instead and it is
    located on the last logical block on the disk."  HeaderSize "must
    be greater than or equal to 92".

    :param name: entry of ``DAMAGES``
    """
    image = Gpt(SOME).image()
    DAMAGES[name](image)
    _check(image, SOME)


@pytest.mark.parametrize(
    "name", ["header-wiped", "alternate-lba", "alternate-lba-range"]
)
@_known(BACKUP_BUG)
def test_gpt_backup_place(name: str) -> None:
    """The backup is found when the primary header does not name it.

    "If the primary GPT is corrupt, software must check the last LBA of
    the device to see if it has a valid GPT Header and point to a valid
    GPT Partition Entry Array."  The primary header is zeroed, or its
    AlternateLBA is damaged (header CRC wrong).

    :param name: what is damaged
    """
    image = Gpt(SOME).image()
    if name == "header-wiped":
        _wipe(HEAD)(image)
    elif name == "alternate-lba":
        _flip(HEAD + 32)(image)
    else:
        _flip(HEAD + 39)(image)
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == SOME
    found = node_parts(disk)
    if found.parts == [PROTECTIVE] or not found.parts:
        raise KnownBugError(found)
    assert found.good(SOME), found


@_known(HEADER_SIZE_BUG)
def test_gpt_header_size_huge() -> None:
    """A HeaderSize of 0xffffffff in the primary: the backup is used.

    HeaderSize "must be less than or equal to the logical block size."
    "If the primary GPT is invalid, the backup GPT is used instead".
    """
    image = Gpt(SOME).image()
    change_header(image, HEAD, reseal=False, header_size=0xFFFFFFFF)
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == SOME
    try:
        found = node_parts(disk)
    except NodeDownError as down:
        raise KnownBugError(str(down)) from down
    assert found.good(SOME), found


@pytest.mark.parametrize("name", ["header", "entries"])
def test_gpt_bad_backup(name: str) -> None:
    """A valid primary table is used although the backup is damaged.

    "If the primary GPT is valid and the backup GPT is invalid software
    must restore the backup GPT."  The disk still has a valid GPT.

    :param name: part of the backup that is wiped
    """
    image = Gpt(SOME).image()
    if name == "header":
        _wipe(BACKUP)(image)
    else:
        _wipe(BACKUP - 16384, 16384)(image)
    _check(image, SOME)


def _no_partitions(image: bytes) -> None:
    """Require that neither host nor node find a partition.

    :param image: image with 512-byte blocks and a protective MBR
    """
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == []
    found = node_parts(disk)
    if found.parts == [PROTECTIVE]:
        raise KnownBugError(found)
    assert found.parts == []


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("signature", marks=_known(PROTECTIVE_BUG)),
        pytest.param("header-crc", marks=_known(PROTECTIVE_BUG)),
        "entry",
    ],
)
def test_gpt_both_damaged(name: str) -> None:
    """Without a valid table no partition is reported.

    "If both the primary and backup GPTs are corrupted this block device
    is defined as not having a valid GUID Partition Header."  OSType
    0xEE "is used by a protective MBR (see 5.2.2) to define a fake
    partition covering the entire disk."

    :param name: what is damaged in both copies
    """
    offset = {"signature": 0, "header-crc": 16}.get(name)
    image = Gpt(SOME).image()
    if offset is None:
        _flip(2 * 512 + 32)(image)
        _flip(BACKUP - 16384 + 32)(image)
    else:
        _flip(HEAD + offset)(image)
        _flip(BACKUP + offset)(image)
    _no_partitions(image)


@_known(NUM_ENTRIES_BUG)
def test_gpt_num_entries_huge() -> None:
    """A table that claims a 4 GiB entry array is not valid.

    PartitionEntryArrayCRC32 "is computed over a byte length of
    NumberOfPartitionEntries * SizeOfPartitionEntry" and "The primary
    GPT Partition Entry Array must be located after the primary GPT
    Header and end before the First Usable LBA."  Both headers say
    2^25 + 1 entries; their CRC covers the first entry only.
    """
    image = Gpt(SOME[:1], num_entries=1).image()
    for offset in (HEAD, BACKUP):
        change_header(image, offset, num_entries=2**25 + 1)
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == []
    try:
        found = node_parts(disk)
    except NodeDownError as down:
        raise KnownBugError(str(down)) from down
    if SOME[0] in found.parts:
        raise KnownBugError(found.parts[:5])
    assert found.parts == [], found


def test_gpt_num_entries_round(request: pytest.FixtureRequest) -> None:
    """An entry array of 4 GiB less 128 bytes is not valid.

    As ``test_gpt_num_entries_huge``, with 2^25 - 1 entries: the size
    fits in 32 bits, rounded up to blocks it does not.

    :param request: pytest request of the test
    """
    if kv("CONFIG_ARCH_RV32"):
        request.applymarker(_known(NUM_ENTRIES_BUG))
    image = Gpt(SOME[:1], num_entries=1).image()
    for offset in (HEAD, BACKUP):
        change_header(image, offset, num_entries=2**25 - 1)
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == []
    try:
        found = node_parts(disk)
    except NodeDownError as down:
        raise KnownBugError(str(down)) from down
    assert found.parts == [], found


@_known(SMALL_ENTRY_BUG)
@pytest.mark.parametrize("entry_size", [1, 16, 64])
def test_gpt_entry_small(entry_size: int) -> None:
    """A table with entries smaller than 128 bytes is not valid.

    SizeOfPartitionEntry: "This field shall be set to a value of 128 x
    2^n where n is an integer greater than or equal to zero".
    The length and the CRC of the array are right in both headers.

    :param entry_size: SizeOfPartitionEntry
    """
    image = Gpt(SOME[:1]).image()
    for offset in (HEAD, BACKUP):
        change_header(
            image,
            offset,
            num_entries=16384 // entry_size,
            entry_size=entry_size,
        )
    disk = get_disk()
    disk.load(image)
    assert host_parts(disk) == []
    found = node_parts(disk)
    if found.parts:
        raise KnownBugError(found.parts[:5])


# Protective MBR


@pytest.mark.parametrize("slot", [1, 2, 3])
@_known(SLOT_BUG)
def test_gpt_protective_slot(slot: int) -> None:
    """The protective record may be any of the four records.

    "Array of four MBR partition records. Contains: one partition record
    as defined See Table (below); and three partition records each set
    to zero."  "One of the Partition Records shall be as defined in
    table 12".

    :param slot: index of the record of type 0xEE
    """
    disk = get_disk()
    disk.load(Gpt(SOME, protective_slot=slot).image())
    assert host_parts(disk) == SOME
    found = node_parts(disk)
    if found.parts == [PROTECTIVE]:
        raise KnownBugError(found)
    assert found.good(SOME), found


def test_gpt_stale() -> None:
    """A legacy MBR wins over the GPT of an earlier use of the disk.

    "If GPT-cognizant software then accesses the disk and honors the
    stale GPT, it will misinterpret the contents of the disk. Software
    may detect this scenario if the legacy MBR contains valid partitions
    rather than a protective MBR".
    """
    image = Gpt(SOME).image()
    image[:512] = mbr_image([record(500, 1500)])[:512]
    _check(image, [Part(500, 1500)])


# Entries that do not fit


BAD_ENTRIES = {
    "after-disk": Part(LAST + 1, 100, "bad"),
    "end-after-disk": Part(16000, 1000, "bad"),
    "end-64-bit": Part(9000, 2**63, "bad"),
    "backup-table": Part(16300, LAST - 16300 + 1, "bad"),
    "primary-table": Part(1, 100, "bad"),
    "reversed": Part(10000, -998, "bad"),
}


@pytest.mark.parametrize(
    "name",
    [
        "after-disk",
        "end-after-disk",
        "end-64-bit",
        pytest.param("backup-table", marks=_known(RANGE_BUG)),
        pytest.param("primary-table", marks=_known(RANGE_BUG)),
        pytest.param("reversed", marks=_known(RANGE_BUG)),
    ],
)
def test_gpt_entry_range(name: str) -> None:
    """An entry outside the usable blocks gives no partition.

    "Each GPT Partition Entry defines a partition that is contained in a
    range that is within the usable space declared by the GPT Header."
    "All data stored on the volume must be stored between the First
    Usable LBA through Last Usable LBA , and only the data structures
    defined by UEFI to manage partitions may reside outside of the
    usable space."  An entry whose EndingLBA is before its StartingLBA
    holds no block.  The good entries around it are still reported.

    :param name: entry of ``BAD_ENTRIES``
    """
    bad = BAD_ENTRIES[name]
    disk = get_disk()
    disk.load(Gpt([SOME[0], bad, SOME[1]]).image())
    if name != "reversed":
        assert host_parts(disk) == SOME
    found = node_parts(disk)
    names = [part.name for part in found.parts]
    if sorted(names) == ["bad", "boot", "data"]:
        raise KnownBugError(found)
    assert found.good(SOME), found


def test_gpt_entry_overlap() -> None:
    """Overlapping entries do not change what each entry says.

    "Each defined partition must not overlap with any other defined
    partition", but this is not one of the tests that "must be performed
    to determine if a GPT is valid": the table is valid and every
    partition is "all the logical blocks inclusive of the StartingLBA
    and EndingLBA".
    """
    parts = [*SOME, Part(4000, 1000, "over")]
    _check(Gpt(parts).image(), parts)


# Logical block size


@_known(BLOCK_BUG)
def test_gpt_4k() -> None:
    """A disk with 4096-byte logical blocks: LBAs count 4096 bytes.

    "The primary GPT Header must be located in LBA 1 (i.e., the second
    logical block)"; "if the logical block size is 4096, the First
    Useable LBA must be greater than or equal to 6"; "The device may
    present a logical block size that is not 512 bytes long."
    """
    parts = [Part(6, 1, "one"), Part(256, 512, "data")]
    disk = get_disk(4096)
    disk.load(Gpt(parts, block=4096).image())
    assert host_parts(disk) == parts
    found = node_parts(disk)
    if "one" not in [part.name for part in found.parts]:
        raise KnownBugError(found)
    assert found.good(parts), found
