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
"""POSIX file operations on the flash file systems, checked by ``fstl``.

littlefs is mounted at ``/mnt/lfs``: on the RAM MTD of the simulator
(``/dev/rammtd``, 128 KiB) or on a virtio-blk disk of QEMU
(``/dev/virtblk0``, host ``build/littlefs/<target>/disk0.img``).  SmartFS
is made on the SMART device of the RAM MTD (``/dev/smart0``) and mounted
at ``/mnt/smart``.  Every test runs once per file system of the build, in
its own directory.  Expectations are quoted from POSIX
(pubs.opengroup.org); where POSIX says nothing (umount), the Linux
interface is the reference.

A power loss is SIGKILL to QEMU: no shutdown, no sync.  What the node
reported before it is read from the QEMU console log
(``-chardev ...,logfile=``).
"""

import hashlib
import random
import re
import time
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional

import pytest
from _fs_common import (
    console_log_size,
    core,
    fields,
    fstl_pass,
    kv,
    power_off,
    run,
    start_fstl,
    verdict_of,
)

SMALL_VOLUME = 1024 * 1024
POWER_LOSS_ROUNDS = 8
PL_BASE = 700
PL_CHUNK = 300

LFS_OPEN_BUG = (
    "fs/littlefs/lfs_vfs.c:612: littlefs_open() gives every open() of a "
    "file its own lfs_file_t; littlefs keeps the size and the unwritten "
    "data of a file in that structure until lfs_file_sync() (fsync(), "
    "close()), so littlefs_read() (lfs_vfs.c:777) through another open "
    "file description does not return what a write() has stored"
)
LFS_INO_BUG = (
    "fs/littlefs/lfs_vfs.c:354: littlefs_statbuf_locked() never sets "
    "st_ino and littlefs_readdir() (lfs_vfs.c:1315) never sets d_ino: "
    "every file has the file serial number 0"
)
LFS_UNLINK_DIR_BUG = (
    "fs/littlefs/lfs_vfs.c:1914: littlefs_unlink() calls lfs_remove() "
    "without checking the file type: unlink() removes an empty directory "
    "and fails with ENOTEMPTY for one with entries; POSIX unlink() fails "
    "with [EPERM] for a directory"
)
SMARTFS_OPEN_BUG = (
    "fs/smartfs/smartfs_smart.c:251: smartfs_open() copies the directory "
    "entry into the struct smartfs_ofile_s of each open(); a write() "
    "through another open file description does not update that copy "
    "(sf->entry.datlen) and smartfs_seek_internal() "
    "(fs/smartfs/smartfs_utils.c:1556) limits the offset to it, so the "
    "data written is not read through the other description"
)
SMARTFS_SEEK_BUG = (
    "fs/smartfs/smartfs_utils.c:1551: smartfs_seek_internal() moves a "
    "negative offset to 0 and (smartfs_utils.c:1556) an offset beyond "
    "the end to the end of the file: lseek() to a negative offset "
    "succeeds (POSIX: EINVAL) and the offset cannot be set beyond the "
    "end of the data"
)
SMARTFS_EXTEND_BUG = (
    "fs/smartfs/smartfs_utils.c:1888: smartfs_extendfile() writes the "
    "extension from a temporary buffer that is never zeroed, and "
    "smartfs_utils.c:1936 compares the room in the sector with the "
    "remaining length instead of SMARTFS_TRUNCBUFFER_SIZE, so up to a "
    "sector is written from the 512-byte buffer: the area added by "
    "ftruncate() is not zero-filled"
)
SMARTFS_DEPTH_BUG = (
    "fs/smartfs/smartfs_utils.c:709: smartfs_finddirentry() fails with "
    "ENAMETOOLONG below 7 directories (CONFIG_SMARTFS_DIRDEPTH - 1, "
    "fs/smartfs/smartfs.h:180) although the pathname is shorter than "
    "PATH_MAX and its components shorter than NAME_MAX"
)
SMARTFS_INO_BUG = (
    "fs/smartfs/smartfs_smart.c:2113: smartfs_stat_common() never sets "
    "st_ino and smartfs_readdir() (smartfs_smart.c:1358) never sets "
    "d_ino: every file has the file serial number 0"
)
SMARTFS_UNLINK_DIR_BUG = (
    "fs/smartfs/smartfs_smart.c:1739: smartfs_unlink() fails with EISDIR "
    "for a directory; POSIX unlink() fails with [EPERM]"
)

