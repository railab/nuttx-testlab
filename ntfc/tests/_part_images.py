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
"""Disk images with GPT and MBR partition tables, and a GPT checker.

Written from the UEFI Specification 2.10, chapter 5 (field offsets of
tables 5.1 to 5.6).  Free space of an image holds the ``fstl`` pattern,
so data read from a wrong place never compares equal.
"""

import functools
import struct
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, NamedTuple, Tuple

from _fs_common import pattern

DISK_SIZE = 8 * 1024 * 1024

FS_DATA = uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4")
BASIC_DATA = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7")
EFI_SYSTEM = uuid.UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b")
SWAP = uuid.UUID("0657fd6d-a4ab-43c4-84e5-0933c84b4f4f")

HEADER = struct.Struct("<8sIIIIQQQQ16sQIII")
HEADER_FIELDS = (
    "signature",
    "revision",
    "header_size",
    "header_crc",
    "reserved",
    "my_lba",
    "alternate_lba",
    "first_usable",
    "last_usable",
    "disk_guid",
    "entry_lba",
    "num_entries",
    "entry_size",
    "entry_crc",
)

# PartitionTypeGUID, UniquePartitionGUID, StartingLBA, EndingLBA,
# Attributes, PartitionName
ENTRY = struct.Struct("<16s16sQQQ72s")

# BootIndicator, StartingCHS, OSType, EndingCHS, StartingLBA, SizeInLBA
RECORD = struct.Struct("<B3sB3sII")
RECORDS = 446
PROTECTIVE = 0xEE
PROTECTIVE_CHS = b"\x00\x02\x00"  # "Set to 0x000200"
NO_CHS = b"\xfe\xff\xff"


class Part(NamedTuple):
    """One partition: first block, number of blocks and name."""

    first: int
    count: int
    name: str = ""


@functools.lru_cache(maxsize=1)
def _background() -> bytes:
    """Return the content of the free space of an image.

    :return: ``DISK_SIZE`` pattern bytes
    """
    return pattern(0, DISK_SIZE, seed=77)


def blank() -> bytearray:
    """Return an image without a partition table.

    :return: image with an empty first and last 64 KiB
    """
    edge = bytes(64 * 1024)
    image = bytearray(_background())
    image[: len(edge)] = edge
    image[-len(edge) :] = edge
    return image


def record(first: int, count: int, kind: int = 0x83) -> bytes:
    """Return a legacy MBR partition record.

    :param first: StartingLBA
    :param count: SizeInLBA
    :param kind: OSType
    :return: 16 bytes
    """
    return RECORD.pack(0, NO_CHS, kind, NO_CHS, first, count)


def boot_record(records: List[bytes]) -> bytes:
    """Return the 512 bytes of an MBR or EBR.

    :param records: up to four partition records
    :return: boot record with signature
    """
    table = b"".join(records).ljust(64, b"\0")
    return bytes(RECORDS) + table + b"\x55\xaa"


def mbr_image(records: List[bytes]) -> bytearray:
    """Return an image with a legacy MBR.

    :param records: up to four partition records
    :return: image
    """
    image = blank()
    image[:512] = boot_record(records)
    return image


def add_ebr(
    image: bytearray, lba: int, first: int, count: int, link: Tuple[int, int]
) -> None:
    """Write an extended boot record.

    :param image: image to change
    :param lba: sector of the EBR
    :param first: start of the logical drive, from the EBR
    :param count: sectors of the logical drive
    :param link: start (from the extended partition) and size of the
        next EBR's area, ``(0, 0)`` in the last one
    """
    records = [record(first, count)]
    if link != (0, 0):
        records.append(record(link[0], link[1], 5))
    image[lba * 512 : lba * 512 + 512] = boot_record(records)


@dataclass
class Gpt:
    """A GPT disk; the defaults make a valid one with 512-byte blocks."""

    parts: List[Part]
    block: int = 512
    num_entries: int = 128
    entry_size: int = 128
    header_size: int = 92
    protective_slot: int = 0
    slots: Dict[int, Part] = field(default_factory=dict)

    @property
    def last(self) -> int:
        """Return the last LBA of the device."""
        return DISK_SIZE // self.block - 1

    @property
    def table_blocks(self) -> int:
        """Return the blocks reserved for one entry array (16 KiB min)."""
        size = max(16384, self.num_entries * self.entry_size)
        return (size + self.block - 1) // self.block

    @property
    def first_usable(self) -> int:
        """Return FirstUsableLBA."""
        return 2 + self.table_blocks

    @property
    def last_usable(self) -> int:
        """Return LastUsableLBA."""
        return self.last - self.table_blocks - 1

    def entries(self) -> bytes:
        """Return the partition entry array.

        :return: ``num_entries * entry_size`` bytes
        """
        slots = dict(enumerate(self.parts))
        slots.update(self.slots)
        table = bytearray(self.num_entries * self.entry_size)
        for slot, part in slots.items():
            offset = slot * self.entry_size
            ENTRY.pack_into(
                table,
                offset,
                FS_DATA.bytes_le,
                uuid.uuid4().bytes_le,
                part.first,
                (part.first + part.count - 1) & (2**64 - 1),
                0,
                part.name.encode("utf-16-le"),
            )
        return bytes(table)

    def _header(self, lba: int, start: int, guid: bytes, crc: int) -> bytes:
        """Return a header without its CRC.

        :param lba: LBA of the header
        :param start: LBA of its partition entry array
        :param guid: DiskGUID
        :param crc: PartitionEntryArrayCRC32
        :return: one logical block
        """
        head = HEADER.pack(
            b"EFI PART",
            0x00010000,
            self.header_size,
            0,
            0,
            lba,
            self.last if lba == 1 else 1,
            self.first_usable,
            self.last_usable,
            guid,
            start,
            self.num_entries,
            self.entry_size,
            crc,
        )
        return head.ljust(self.block, b"\0")

    def image(self) -> bytearray:
        """Return the disk with protective MBR and both tables.

        :return: image
        """
        image = blank()
        records = [bytes(16)] * 4
        records[self.protective_slot] = RECORD.pack(
            0, PROTECTIVE_CHS, PROTECTIVE, b"\xff\xff\xff", 1, self.last
        )
        image[:512] = boot_record(records)
        guid, table = uuid.uuid4().bytes_le, self.entries()
        backup = self.last - self.table_blocks
        for lba, start in ((1, 2), (self.last, backup)):
            at = start * self.block
            image[at : at + len(table)] = table
            at = lba * self.block
            head = self._header(lba, start, guid, zlib.crc32(table))
            image[at : at + self.block] = head
            seal(image, at)
        return image


