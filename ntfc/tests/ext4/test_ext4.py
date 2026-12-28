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
"""ext2/3/4 (lwext4) interoperability with e2fsprogs.

The reference is the host: ``mke2fs`` makes each file system from a host
directory, the node mounts it at ``/mnt/ext4``; what the node writes is
checked with ``e2fsck`` and ``debugfs`` after umount.  Where the on-disk
format says nothing, expectations are quoted from POSIX
(pubs.opengroup.org) or from the Linux interface (man7.org,
docs.kernel.org).
"""

import os
import random
import re
import shutil
import time
from pathlib import Path
from typing import Dict, Iterator, List

import pytest
from _ext4_common import (
    MNT,
    Disk,
    mounted,
    node,
    qemu_log,
    tool,
    tree_of,
)
from _fs_common import (
    console_log_size,
    core,
    fields,
    fstl,
    fstl_pass,
    pattern,
    power_off,
    run,
    start_fstl,
)
from _virtio_common import crc32

pytestmark = [
    pytest.mark.dep_config("CONFIG_FS_LWEXT4"),
    pytest.mark.cmd_check("fstl_main"),
    pytest.mark.usefixtures("reboot_after_failure"),
]

PROFILES_RW = ["ext4", "ext4-1k", "ext3"]
GIB = 1 << 30
MIB = 1 << 20

EXT2_JOURNAL_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_bind() calls ext4_recover() and "
    "ext4_journal_start() for every writable mount with "
    "CONFIG_LWEXT4_ENABLE_JOURNAL; on a file system without a journal the "
    "mount fails with ENOTSUP (Linux mounts ext2 read-write)"
)


class KnownBugError(Exception):
    """A result matched the signature of a known upstream bug."""


@pytest.fixture(scope="module")
def disk(tmp_path_factory: pytest.TempPathFactory) -> Disk:
    """Return the disk of the node.

    :param tmp_path_factory: pytest factory of temporary directories
    :return: the disk
    """
    return Disk(tmp_path_factory.mktemp("ext4"))


@pytest.fixture(autouse=True)
def unmounted(disk: Disk) -> Iterator[None]:
    """Start and end every test with nothing mounted at ``MNT``.

    :param disk: disk of the node
    """
    if mounted():
        disk.umount()
    yield
    if not core().device.notalive and mounted():
        run(f"umount {MNT}", 60)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Return an empty host directory to make a file system from.

    :param tmp_path: pytest temporary directory
    :return: directory
    """
    path = tmp_path / "tree"
    path.mkdir()
    return path


def _file(path: Path, size: int, seed: int) -> None:
    """Create a host file with the ``fstl`` pattern.

    :param path: file
    :param size: bytes
    :param seed: pattern seed
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pattern(0, size, seed))


def _verify(path: str, size: int, seed: int) -> None:
    """Require a node file with the ``fstl`` pattern.

    :param path: path below ``MNT``
    :param size: bytes
    :param seed: pattern seed
    """
    assert fstl_pass(f"stat {MNT}/{path}")["size"] == str(size)
    fstl_pass(f"verify {MNT}/{path} {size} -s {seed}", 120)


def _stat(path: str) -> Dict[str, int]:
    """Return the fields the node's ``stat()`` gives.

    :param path: path below ``MNT``, empty for the root
    :return: numbers by field name, ``mode`` read as octal
    """
    got = fstl_pass(f"stat {MNT}/{path}" if path else f"stat {MNT}")
    return {
        key: int(value, 8 if key == "mode" else 10)
        for key, value in got.items()
    }


def _names(path: str, count: int) -> List[str]:
    """Return the names the node lists in a directory.

    :param path: path below ``MNT``
    :param count: number of entries it must hold
    :return: names, without ``.`` and ``..``
    """
    out = run(f"fstl dirents {MNT}/{path} -n {count}", 180)
    assert "fstl: PASS dirents" in out, out[-2000:]
    return re.findall(r"fstl: ent (\S+) ", out)


# Reading file systems that the host made


@pytest.mark.parametrize("profile", PROFILES_RW + ["ext2"])
def test_ext4_read_host_files(disk: Disk, tree: Path, profile: str) -> None:
    """Files that ``mke2fs -d`` stored are read back by the node.

    The reference is the host directory the file system was made from:
    names, sizes and content.  A 3 MiB file needs more than the direct
    blocks of an inode, one name has 200 bytes.  The read only mount of
    ext2 and the mounts of ext3 and ext4 leave a file system that
    ``e2fsck -fn`` accepts.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    (tree / "hello").write_text("hello from the host\n")
    (tree / "empty").touch()
    _file(tree / "big", 3 * MIB + 123, 5)
    _file(tree / "d1/d2/d3/deep", 5000, 6)
    _file(tree / ("n" * 200), 100, 7)
    disk.mkfs(profile, tree)
    disk.mount("ro" if profile == "ext2" else "")
    assert "hello from the host" in run(f"cat {MNT}/hello")
    assert _stat("empty")["size"] == 0
    _verify("big", 3 * MIB + 123, 5)
    _verify("d1/d2/d3/deep", 5000, 6)
    _verify("n" * 200, 100, 7)
    want = sorted(p.name for p in tree.iterdir()) + ["lost+found"]
    assert sorted(_names("", len(want))) == sorted(want)
    disk.umount()
    disk.fsck()


@pytest.mark.xfail(strict=True, reason=EXT2_JOURNAL_BUG, raises=KnownBugError)
def test_ext4_mount_ext2_write(disk: Disk, tree: Path) -> None:
    """An ext2 file system mounts read-write.

    Linux mounts ext2 file systems read-write; they have no journal
    (ext4(5): "has_journal  Create a journal to ensure file system
    consistency even across unclean shutdowns." is a feature of ext3
    and ext4).

    :param disk: disk of the node
    :param tree: host source directory
    """
    disk.mkfs("ext2", tree)
    disk.attach()
    out = run(f"mount -t ext4 {disk.dev} {MNT}", 60)
    if "failed: 138" in out or "failed: 95" in out:
        raise KnownBugError(out)
    assert "failed" not in out and mounted(), out
    node(f"echo x > {MNT}/new")
    disk.umount()
    disk.fsck()


HOLE_BUG = (
    "lwext4 ext4_fread() (src/ext4.c): for a whole block of a hole it passes "
    "block number 0 to ext4_blocks_get_direct(), so read() returns block 0 "
    "of the file system (with the superblock) instead of zeros"
)


@pytest.mark.parametrize(
    "profile",
    [
        "ext4-1k",
        pytest.param(
            "ext4",
            marks=pytest.mark.xfail(
                strict=True, reason=HOLE_BUG, raises=KnownBugError
            ),
        ),
        pytest.param(
            "ext3",
            marks=pytest.mark.xfail(
                strict=True, reason=HOLE_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_read_hole(disk: Disk, tree: Path, profile: str) -> None:
    """A hole of a host file reads as zeros.

    POSIX ``lseek()``: "subsequent reads of data in the gap shall return
    bytes with the value 0".  Block 0 of a file system with 1 KiB blocks
    holds no data, with 4 KiB blocks it holds the superblock.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    with open(tree / "sparse", "wb") as sparse:
        sparse.seek(2 * MIB)
        sparse.write(b"end")
    disk.mkfs(profile, tree)
    disk.mount()
    assert _stat("sparse")["size"] == 2 * MIB + 3
    got = fstl_pass(f"devrd {MNT}/sparse {2 * MIB} 3 OK")
    assert int(got["crc"], 16) == crc32(b"end"), got
    got = fstl_pass(f"devrd {MNT}/sparse {MIB} 4096 OK")
    if int(got["crc"], 16) != crc32(bytes(4096)):
        raise KnownBugError(got)
    disk.umount()
    disk.fsck()