# Known upstream bugs: test name without the file system -> reason

XFAILS: Dict[str, Dict[str, str]] = {
    "littlefs": {
        "test_flash_two_descriptors": LFS_OPEN_BUG,
        "test_flash_inode_numbers": LFS_INO_BUG,
        "test_flash_errno[unlink-dir]": LFS_UNLINK_DIR_BUG,
    },
    "smartfs": {
        "test_flash_two_descriptors": SMARTFS_OPEN_BUG,
        "test_flash_pread_pwrite": SMARTFS_SEEK_BUG,
        "test_flash_lseek_negative": SMARTFS_SEEK_BUG,
        "test_flash_truncate": SMARTFS_EXTEND_BUG,
        "test_flash_extend_after_seek": SMARTFS_EXTEND_BUG,
        "test_flash_nested_dirs": SMARTFS_DEPTH_BUG,
        "test_flash_inode_numbers": SMARTFS_INO_BUG,
        "test_flash_errno[unlink-dir]": SMARTFS_UNLINK_DIR_BUG,
    },
}


@dataclass
class Volume:
    """A file system under test."""

    fstype: str
    mnt: str
    dev: str
    persistent: bool
    small: bool = True


def _mounted(vol: Volume) -> bool:
    """Tell whether the volume is mounted.

    :param vol: volume
    :return: True if ``mount`` lists its mount point with its type
    """
    return f"{vol.mnt} type {vol.fstype}" in run("mount")


def _mount(vol: Volume, options: str = "") -> None:
    """Mount the volume; it must hold its file system already.

    :param vol: volume
    :param options: mount options
    """
    opts = f"-o {options} " if options else ""
    out = run(f"mount -t {vol.fstype} {opts}{vol.dev} {vol.mnt}", 120)
    assert "failed" not in out, out
    assert _mounted(vol), run("mount")


def _umount(vol: Volume) -> None:
    """Unmount the volume.

    :param vol: volume
    """
    out = run(f"umount {vol.mnt}")
    assert "failed" not in out, out
    assert not _mounted(vol), run("mount")


def _littlefs() -> Volume:
    """Return the littlefs volume of the build, formatted and mounted.

    :return: volume on the virtio-blk disk or on the RAM MTD
    """
    if not kv("CONFIG_FS_LITTLEFS"):
        pytest.skip("no CONFIG_FS_LITTLEFS")
    if kv("CONFIG_DRIVERS_VIRTIO_BLK"):
        vol = Volume("littlefs", "/mnt/lfs", "/dev/virtblk0", True)
    elif kv("CONFIG_RAMMTD"):
        vol = Volume("littlefs", "/mnt/lfs", "/dev/rammtd", False)
    else:
        pytest.skip("no storage for littlefs")
    if _mounted(vol):
        _umount(vol)
    _mount(vol, "forceformat")
    return vol


def _smartfs() -> Volume:
    """Return the SmartFS volume of the build, formatted and mounted.

    :return: volume on the SMART device of the RAM MTD
    """
    for opt in ("CONFIG_FS_SMARTFS", "CONFIG_FSUTILS_MKSMARTFS"):
        if not kv(opt):
            pytest.skip(f"no {opt}")
    vol = Volume("smartfs", "/mnt/smart", "/dev/smart0", False)
    if _mounted(vol):
        _umount(vol)
    out = run(f"mksmartfs {vol.dev}", 120)
    assert "failed" not in out and "error" not in out.lower(), out
    _mount(vol)
    return vol


@pytest.fixture(scope="module", params=["littlefs", "smartfs"])
def vol(request: pytest.FixtureRequest) -> Volume:
    """Format and mount one file system of the build, once.

    :param request: pytest request
    :return: the volume
    """
    made = _littlefs() if request.param == "littlefs" else _smartfs()
    got = fstl_pass(f"statfs {made.mnt}")
    made.small = int(got["bsize"]) * int(got["blocks"]) < SMALL_VOLUME
    return made


@pytest.fixture(autouse=True)
def known_bugs(request: pytest.FixtureRequest, vol: Volume) -> None:
    """Expect the tests of ``XFAILS`` to fail on their file system.

    :param request: pytest request
    :param vol: volume
    """
    name = str(request.node.originalname)
    callspec = getattr(request.node, "callspec", None)
    if callspec is not None:
        case = [i for i in str(callspec.id).split("-") if i != vol.fstype]
        if case:
            name += "[" + "-".join(case) + "]"
    reason = XFAILS[vol.fstype].get(name)
    if reason:
        request.applymarker(pytest.mark.xfail(strict=True, reason=reason))


