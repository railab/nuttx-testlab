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

"""SPIFFS, NXFFS and mnemofs, checked by ``fstl``.

Three file systems for FLASH, on emulated FLASH:

- ``spiffs``, ``nxffs`` and ``mnemofs``: an MTD device
  (``CONFIG_FILEMTD``) on a file of the host, which the node reaches
  through hostfs (simulator) or virtio 9P (QEMU).  A write clears bits,
  only an erase sets them.  The host makes the file new for each test,
  so it is erased FLASH or an image made on the host;
- ``nand``: mnemofs on the virtual NAND device (``/dev/nand``), which has
  bad blocks and refuses to write a page twice without an erase.

Expectations are quoted from POSIX (pubs.opengroup.org) and from the
NuttX documentation (``Documentation/os/filesystem``), which also gives
the limits of NXFFS: no ``O_APPEND``, no ``O_RDWR``, a file is written
once, from its start to its end.  Tests that need more than that do not
run on NXFFS.

A power loss is SIGKILL to QEMU.
"""

import random
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

import _spiffs_image
import pytest
from _fs_common import (
    console_log_size,
    core,
    fields,
    fstl,
    fstl_pass,
    kv,
    pattern,
    power_off,
    qemu_arg,
    run,
    start_fstl,
)

MNT = "/mnt/flash"
MEDIA = "/mnt/media"
MTD = "/dev/tlmtd"
IMAGE = "flash.img"
POWER_LOSS_ROUNDS = 5
NXFFS_INODE_LEN = 26  # Magic, state, name length, 5 32-bit fields
PL_BASE = 700
PL_STEP = 100


@dataclass
class Kind:
    """A file system and the FLASH it is tested on."""

    fstype: str
    magic: int
    page: int = 0
    erase: int = 0
    size: int = 0


KINDS = {
    "spiffs": Kind("spiffs", 0x20090315, 256, 4096, 256 * 1024),
    "nxffs": Kind("nxffs", 0x4747, 256, 4096, 256 * 1024),
    "mnemofs": Kind("mnemofs", 0x704B8E4D, 512, 16384, 512 * 1024),
    "mnemofs1m": Kind("mnemofs", 0x704B8E4D, 512, 16384, 1024 * 1024),
    "nand": Kind("mnemofs", 0x704B8E4D),
}

SPIFFS_APPEND_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_open() moves the offset to the end "
    "for O_APPEND, spiffs_write() does not: after lseek() the data is "
    "written at the offset set there"
)
SPIFFS_MODIFY_BUG = (
    "fs/spiffs/src/spiffs_volume.c: spiffs_fobj_write() goes on after a "
    "write inside the file is complete and returns the 0 of the empty "
    "spiffs_fobj_modify() that follows: write() of a page or more returns 0"
)
SPIFFS_SEEK_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_seek() refuses an offset beyond the "
    "end of the file with ENOSYS"
)
SPIFFS_EXTEND_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_truncate() returns success for a "
    "length above the file size and does not extend the file"
)
SPIFFS_GC_BUG = (
    "fs/spiffs/src/spiffs_gc.c: spiffs_gc_check() starts spiffs_gc_clean() "
    "on a volume without a free page for spiffs_page_move(): it stops with "
    "ENOSPC half way, a file loses a data page, and no later file can be "
    "created although files were removed"
)
SPIFFS_FLUSH_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_write() caches small writes and "
    "ignores that spiffs_fobj_write() stored a part of the cache page only "
    "when the volume is full: data of successful write() calls is lost"
)
SPIFFS_READDIR_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_readdir() returns EFTYPE, not "
    "ENOENT, at the end of the directory: readdir() sets errno"
)
SPIFFS_UNLINK_BUG = (
    "fs/spiffs/src/spiffs_vfs.c: spiffs_unlink() of an open file sets a "
    "flag only, the name stays until the last close"
)
NXFFS_OFFSET_BUG = (
    "fs/nxffs/nxffs_write.c: nxffs_write() sets the file offset to the "
    "length of the current data block, not of the file"
)
NXFFS_PARTIAL_BUG = (
    "fs/nxffs/nxffs_write.c: nxffs_write() returns ENOSPC after it has "
    "stored a part of the data: the file has bytes that no write() reported"
)
NXFFS_WRSEM_BUG = (
    "fs/nxffs/nxffs_open.c: nxffs_wrclose() and nxffs_wrinode() both post "
    "wrsem: after the first closed file two writers run at once on the "
    "single g_wrfile"
)
NXFFS_PACK_BUG = (
    "fs/nxffs/nxffs_pack.c: nxffs_wrinodehdr() does not call "
    "nxffs_updateinode() when the inode header is in an earlier erase "
    "block: an open file keeps its old FLASH offsets"
)
NXFFS_REFORMAT_BUG = (
    "fs/nxffs/nxffs_reformat.c: nxffs_reformat() keeps the cached block "
    "and the offsets of the first inode and of the free FLASH from before "
    "the erase: files written after FIOC_REFORMAT are not found"
)
SPIFFS_MOVE_BUG = (
    "fs/spiffs/src/spiffs_core.c: spiffs_page_move() writes a page before "
    "its object lookup entry: after a power loss between the two the page "
    "is taken as free and written again without an erase"
)
NXFFS_LIMITS_BUG = (
    "fs/nxffs/nxffs_initialize.c: nxffs_limits() counts the bytes that "
    "nxffs_getc() returns, not the block headers it skips: after a file "
    "without inode header the free FLASH starts too early and a new file "
    "is written over old data"
)
MNEMOFS_SUPERBLOCK_BUG = (
    "fs/mnemofs/mnemofs.c: mnemofs_write_superblock() writes the superblock "
    "page again without an erase when the root directory moves to a new "
    "block: EACCES from NAND, a volume that does not mount on FLASH that "
    "clears bits"
)
MNEMOFS_TRUNCATE_BUG = (
    "fs/mnemofs/mnemofs_dirent.c: mfs_dir_truncate_file() changes the size "
    "and keeps the last page as the start of the page list, which is "
    "searched by size: the data is lost"
)
MNEMOFS_DIRLOC_BUG = (
    "fs/mnemofs/mnemofs_file.c: mfs_file_open() with O_TRUNC keeps the old "
    "place of the directory entry when mfs_file_reset_empty() moves the "
    "directory to a new block: what is written then is lost"
)
MNEMOFS_ROOTDIR_BUG = (
    "fs/mnemofs/mnemofs_dirent.c: mfs_parent_dir() compares the page number "
    "of a file with the block number of the root directory: write() or "
    "open() fails with EBUSY when they are equal"
)
MNEMOFS_DIRSIZE_BUG = (
    "fs/mnemofs/mnemofs_dirent.c: mfs_direntry_add_noflush() puts one entry "
    "in a page and a directory in one block: 30 files fill a directory of "
    "an empty volume, and unlink() then fails with ENOSPC"
)
MNEMOFS_STATFS_BUG = (
    "fs/mnemofs/mnemofs.c: mnemofs_statfs() has f_bsize in pages, f_blocks "
    "in erase blocks and an f_bfree that does not change"
)

