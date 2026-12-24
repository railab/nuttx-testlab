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
"""Helpers of the ``partition`` scenario: disks, ``parttl``, host tools.

QEMU has two virtio-blk disks (``testenv/partition.sh``), the simulator
two loop devices on host files behind hostfs; one with 512-byte blocks,
one with 4096-byte blocks.  A test writes a whole image to the host file
and lets the node parse it.
"""

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, NamedTuple, Tuple

import pytest
from _fs_common import core, fields, fstl_pass, kv, run
from _part_images import DISK_SIZE, Part
from _virtio_common import host_file

HOST_MNT = "/mnt/disks"
IMAGES = {512: "disk.img", 4096: "blk4k.img"}
NODE_DIR = "/dev/tl"
EXTENDED = ("0x5", "0xf", "0x85")

PART_RE = r"parttl: part index=(\d+) first=(\d+) n=(\d+) bs=(\d+) name=(.*)"
VERDICT_RE = r"parttl: (PASS|FAIL) [^\r\n]*(?=[\r\n])"

_DISKS: Dict[int, "Disk"] = {}


class KnownBugError(Exception):
    """A result matched the signature of a known upstream bug."""


class NodeDownError(Exception):
    """The node gave no verdict; it was rebooted."""


class Listing(NamedTuple):
    """What ``parse_block_partition()`` returned and reported."""

    ret: int
    parts: List[Part]
    endless: bool

    def good(self, parts: List[Part]) -> bool:
        """Tell whether the call succeeded with the given partitions.

        :param parts: partitions sorted by start
        :return: True if it did
        """
        return self.ret >= 0 and self.parts == parts and not self.endless


class Disk:
    """A block device of the node and its image on the host."""

    def __init__(self, path: Path, dev: str, block: int) -> None:
        """Remember where the disk is.

        :param path: image file on the host
        :param dev: device node
        :param block: logical block size
        """
        self.path = path
        self.dev = dev
        self.block = block

    def load(self, image: bytes) -> bytes:
        """Write a whole image.

        :param image: ``DISK_SIZE`` bytes
        :return: the image
        """
        assert len(image) == DISK_SIZE
        with open(self.path, "r+b") as disk:
            disk.write(image)
        return bytes(image)

    def content(self) -> bytes:
        """Read the whole image.

        :return: image
        """
        return self.path.read_bytes()

    def blocks(self, first: int, count: int) -> bytes:
        """Read blocks of the image.

        :param first: first block
        :param count: number of blocks
        :return: data
        """
        return self.content()[
            first * self.block : (first + count) * self.block
        ]


def _sim_disks() -> Dict[int, Disk]:
    """Make two host files and loop devices on them.

    :return: disks by block size
    """
    root = Path(tempfile.mkdtemp(prefix="tlpart"))
    root.chmod(0o777)
    disks = {}
    out = run(f"mount -t hostfs -o fs={root} {HOST_MNT}")
    assert "failed" not in out, out
    for minor, (block, name) in enumerate(IMAGES.items()):
        path = root / name
        path.write_bytes(bytes(DISK_SIZE))
        path.chmod(0o666)
        dev = f"/dev/loop{minor}"
        out = run(f"losetup -b {block} {dev} {HOST_MNT}/{name}")
        assert "failed" not in out, out
        disks[block] = Disk(path, dev, block)
    return disks


def _qemu_disks() -> Dict[int, Disk]:
    """Find the virtio-blk node of each image by its block size.

    :return: disks by block size
    """
    disks = {}
    for minor in range(len(IMAGES)):
        dev = f"/dev/virtblk{minor}"
        block = int(fstl_pass(f"geom {dev}")["sectorsize"])
        disks[block] = Disk(host_file(IMAGES[block]), dev, block)
    assert set(disks) == set(IMAGES), disks
    return disks


def get_disk(block: int = 512) -> Disk:
    """Return a disk; set the disks up on first use and after a reboot.

    :param block: logical block size
    :return: disk
    """
    if kv("CONFIG_SIM_HOSTFS"):
        if f"{HOST_MNT} type hostfs" not in run("mount"):
            _DISKS.update(_sim_disks())
    elif not _DISKS:
        _DISKS.update(_qemu_disks())
    return _DISKS[block]


def parttl(args: str, timeout: int = 20) -> str:
    """Run ``parttl`` and return its output up to the verdict.

    :param args: command and arguments
    :param timeout: seconds to wait for the verdict
    :return: output with the verdict line
    """
    ret = core().sendCommandReadUntilPattern(
        f"parttl {args}", pattern=VERDICT_RE, timeout=timeout
    )
    output = str(ret.output)
    if not re.search(VERDICT_RE, output):
        assert pytest.products[0].reboot(), "reboot failed"
        raise NodeDownError(f"parttl {args}: {output[-1500:]}")
    return output


def verdict(args: str) -> Dict[str, str]:
    """Run ``parttl``, require a PASS verdict and return its fields.

    :param args: command and arguments
    :return: ``key=value`` fields of the verdict line
    """
    found = re.search(VERDICT_RE, parttl(args))
    assert found and found.group(1) == "PASS", (args, found)
    return fields(found.group(0))


def node_parts(disk: Disk) -> Listing:
    """Let the node parse the partition table of a disk.

    :param disk: disk
    :return: return value and partitions, sorted by start
    """
    output = parttl(f"list {disk.dev}")
    parts = []
    for match in re.finditer(PART_RE, output):
        assert int(match.group(4)) == disk.block, match.group(0)
        first, count = int(match.group(2)), int(match.group(3))
        parts.append(Part(first, count, match.group(5).rstrip("\r")))
    found = re.search(VERDICT_RE, output)
    assert found
    if " endless " in found.group(0):
        # The handler left the parser with exit(): start afresh
        assert pytest.products[0].reboot(), "reboot failed"
        return Listing(0, parts, True)
    values = fields(found.group(0))
    assert int(values["n"]) == len(parts), output
    return Listing(int(values["ret"]), sorted(parts), False)


def _partx(disk: Disk) -> List[Dict[str, str]]:
    """Read the partition table of an image with ``partx``.

    :param disk: disk
    :return: columns of each partition
    """
    out = subprocess.run(
        ["partx", "-S", str(disk.block), "-P", "-o"]
        + ["START,SECTORS,TYPE,NAME", str(disk.path)],
        check=False,
        capture_output=True,
        text=True,
    ).stdout
    return [
        dict(re.findall(r'(\w+)="([^"]*)"', line)) for line in out.splitlines()
    ]


def host_parts(disk: Disk) -> List[Part]:
    """Return the partitions that ``partx`` finds in an image.

    :param disk: disk
    :return: partitions sorted by start, without extended ones
    """
    scale = disk.block // 512  # partx counts 512-byte sectors
    return sorted(
        Part(
            int(row["START"]) // scale,
            int(row["SECTORS"]) // scale,
            row["NAME"],
        )
        for row in _partx(disk)
        if row["TYPE"] not in EXTENDED
    )


def host_types(disk: Disk) -> List[str]:
    """Return the partition types that ``partx`` finds in an image.

    :param disk: disk
    :return: types in the order of the table
    """
    return [row["TYPE"] for row in _partx(disk)]


def nsh(cmd: str) -> Tuple[int, str]:
    """Run an NSH command and return its exit status.

    :param cmd: command line
    :return: status and output
    """
    out = run(cmd, timeout=60)
    status = run("echo rc=$?")
    found = re.search(r"rc=(\d+)", status)
    assert found, (out, status)
    return int(found.group(1)), out