@pytest.fixture
def work(request: pytest.FixtureRequest, vol: Volume) -> Iterator[str]:
    """Create an empty directory for the test and remove it afterwards.

    The name is short: SmartFS names hold 16 characters.

    :param request: pytest request
    :param vol: volume
    :return: node path
    """
    if not _mounted(vol):
        _mount(vol)
    name = "t" + hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:6]
    path = f"{vol.mnt}/{name}"
    run(f"rm -rf {path}")
    out = run(f"mkdir {path}")
    assert "failed" not in out, out
    yield path
    if not core().device.notalive and _mounted(vol):
        run(f"rm -rf {path}", 60)


def _entries(path: str, count: int) -> Dict[str, Dict[str, str]]:
    """Return the entries ``fstl dirents`` lists for a directory.

    :param path: node directory
    :param count: number of entries it must hold
    :return: ``type``, ``mode`` and ``size`` by name
    """
    out = run(f"fstl dirents {path} -n {count}", 60)
    assert verdict_of(out).startswith("fstl: PASS dirents"), out
    return {
        name: fields(rest)
        for name, rest in re.findall(r"fstl: ent (\S+) ([^\r\n]*)", out)
    }


# Data


def test_flash_write_verify(vol: Volume, work: str) -> None:
    """Pattern data written to a file is read back (write(), read()).

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."  30000 bytes, 70000 on a volume of 1 MiB or more.
    """
    size = 30000 if vol.small else 70000
    fstl_pass(f"write {work}/w.bin {size} -s 3")
    assert fstl_pass(f"stat {work}/w.bin")["size"] == str(size)
    fstl_pass(f"verify {work}/w.bin {size} -s 3")
    fstl_pass(f"verify {work}/w.bin {size} -s 3 -b 777")


def test_flash_append_reopen(work: str) -> None:
    """Data appended after a reopen continues the file.

    POSIX open(), O_APPEND: "If set, the file offset shall be set to
    the end of the file prior to each write."
    """
    fstl_pass(f"write {work}/a.bin 3000 -s 4")
    fstl_pass(f"write {work}/a.bin 5000 -s 4 -a")
    fstl_pass(f"verify {work}/a.bin 8000 -s 4")


def test_flash_pread_pwrite(work: str) -> None:
    """pread/pwrite, lseek and a write past the end.

    POSIX lseek(): "The lseek() function shall allow the file offset to
    be set beyond the end of the existing data in the file. If data is
    later written at this point, subsequent reads of data in the gap
    shall return bytes with the value 0 until data is actually written
    into the gap."  pread()/pwrite() do not change the file offset.
    """
    fstl_pass(f"pio {work}/p.bin")
    assert fstl_pass(f"stat {work}/p.bin")["size"] == "10004"


def test_flash_two_descriptors(work: str) -> None:
    """A read through one descriptor returns what another one wrote.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."
    """
    fstl_pass(f"twofd {work}/t.bin")


def test_flash_truncate(work: str) -> None:
    """ftruncate(), truncate() and O_TRUNC.

    POSIX ftruncate(): "If the size of the file previously exceeded
    length, the extra data shall no longer be available to reads on the
    file."  "If the file size is increased, the extended area shall
    appear as if it were zero-filled."
    """
    fstl_pass(f"trunc {work}/t.bin")
    assert fstl_pass(f"stat {work}/t.bin")["size"] == "0"


def test_flash_extend_after_seek(work: str) -> None:
    """ftruncate() extension after a seek to the start keeps the data.

    POSIX ftruncate(): "If the file size is increased, the extended
    area shall appear as if it were zero-filled"; the file offset is
    not changed.
    """
    fstl_pass(f"extend {work}/e.bin")


def test_flash_readv_writev(work: str) -> None:
    """readv() and writev().

    POSIX readv(): "The readv() function shall always fill an area
    completely before proceeding to the next."  writev(): "The writev()
    function shall always write a complete area before proceeding to the
    next."  A failed writev() returns -1 and "the file-pointer shall
    remain unchanged".
    """
    fstl_pass(f"iov {work}/v.bin")