# Known upstream bugs: by volume and test[-case], the reason and what the
# failing check shows

KNOWN_BUGS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "spiffs": {
        "test_flashfs_append_after_seek": (
            SPIFFS_APPEND_BUG,
            "FAIL append step=2",
        ),
        "test_flashfs_overwrite-512": (
            SPIFFS_MODIFY_BUG,
            "FAIL patch write pos=1000 ret=0 want=512",
        ),
        "test_flashfs_overwrite_grow": (
            SPIFFS_MODIFY_BUG,
            "dd: failed to write",
        ),
        "test_flashfs_gap": (SPIFFS_SEEK_BUG, "FAIL gap lseek errno=ENOSYS"),
        "test_flashfs_truncate-7000": (
            SPIFFS_EXTEND_BUG,
            "FAIL resize size=5000 good=5000 want=7000",
        ),
        "test_flashfs_full_volume": (
            SPIFFS_GC_BUG,
            r"FAIL chkvol f\d+ errno=257",
        ),
        "test_flashfs_space_reuse": (
            SPIFFS_GC_BUG,
            "FAIL write open ret=-1 errno=ENOSPC",
        ),
        "test_flashfs_fill_one_file-100": (
            SPIFFS_FLUSH_BUG,
            r"FAIL fillone data written=178200 st_size=178000",
        ),
        "test_flashfs_directory_entries": (
            SPIFFS_READDIR_BUG,
            "FAIL dirents end n=3 errno=135",
        ),
        "test_flashfs_unlink_open_file": (
            SPIFFS_UNLINK_BUG,
            "FAIL unlopen name errno=EEXIST",
        ),
        "test_spiffs_interrupted_update": (
            SPIFFS_MOVE_BUG,
            "FAIL verify open ret=-1 errno=ENOENT",
        ),
    },
    "nxffs": {
        "test_flashfs_offset_after_write": (
            NXFFS_OFFSET_BUG,
            r"FAIL seekcur pos=\d+ want=300",
        ),
        "test_flashfs_fill_one_file-100": (
            NXFFS_PARTIAL_BUG,
            r"FAIL fillone data written=2467\d\d st_size=2467\d\d",
        ),
        "test_flashfs_fill_one_file-500": (
            NXFFS_PARTIAL_BUG,
            r"FAIL fillone data written=246500 st_size=2467\d\d",
        ),
        "test_nxffs_second_writer_waits": (
            NXFFS_WRSEM_BUG,
            "FAIL twowr second open did not wait",
        ),
        "test_nxffs_optimize_open_file": (
            NXFFS_PACK_BUG,
            "FAIL packrd pos=4500 ret=-1",
        ),
        "test_nxffs_reformat": (
            NXFFS_REFORMAT_BUG,
            "FAIL verify open ret=-1 errno=ENOENT",
        ),
        "test_nxffs_interrupted_write": (
            NXFFS_LIMITS_BUG,
            "FAIL verify open ret=-1 errno=ENOENT",
        ),
    },
    "mnemofs": {
        "test_flashfs_overwrite-100": (
            MNEMOFS_SUPERBLOCK_BUG,
            "mount failed: 22",
        ),
        "test_flashfs_truncate-2000": (
            MNEMOFS_TRUNCATE_BUG,
            "FAIL resize size=2000 good=(0|-1) want=2000",
        ),
        "test_flashfs_truncate-7000": (
            MNEMOFS_TRUNCATE_BUG,
            "FAIL resize size=7000 good=(0|-1) want=7000",
        ),
        "test_flashfs_rewrite": (
            MNEMOFS_DIRLOC_BUG,
            r"FAIL rewrite data n=\d+ errno=EIO",
        ),
        "test_flashfs_many_files": (
            MNEMOFS_DIRSIZE_BUG,
            "files created: .*'30'.*ENOSPC",
        ),
        "test_flashfs_full_volume": (
            MNEMOFS_SUPERBLOCK_BUG,
            "mount failed: 22",
        ),
        "test_flashfs_space_reuse": (
            MNEMOFS_DIRSIZE_BUG,
            "FAIL err unlink errno=ENOSPC",
        ),
        "test_flashfs_statfs": (MNEMOFS_STATFS_BUG, "statfs size=16384 "),
        "test_flashfs_power_loss": (
            MNEMOFS_SUPERBLOCK_BUG,
            "mount failed: 22",
        ),
    },
    "mnemofs1m": {
        "test_mnemofs_page_numbers": (
            MNEMOFS_ROOTDIR_BUG,
            "FAIL rewrite write n=.* errno=EBUSY",
        ),
    },
    "nand": {
        "test_flashfs_statfs": (MNEMOFS_STATFS_BUG, "statfs bfree "),
        "test_flashfs_truncate-2000": (
            MNEMOFS_TRUNCATE_BUG,
            "FAIL resize size=2000 good=-1 want=2000",
        ),
        "test_flashfs_truncate-7000": (
            MNEMOFS_TRUNCATE_BUG,
            "FAIL resize size=7000 good=-1 want=7000",
        ),
        "test_flashfs_concurrent": (
            MNEMOFS_SUPERBLOCK_BUG,
            "FAIL conc n=4 started=4 failed=",
        ),
        **{
            name: (MNEMOFS_SUPERBLOCK_BUG, "FAIL .*errno=EACCES")
            for name in (
                "test_flashfs_write_verify",
                "test_flashfs_overwrite-100",
                "test_flashfs_overwrite-512",
                "test_flashfs_offset_after_write",
                "test_flashfs_rewrite",
                "test_flashfs_many_files",
                "test_flashfs_full_volume",
                "test_flashfs_space_reuse",
                "test_flashfs_fill_one_file-100",
                "test_flashfs_fill_one_file-500",
            )
        },
    },
}

