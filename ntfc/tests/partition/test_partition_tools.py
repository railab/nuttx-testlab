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
"""``mkgpt`` and ``mkmbr``: tables written by NuttX, judged by the host.

``partx`` and the checker of ``_part_images.py`` read the image; the
node's own parser has to find the same partitions.  Expectations are
quoted from the NuttX documentation of the commands
(``applications/fsutils/mkgpt``, ``mkmbr``) and the UEFI Specification
2.10, chapter 5.
"""

from typing import Callable, Dict, Iterator, List

import pytest
from _fs_common import kv, run
from _part_images import (
    BASIC_DATA,
    EFI_SYSTEM,
    FS_DATA,
    RECORD,
    RECORDS,
    SWAP,
    Gpt,
    Part,
    blank,
    gpt_errors,
    gpt_guids,
)
from _partition_common import (
    Disk,
    KnownBugError,
    get_disk,
    host_parts,
    host_types,
    node_parts,
    nsh,
)

LAST = 16383
FIRST_USABLE = 34
LAST_USABLE = LAST - 33
MIB = 2048  # Sectors
LIST = "/tmp/parts.txt"

CHS_BUG = (
    "apps/fsutils/mkgpt/mkgpt_lib.c: init_mbr() writes the StartingCHS "
    "bytes 00 01 00 (sector 1, LBA 0) instead of 00 02 00"
)
BLOCK_BUG = (
    "apps/fsutils/mkgpt/mkgpt_lib.c: mkgpt_init() counts the disk in "
    "512-byte sectors whatever its logical block size is"
)

WRAP_BUG = (
    "apps/fsutils/mkmbr/mkmbr.c: main() compares start + size with the "
    "size of the disk after the sum has wrapped"
)

mkgpt = pytest.mark.cmd_check("mkgpt_main")
mkmbr = pytest.mark.cmd_check("mkmbr_main")
pytestmark = pytest.mark.cmd_check("parttl_main")


@pytest.fixture
def disk() -> Disk:
    """Return the disk with 512-byte blocks, without a table.

    :return: disk
    """
    dev = get_disk()
    dev.load(blank())
    return dev


@pytest.fixture
def part_list() -> Iterator[Callable[[List[str]], None]]:
    """Return a function that writes lines to ``LIST`` on the node.

    :return: function that takes the lines
    """
    if " /tmp type tmpfs" not in run("mount"):
        run("mount -t tmpfs /tmp")

    def write(lines: List[str]) -> None:
        for i, line in enumerate(lines):
            run(f'echo "{line}" {">>" if i else ">"} {LIST}')

    yield write
    run(f"rm {LIST}")


def _agree(disk: Disk, parts: List[Part]) -> None:
    """Require the same partitions from the host and the node.

    :param disk: disk
    :param parts: partitions
    """
    assert host_parts(disk) == parts
    found = node_parts(disk)
    assert found.good(parts), found


# mkgpt