def test_flash_append(work: str) -> None:
    """O_APPEND writes land at the end regardless of the offset.

    POSIX open(): "If set, the file offset shall be set to the end of
    the file prior to each write."
    """
    fstl_pass(f"append {work}/a.bin")
    fstl_pass(f"verify {work}/a.bin 1500")


def test_flash_lseek_negative(work: str) -> None:
    """lseek() to a negative offset fails with EINVAL.

    POSIX lseek(): "[EINVAL] The whence argument is not a proper value,
    or the resulting file offset would be negative for a regular file,
    block special file, or directory."
    """
    fstl_pass(f"write {work}/f 100")
    fstl_pass(f"err seekneg {work}/f EINVAL")


def test_flash_fsync(vol: Volume, work: str) -> None:
    """fsync() and fdatasync() succeed; the data is there after a remount.

    POSIX fsync(): "The fsync() function shall not return until the
    system has completed that action or until an error is detected."
    """
    fstl_pass(f"sync {work}/s.bin")
    _umount(vol)
    _mount(vol)
    fstl_pass(f"verify {work}/s.bin 65536")


@pytest.mark.parametrize(
    "op",
    ["rdwrite", "rdpwrite", "wrread", "wrpread"],
)
def test_flash_wrong_access_mode(work: str, op: str) -> None:
    """A read or write in the wrong access mode fails with EBADF.

    POSIX write() and pwrite(): "[EBADF] The fildes argument is not a
    valid file descriptor open for writing."  read() and pread():
    "[EBADF] The fildes argument is not a valid file descriptor open for
    reading."  A file open for reading only is not changed.
    """
    fstl_pass(f"write {work}/m.bin 16 -s 9")
    fstl_pass(f"err {op} {work}/m.bin EBADF")
    if op.startswith("rd"):
        fstl_pass(f"verify {work}/m.bin 16 -s 9")


# Name space


def test_flash_rename_file(work: str) -> None:
    """rename() of a file to a new name keeps its data.

    POSIX rename(): "The rename() function shall change the name of a
    file."  [ENOENT]: "The old argument does not name an existing file".
    """
    fstl_pass(f"write {work}/old.bin 3000 -s 6")
    fstl_pass(f"err rename {work}/old.bin {work}/new.bin OK")
    fstl_pass(f"err stat {work}/old.bin ENOENT")
    fstl_pass(f"verify {work}/new.bin 3000 -s 6")
    assert set(_entries(work, 1)) == {"new.bin"}


def test_flash_rename_replace(work: str) -> None:
    """rename() onto an existing file replaces it.

    POSIX rename(): "a directory entry named new shall remain visible to
    other threads throughout the renaming operation and refer either to
    the file referred to by new or old before the operation began."
    """
    fstl_pass(f"write {work}/a 2000 -s 1")
    fstl_pass(f"write {work}/b 500 -s 2")
    fstl_pass(f"err rename {work}/a {work}/b OK")
    fstl_pass(f"err stat {work}/a ENOENT")
    fstl_pass(f"verify {work}/b 2000 -s 1")
    assert set(_entries(work, 1)) == {"b"}


def test_flash_rename_same(work: str) -> None:
    """rename() of a file to its own name does nothing.

    POSIX rename(): "If the old argument and the new argument resolve
    to either the same existing directory entry or different directory
    entries for the same existing file, rename() shall return
    successfully and perform no other action."
    """
    fstl_pass(f"write {work}/a 2000 -s 1")
    fstl_pass(f"err rename {work}/a {work}/a OK")
    fstl_pass(f"verify {work}/a 2000 -s 1")
    assert set(_entries(work, 1)) == {"a"}


def test_flash_rename_dir(work: str) -> None:
    """rename() moves a directory with its contents to another one.

    POSIX rename(): "The rename() function shall change the name of a
    file."
    """
    for path in ("src", "src/sub", "dst"):
        fstl_pass(f"err mkdir {work}/{path} OK")
    fstl_pass(f"write {work}/src/sub/f 500 -s 7")
    fstl_pass(f"err rename {work}/src {work}/dst/moved OK")
    fstl_pass(f"err stat {work}/src ENOENT")
    fstl_pass(f"verify {work}/dst/moved/sub/f 500 -s 7")
    assert set(_entries(work, 1)) == {"dst"}
    assert set(_entries(f"{work}/dst", 1)) == {"moved"}