ALL = ["spiffs", "nxffs", "mnemofs", "nand"]
FILE_MTD = ["spiffs", "nxffs", "mnemofs"]
REWRITABLE = ["spiffs", "mnemofs", "nand"]
MNEMOFS = ["mnemofs", "nand"]


class KnownBugError(Exception):
    """The check failed with the signature of a known upstream bug."""


@dataclass
class Volume:
    """A mounted file system."""

    name: str
    kind: Kind
    known: str = ""

    def fstl(self, args: str, timeout: int = 120) -> Dict[str, str]:
        """Run ``fstl`` and require PASS.

        :param args: arguments, ``@`` stands for the mount point
        :param timeout: seconds to wait for the verdict
        :return: ``key=value`` fields of the verdict
        :raises KnownBugError: if the verdict is the one of the known bug
         of this test
        """
        cmd = args.replace("@", MNT)
        return self.judge(cmd, fstl(cmd, timeout))

    def judge(self, cmd: str, verdict: str) -> Dict[str, str]:
        """Require a PASS verdict.

        :param cmd: arguments of the ``fstl`` run
        :param verdict: its verdict line
        :return: ``key=value`` fields of the verdict
        :raises KnownBugError: if the verdict is the one of the known bug
         of this test
        """
        if verdict.startswith("fstl: PASS"):
            return fields(verdict)
        if self.known and re.search(self.known, verdict):
            raise KnownBugError(f"fstl {cmd}: {verdict}")
        raise AssertionError(f"fstl {cmd}: {verdict!r}")

    def known_if(self, wrong: bool, text: str) -> None:
        """Fail if a check outside ``fstl`` is wrong.

        :param wrong: result of the check
        :param text: description of the wrong result
        :raises KnownBugError: if the text is the one of the known bug
        """
        if wrong and self.known and re.search(self.known, text):
            raise KnownBugError(text)
        assert not wrong, text

    def mount(self, options: str = "") -> None:
        """Mount the volume.

        :param options: mount options
        """
        dev = "/dev/nand" if self.name == "nand" else MTD
        opts = f"-o {options} " if options else ""
        if self.name == "nxffs":
            fstl_pass(f"nxinit {MTD}", 120)
            dev = ""
        out = run(f"mount -t {self.kind.fstype} {opts}{dev} {MNT}", 120)
        self.known_if("failed" in out, f"mount: {out}")
        assert f"{MNT} type" in run("mount")

    def remount(self) -> None:
        """Unmount and mount: the volume is read from the FLASH again."""
        _umount()
        self.mount()


def _umount() -> None:
    """Unmount the volume."""
    out = run(f"umount {MNT}", 60)
    assert "failed" not in out, out


def _media_dir() -> Path:
    """Return the host directory with the FLASH file, reachable by node.

    :return: host path
    """
    if kv("CONFIG_SIM_HOSTFS"):
        root = Path(tempfile.gettempdir()) / "tlflashfs"
        root.mkdir(exist_ok=True)
        root.chmod(0o777)
        cmd = f"mount -t hostfs -o fs={root} {MEDIA}"
    else:
        root = qemu_arg(r"-fsdev\s+local,id=tlfs,\S*?path=")
        assert root.is_dir(), f"{root} missing (testenv/v9fs.sh start)"
        cmd = f"mount -t v9fs -o trans=virtio,tag=tlshare {MEDIA}"
    if f"{MEDIA} type" not in run("mount"):
        out = run(cmd)
        assert "failed" not in out, out
    return root


def _attach(kind: Kind) -> None:
    """Make the MTD device on the FLASH file.

    :param kind: file system and geometry
    """
    out = run(
        f"lomtd -b {kind.page} -e {kind.erase} {MTD} {MEDIA}/{IMAGE}", 60
    )
    assert "ailed" not in out, out


def _detach() -> None:
    """Take the volume and the MTD device of an earlier test away."""
    if f"{MNT} type" in run("mount"):
        _umount()
    if "tlmtd" in run("ls /dev"):
        out = run(f"lomtd -d {MTD}")
        assert "ailed" not in out, out