@pytest.mark.parametrize("profile", ["ext4", "ext4-1k"])
def test_ext4_read_indexed_dir(disk: Disk, tree: Path, profile: str) -> None:
    """A large directory with a hash tree index lists and finds entries.

    ``e2fsck -D`` builds the index (the ``dir_index`` feature).  The
    names and the content of the files are those of the host directory;
    every listed name is found by ``lstat()``.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    (tree / "many").mkdir()
    names = [f"entry-{i:04d}-{'x' * (i % 40)}" for i in range(600)]
    for name in names:
        (tree / "many" / name).write_text(name)
    disk.mkfs(profile, tree, index_dirs=True)
    disk.mount()
    assert sorted(_names("many", len(names))) == sorted(names)
    for name in names[::59]:
        assert name in run(f"cat {MNT}/many/{name}")
    disk.umount()
    disk.fsck()


# Symbolic and hard links

SYMLINK_DIR_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_open() and lwext4_stat() follow only "
    "a symbolic link in the last component; lwext4 does not follow one in "
    "the path prefix, so dirlink/file fails"
)
SYMLINK_ABS_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_open() and lwext4_stat() resolve an "
    "absolute link target below the mount point instead of from the root "
    "directory"
)
LONG_TARGET = "./" * 40 + "target"
RMDIR_CRASH = (
    "crash: lwext4 ext4_dir_dx_init() (src/ext4_dir_idx.c, rmdir() of a "
    "directory without extents): ext4_fs_init_inode_dblk_idx() gives block 0 "
    "for the unallocated leaf block, ext4_bcache_free() asserts b->lb_id"
)


@pytest.mark.parametrize(
    "link,path",
    [
        ("target", "link"),
        (LONG_TARGET, "link"),
        ("../target", "sub/link"),
        ("sub/second", "link"),
        pytest.param(
            "sub",
            "link/inside",
            marks=pytest.mark.xfail(
                strict=True, reason=SYMLINK_DIR_BUG, raises=KnownBugError
            ),
        ),
        pytest.param(
            f"{MNT}/target",
            "link",
            marks=pytest.mark.xfail(
                strict=True, reason=SYMLINK_ABS_BUG, raises=KnownBugError
            ),
        ),
    ],
    ids=["relative", "long", "dotdot", "chain", "directory", "absolute"],
)
def test_ext4_symlink(disk: Disk, tree: Path, link: str, path: str) -> None:
    """A symbolic link of the host leads to the same file on the node.

    POSIX XBD 4.16 Pathname Resolution: "the system shall prefix the
    remaining pathname, if any, with the contents of the symbolic link"
    and "If the resulting pathname does not begin with a <slash>, the
    predecessor of the first filename of the pathname is taken to be the
    directory containing the symbolic link."  A link of 86 bytes does not
    fit in the inode.

    :param disk: disk of the node
    :param tree: host source directory
    :param link: content of the link
    :param path: path that goes through the link
    """
    name = "sub/link" if path == "sub/link" else "link"
    _file(tree / "target", 3000, 11)
    _file(tree / "sub/inside", 3000, 11)
    os.symlink("../target", tree / "sub/second")
    os.symlink(link, tree / name)
    disk.mkfs("ext4", tree)
    disk.mount()
    assert run(f"readlink {MNT}/{name}").count(link) >= 1
    verdict = fstl(f"verify {MNT}/{path} 3000 -s 11")
    if "errno=ENOENT" in verdict:
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict
    assert _stat(path)["size"] == 3000


@pytest.mark.parametrize(
    "link,expect", [("link", "ELOOP"), ("nothing", "ENOENT")]
)
def test_ext4_symlink_error(
    disk: Disk, tree: Path, link: str, expect: str
) -> None:
    """A link to itself gives ELOOP, a dangling link ENOENT.

    POSIX ``open()``: "[ELOOP] A loop exists in symbolic links
    encountered during resolution of the path argument." and "[ENOENT]
    O_CREAT is not set and a component of path does not name an existing
    file".

    :param disk: disk of the node
    :param tree: host source directory
    :param link: content of the link ``link``
    :param expect: errno name
    """
    os.symlink(link, tree / "link")
    disk.mkfs("ext4", tree)
    disk.mount()
    fstl_pass(f"err open {MNT}/link {expect}")
    fstl_pass(f"err stat {MNT}/link {expect}")


def test_ext4_hard_links(disk: Disk, tree: Path) -> None:
    """Hard links of the host and of the node share one inode.

    POSIX ``link()``: "The link() function shall atomically create a new
    hard link for the existing file and the link count of the file shall
    be incremented by one."  ``unlink()``: "shall decrement the link
    count of the file referenced by the directory entry."

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "a", 4000, 3)
    os.link(tree / "a", tree / "b")
    disk.mkfs("ext4", tree)
    disk.mount()
    assert _stat("a")["ino"] == _stat("b")["ino"] != 0
    assert _stat("a")["nlink"] == 2
    node(f"ln {MNT}/a {MNT}/c")
    assert _stat("c")["nlink"] == 3
    node(f"rm {MNT}/a")
    assert _stat("b")["nlink"] == 2
    _verify("c", 4000, 3)
    disk.umount()
    disk.fsck()
    got = disk.inode("/b")
    assert got["links"] == 2
    assert disk.inode("/c")["ino"] == got["ino"]