def test_flash_nested_dirs(work: str) -> None:
    """A file below 12 nested directories (mkdir(), open()).

    POSIX mkdir(): "The mkdir() function shall create a new directory
    with name path."
    """
    fstl_pass(f"deep {work}/n 12")
    leaf = "/".join(["d"] * 12)
    fstl_pass(f"verify {work}/n/{leaf}/f 1000 -s 12")


def test_flash_readdir(work: str) -> None:
    """readdir() returns every entry once, with its type and size.

    POSIX readdir(): "The type DIR, which is defined in the <dirent.h>
    header, represents a directory stream, which is an ordered sequence
    of all the directory entries in a particular directory."  "The
    readdir() function shall not return directory entries containing
    empty names."  An unlinked file is no longer returned.
    """
    sizes = {f"f{i:02d}": 10 * i for i in range(20)}
    for name, size in sizes.items():
        fstl_pass(f"write {work}/{name} {size}")
    for name in ("d0", "d1"):
        fstl_pass(f"err mkdir {work}/{name} OK")
    ents = _entries(work, 22)
    assert set(ents) == set(sizes) | {"d0", "d1"}
    for name, size in sizes.items():
        assert ents[name]["type"] == "8", ents[name]
        assert ents[name]["size"] == str(size), ents[name]
    assert ents["d0"]["type"] == "4" and ents["d1"]["type"] == "4"
    fstl_pass(f"err unlink {work}/f07 OK")
    assert set(_entries(work, 21)) == (set(sizes) | {"d0", "d1"}) - {"f07"}


def test_flash_inode_numbers(work: str) -> None:
    """Every file and directory has its own nonzero st_ino.

    POSIX <sys/stat.h>: "The st_ino and st_dev fields taken together
    uniquely identify the file within the system."  readdir(): d_ino
    is "File serial number", the same number.
    """
    for name in ("a", "b", "c"):
        fstl_pass(f"write {work}/{name} 16 -s {ord(name)}")
    fstl_pass(f"err mkdir {work}/d OK")
    inos = {
        name: int(fstl_pass(f"stat {work}/{name}")["ino"])
        for name in ("a", "b", "c", "d")
    }
    assert 0 not in inos.values(), inos
    assert len(set(inos.values())) == 4, inos
    assert fstl_pass(f"ls {work} -n 4 -q")["n"] == "4"


def test_flash_rmdir_deleted_full(work: str) -> None:
    """rmdir() of a directory whose entries were all unlinked succeeds.

    POSIX rmdir(): "The rmdir() function shall remove a directory whose
    name is given by path. The directory shall be removed only if it is
    an empty directory."
    """
    fstl_pass(f"fillrm {work}/full 40", timeout=120)
    assert _entries(work, 0) == {}


ERRNO_CASES = [
    ("open-missing", "open", "nope", None, "ENOENT"),
    ("stat-missing", "stat", "nope", None, "ENOENT"),
    ("unlink-missing", "unlink", "nope", None, "ENOENT"),
    ("rmdir-missing", "rmdir", "nope", None, "ENOENT"),
    ("rename-missing", "rename", "nope", "z", "ENOENT"),
    ("creat-no-parent", "creat", "nodir/x", None, "ENOENT"),
    ("mkdir-no-parent", "mkdir", "nodir/x", None, "ENOENT"),
    ("mkdir-exists-dir", "mkdir", "d", None, "EEXIST"),
    ("mkdir-exists-file", "mkdir", "f", None, "EEXIST"),
    ("rmdir-not-empty", "rmdir", "d", None, "ENOTEMPTY|EEXIST"),
    ("rmdir-file", "rmdir", "f", None, "ENOTDIR"),
    ("rename-dir-to-file", "rename", "d", "f", "ENOTDIR"),
    ("rename-dir-to-full", "rename", "e", "d", "ENOTEMPTY|EEXIST"),
    ("mkdir-below-file", "mkdir", "f/x", None, "ENOTDIR"),
    ("unlink-dir", "unlink", "d", None, "EPERM"),
    ("rename-file-to-dir", "rename", "f", "d", "EISDIR"),
    ("rename-into-self", "rename", "d", "d/sub", "EINVAL"),
    ("excl-exists", "excl", "f", None, "EEXIST"),
    ("wronly-dir", "wronly", "d", None, "EISDIR"),
    ("opendir-file", "opendir", "f", None, "ENOTDIR"),
    ("open-below-file", "open", "f/x", None, "ENOTDIR"),
]