def _prepare(vol: Volume, image: bytes = b"") -> None:
    """Mount a volume on new FLASH.

    :param vol: volume
    :param image: FLASH contents, erased FLASH if empty
    """
    _detach()
    if vol.name == "nand":
        if " nand\r" not in run("ls /dev").replace("\n", "\r"):
            run("nand", 60)
        vol.mount("forceformat")
        return
    erased = b"\xff" * vol.kind.size
    (_media_dir() / IMAGE).write_bytes(image or erased)
    _attach(vol.kind)
    vol.mount("forceformat" if vol.kind.fstype == "mnemofs" else "")


@pytest.fixture(scope="module", autouse=True)
def media() -> Iterator[None]:
    """Skip builds without the MTD device on a file, clean up at the end."""
    if not kv("CONFIG_FILEMTD"):
        pytest.skip("no CONFIG_FILEMTD")
    yield
    if core().device.notalive:
        return
    _detach()
    root = _media_dir()
    run(f"umount {MEDIA}")
    (root / IMAGE).unlink(missing_ok=True)
    if kv("CONFIG_SIM_HOSTFS"):
        shutil.rmtree(root)


@pytest.fixture(params=ALL)
def vol(request: pytest.FixtureRequest) -> Volume:
    """Mount a file system on new FLASH.

    A test of ``KNOWN_BUGS`` is expected to fail with the signature
    given there.

    :param request: pytest request
    :return: the volume
    """
    made = Volume(request.param, KINDS[request.param])
    options = [f"CONFIG_FS_{made.kind.fstype.upper()}"]
    if made.name == "nand":
        options.append("CONFIG_TESTING_NAND_SIM")
    for opt in options:
        if not kv(opt):
            pytest.skip(f"no {opt}")
    case = [
        part
        for part in str(request.node.callspec.id).split("-")
        if part != made.name
    ]
    name = "-".join([str(request.node.originalname), *case])
    if name in KNOWN_BUGS[made.name]:
        reason, made.known = KNOWN_BUGS[made.name][name]
        request.applymarker(
            pytest.mark.xfail(strict=True, raises=KnownBugError, reason=reason)
        )
    _prepare(made)
    return made


def only(*names: str) -> pytest.MarkDecorator:
    """Run a test on some of the volumes only.

    :param names: names in ``KINDS``
    :return: decorator
    """
    return pytest.mark.parametrize("vol", names, indirect=True)


def _names(path: str = MNT) -> List[str]:
    """Return the names NSH ``ls`` prints for a directory.

    :param path: node directory
    :return: sorted names
    """
    out = run(f"ls {path}", 60)
    head, found, rest = out.partition(f"{path}:")
    assert found, out
    lines = [line.strip() for line in rest.splitlines()]
    return sorted(
        line.rstrip("/") for line in lines if line and "nsh>" not in line
    )


# Data


def test_flashfs_write_verify(vol: Volume) -> None:
    """Files of several sizes are read back, also after a remount.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."
    """
    sizes = (0, 1, 251, 4096, 30000)
    for size in sizes:
        vol.fstl(f"write @/w{size} {size} -s {size}")
    for _ in range(2):
        for size in sizes:
            assert vol.fstl(f"stat @/w{size}")["size"] == str(size)
            vol.fstl(f"verify @/w{size} {size} -s {size}")
            vol.fstl(f"verify @/w{size} {size} -s {size} -b 77")
        vol.remount()


@only(*REWRITABLE)
def test_flashfs_append_reopen(vol: Volume) -> None:
    """Data appended after a reopen continues the file.

    POSIX open(), O_APPEND: "If set, the file offset shall be set to the
    end of the file prior to each write."
    """
    vol.fstl("write @/a 3000 -s 4")
    vol.fstl("write @/a 500 -s 4 -a")
    vol.fstl("verify @/a 3500 -s 4")
    vol.remount()
    vol.fstl("verify @/a 3500 -s 4")


@only(*REWRITABLE)
def test_flashfs_append_after_seek(vol: Volume) -> None:
    """lseek() does not move an O_APPEND write away from the end.

    POSIX write(): "If the O_APPEND flag of the file status flags is set,
    the file offset shall be set to the end of the file prior to each
    write".
    """
    vol.fstl("append @/a")


@pytest.mark.parametrize("chunk", [100, 512])
@only(*REWRITABLE)
def test_flashfs_overwrite(vol: Volume, chunk: int) -> None:
    """The middle of a file is overwritten, less or more than a page a time.

    POSIX write(): "Before successful return from write(), the file
    offset shall be incremented by the number of bytes actually written."
    and the read() rule of ``test_flashfs_write_verify``.
    """
    vol.fstl(f"patch @/p 6000 1000 2500 -b {chunk}")
    vol.remount()
    vol.fstl("patch @/p 6000 1000 2500 -a")


@only(*REWRITABLE)
def test_flashfs_overwrite_grow(vol: Volume) -> None:
    """``dd`` overwrites a file of 700 bytes with 1536 bytes.

    The first 512-byte write is inside the file, the second one goes past
    its end.  POSIX write(): "Upon successful completion, these functions
    shall return the number of bytes actually written".
    """
    vol.fstl("write @/src 1536 -s 9")
    vol.fstl("write @/dst 700 -s 4")
    dd = f"dd if={MNT}/src of={MNT}/dst bs=512 count=3 conv=nocreat,notrunc"
    out = run(dd, 60)
    vol.known_if("failed" in out, out)
    vol.remount()
    vol.fstl("verify @/dst 1536 -s 9")