def seal(image: bytearray, offset: int) -> None:
    """Compute the CRC of a GPT header in an image.

    :param image: image to change
    :param offset: byte offset of the header
    """
    size = struct.unpack_from("<I", image, offset + 12)[0]
    struct.pack_into("<I", image, offset + 16, 0)
    crc = zlib.crc32(image[offset : offset + size])
    struct.pack_into("<I", image, offset + 16, crc)


def read_header(image: bytes, offset: int) -> Dict[str, Any]:
    """Return the fields of a GPT header.

    :param image: image
    :param offset: byte offset of the header
    :return: values by field name
    """
    return dict(zip(HEADER_FIELDS, HEADER.unpack_from(image, offset)))


def change_header(
    image: bytearray, offset: int, reseal: bool = True, **values: Any
) -> None:
    """Change fields of a GPT header.

    :param image: image to change
    :param offset: byte offset of the header
    :param reseal: compute the header CRC again
    :param values: new values by field name
    """
    head = read_header(image, offset)
    head.update(values)
    HEADER.pack_into(image, offset, *(head[key] for key in HEADER_FIELDS))
    if reseal:
        seal(image, offset)


def _copy_errors(image: bytes, lba: int, last: int) -> List[str]:
    """Check one GPT copy against UEFI 5.3 (512-byte blocks).

    :param image: image
    :param lba: LBA of the header
    :param last: last LBA of the device
    :return: what is wrong
    """
    head = read_header(image, lba * 512)
    size = head["num_entries"] * head["entry_size"]
    first = head["entry_lba"]
    end = first + max(size, 16384) // 512 - 1
    primary = lba == 1
    low = 1 if primary else head["last_usable"]
    high = head["first_usable"] if primary else last
    raw = bytearray(image[lba * 512 : lba * 512 + 92])
    raw[16:20] = bytes(4)
    checks = {
        "Signature": head["signature"] == b"EFI PART",
        "Revision": head["revision"] == 0x00010000,
        "HeaderSize": head["header_size"] == 92,
        "HeaderCRC32": head["header_crc"] == zlib.crc32(raw),
        "Reserved": head["reserved"] == 0,
        "MyLBA": head["my_lba"] == lba,
        "AlternateLBA": head["alternate_lba"] == (last if primary else 1),
        "FirstUsableLBA": head["first_usable"] >= 34,
        "SizeOfPartitionEntry": head["entry_size"] == 128,
        "PartitionEntryArrayCRC32": head["entry_crc"]
        == zlib.crc32(image[first * 512 : first * 512 + size]),
        "place of the entry array": low < first and end < high,
        "rest of the block": not any(image[lba * 512 + 92 : (lba + 1) * 512]),
    }
    return [f"LBA {lba}: {name}" for name, good in checks.items() if not good]


def gpt_errors(image: bytes) -> List[str]:
    """Check both GPT copies of an image against UEFI 5.3.

    :param image: image with 512-byte blocks and a version 1.0 table
    :return: what is wrong, empty if both are valid and agree
    """
    last = len(image) // 512 - 1
    errors = _copy_errors(image, 1, last) + _copy_errors(image, last, last)
    one, two = read_header(image, 512), read_header(image, last * 512)
    for name in ("disk_guid", "first_usable", "last_usable", "entry_crc"):
        if one[name] != two[name]:
            errors.append(f"copies differ: {name}")
    return errors


def gpt_guids(image: bytes) -> List[Tuple[uuid.UUID, uuid.UUID]]:
    """Return the type and unique GUIDs of the used entries.

    :param image: image with 512-byte blocks
    :return: (type, unique) of each entry, in order
    """
    head = read_header(image, 512)
    found = []
    for i in range(head["num_entries"]):
        at = head["entry_lba"] * 512 + i * head["entry_size"]
        kind, unique = struct.unpack_from("<16s16s", image, at)
        if any(kind):
            found.append(
                (uuid.UUID(bytes_le=kind), uuid.UUID(bytes_le=unique))
            )
    return found