@pytest.mark.parametrize(
    "op,path,path2,expect",
    [
        pytest.param(op, path, path2, expect, id=case)
        for case, op, path, path2, expect in ERRNO_CASES
    ],
)
def test_flash_errno(
    work: str, op: str, path: str, path2: Optional[str], expect: str
) -> None:
    """Failing calls return the POSIX errno and change nothing.

    POSIX open(): "[ENOENT] O_CREAT is not set and a component of path
    does not name an existing file, or O_CREAT is set and a component of
    the path prefix of path does not name an existing file"; "[EEXIST]
    O_CREAT and O_EXCL are set, and the named file exists."; "[EISDIR]
    The named file is a directory and oflag includes O_WRONLY or
    O_RDWR"; "[ENOTDIR] A component of the path prefix names an existing
    file that is neither a directory nor a symbolic link to a
    directory".  mkdir(): "[EEXIST] The named file exists."  rmdir():
    "[EEXIST] or [ENOTEMPTY] The path argument names a directory that is
    not an empty directory, or there are hard links to the directory
    other than dot or a single entry in dot-dot."; "[ENOTDIR] A
    component of path names an existing file that is neither a directory
    nor a symbolic link to a directory."  unlink(): "[EPERM] The file
    named by path is a directory, and either the calling process does
    not have appropriate privileges, or the implementation prohibits
    using unlink() on directories."  rename(): "[EISDIR] The new
    argument points to a directory and the old argument points to a file
    that is not a directory."; "[EEXIST] or [ENOTEMPTY] The new argument
    names a directory that is not empty."; "[EINVAL] The old pathname names an
    ancestor directory of the new pathname"; "[ENOENT] The old argument
    does not name an existing file"; [ENOTDIR]: "or the old argument
    names a directory and the new argument names a non-directory file".
    """
    fstl_pass(f"write {work}/f 4 -s 1")
    for name in ("d", "e"):
        fstl_pass(f"err mkdir {work}/{name} OK")
    fstl_pass(f"write {work}/d/x 0")
    second = f" {work}/{path2}" if path2 else ""
    fstl_pass(f"err {op} {work}/{path}{second} {expect}")
    assert set(_entries(work, 3)) == {"f", "d", "e"}
    assert set(_entries(f"{work}/d", 1)) == {"x"}
    assert _entries(f"{work}/e", 0) == {}
    fstl_pass(f"verify {work}/f 4 -s 1")


# Volume


def test_flash_statfs(vol: Volume, work: str) -> None:
    """statfs() reports the block size, the blocks and the free blocks.

    POSIX <sys/statvfs.h>: f_bsize "File system block size.", f_blocks
    "Total number of blocks on file system in units of f_frsize.",
    f_bfree "Total number of free blocks."  A file of 20 blocks takes at
    least 20 of the free blocks.
    """
    before = fstl_pass(f"statfs {vol.mnt}")
    bsize = int(before["bsize"])
    assert bsize > 0 and int(before["blocks"]) > 0, before
    assert int(before["bfree"]) <= int(before["blocks"]), before
    fstl_pass(f"write {work}/s.bin {20 * bsize}")
    after = fstl_pass(f"statfs {vol.mnt}")
    assert int(after["blocks"]) == int(before["blocks"]), (before, after)
    assert int(after["bfree"]) <= int(before["bfree"]) - 20, (before, after)


def test_flash_umount_inside(vol: Volume, work: str) -> None:
    """umount() of a path inside the volume fails and keeps it mounted.

    POSIX has no umount; Linux umount(2): "[EINVAL] target is not a
    mount point."
    """
    fstl_pass(f"umount {work} EINVAL")
    assert _mounted(vol), run("mount")
    fstl_pass(f"err stat {work} OK")


def test_flash_remount(vol: Volume, work: str) -> None:
    """Files and directories are there after umount and mount.

    POSIX has no umount.  The mount does not format: the volume holds
    what was written before, as documented for the littlefs mount
    options ("autoformat - format if mount fails", "forceformat -
    always format before mounting": neither is given).
    """
    fstl_pass(f"err mkdir {work}/keep OK")
    fstl_pass(f"write {work}/keep/p.bin 20000 -s 8")
    _umount(vol)
    _mount(vol)
    fstl_pass(f"verify {work}/keep/p.bin 20000 -s 8")
    assert set(_entries(f"{work}/keep", 1)) == {"p.bin"}