@only(*REWRITABLE)
def test_flashfs_gap(vol: Volume) -> None:
    """A write past the end leaves a gap of zeros.

    POSIX lseek(): "The lseek() function shall allow the file offset to
    be set beyond the end of the existing data in the file. If data is
    later written at this point, subsequent reads of data in the gap
    shall return bytes with the value 0 until data is actually written
    into the gap."
    """
    vol.fstl("gap @/g 1000 700")


@pytest.mark.parametrize("new", [0, 2000, 7000])
@only(*REWRITABLE)
def test_flashfs_truncate(vol: Volume, new: int) -> None:
    """truncate() of a 5000-byte file.

    POSIX truncate(): "If the file previously was larger than length, the
    extra data is discarded. If the file was previously shorter than
    length, its size is increased, and the extended area appears as if it
    were zero-filled."
    """
    vol.fstl(f"resize @/t 5000 {new}")


def test_flashfs_offset_after_write(vol: Volume) -> None:
    """The file offset follows the bytes written.

    POSIX write(): "Before successful return from write(), the file
    offset shall be incremented by the number of bytes actually written."
    """
    vol.fstl("seekcur @/s 5000 -b 100")


def test_flashfs_dup(vol: Volume) -> None:
    """Writes through a descriptor and its dup() continue each other.

    POSIX dup() is fcntl(fildes, F_DUPFD, 0), and fcntl() F_DUPFD: "The
    new file descriptor shall refer to the same open file description as
    the original file descriptor, and shall share any locks."
    """
    vol.fstl("dupwr @/d")


def test_flashfs_rewrite(vol: Volume) -> None:
    """A file replaced again and again wears blocks out of its own only.

    100 versions of 10000 bytes write several times the size of the
    volume, so blocks are erased and other data is moved.  POSIX open(),
    O_TRUNC: "its length shall be truncated to 0".
    """
    vol.fstl("write @/keep 5000 -s 9")
    vol.fstl("rewrite @/r 10000 100", 900)
    vol.fstl("verify @/keep 5000 -s 9")
    vol.remount()
    vol.fstl("verify @/keep 5000 -s 9")
    vol.fstl("verify @/r 10000 -s 100")


@only("mnemofs1m")
def test_mnemofs_page_numbers(vol: Volume) -> None:
    """A file is replaced 1000 times on 64 blocks of 32 pages.

    ``test_flashfs_rewrite`` with only one file and more blocks than
    pages in a block.
    """
    vol.fstl("rewrite @/r 10000 1000", 1200)


@only(*REWRITABLE)
def test_flashfs_concurrent(vol: Volume) -> None:
    """Four threads write and check a file each at the same time.

    The read() rule of ``test_flashfs_write_verify``.  NXFFS has one
    writer at a time, see ``test_nxffs_second_writer_waits``.
    """
    vol.fstl("conc @ 4 8000", 300)


# Space


def test_flashfs_many_files(vol: Volume) -> None:
    """64 small files in the root, listed and read after a remount.

    6400 bytes: POSIX open() [ENOSPC] is for "The directory or file
    system that would contain the new file cannot be expanded".
    """
    count = 64
    got = vol.fstl(f"fillvol @ 100 -n {count}", 600)
    vol.known_if(got["n"] != str(count), f"files created: {got}")
    vol.remount()
    vol.fstl(f"chkvol @ 100 -n {count}", 300)
    names = _names()
    want = sorted(f"f{i}" for i in range(count))
    vol.known_if(names != want, f"ls: {names}")


def test_flashfs_full_volume(vol: Volume) -> None:
    """Files stay whole when the volume is full, also after a remount.

    POSIX write(), [ENOSPC]: "There was no free space remaining on the
    device containing the file."
    """
    count = vol.fstl("fillvol @ 3000", 900)["n"]
    assert int(count) > 1
    vol.fstl(f"chkvol @ 3000 -n {count}", 300)
    vol.remount()
    vol.fstl(f"chkvol @ 3000 -n {count}", 300)


def test_flashfs_space_reuse(vol: Volume) -> None:
    """The space of removed files is used again on a full volume.

    POSIX unlink(): "When the file's link count becomes 0 and no process
    has a reference to the file via an open file descriptor or a memory
    mapping (see mmap()), the space occupied by the file shall be freed".
    Eight files are removed, one as big as each of them is written.
    """
    count = int(vol.fstl("fillvol @ 3000", 900)["n"])
    assert count > 8
    for i in range(count - 8, count):
        vol.fstl(f"err unlink @/f{i} OK")
    vol.fstl("write @/new 3000 -s 5", 300)
    vol.fstl("verify @/new 3000 -s 5")
    vol.fstl(f"chkvol @ 3000 -n {count - 8}", 300)


@pytest.mark.parametrize("chunk", [100, 500])
def test_flashfs_fill_one_file(vol: Volume, chunk: int) -> None:
    """One file is written until ENOSPC; it holds all that was written.

    POSIX write(): "If a write() requests that more bytes be written than
    there is room for (for example, the file size limit of the process or
    the physical end of a medium), only as many bytes as there is room
    for shall be written." and "Before successful return from write(), the
    file offset shall be incremented by the number of bytes actually
    written."
    """
    vol.fstl(f"fillone @/one -b {chunk}", 900)


def test_flashfs_statfs(vol: Volume) -> None:
    """statfs() has the type, a size and, except NXFFS, the free space.

    POSIX <sys/statvfs.h>: "f_bfree Total number of free blocks."  NXFFS
    documentation: "The statfs() implementation is minimal.  It should
    have some calculation of the f_bfree, f_bavail, f_files, f_ffree
    return values."
    """
    before = vol.fstl("statfs @")
    assert int(before["type"], 0) == vol.kind.magic
    if vol.kind.size:
        total = int(before["bsize"]) * int(before["blocks"])
        vol.known_if(
            not vol.kind.size // 2 <= total <= vol.kind.size,
            f"statfs size={total} of {vol.kind.size}",
        )
    if vol.name == "nxffs":
        return
    vol.fstl("write @/s 20000")
    after = vol.fstl("statfs @")
    used = int(before["bfree"]) - int(after["bfree"])
    vol.known_if(
        used <= 0, f"statfs bfree {before['bfree']} -> {after['bfree']}"
    )