# Inode attributes

ROOT_STAT_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_stat() makes up the attributes of the "
    "mount root (mode 0755, owner 0, st_ino 0, 2 links) instead of reading "
    "inode 2"
)
OWNER_HIGH_BUG = (
    "lwext4 ext4_inode_get_uid()/get_gid() (include/ext4_inode.h, used by "
    "fs/lwext4/lwext4_vfs.c: lwext4_fill_stat()) return only the low 16 "
    "bits of the owner"
)


@pytest.mark.parametrize(
    "name,mode,uid,gid",
    [
        ("plain", 0o100640, 1000, 1001),
        ("setuid", 0o104755, 0, 0),
        ("dir", 0o041770, 33, 44),
        pytest.param(
            "bigid",
            0o100600,
            70000,
            80000,
            marks=pytest.mark.xfail(
                strict=True, reason=OWNER_HIGH_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_stat_host_inode(
    disk: Disk, tree: Path, name: str, mode: int, uid: int, gid: int
) -> None:
    """``stat()`` gives the mode, owner, size and time of the inode.

    POSIX ``<sys/stat.h>``: st_mode, st_uid, st_gid, st_size, st_mtim
    are the attributes of the file; the reference is what ``debugfs
    stat`` shows for the inode.  ext4 keeps 32-bit owners (the low and
    the high 16 bits).

    :param disk: disk of the node
    :param tree: host source directory
    :param name: entry to check
    :param mode: file type and mode bits
    :param uid: owner
    :param gid: group
    """
    path = tree / name
    if mode & 0o170000 == 0o040000:
        path.mkdir()
    else:
        path.write_bytes(b"x" * 1234)
    os.chown(path, uid, gid)
    os.chmod(path, mode & 0o7777)
    os.utime(path, (1000000000, 1234567890))
    disk.mkfs("ext4", tree)
    want = disk.inode(f"/{name}")
    disk.mount()
    got = _stat(name)
    assert want["mode"] == mode & 0o7777
    assert got["mode"] == mode
    if (got["uid"], got["gid"]) == (uid & 0xFFFF, gid & 0xFFFF) != (uid, gid):
        raise KnownBugError(got)
    assert (got["uid"], got["gid"]) == (uid, gid)
    assert got["size"] == want["size"]
    assert got["mtime"] == 1234567890
    assert got["ino"] == want["ino"]
    assert got["nlink"] == want["links"]


@pytest.mark.xfail(strict=True, reason=ROOT_STAT_BUG, raises=KnownBugError)
def test_ext4_stat_root(disk: Disk, tree: Path) -> None:
    """``stat()`` of the mount point gives the root inode.

    Linux shows the attributes of inode 2 at the mount point.  The host
    sets mode 0750 and owner 1000 with ``debugfs``.

    :param disk: disk of the node
    :param tree: host source directory
    """
    (tree / "sub").mkdir()
    disk.mkfs("ext4", tree)
    disk.debugfs_write(
        [
            "set_inode_field <2> mode 040750",
            "set_inode_field <2> uid 1000",
        ]
    )
    want = disk.inode("<2>")
    disk.mount()
    got = _stat("")
    if (got["mode"], got["uid"], got["ino"]) == (0o040755, 0, 0):
        raise KnownBugError(got)
    assert got["mode"] == 0o040750
    assert (got["uid"], got["ino"]) == (1000, 2)
    assert got["nlink"] == want["links"]


def test_ext4_change_attributes(disk: Disk, tree: Path) -> None:
    """``chmod()``, ``chown()`` and ``utimens()`` reach the inode.

    POSIX ``chmod()`` sets the mode bits, ``chown()`` the owner and
    group, ``futimens()`` the access and modification times.  ``debugfs
    stat`` shows them after umount.

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "f", 100, 1)
    (tree / "d").mkdir()
    disk.mkfs("ext4", tree)
    disk.mount()
    fstl_pass(f"chmod {MNT}/f 4750")
    fstl_pass(f"chmod {MNT}/d 1700")
    node(f"chown 1234:4321 {MNT}/f")
    fstl_pass(f"utime {MNT}/d 1500000000")
    disk.umount()
    disk.fsck()
    got = disk.inode("/f")
    assert (got["mode"], got["uid"], got["gid"]) == (0o4750, 1234, 4321)
    got = disk.inode("/d")
    assert got["mode"] == 0o1700
    assert (got["atime"], got["mtime"]) == (1500000000, 1500000000)


CREATE_MODE_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_open() and lwext4_mkdir() do not pass "
    "the mode to lwext4, which creates files 0666 and directories 0777 "
    "(documented as a limitation in Documentation/os/filesystem/ext4.rst)"
)


@pytest.mark.xfail(strict=True, reason=CREATE_MODE_BUG, raises=KnownBugError)
def test_ext4_create_mode(disk: Disk, tree: Path) -> None:
    """A new file and directory get the mode of the call.

    POSIX ``open()``: "the access permission bits (see <sys/stat.h>) of
    the file mode shall be set to the value of the argument following
    the oflag argument"; ``mkdir()``: "The file permission bits [...] of
    the new directory shall be initialized from mode."  Both are reduced
    by the file mode creation mask: 0644 and 0755 stay the same with a
    mask of 022 or 0.

    :param disk: disk of the node
    :param tree: host source directory
    """
    disk.mkfs("ext4", tree)
    disk.mount()
    fstl_pass(f"err creat {MNT}/file OK")
    fstl_pass(f"err mkdir {MNT}/dir OK")
    disk.umount()
    got = (disk.inode("/file")["mode"], disk.inode("/dir")["mode"])
    if got == (0o666, 0o777):
        raise KnownBugError(got)
    assert got == (0o644, 0o755)


CREATE_TIME_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_open(O_CREAT) and lwext4_mkdir() set "
    "no timestamp and lwext4 leaves atime, mtime and ctime of a new inode "
    "0 (1970)"
)


@pytest.mark.xfail(strict=True, reason=CREATE_TIME_BUG, raises=KnownBugError)
def test_ext4_create_times(disk: Disk, tree: Path) -> None:
    """A new file and directory have the current time in the inode.

    POSIX ``open()``: "upon successful completion, open() shall mark for
    update the last data access, last data modification, and last file
    status change timestamps of the file"; ``mkdir()`` says the same for
    the directory.

    :param disk: disk of the node
    :param tree: host source directory
    """
    disk.mkfs("ext4", tree)
    disk.mount()
    node('date -s "Jan 1 12:00:00 2030"')
    start = 1893499200
    fstl_pass(f"err creat {MNT}/file OK")
    fstl_pass(f"err mkdir {MNT}/dir OK")
    disk.umount()
    for name in ("file", "dir"):
        got = disk.inode(f"/{name}")
        times = [got["atime"], got["mtime"], got["ctime"]]
        if times == [0, 0, 0]:
            raise KnownBugError(got)
        assert all(start <= t < start + 120 for t in times), (name, got)


# Writing, checked by e2fsck and debugfs


@pytest.mark.parametrize("profile", PROFILES_RW)
def test_ext4_write_checked_by_host(
    disk: Disk, tree: Path, tmp_path: Path, profile: str
) -> None:
    """What the node changes is what the host finds, without errors.

    The node creates, extends, truncates, renames and removes files and
    links in directories of the host.  After umount ``e2fsck -fn`` finds
    no error and ``debugfs rdump`` gives the tree of the same operations
    made on a host directory.

    :param disk: disk of the node
    :param tree: host source directory
    :param tmp_path: pytest temporary directory
    :param profile: ``mke2fs`` profile
    """
    _file(tree / "keep", 70000, 1)
    _file(tree / "gone", 9000, 2)
    _file(tree / "old/name", 9000, 3)
    _file(tree / "cut", 100000, 4)
    (tree / "new/sub").mkdir(parents=True)
    disk.mkfs(profile, tree)
    disk.mount()
    fstl_pass(f"write {MNT}/new/sub/data {2 * MIB} -s 9", 180)
    node(f"echo text > {MNT}/new/text")
    fstl_pass(f"write {MNT}/keep 30000 -s 1 -a")
    node(f"truncate -s 1234 {MNT}/cut")
    node(f"rm {MNT}/gone")
    node(f"mv {MNT}/old/name {MNT}/new/moved")
    node(f"ln -s sub/data {MNT}/new/link")
    disk.umount()
    disk.fsck()
    want = tmp_path / "want"
    shutil.copytree(tree, want, symlinks=True)
    _file(want / "new/sub/data", 2 * MIB, 9)
    (want / "new/text").write_text("text\n")
    _file(want / "keep", 100000, 1)
    os.truncate(want / "cut", 1234)
    (want / "gone").unlink()
    (want / "old/name").rename(want / "new/moved")
    os.symlink("sub/data", want / "new/link")
    assert tree_of(disk.extract()) == tree_of(want)


MKDIR_CSUM_BUG = (
    "lwext4 ext4_dir_dx_init() (src/ext4_dir_idx.c) computes the checksum "
    "of the empty leaf block before it sets the inode field of its entry: "
    "on a metadata_csum file system every new directory has a bad checksum"
)


@pytest.mark.parametrize(
    "profile",
    [
        "ext3",
        "ext4-1k",
        pytest.param(
            "ext4",
            marks=pytest.mark.xfail(
                strict=True, reason=MKDIR_CSUM_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_mkdir(disk: Disk, tree: Path, profile: str) -> None:
    """Directories made by the node have no error, empty and with a file.

    ``e2fsck -fn`` checks the entries, the hash index and, with the
    ``metadata_csum`` feature, the checksum of every directory block.
    The node first lists 2000 files, so that its block buffers are reused
    memory, as on a node that has run for a while.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    (tree / "many").mkdir()
    for i in range(2000):
        (tree / "many" / f"f{i:04d}-{'x' * 20}").touch()
    disk.mkfs(profile, tree)
    disk.mount()
    out = run(f"fstl dirents {MNT}/many -n 2000 -q", 180)
    assert "fstl: PASS dirents" in out, out[-2000:]
    for i in range(8):
        fstl_pass(f"err mkdir {MNT}/dir{i} OK")
    disk.umount()
    report = disk.fsck_report()
    if "fails checksum" in report and profile == "ext4":
        raise KnownBugError(report)
    assert not report, report
    disk.mount()
    node(f"echo x > {MNT}/dir7/abc")
    disk.umount()
    disk.fsck()
    assert " abc " in disk.debugfs("ls /dir7").replace("\n", " ")


LONG_LINK_BUG = (
    "lwext4 ext4_fsymlink_set() (src/ext4.c) writes only the target into "
    "the new block of a long symbolic link and leaves the old content "
    "behind it: e2fsck calls the link invalid"
)


@pytest.mark.parametrize(
    "length",
    [
        59,
        pytest.param(
            200,
            marks=pytest.mark.xfail(
                strict=True, reason=LONG_LINK_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_symlink_created(disk: Disk, tree: Path, length: int) -> None:
    """A link the node makes in reused blocks is a valid link.

    POSIX ``symlink()``: "The symlink() function shall create a symbolic
    link called path2 that contains the string pointed to by path1".  A
    short target is stored in the inode, a long one in a block.  The host
    has written that file system once before: the free blocks are not
    zero.

    :param disk: disk of the node
    :param tree: host source directory
    :param length: bytes of the target
    """
    target = "t" * length
    disk.mkfs("ext4-1k", tree)
    filler = disk.work / "filler"
    filler.write_bytes(b"\xaa" * (8 * MIB))
    disk.debugfs_write([f"write {filler} filler", "rm filler"])
    disk.mount()
    node(f"ln -s {target} {MNT}/link")
    assert target in run(f"readlink {MNT}/link")
    disk.umount()
    report = disk.fsck_report()
    if "Symlink /link" in report:
        raise KnownBugError(report)
    assert not report, report


@pytest.mark.parametrize("profile", PROFILES_RW)
def test_ext4_rmdir(disk: Disk, tree: Path, profile: str) -> None:
    """An empty directory of the host is removed.

    POSIX ``rmdir()``: "The rmdir() function shall remove a directory
    whose name is given by path."

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    if profile == "ext3":
        pytest.skip(RMDIR_CRASH)
    (tree / "olddir").mkdir()
    disk.mkfs(profile, tree)
    disk.mount()
    node(f"rmdir {MNT}/olddir")
    fstl_pass(f"err stat {MNT}/olddir ENOENT")
    disk.umount()
    disk.fsck()
    assert "olddir" not in disk.debugfs("ls /")


@pytest.mark.parametrize("profile", PROFILES_RW)
def test_ext4_rmdir_emptied(disk: Disk, tree: Path, profile: str) -> None:
    """A directory of several blocks whose files were deleted is removed.

    POSIX ``rmdir()``: "The directory shall be removed only if it is an
    empty directory."  The deleted files leave unused entries in its
    blocks; e2fsck accepts the volume after the removal.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    names = [f"file-with-a-long-name-{i:03d}" for i in range(300)]
    for name in names:
        _file(tree / "d" / name, 10, 1)
    disk.mkfs(profile, tree)
    disk.debugfs_write([f"rm /d/{name}" for name in names])
    assert disk.inode("/d")["size"] > 4096
    disk.mount()
    fstl_pass(f"err rmdir {MNT}/d OK")
    disk.umount()
    disk.fsck()
    assert "/d/" not in disk.debugfs("ls -p /")


RMDIR_TREE_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_rmdir() calls ext4_dir_rm(), which "
    "removes a directory with all its content instead of ENOTEMPTY"
)
RENAME_TREE_BUG = (
    "lwext4 ext4_frename() (src/ext4.c) fails with EEXIST for an existing "
    "directory, so VFS mountptrename() removes it with lwext4_rmdir(), "
    "which calls the recursive ext4_dir_rm()"
)
UNLINK_DIR_BUG = (
    "lwext4 ext4_fremove() (src/ext4.c, used by lwext4_unlink()) returns "
    "EOK for a directory and removes nothing"
)


@pytest.mark.parametrize(
    "args,expect",
    [
        pytest.param(
            "rmdir {0}/d",
            "ENOTEMPTY|EEXIST",
            marks=pytest.mark.xfail(
                strict=True, reason=RMDIR_TREE_BUG, raises=KnownBugError
            ),
        ),
        pytest.param(
            "rename {0}/empty {0}/d",
            "ENOTEMPTY|EEXIST",
            marks=pytest.mark.xfail(
                strict=True, reason=RENAME_TREE_BUG, raises=KnownBugError
            ),
        ),
        pytest.param(
            "unlink {0}/d",
            "EPERM|EISDIR",
            marks=pytest.mark.xfail(
                strict=True, reason=UNLINK_DIR_BUG, raises=KnownBugError
            ),
        ),
    ],
    ids=["rmdir", "rename-dir", "unlink"],
)
def test_ext4_remove_error(
    disk: Disk, tree: Path, args: str, expect: str
) -> None:
    """A directory with content is not removed or replaced.

    POSIX ``rmdir()``: "If the directory is not an empty directory,
    rmdir() shall fail and set errno to [EEXIST] or [ENOTEMPTY]."
    ``unlink()``: "[EPERM] The file named by path is a directory, and
    either the calling process does not have appropriate privileges or
    the implementation prohibits using unlink() on directories." (Linux:
    EISDIR).  ``rename()``: "[EEXIST] or [ENOTEMPTY] [CX] The new argument
    names a directory that is not empty."  Nothing is removed.

    :param disk: disk of the node
    :param tree: host source directory
    :param args: ``fstl err`` call, ``{0}`` is the mount point
    :param expect: errno names
    """
    _file(tree / "d/sub/file", 100, 1)
    (tree / "empty").mkdir()
    disk.mkfs("ext4", tree)
    disk.mount()
    verdict = fstl(f"err {args.format(MNT)} {expect}")
    if "errno=OK" in verdict:
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict
    _verify("d/sub/file", 100, 1)
    disk.umount()
    disk.fsck()


RENAME_DIR_BUG = (
    "lwext4 ext4_link() (src/ext4.c, used by ext4_frename()) changes the "
    "inode of '..' of a renamed directory and does not update the checksum "
    "of the block (metadata_csum)"
)


@pytest.mark.parametrize(
    "profile",
    [
        "ext3",
        "ext4-1k",
        pytest.param(
            "ext4",
            marks=pytest.mark.xfail(
                strict=True, reason=RENAME_DIR_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_rename_directory(disk: Disk, tree: Path, profile: str) -> None:
    """A directory moved to another parent keeps a consistent tree.

    POSIX ``rename()`` renames old to new; on disk the ``..`` entry of
    the moved directory names the new parent and both link counts change,
    which ``e2fsck -fn`` checks.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    _file(tree / "a/sub/file", 100, 1)
    (tree / "b").mkdir()
    disk.mkfs(profile, tree)
    disk.mount()
    node(f"mv {MNT}/a/sub {MNT}/b/sub")
    _verify("b/sub/file", 100, 1)
    disk.umount()
    report = disk.fsck_report()
    if "fails checksum" in report and profile == "ext4":
        raise KnownBugError(report)
    assert not report, report


@pytest.mark.parametrize("profile", ["ext4", "ext4-1k"])
def test_ext4_write_indexed_dir(disk: Disk, tree: Path, profile: str) -> None:
    """Entries added to and removed from an indexed directory are found.

    The host makes 500 files with long names and builds the hash tree
    with ``e2fsck -D``; the node adds 120 and removes some, so that leaf
    blocks split.  ``e2fsck -fn`` checks the hash order of the tree.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    (tree / "many").mkdir()
    old = [f"old-{i:04d}-{'o' * (80 + i % 4)}" for i in range(500)]
    for name in old:
        (tree / "many" / name).touch()
    disk.mkfs(profile, tree, index_dirs=True)
    disk.mount()
    new = [f"new-{i:04d}-{'n' * (80 + i % 4)}" for i in range(120)]
    for name in new:
        node(f"echo {name[:8]} > {MNT}/many/{name}")
    gone = old[::9] + new[::30]
    for name in gone:
        node(f"rm {MNT}/many/{name}")
    want = set(old + new) - set(gone)
    disk.umount()
    disk.fsck()
    disk.mount()
    assert sorted(_names("many", len(want))) == sorted(want)


FSTAT_PATH_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_fstat() looks the file up by the path "
    "it was opened with, so fstat() of an unlinked or renamed open file "
    "fails with ENOENT"
)


@pytest.mark.xfail(strict=True, reason=FSTAT_PATH_BUG, raises=KnownBugError)
@pytest.mark.parametrize("op", ["unlink", "rename"])
def test_ext4_open_file_kept(disk: Disk, tree: Path, op: str) -> None:
    """An open file stays usable after ``unlink()`` or ``rename()``.

    POSIX ``unlink()``: "If one or more processes have such a reference
    to the file when the last link is removed, the link shall be removed
    before unlink() returns, but the removal of the file contents shall
    be postponed until there are no such references to the file."
    ``fstat()`` "shall obtain information about an open file associated
    with the file descriptor".

    :param disk: disk of the node
    :param tree: host source directory
    :param op: what happens to the name of the open file
    """
    disk.mkfs("ext4", tree)
    disk.mount()
    verdict = fstl(f"fdkeep {op} {MNT}/one {MNT}/two")
    if fields(verdict).get("fstat") == "ENOENT":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict
    disk.umount()
    disk.fsck()


SPARSE_BUG = (
    "lwext4 ext4_fseek() (src/ext4.c, used by fs/lwext4/lwext4_vfs.c: "
    "lwext4_seek()) rejects an offset beyond the end of the file with "
    "EINVAL, so a file cannot get a hole"
)


@pytest.mark.xfail(strict=True, reason=SPARSE_BUG, raises=KnownBugError)
def test_ext4_write_hole(disk: Disk, tree: Path) -> None:
    """Writing beyond the end of a file leaves a hole of zeros.

    POSIX ``lseek()``: "The lseek() function shall allow the file offset
    to be set beyond the end of the existing data in the file.  If data
    is later written at this point, subsequent reads of data in the gap
    shall return bytes with the value 0".  ``pwrite()`` writes "into a
    given position".

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "f", 100, 1)
    disk.mkfs("ext4", tree)
    disk.mount()
    verdict = fstl(f"devwr {MNT}/f {MIB} 4096 done OK -s 1")
    if fields(verdict).get("errno") == "EINVAL":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict
    disk.umount()
    disk.fsck()
    got = (disk.extract() / "f").read_bytes()
    gap = bytes(MIB - 100)
    assert got == pattern(0, 100, 1) + gap + pattern(MIB, 4096, 1)


def _huge(tree: Path) -> List[int]:
    """Make the sparse 5 GiB file ``huge`` with data at three places.

    :param tree: host source directory
    :return: offsets of the data, pattern seeds 1, 2 and 3
    """
    places = [0, 4 * GIB - 2048, 5 * GIB - 4096]
    with open(tree / "huge", "wb") as huge:
        for seed, offset in enumerate(places, 1):
            huge.seek(offset)
            huge.write(pattern(0, 4096, seed))
    return places


def test_ext4_large_file(disk: Disk, tree: Path) -> None:
    """A file beyond 4 GiB of the host is read and extended.

    ext4 keeps 64-bit file sizes (the ``large_file`` feature); the host
    file is sparse, 5 GiB long, with data at its start, across 4 GiB and
    at its end.  The node reads each place and appends 4 KiB; the host
    finds the new size, the appended blocks and no error.

    :param disk: disk of the node
    :param tree: host source directory
    """
    size = 5 * GIB
    places = _huge(tree)
    disk.mkfs("ext4", tree)
    disk.mount()
    for seed, offset in enumerate(places, 1):
        got = fstl_pass(f"devrd {MNT}/huge {offset} 4096 OK")
        assert int(got["crc"], 16) == crc32(pattern(0, 4096, seed)), offset
    fstl_pass(f"devwr {MNT}/huge {size} 4096 done OK -s 9")
    disk.umount()
    disk.fsck()
    assert disk.inode("/huge")["size"] == size + 4096
    bsize = int(disk.superblock()["Block size"])
    block = int(disk.debugfs(f"bmap /huge {size // bsize}").split()[0])
    with open(disk.image, "rb") as image:
        image.seek(block * bsize)
        data = image.read(bsize)
    assert data == pattern(size % (4 * GIB), bsize, 9)


SIZE_HIGH_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_fill_stat() decodes the inode with "
    "fs->fs.sb, which bind() never fills (only mkfs uses it): rev_level 0 "
    "makes ext4_inode_get_size() drop i_size_high"
)


@pytest.mark.xfail(strict=True, reason=SIZE_HIGH_BUG, raises=KnownBugError)
def test_ext4_large_file_stat(disk: Disk, tree: Path) -> None:
    """``stat()`` gives the size of a file beyond 4 GiB.

    POSIX ``<sys/stat.h>``: st_size is "For regular files, the file size
    in bytes."

    :param disk: disk of the node
    :param tree: host source directory
    """
    _huge(tree)
    disk.mkfs("ext4", tree)
    disk.mount()
    size = _stat("huge")["size"]
    if size == 5 * GIB % (4 * GIB):
        raise KnownBugError(size)
    assert size == 5 * GIB


ENOSPC_BUG = (
    "lwext4 ext4_fwrite() (src/ext4.c) replaces the ENOSPC of "
    "ext4_fs_append_inode_dblk() with the result of "
    "ext4_fs_put_inode_ref(): write() on a full file system returns 0"
)


@pytest.mark.xfail(strict=True, reason=ENOSPC_BUG, raises=KnownBugError)
def test_ext4_no_space(disk: Disk, tree: Path) -> None:
    """A full file system gives ENOSPC and stays consistent.

    POSIX ``write()``: "[ENOSPC] There was no free space remaining on the
    device containing the file."  After the file is removed its space can
    be used again and ``e2fsck -fn`` finds no error.  ``fstl write``
    reports a ``write()`` that returns 0 as EIO.

    :param disk: disk of the node
    :param tree: host source directory
    """
    (tree / "ballast").write_bytes(random.randbytes(40 * MIB))
    disk.mkfs("ext4-1k", tree)
    disk.mount()
    free = int(fstl_pass(f"statfs {MNT}")["bfree"])
    verdict = fstl(f"write {MNT}/fill {32 * MIB} -s 2", 300)
    if "errno=EIO" in verdict and _stat("fill")["size"] > (free - 64) * 1024:
        raise KnownBugError(verdict)
    assert "errno=ENOSPC" in verdict, verdict
    node(f"rm {MNT}/fill")
    assert int(fstl_pass(f"statfs {MNT}")["bfree"]) >= free - 16
    fstl_pass(f"write {MNT}/again {MIB} -s 3", 120)
    disk.umount()
    disk.fsck()


def test_ext4_statfs(disk: Disk, tree: Path) -> None:
    """``statfs()`` gives the counts of the superblock.

    statfs(2): "f_bsize; /* Optimal transfer block size */ ... f_bfree;
    /* Free blocks in filesystem */ ... f_files; /* Total inodes in
    filesystem */ ... f_ffree; /* Free inodes in filesystem */" and
    "EXT4_SUPER_MAGIC 0xef53".  ``dumpe2fs -h`` gives the values.

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "f", MIB, 1)
    disk.mkfs("ext4", tree)
    want = disk.superblock()
    disk.mount()
    got = fstl_pass(f"statfs {MNT}")
    assert int(got["type"], 16) == 0xEF53
    assert int(got["bsize"]) == int(want["Block size"])
    assert int(got["files"]) == int(want["Inode count"])
    assert int(got["ffree"]) == int(want["Free inodes"])
    assert int(got["bfree"]) == int(want["Free blocks"])
    assert int(got["bfree"]) < int(got["blocks"])
    assert int(got["blocks"]) <= int(want["Block count"])
    assert int(got["namelen"]) == 255


def test_ext4_read_only_mount(disk: Disk, tree: Path) -> None:
    """A read only mount reads and changes nothing.

    mount(2): "MS_RDONLY  Mount filesystem read-only."  POSIX:
    "[EROFS]" for ``open()`` that would create or write, ``mkdir()``,
    ``unlink()`` and ``rename()``.  The image keeps every byte.

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "f", 5000, 1)
    (tree / "d").mkdir()
    disk.mkfs("ext4", tree)
    before = disk.image.read_bytes()
    disk.mount("ro")
    _verify("f", 5000, 1)
    fstl_pass(f"err creat {MNT}/new EROFS")
    fstl_pass(f"err mkdir {MNT}/newdir EROFS")
    fstl_pass(f"err unlink {MNT}/f EROFS")
    fstl_pass(f"err rmdir {MNT}/d EROFS")
    fstl_pass(f"err rename {MNT}/f {MNT}/g EROFS")
    disk.umount()
    assert disk.image.read_bytes() == before


RO_OPEN_BUG = (
    "lwext4 ext4_generic_open2() (src/ext4.c) rejects only O_CREAT on a "
    "read only mount: open() for writing succeeds instead of EROFS"
)


@pytest.mark.xfail(strict=True, reason=RO_OPEN_BUG, raises=KnownBugError)
def test_ext4_read_only_open(disk: Disk, tree: Path) -> None:
    """A file of a read only mount cannot be opened for writing.

    POSIX ``open()``: "[EROFS] The named file resides on a read-only file
    system and either O_WRONLY, O_RDWR, O_CREAT (if the file does not
    exist), or O_TRUNC is set in the oflag argument."

    :param disk: disk of the node
    :param tree: host source directory
    """
    _file(tree / "f", 100, 1)
    disk.mkfs("ext4", tree)
    disk.mount("ro")
    verdict = fstl(f"err wronly {MNT}/f EROFS")
    if "errno=OK" in verdict:
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


MS_RDONLY_BUG = (
    "fs/mount/fs_mount.c: mount() keeps only MS_NOEXEC of mountflags and "
    "calls bind() without them, fs/lwext4/lwext4_vfs.c takes read only "
    "from the data string alone: NSH mount -o ro (MS_RDONLY) mounts "
    "read-write"
)


@pytest.mark.xfail(strict=True, reason=MS_RDONLY_BUG, raises=KnownBugError)
def test_ext4_mount_rdonly_flag(disk: Disk, tree: Path) -> None:
    """``mount -o ro`` mounts read only.

    mount(2): "MS_RDONLY  Mount filesystem read-only."  NSH ``mount -o
    ro`` passes that flag.

    :param disk: disk of the node
    :param tree: host source directory
    """
    disk.mkfs("ext4", tree)
    disk.attach()
    node(f"mount -t ext4 -o ro {disk.dev} {MNT}")
    verdict = fstl(f"err creat {MNT}/new EROFS")
    if "errno=OK" in verdict:
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


# Journal

RO_REPLAY_BUG = (
    "fs/lwext4/lwext4_vfs.c: lwext4_bind() skips ext4_recover() for a read "
    "only mount, so committed transactions of the journal are not seen "
    "(Linux replays the journal of a read only mount)"
)


@pytest.mark.parametrize(
    "profile,options",
    [
        ("ext3", ""),
        ("ext4-1k", ""),
        ("ext4", ""),
        pytest.param(
            "ext4-1k",
            "ro",
            marks=pytest.mark.xfail(
                strict=True, reason=RO_REPLAY_BUG, raises=KnownBugError
            ),
        ),
    ],
)
def test_ext4_journal_replay(
    disk: Disk, tree: Path, profile: str, options: str
) -> None:
    """A mount replays a transaction the host left in the journal.

    ``debugfs journal_write`` commits new content of the blocks of a
    file to the journal without writing them in place.  ext4 journal
    documentation: "the journal can be replayed all the way to the
    latest commit record".  mount(8): "ext3 and ext4 will replay the
    journal if the filesystem is dirty."

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    :param options: mount options
    """
    _file(tree / "victim", 8192, 1)
    disk.mkfs(profile, tree)
    blocks = disk.debugfs("blocks /victim").split()
    new = disk.work / "journal.data"
    new.write_bytes(pattern(0, 8192, 2))
    flags = " -c -v 3" if profile == "ext4" else ""
    disk.debugfs_write(
        [
            f"journal_open{flags}",
            f"journal_write -b {','.join(blocks)} {new}",
            "journal_close",
        ]
    )
    assert "needs_recovery" in disk.superblock()["Filesystem features"]
    disk.mount(options)
    verdict = fstl(f"verify {MNT}/victim 8192 -s 2")
    if not verdict.startswith("fstl: PASS"):
        fstl_pass(f"verify {MNT}/victim 8192 -s 1")
        raise KnownBugError(verdict)
    disk.umount()
    if not options:
        assert "needs_recovery" not in disk.superblock()["Filesystem features"]
        disk.fsck()


JOURNAL_SEQ_BUG = (
    "lwext4 jbd_journal_stop() (src/ext4_journal.c) sets trans_id to 0 "
    "before it writes the journal superblock: every mount after a clean "
    "umount counts from 1 again and a replay after a crash takes old "
    "transactions of earlier mounts for new ones"
)


@pytest.mark.xfail(strict=True, reason=JOURNAL_SEQ_BUG, raises=KnownBugError)
@pytest.mark.parametrize("profile", ["ext3", "ext4"])
def test_ext4_journal_sequence(disk: Disk, tree: Path, profile: str) -> None:
    """Transaction IDs of the journal do not start again after umount.

    ext4 journal: s_sequence is the "First commit ID expected in log",
    and a replay follows the log while the IDs continue.  The old records
    stay in the journal, so as on Linux every clean umount leaves a
    higher ID than the one before.  ``dumpe2fs -h`` reads it.

    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    disk.mkfs(profile, tree)
    last = 0
    for i in range(3):
        disk.mount()
        fstl_pass(f"sync {MNT}/f{i}")
        disk.umount()
        seq = int(disk.superblock()["Journal sequence"], 16)
        if seq == 0:
            raise KnownBugError(seq)
        assert seq > last, f"mount {i}: {seq} after {last}"
        last = seq


# Power loss

PL_BASE = 900
PL_CHUNK = 300
PL_ROUNDS = 6


def _reported(text: str, what: str) -> List[int]:
    """Return the numbers of the progress lines of one kind.

    :param text: console output
    :param what: progress line name
    :return: numbers in the order printed
    """
    return [int(n) for n in re.findall(rf"fstl: {what} (\d+)\r*\n", text)]


def _crash(args: str, until: str, rng: random.Random) -> str:
    """Kill QEMU while ``fstl`` writes and return what it printed.

    :param args: ``fstl`` arguments
    :param until: regex of the progress line to reach first
    :param rng: source of the delay after it
    :return: console output
    """
    start = console_log_size()
    start_fstl(args, until)
    time.sleep(rng.uniform(0, 0.1))
    return power_off(start)


def _recover(disk: Disk) -> None:
    """Replay the journal on a copy of the image as the host would.

    The node has booted again and has not mounted the disk yet.

    :param disk: disk of the node
    """
    copy = disk.work / "crash.img"
    shutil.copyfile(disk.image, copy)
    tool("e2fsck", "-E", "journal_only", "-y", str(copy), ok=(0, 1))
    disk.fsck(copy)


@pytest.mark.parametrize("profile", ["ext3", "ext4"])
def test_ext4_power_loss_append(
    request: pytest.FixtureRequest, disk: Disk, tree: Path, profile: str
) -> None:
    """Power loss during appends: consistent, synced data is there.

    POSIX ``fsync()``: "shall request that all data for the open file
    descriptor named by fildes is to be transferred to the storage
    device ...  The fsync() function shall not return until the system
    has completed that action".  ext4 journal: "the journal can be
    replayed all the way to the latest commit record, guaranteeing the
    atomicity of whatever gets written through the journal".

    The node appends 300 bytes and calls ``fsync()``, for ever; QEMU is
    killed, 6 times, with no umount in between.  After each kill the host
    replays the journal of a copy and ``e2fsck -fn`` finds no error; the
    node mounts the image and every synced byte is there.  After the last
    umount the image has no error.

    :param request: pytest request
    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    if not qemu_log():
        pytest.skip("power loss needs QEMU")
    rng = random.Random(request.node.nodeid)
    disk.mkfs(profile, tree)
    disk.mount()
    synced: Dict[str, int] = {}
    for i in range(PL_ROUNDS):
        stop = PL_CHUNK * rng.randint(2, 40)
        text = _crash(
            f"plappend {MNT}/a{i} {PL_CHUNK} -s {i + 1}",
            rf"fstl: plappend synced {stop}\r*\n",
            rng,
        )
        synced[f"a{i}"] = max(_reported(text, "plappend synced"))
        assert core().reboot(), "reboot failed"
        _recover(disk)
        disk.mount()
        for seed, (name, size) in enumerate(synced.items(), 1):
            fstl_pass(f"plprefix {MNT}/{name} {size} -s {seed}")
    disk.umount()
    disk.fsck()


RENAME_ATOMIC_BUG = (
    "intermittent: lwext4 ext4_frename() (src/ext4.c) fails with EEXIST for "
    "an existing target, so VFS mountptrename() unlinks it first "
    "(ext4_fremove() truncates and removes in separate transactions); a "
    "power loss leaves no cur or an empty cur"
)


@pytest.mark.skip(reason=RENAME_ATOMIC_BUG)
@pytest.mark.parametrize("profile", ["ext3", "ext4"])
def test_ext4_power_loss_rename(
    request: pytest.FixtureRequest, disk: Disk, tree: Path, profile: str
) -> None:
    """Power loss while a file is replaced by rename(): old or new.

    POSIX ``rename()``: "a directory entry named new shall remain
    visible to other threads throughout the renaming operation and refer
    either to the file referred to by new or old before the operation
    began."  With a journal that holds after a crash too.

    The node writes version n to ``new``, calls ``fsync()`` and renames
    it over ``cur``, for ever; QEMU is killed, 6 times.  After each kill
    the journal replay leaves no error and ``cur`` is one whole version,
    the last one whose ``rename()`` had started or the one before.

    :param request: pytest request
    :param disk: disk of the node
    :param tree: host source directory
    :param profile: ``mke2fs`` profile
    """
    if not qemu_log():
        pytest.skip("power loss needs QEMU")
    rng = random.Random(request.node.nodeid)
    disk.mkfs(profile, tree)
    disk.mount()
    prev = 0
    for i in range(PL_ROUNDS):
        stop = rng.randint(2, 30)
        text = _crash(
            f"plrename {MNT} {PL_BASE}",
            rf"fstl: plrename (done|start) {stop}\r*\n",
            rng,
        )
        started = max(_reported(text, "plrename start"))
        assert core().reboot(), "reboot failed"
        _recover(disk)
        disk.mount()
        got = int(fstl_pass(f"plwhole {MNT}/cur {PL_BASE}")["n"])
        before = started - 1 if started > 1 else prev
        assert got in (started, before), f"round {i}: {got=} {started=}"
        prev = got
    disk.umount()
    disk.fsck()


def test_ext4_persistence(disk: Disk, tree: Path) -> None:
    """Data written before umount is there after mount.

    Linux: a file system keeps what was written across umount and mount.
    Three rounds add a file; every file of the earlier rounds is intact
    and ``e2fsck -fn`` finds no error.

    :param disk: disk of the node
    :param tree: host source directory
    """
    disk.mkfs("ext4", tree)
    for i in range(3):
        disk.mount()
        fstl_pass(f"write {MNT}/f{i} 50000 -s {i + 1}")
        for j in range(i + 1):
            _verify(f"f{j}", 50000, j + 1)
        disk.umount()
        disk.fsck()