# Power loss


def _persistent(vol: Volume) -> None:
    """Skip a power loss test on a volume that does not outlive the node.

    :param vol: volume
    """
    if not vol.persistent:
        pytest.skip(f"{vol.fstype} on {vol.dev} does not outlive the node")


def _reported(text: str, what: str) -> List[int]:
    """Return the numbers of the progress lines of one kind.

    :param text: console output
    :param what: progress line name, e.g. ``plrename done``
    :return: numbers in the order printed
    """
    return [int(n) for n in re.findall(rf"fstl: {what} (\d+)\r*\n", text)]


def _boot(vol: Volume) -> None:
    """Start the node after a power loss and mount without formatting.

    :param vol: volume
    """
    assert core().reboot(), "reboot failed"
    _mount(vol)


def test_flash_power_loss_rename(
    request: pytest.FixtureRequest, vol: Volume, work: str
) -> None:
    """Power loss while a file is replaced by rename(): old or new, whole.

    POSIX rename(): "a directory entry named new shall remain visible to
    other threads throughout the renaming operation and refer either to
    the file referred to by new or old before the operation began."
    fsync(): "The fsync() function shall request that all data for the
    open file descriptor named by fildes is to be transferred to the
    storage device associated with the file described by fildes."

    The node writes version n of a file to ``new``, calls fsync() and
    close() and renames it over ``cur``, for ever; versions differ in
    size and in every word.  QEMU is killed at a random time, 8 times.
    After each boot the volume mounts without formatting, a file written
    before the first round is intact, and ``cur`` is one whole version:
    the last one whose rename() had started or the one before it.
    """
    _persistent(vol)
    rng = random.Random(request.node.nodeid)
    fstl_pass(f"write {work}/keep.bin 5000 -s 77")
    prev = 0
    for i in range(POWER_LOSS_ROUNDS):
        start = console_log_size()
        stop = rng.randint(2, 30)
        start_fstl(
            f"plrename {work} {PL_BASE}",
            rf"fstl: plrename (done|start) {stop}\r*\n",
        )
        time.sleep(rng.uniform(0, 0.1))
        text = power_off(start)
        started = max(_reported(text, "plrename start"))
        _boot(vol)
        fstl_pass(f"verify {work}/keep.bin 5000 -s 77")
        got = int(fstl_pass(f"plwhole {work}/cur {PL_BASE}")["n"])
        before = started - 1 if started > 1 else prev
        assert got in (started, before), f"round {i}: {got=} {started=}"
        prev = got
        names = set(_entries(work, -1))
        assert {"cur", "keep.bin"} <= names <= {"cur", "keep.bin", "new"}


def test_flash_power_loss_append(
    request: pytest.FixtureRequest, vol: Volume, work: str
) -> None:
    """Power loss during appends with fsync(): synced data is there.

    POSIX fsync(): "The fsync() function shall request that all data for
    the open file descriptor named by fildes is to be transferred to the
    storage device associated with the file described by fildes."  "The
    fsync() function shall not return until the system has completed
    that action or until an error is detected."

    The node appends 300 pattern bytes to a file and calls fsync(), for
    ever, and reports the size after each fsync().  QEMU is killed at a
    random time, 8 times, a new file each time.  After each boot the
    volume mounts without formatting and every file of this and the
    earlier rounds holds at least the pattern bytes reported synced.
    """
    _persistent(vol)
    rng = random.Random(request.node.nodeid)
    synced: Dict[str, int] = {}
    for i in range(POWER_LOSS_ROUNDS):
        start = console_log_size()
        stop = PL_CHUNK * rng.randint(2, 40)
        start_fstl(
            f"plappend {work}/a{i} {PL_CHUNK} -s {i + 1}",
            rf"fstl: plappend synced {stop}\r*\n",
        )
        time.sleep(rng.uniform(0, 0.1))
        text = power_off(start)
        synced[f"a{i}"] = max(_reported(text, "plappend synced"))
        _boot(vol)
        for seed, (name, size) in enumerate(synced.items(), 1):
            fstl_pass(f"plprefix {work}/{name} {size} -s {seed}")
        assert set(_entries(work, len(synced))) == set(synced)