# Names


def test_flashfs_name_length(vol: Volume) -> None:
    """The longest name works, one character more is refused.

    POSIX open(), [ENAMETOOLONG]: "The length of a component of a
    pathname is longer than {NAME_MAX}."  POSIX <sys/statvfs.h>:
    "f_namemax Maximum filename length."
    """
    limit = int(kv("CONFIG_NAME_MAX"))
    if vol.name != "nxffs":
        limit = int(vol.fstl("statfs @")["namelen"])
    name = "n" * limit
    vol.fstl(f"write @/{name} 10")
    vol.fstl(f"verify @/{name} 10")
    assert _names() == [name]
    vol.fstl(f"err open @/{name}n ENAMETOOLONG")


def test_flashfs_directory_entries(vol: Volume) -> None:
    """readdir() returns the files, then the end of the directory.

    POSIX readdir(): "When the end of the directory is encountered, a
    null pointer shall be returned and errno is not changed."
    """
    for name in ("a", "b", "c"):
        vol.fstl(f"write @/{name} 10")
    assert vol.fstl("dirents @")["n"] == "3"


@only("spiffs", "nxffs")
def test_flashfs_slash_in_name(vol: Volume) -> None:
    """A flat file system keeps '/' in a file name.

    NXFFS documentation: "There are no directories, however, '/' may be
    used within a file name string providing some illusion of
    directories."  spiffsgen.py stores the path of a file as its name.
    """
    vol.fstl("write @/d/e/f 3000 -s 1")
    vol.fstl("write @/d/e/g 2000 -s 2")
    vol.remount()
    vol.fstl("verify @/d/e/f 3000 -s 1")
    vol.fstl("verify @/d/e/g 2000 -s 2")


@only(*MNEMOFS)
def test_flashfs_directories(vol: Volume) -> None:
    """mkdir(), files at two levels, rmdir(), kept over a remount.

    POSIX rmdir(): "The rmdir() function shall remove a directory whose
    name is given by path. The directory shall be removed only if it is
    an empty directory."
    """
    vol.fstl("err mkdir @/d OK")
    vol.fstl("err mkdir @/d EEXIST")
    vol.fstl("err mkdir @/d/e OK")
    vol.fstl("write @/d/a 1000 -s 1")
    vol.fstl("write @/d/e/b 1000 -s 2")
    vol.remount()
    vol.fstl("verify @/d/a 1000 -s 1")
    vol.fstl("verify @/d/e/b 1000 -s 2")
    assert _names(f"{MNT}/d") == ["a", "e"]
    vol.fstl("err rmdir @/d/e ENOTEMPTY|EEXIST")
    vol.fstl("err unlink @/d/e/b OK")
    vol.fstl("err rmdir @/d/e OK")
    vol.fstl("err stat @/d/e ENOENT")
    vol.fstl("verify @/d/a 1000 -s 1")


@only(*REWRITABLE)
def test_flashfs_rename_replaces(vol: Volume) -> None:
    """rename() to an existing name replaces that file.

    POSIX rename(): "Otherwise, if the directory entry named by new
    exists, it shall be removed and old renamed to new."
    """
    vol.fstl("write @/a 100 -s 1")
    vol.fstl("write @/b 200 -s 2")
    vol.fstl("err rename @/a @/b OK")
    vol.fstl("verify @/b 100 -s 1")
    vol.fstl("err stat @/a ENOENT")
    vol.remount()
    vol.fstl("verify @/b 100 -s 1")
    assert _names() == ["b"]


@only("spiffs")
def test_flashfs_rename_open_file(vol: Volume) -> None:
    """A descriptor goes on with its file after rename().

    POSIX open(): "It shall create an open file description that refers
    to a file and a file descriptor that refers to that open file
    description.", and the read() rule of ``test_flashfs_write_verify``.
    mnemofs and NXFFS refuse to rename an open file.
    """
    vol.fstl("renopen @/a @/b")


def test_flashfs_unlink_open_file(vol: Volume) -> None:
    """unlink() of an open file removes the name, the data stays.

    POSIX unlink(): "If one or more processes have such a reference to
    the file when the last link is removed, the link shall be removed
    before unlink() returns, but the removal of the file contents shall
    be postponed until there are no such references to the file."
    [EBUSY] is allowed: "it is being used by the system or another
    process and the implementation considers this an error."
    """
    cmd = f"unlopen {MNT}/u"
    verdict = fstl(cmd)
    if verdict == "fstl: FAIL unlopen unlink errno=EBUSY":
        vol.fstl("verify @/u 3000 -s 1")
        vol.fstl("err unlink @/u OK")
    else:
        vol.judge(cmd, verdict)


@pytest.mark.parametrize(
    ("args", "expect"),
    [
        pytest.param("open @/none", "ENOENT", id="open"),
        pytest.param("stat @/none", "ENOENT", id="stat"),
        pytest.param("unlink @/none", "ENOENT", id="unlink"),
        pytest.param("excl @/a", "EEXIST", id="excl"),
        pytest.param("rdwrite @/a", "EBADF", id="rdwrite"),
        pytest.param("seekneg @/a", "EINVAL", id="seekneg"),
    ],
)
def test_flashfs_errno(vol: Volume, args: str, expect: str) -> None:
    """Errors of open(), stat(), unlink(), write() and lseek().

    POSIX [ENOENT]: "A component of path does not name an existing file";
    open() [EEXIST]: "O_CREAT and O_EXCL are set, and the named file
    exists."; write() [EBADF]: "The fildes argument is not a valid file
    descriptor open for writing."; lseek() [EINVAL]: "the resulting file
    offset would be negative for a regular file".
    """
    vol.fstl("write @/a 100 -s 1")
    vol.fstl(f"err {args} {expect}")
    vol.fstl("verify @/a 100 -s 1")