@mkgpt
def test_mkgpt_write(disk: Disk) -> None:
    """``mkgpt write`` makes the partitions of its command line.

    "The colon and whitespace forms are equivalent."  "An integer
    without a suffix is in MiB.  The suffixes k, M, and G
    (case-insensitive) select KiB, MiB, and GiB."  "The exact values 0
    and -1 allocate all remaining usable space".  "An empty name, for
    example :1M, reserves space without creating a GPT entry."  The
    default start "places the first partition immediately after the GPT
    entries."  UEFI 5.3: both copies are valid; UniquePartitionGUID is
    "unique for every partition entry".

    :param disk: disk without a table
    """
    code, out = nsh(
        f'mkgpt write {disk.dev} boot:1M=efi "meta 512k=data" :1m '
        '"swap 2=swap" log:3K=linux rest:-1'
    )
    assert code == 0, out
    sizes = [MIB, MIB // 2, MIB, 2 * MIB, 6]
    starts = [FIRST_USABLE + sum(sizes[:i]) for i in range(6)]
    parts = [
        Part(starts[0], sizes[0], "boot"),
        Part(starts[1], sizes[1], "meta"),
        Part(starts[3], sizes[3], "swap"),
        Part(starts[4], sizes[4], "log"),
        Part(starts[5], LAST_USABLE - starts[5] + 1, "rest"),
    ]
    assert gpt_errors(disk.content()) == []
    _agree(disk, parts)
    types = [EFI_SYSTEM, BASIC_DATA, SWAP, FS_DATA, FS_DATA]
    assert host_types(disk) == [str(kind) for kind in types]
    unique = [guid for _, guid in gpt_guids(disk.content())]
    assert len(set(unique)) == len(parts)
    data = blank()[FIRST_USABLE * 512 : (LAST_USABLE + 1) * 512]
    assert disk.blocks(FIRST_USABLE, LAST_USABLE - 33) == data


@mkgpt
def test_mkgpt_rewrite(disk: Disk) -> None:
    """A second ``mkgpt write`` replaces the table.

    "Use write to replace the GPT".  UEFI 5.3.3: "Any time a new
    partition entry is created a new GUID must be generated for that
    partition".

    :param disk: disk without a table
    """
    guids = []
    for spec, parts in (
        ("one:1 two:1", [Part(34, MIB, "one"), Part(34 + MIB, MIB, "two")]),
        ("one:1", [Part(34, MIB, "one")]),
    ):
        code, out = nsh(f"mkgpt write {disk.dev} {spec}")
        assert code == 0, out
        assert gpt_errors(disk.content()) == []
        _agree(disk, parts)
        guids += [guid for _, guid in gpt_guids(disk.content())]
    assert len(set(guids)) == 3


@mkgpt
def test_mkgpt_protective_mbr(disk: Disk) -> None:
    """The protective MBR covers the disk.

    UEFI 5.2.3: "One of the Partition Records shall be as defined in
    table 12": BootIndicator "Set to 0x00", OSType "Set to 0xEE",
    StartingLBA "Set to 0x00000001", SizeInLBA "Set to the size of the
    disk minus one"; "The remaining Partition Records shall each be set
    to zeros."

    :param disk: disk without a table
    """
    code, out = nsh(f"mkgpt write {disk.dev} all:-1")
    assert code == 0, out
    mbr = disk.blocks(0, 1)
    flag, _, kind, _, first, count = RECORD.unpack_from(mbr, RECORDS)
    assert (flag, kind, first, count) == (0, 0xEE, 1, LAST)
    assert mbr[RECORDS + 16 : 510] == bytes(48)
    assert mbr[510:] == b"\x55\xaa"


@mkgpt
@pytest.mark.xfail(strict=True, reason=CHS_BUG, raises=KnownBugError)
def test_mkgpt_protective_chs(disk: Disk) -> None:
    """The protective record starts at the CHS address of LBA 1.

    UEFI 5.2.3: "One of the Partition Records shall be as defined in
    table 12", StartingCHS "Set to 0x000200, corresponding to the
    Starting LBA field."  Its three bytes are head, sector and track
    (``MBR_PARTITION_RECORD``).

    :param disk: disk without a table
    """
    code, out = nsh(f"mkgpt write {disk.dev} all:-1")
    assert code == 0, out
    start = RECORD.unpack_from(disk.blocks(0, 1), RECORDS)[1]
    if start == b"\x00\x01\x00":
        raise KnownBugError(start.hex())
    assert start == b"\x00\x02\x00"


BAD_SPECS = {
    "none": "",
    "duplicate": "one:1 two:1 one:1",
    "after-rest": "all:-1 more:1",
    "too-large": "one:8M",
    "one-sector-too-large": "one:8159k",
    "zero": "one:0k",
    "negative": "one:-2",
    "no-number": "one:x",
    "no-size": "one",
    "name-37": "n" * 37 + ":1",
    "overflow": "one:18014398509481985k",
}


@mkgpt
@pytest.mark.parametrize("name", list(BAD_SPECS))
def test_mkgpt_bad_partition(disk: Disk, name: str) -> None:
    """A partition list that cannot be done fails and writes nothing.

    "The exact values 0 and -1 allocate all remaining usable space, so
    such an entry must be last."  "Partition names must otherwise be
    unique."  UEFI 5.3.1: a partition "is within the usable space
    declared by the GPT Header"; PartitionName has 72 bytes.

    :param disk: disk without a table
    :param name: entry of ``BAD_SPECS``
    """
    before = disk.content()
    code, out = nsh(f"mkgpt write {disk.dev} {BAD_SPECS[name]}")
    assert code != 0, out
    assert disk.content() == before


@mkgpt
def test_mkgpt_largest(disk: Disk) -> None:
    """The largest size in KiB that fits is accepted.

    :param disk: disk without a table
    """
    code, out = nsh(f"mkgpt write {disk.dev} one:8158k")
    assert code == 0, out
    assert gpt_errors(disk.content()) == []
    _agree(disk, [Part(FIRST_USABLE, 8158 * 2, "one")])


@mkgpt
def test_mkgpt_file(
    disk: Disk, part_list: Callable[[List[str]], None]
) -> None:
    """``mkgpt write <disk> @<file>`` reads one entry per line.

    "Leading and trailing whitespace is ignored, and blank lines and
    lines beginning with # are ignored."

    :param disk: disk without a table
    :param part_list: writes the file
    """
    part_list(["# name size type", "", "  boot_a:1M=linux  ", "meta 16k=data"])
    code, out = nsh(f"mkgpt write {disk.dev} @{LIST}")
    assert code == 0, out
    assert gpt_errors(disk.content()) == []
    _agree(disk, [Part(34, MIB, "boot_a"), Part(34 + MIB, 32, "meta")])


@mkgpt
def test_mkgpt_entries(
    disk: Disk, part_list: Callable[[List[str]], None]
) -> None:
    """The entry array holds 128 partitions, one more is refused.

    UEFI 5.3.1: the 16,384 bytes reserved for the array are "32 blocks
    for the GPT Partition Entry Array", 128 entries of 128 bytes.

    :param disk: disk without a table
    :param part_list: writes the file
    """
    part_list([f"p{i}:1k" for i in range(128)])
    code, out = nsh(f"mkgpt write {disk.dev} @{LIST}")
    assert code == 0, out
    assert gpt_errors(disk.content()) == []
    _agree(disk, [Part(34 + 2 * i, 2, f"p{i}") for i in range(128)])
    before = disk.content()
    run(f"echo p128:1k >> {LIST}")
    code, out = nsh(f"mkgpt write {disk.dev} @{LIST}")
    assert code != 0, out
    assert disk.content() == before


READ_DAMAGE: Dict[str, int] = {
    "signature": 512,
    "header-crc": 512 + 16,
    "disk-guid": 512 + 60,
    "entry": 2 * 512 + 32,
    "mbr-signature": 510,
}


@mkgpt
def test_mkgpt_read(disk: Disk) -> None:
    """``mkgpt read`` accepts and shows a table made on the host.

    "Use write to replace the GPT and read to verify and display an
    existing GPT".

    :param disk: disk without a table
    """
    parts = [Part(2048, 4096, "boot"), Part(8192, 100, "data")]
    before = disk.load(Gpt(parts).image())
    code, out = nsh(f"mkgpt read {disk.dev}")
    assert code == 0, out
    for part in parts:
        end = part.first + part.count - 1
        words = [str(part.first), str(end), part.name]
        rows = [line.split()[1:] for line in out.splitlines()]
        assert words in rows, out
    assert disk.content() == before


@mkgpt
@pytest.mark.parametrize("name", list(READ_DAMAGE))
def test_mkgpt_read_damaged(disk: Disk, name: str) -> None:
    """``mkgpt read`` fails for a table that is not valid.

    UEFI 5.3.2: "The following test must be performed to determine if a
    GPT is valid: Check the Signature; Check the Header CRC; ... Check
    the CRC of the GUID Partition Entry Array".

    :param disk: disk without a table
    :param name: entry of ``READ_DAMAGE``
    """
    image = Gpt([Part(2048, 4096, "boot")]).image()
    image[READ_DAMAGE[name]] ^= 0xFF
    disk.load(image)
    code, out = nsh(f"mkgpt read {disk.dev}")
    assert code != 0, out


@mkgpt
@pytest.mark.xfail(strict=True, reason=BLOCK_BUG, raises=KnownBugError)
def test_mkgpt_4k() -> None:
    """On 4096-byte blocks the table is valid or refused.

    UEFI 5.3.1: "The primary GPT Header must be located in LBA 1 (i.e.,
    the second logical block)".
    """
    disk = get_disk(4096)
    disk.load(blank())
    code, out = nsh(f"mkgpt write {disk.dev} all:1")
    if host_parts(disk) == [] and disk.content()[512:520] == b"EFI PART":
        raise KnownBugError((code, out))
    assert code != 0 or [part.count for part in host_parts(disk)] == [256]


# mkmbr


@mkmbr
def test_mkmbr_write(disk: Disk) -> None:
    """``mkmbr`` writes one to four partitions of type 0x83.

    "Pass a writable block device and one to four start-sector and
    sector-count pairs. The utility uses 512-byte sectors and partition
    type 0x83."  "The tool replaces the partition table and does not
    format partitions."

    :param disk: disk without a table
    """
    before = disk.content()
    pairs = [(1, 63), (64, 2000), (4096, 100), (4196, LAST + 1 - 4196)]
    for count in (4, 1):
        args = " ".join(f"{first} {size}" for first, size in pairs[:count])
        code, out = nsh(f"mkmbr {disk.dev} {args}")
        assert code == 0, out
        _agree(disk, [Part(*pair) for pair in pairs[:count]])
        assert host_types(disk) == ["0x83"] * count
        assert disk.content()[512:] == before[512:]


@mkmbr
def test_mkmbr_auto(disk: Disk) -> None:
    """``auto`` takes the next free sector and the rest of the disk.

    "mkmbr /dev/ram0 2048 4096 auto auto": "The first partition starts
    at sector 2048 and spans 4096 sectors. The second starts immediately
    afterward and consumes the rest of the disk."

    :param disk: disk without a table
    """
    code, out = nsh(f"mkmbr {disk.dev} 2048 4096 auto auto")
    assert code == 0, out
    _agree(disk, [Part(2048, 4096), Part(6144, LAST + 1 - 6144)])


BAD_PAIRS = {
    "no-pair": "",
    "odd": "2048 100 4096",
    "five": "10 1 20 1 30 1 40 1 50 1",
    "end-after-disk": f"2048 {LAST + 2 - 2048}",
    "start-after-disk": f"{LAST + 2} 1",
    "overlap": "2048 4096 4096 100",
    "sector-0": "0 100",
    "wrap-32": "2048 0xffffffff",
    "wrap-64": "2048 0xffffffffffffffff",
}


@mkmbr
@pytest.mark.parametrize("name", list(BAD_PAIRS))
def test_mkmbr_bad_pairs(
    request: pytest.FixtureRequest, disk: Disk, name: str
) -> None:
    """Pairs that cannot be done fail and write nothing.

    UEFI 5.2.1: "The partition defined by each MBR Partition Record must
    physically reside on the disk (i.e., not exceed the capacity of the
    disk)."; "Each partition must not overlap with other partitions."

    :param request: pytest request
    :param disk: disk without a table
    :param name: entry of ``BAD_PAIRS``
    """
    wraps = name == ("wrap-32" if kv("CONFIG_ARCH_RV32") else "wrap-64")
    if wraps:  # The largest unsigned long of the target
        request.node.add_marker(
            pytest.mark.xfail(
                strict=True, reason=WRAP_BUG, raises=KnownBugError
            )
        )
    before = disk.content()
    code, out = nsh(f"mkmbr {disk.dev} {BAD_PAIRS[name]}")
    if wraps and code == 0:
        raise KnownBugError(host_parts(disk))
    assert code != 0, out
    assert disk.content() == before