def test_flashfs_umount_busy(vol: Volume) -> None:
    """umount2() with flags 0 refuses while a file is open.

    ``include/sys/mount.h`` has MNT_FORCE and MNT_DETACH to unmount a
    busy volume; without them it is EBUSY and the file stays usable.
    """
    vol.fstl(f"umbusy @/a {MNT}")
    vol.fstl("verify @/a 1000 -s 6")


# NXFFS as documented


@only("nxffs")
def test_nxffs_write_once(vol: Volume) -> None:
    """A closed file is not extended, but can be written anew.

    NXFFS documentation: "Files may not be increased in size after they
    have been closed.  The O_APPEND open flag is not supported.", "The
    O_RDWR open flag is not supported." and "The current design does not
    permit re-opening of files for write access unless the file is
    truncated to zero length."
    """
    vol.fstl("write @/a 3000 -s 1")
    for args in ("write @/a 500 -s 1 -a", "patch @/a 3000 0 10"):
        assert fstl(args.replace("@", MNT)).startswith("fstl: FAIL")
        names = _names()
        assert names == ["a"], names
    vol.fstl("write @/a 2000 -s 2")
    vol.remount()
    vol.fstl("verify @/a 2000 -s 2")


@only("nxffs")
def test_nxffs_second_writer_waits(
    reboot_after_failure: None, vol: Volume
) -> None:
    """A second open() for writing waits until the first writer closes.

    NXFFS documentation: "If one thread has a file opened for writing and
    another thread attempts to open a file for writing, then that second
    thread will be blocked and will have to wait for the first thread to
    close the file."  Checked after a file has been written and closed.
    """
    vol.fstl("write @/first 100")
    vol.fstl("twowr @/a @/b 3000")


@only("nxffs")
def test_nxffs_optimize(vol: Volume) -> None:
    """FIOC_OPTIMIZE packs the volume and keeps the files.

    NXFFS documentation, FIOC_OPTIMIZE: "Will force immediate repacking
    of the file system."
    """
    vol.fstl("fillvol @ 3000 -n 20")
    for i in (0, 3, 7):
        vol.fstl(f"err unlink @/f{i} OK")
    vol.fstl("volctl @ optimize 0 OK")
    for _ in range(2):
        for i in (1, 2, 4, 6, 8, 19):
            vol.fstl(f"verify @/f{i} 3000 -s {i + 1}")
        vol.remount()


@only("nxffs")
def test_nxffs_optimize_open_file(vol: Volume) -> None:
    """A file open for reading stays readable over FIOC_OPTIMIZE.

    The read() rule of ``test_flashfs_write_verify``; the file is longer
    than an erase block and moves, as a file before it was removed.
    """
    vol.fstl("write @/x 9000")
    vol.fstl("write @/a 9000 -s 4")
    vol.fstl("err unlink @/x OK")
    vol.fstl("packrd @/a 9000 -s 4")


@only("nxffs")
def test_nxffs_reformat(vol: Volume) -> None:
    """FIOC_REFORMAT leaves an empty volume that can be used.

    NXFFS documentation, FIOC_REFORMAT: "Will force the flash to be
    erased and a fresh, empty NXFFS file system to be written on it." and
    "It refuses to run while any file on the volume is open, so issuing
    it on a descriptor for a file inside the volume can never succeed",
    with EBUSY.
    """
    vol.fstl("write @/a 1000")
    vol.fstl("volctl @/a reformat 0 EBUSY")
    vol.fstl("verify @/a 1000")
    vol.fstl("volctl @ reformat 0 OK")
    vol.fstl("err stat @/a ENOENT")
    vol.fstl("write @/b 1000 -s 2")
    vol.fstl("verify @/b 1000 -s 2")


# SPIFFS images


def _image_files() -> Dict[str, bytes]:
    """Return files for a SPIFFS image, with sizes around its limits.

    105 data pages fit in the first index page of a file.

    :return: contents by name, the pattern of seed i for ``/i<i>``
    """
    page = _spiffs_image.DATA_LEN
    sizes = (0, 1, page, page + 1, 105 * page, 105 * page + 1, 70000)
    return {f"/i{i}": pattern(0, n, i) for i, n in enumerate(sizes)}


@pytest.mark.parametrize("magic", [False, True], ids=["plain", "magic"])
@only("spiffs")
def test_spiffs_host_image(vol: Volume, magic: bool) -> None:
    """The node reads and extends an image made on the host.

    SPIFFS documentation: "This implementation is supposed to be
    compatible with images generated by the following tools:", mkspiffs
    and the spiffsgen.py of ESP-IDF.  The image has the layout of spiffsgen.py.
    """
    files = _image_files()
    _prepare(vol, _spiffs_image.build(files, vol.kind.size, magic))
    assert _names() == sorted(name[1:] for name in files)
    for i, data in enumerate(files.values()):
        vol.fstl(f"verify @/i{i} {len(data)} -s {i}")
    vol.fstl("write @/i1 3000 -s 8")
    vol.fstl("write @/new 5000 -s 9")
    vol.remount()
    vol.fstl("verify @/i1 3000 -s 8")
    vol.fstl("verify @/new 5000 -s 9")
    vol.fstl("verify @/i6 70000 -s 6")


@only("spiffs")
def test_spiffs_node_image(vol: Volume) -> None:
    """The host reads the files the node wrote from the image.

    See ``test_spiffs_host_image``.
    """
    want = {}
    for i, data in enumerate(_image_files().values()):
        vol.fstl(f"write @/i{i} {len(data)} -s {i}")
        want[f"/i{i}"] = data
    vol.fstl("err unlink @/i2 OK")
    vol.fstl("write @/i3 777 -s 11")
    vol.fstl("err rename @/i4 @/d/r4 OK")
    del want["/i2"]
    want["/i3"] = pattern(0, 777, 11)
    want["/d/r4"] = want.pop("/i4")
    _umount()
    found = _spiffs_image.parse((_media_dir() / IMAGE).read_bytes())
    assert sorted(found) == sorted(want)
    assert found == want


# mnemofs mount options


@only("mnemofs")
def test_mnemofs_format_options(vol: Volume) -> None:
    """Mount with autoformat keeps a volume, forceformat empties it.

    mnemofs documentation: autoformat "will format the device only if it
    can not detect mnemofs being already formatted onto it"; for a brand
    new device a mount without options "won't work, and would need a
    format".
    """
    vol.fstl("write @/a 3000 -s 1")
    _umount()
    vol.mount("autoformat")
    vol.fstl("verify @/a 3000 -s 1")
    _umount()
    vol.mount("forceformat")
    assert _names() == []
    _detach()
    (_media_dir() / IMAGE).write_bytes(b"\xff" * vol.kind.size)
    _attach(vol.kind)
    assert "failed" in run(f"mount -t mnemofs {MTD} {MNT}", 60)
    vol.mount("autoformat")
    vol.fstl("write @/b 1000")


# Power loss


def _done_files(log: str) -> Tuple[int, int]:
    """Return how many files ``fstl plnew`` started and finished.

    :param log: console output
    :return: last file started, last file done
    """
    started = re.findall(r"plnew start (\d+)\r?\n", log)
    done = re.findall(r"plnew done (\d+)\r?\n", log)
    return int(started[-1]), int(done[-1])


@only(*FILE_MTD)
def test_flashfs_power_loss(vol: Volume) -> None:
    """Files closed before a power loss are there after it.

    POSIX fsync(): "shall force all currently queued I/O operations
    associated with the file indicated by file descriptor fildes to the
    synchronized I/O completion state."; ``fstl plnew`` calls fsync() and
    close() before it reports a file.  QEMU is killed at a random time
    while files are created, then the volume is mounted without a format.
    """
    if kv("CONFIG_SIM_HOSTFS"):
        pytest.skip("the simulator has no console log to read after SIGKILL")
    rng = random.Random(vol.name)
    for _ in range(POWER_LOSS_ROUNDS):
        _prepare(vol)
        start = console_log_size()
        until = rng.randint(10, 20)
        start_fstl(f"plnew {MNT} {PL_BASE}", f"fstl: plnew done {until}")
        log = power_off(start)
        assert pytest.product.reboot(), "reboot failed"
        started, done = _done_files(log)
        assert started >= done >= until
        _media_dir()
        _attach(vol.kind)
        vol.mount()
        for n in range(1, done + 1):
            size = PL_BASE + (n % 8) * PL_STEP
            vol.fstl(f"verify @/n{n} {size} -s {n}")


def _files_after_loss(vol: Volume) -> None:
    """Check the files on an interrupted volume, then write a new one.

    :param vol: volume with files 1 to 5, unmounted, FLASH changed
    """
    _attach(vol.kind)
    vol.mount()
    for i in range(1, 6):
        vol.fstl(f"verify @/f{i} {i * 300} -s {i}")
    vol.fstl("write @/after 3000 -s 7")
    vol.fstl("verify @/after 3000 -s 7")
    vol.remount()
    vol.fstl("verify @/after 3000 -s 7")
    for i in range(1, 6):
        vol.fstl(f"verify @/f{i} {i * 300} -s {i}")


@only("spiffs")
def test_spiffs_interrupted_update(vol: Volume) -> None:
    """A new file is whole after a power loss in the update of a file.

    SPIFFS writes an index page to a free page and then marks that page
    used in the object lookup.  The host makes the state between the two.
    The read() rule of ``test_flashfs_write_verify`` holds for the files
    before the loss and for a new one.
    """
    for i in range(1, 6):
        vol.fstl(f"write @/f{i} {i * 300} -s {i}")
    _detach()
    path = _media_dir() / IMAGE
    path.write_bytes(_spiffs_image.interrupt_move(path.read_bytes()))
    _files_after_loss(vol)


@only("nxffs")
def test_nxffs_interrupted_write(vol: Volume) -> None:
    """A new file is whole after a power loss in the write of a file.

    NXFFS writes the inode header of a file when it is closed.  The host
    erases the header of the last file, which spans several blocks: the
    state before the close.  See ``test_spiffs_interrupted_update``.
    """
    for i in range(1, 6):
        vol.fstl(f"write @/f{i} {i * 300} -s {i}")
    vol.fstl("write @/cut 1000 -s 6")
    _detach()
    path = _media_dir() / IMAGE
    image = bytearray(path.read_bytes())
    header = image.rindex(b"Inod")
    name = int.from_bytes(image[header + 6 : header + 10], "little")
    assert image[name : name + 3] == b"cut"
    image[header : header + NXFFS_INODE_LEN] = b"\xff" * NXFFS_INODE_LEN
    path.write_bytes(image)
    _files_after_loss(vol)
    vol.fstl("err stat @/cut ENOENT")
