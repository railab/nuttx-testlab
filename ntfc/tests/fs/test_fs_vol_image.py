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
"""File system images made on the host, mounted through the loop device.

The host makes a ROMFS image (``genromfs``) or a FAT12/16/32 image
(``mkfs.vfat``, ``mtools``) in the directory QEMU exports over virtio 9P
(``/mnt/v9fs/img``).  The node binds it to ``/dev/loop0`` (``losetup``)
and mounts it at ``/mnt/img``.  The host knows every file: its data is
the ``fstl`` pattern.  Expectations are quoted from POSIX
(pubs.opengroup.org).
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Iterator, Tuple

import pytest
from _fs_common import fields, fstl_pass, kv, pattern, qemu_arg, run

V9FS = "/mnt/v9fs"
LOOP = "/dev/loop0"
MNT = "/mnt/img"
MTOOLS_ENV = {**os.environ, "MTOOLS_SKIP_CHECK": "1"}

# Files of the images: path -> (size, pattern seed).  Names hold at most
# 32 characters (NAME_MAX of the node).

ROMFS_FILES = {
    "empty": (0, 1),
    "one": (1, 2),
    "b31": (31, 3),
    "b32": (32, 4),
    "b33": (33, 5),
    "s511": (511, 6),
    "s512": (512, 7),
    "s513": (513, 8),
    "k4": (4096, 9),
    "big.bin": (70001, 10),
    "a_file_name_of_32_characters.bin": (100, 11),
    "d1/f1": (1000, 12),
    "d1/d2/f2": (2000, 13),
    "d1/d2/d3/f3": (3000, 14),
}
ROMFS_DIRS = ("d1/d2/d3", "hollow")

FAT_FILES = {
    "SHORT.BIN": (1000, 1),
    "EMPTY": (0, 2),
    "BIG.BIN": (70001, 3),
    "LongFileName.Mixed.case.dat": (5000, 4),
    "SUB/INNER.BIN": (3000, 5),
    "SUB/long_directory_name/leaf.bin": (700, 6),
}
FAT_DIRS = ("SUB", "SUB/long_directory_name", "HOLLOW")

# FAT type -> image size, sectors per cluster: 12 bits below 4085
# clusters, 16 bits below 65525, 32 bits from there on

FAT_GEOMETRY = {
    12: (1024 * 1024, 1),
    16: (8 * 1024 * 1024, 1),
    32: (40 * 1024 * 1024, 1),
}

ROMFS_EROFS_BUG = (
    "fs/romfs/fs_romfs.c:248: romfs_open() fails an open with write "
    "access with EACCES, also the one truncate() makes; POSIX open() and "
    "truncate() fail with [EROFS] on a read-only file system"
)
ROMFS_CREAT_BUG = (
    "fs/romfs/fs_romfs.c:254: romfs_open() of a missing file with "
    "O_CREAT returns the ENOENT of romfs_finddirentry(); POSIX open() "
    "fails with [EROFS] on a read-only file system"
)
VFS_EROFS_BUG = (
    "fs/vfs/fs_unlink.c:149, fs_mkdir.c:125, fs_rmdir.c:130 and "
    "fs_rename.c:359: a mounted file system without the unlink, "
    "mkdir, rmdir or rename operation (romfs: fs/romfs/fs_romfs.c:119 "
    "g_romfs_operations) fails the call with ENOSYS; POSIX: [EROFS] on a "
    "read-only file system"
)
ROMFS_READLINK_BUG = (
    "fs/romfs/fs_romfs.c:119: g_romfs_operations has no readlink "
    "operation, so readlink() of a ROMFS symbolic link fails with ENOSYS "
    "(fs/vfs/fs_readlink.c:117); romfs only reports the link type "
    "(fs_romfs.c:1098, fs_romfs.c:1431)"
)
ROMFS_FOLLOW_BUG = (
    "fs/romfs/fs_romfsutil.c:264: romfs_followhardlinks() resolves hard "
    "links only, so a path that names a symbolic link is never "
    "followed: stat() and fstat() describe the link itself "
    "(fs/romfs/fs_romfs.c:1423 romfs_stat_common(), st_size is the "
    "target length) and open() does not read the target file"
)
FAT_UMOUNT_BUG = (
    "fs/fat/fs_fat32.c:3441: fat_unbind() frees the sector cache "
    "(fs_buffer) without fat_fscacheflush(); fat_open() creates the "
    "directory entry only in that cache (fat_dircreate(), "
    "fs_fat32.c:674) and fat_sync() writes nothing for a file that was "
    "not written (fs_fat32.c:2348), so an empty file created just "
    "before umount is not on the volume"
)


def _host(*cmd: str) -> str:
    """Run a host tool and return its output.

    :param cmd: command and arguments
    :return: standard output
    """
    assert shutil.which(cmd[0]), f"{cmd[0]} is not installed on the host"
    done = subprocess.run(
        cmd, capture_output=True, text=True, env=MTOOLS_ENV, check=False
    )
    assert done.returncode == 0, f"{cmd}: {done.stdout}{done.stderr}"
    return done.stdout


def _mounted(path: str, fstype: str) -> bool:
    """Tell whether ``mount`` lists a mount point of a type.

    :param path: mount point
    :param fstype: file system type as printed by ``mount``
    :return: True if mounted
    """
    return f"{path} type {fstype}" in run("mount")


def _nsh(cmd: str, timeout: int = 60) -> None:
    """Run an NSH command that must not fail.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    """
    out = run(cmd, timeout)
    assert "failed" not in out and "nsh:" not in out, out


@pytest.fixture(scope="module")
def share() -> Path:
    """Mount the 9P share if it is not mounted.

    :return: host path of the share
    """
    for opt in ("CONFIG_FS_V9FS", "CONFIG_DEV_LOOP"):
        if not kv(opt):
            pytest.skip(f"no {opt}")
    root = qemu_arg(r"-fsdev\s+local,id=tlfs,\S*?path=")
    assert root.is_dir(), f"{root} missing (testenv/v9fs.sh start)"
    if not _mounted(V9FS, "v9fs"):
        _nsh(f"mount -t v9fs -o trans=virtio,tag=tlshare {V9FS}")
    return root


@pytest.fixture
def imgdir(share: Path) -> Iterator[Path]:
    """Create the empty host directory of the images; detach afterwards.

    :param share: host path of the share
    :return: host path, ``/mnt/v9fs/img`` on the node
    """
    host = share / "img"
    if host.exists():
        shutil.rmtree(host)
    host.mkdir()
    yield host
    if "/mnt/img type" in run("mount"):
        run(f"umount {MNT}")
    if "loop0" in run("ls /dev"):
        run(f"losetup -d {LOOP}")
    shutil.rmtree(host)


def _attach(image: str, fstype: str, options: str = "") -> None:
    """Bind an image to the loop device and mount it.

    :param image: image file name in the image directory
    :param fstype: file system type
    :param options: ``losetup`` options
    """
    _nsh(f"losetup {options}{LOOP} {V9FS}/img/{image}")
    _nsh(f"mount -t {fstype} {LOOP} {MNT}")
    assert _mounted(MNT, fstype), run("mount")


def _detach() -> None:
    """Unmount the image and release the loop device."""
    _nsh(f"umount {MNT}")
    assert "/mnt/img type" not in run("mount")
    _nsh(f"losetup -d {LOOP}")
    assert "loop0" not in run("ls /dev")


def _entries(path: str, count: int) -> Dict[str, Dict[str, str]]:
    """Return the entries ``fstl dirents`` lists for a directory.

    :param path: node directory
    :param count: number of entries it must hold
    :return: ``type``, ``mode`` and ``size`` by name
    """
    out = run(f"fstl dirents {path} -n {count}", 60)
    assert "fstl: PASS dirents" in out, out
    ents = {}
    for line in out.splitlines():
        if line.startswith("fstl: ent "):
            name, rest = line[len("fstl: ent ") :].split(" ", 1)
            ents[name] = fields(rest)
    return ents


def _populate(root: Path, files: Dict[str, Tuple[int, int]]) -> None:
    """Write the pattern files of an image below a host directory.

    :param root: host directory
    :param files: size and seed by relative path
    """
    for rel, (size, seed) in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(pattern(0, size, seed))


def _check_tree(
    node: str, files: Dict[str, Tuple[int, int]], dirs: Tuple[str, ...]
) -> None:
    """Compare the mounted tree with what the host put into the image.

    Every directory lists exactly its entries with their types and
    sizes; every file holds its pattern.

    :param node: mount point
    :param files: size and seed by relative path
    :param dirs: relative paths of the directories
    """
    alldirs = set(dirs)
    for rel in list(files) + list(dirs):
        parts = rel.split("/")[:-1]
        alldirs |= {"/".join(parts[: i + 1]) for i in range(len(parts))}
    for directory in sorted(alldirs | {""}):
        prefix = f"{directory}/" if directory else ""
        want = {}
        for rel in list(files) + sorted(alldirs):
            if rel.startswith(prefix) and "/" not in rel[len(prefix) :]:
                if rel and rel != directory:
                    want[rel[len(prefix) :]] = files.get(rel)
        got = _entries(f"{node}/{directory}".rstrip("/"), len(want))
        assert set(got) == set(want), (directory, got)
        for name, info in want.items():
            if info is None:
                assert got[name]["type"] == "4", (name, got[name])
            else:
                assert got[name]["type"] == "8", (name, got[name])
                assert got[name]["size"] == str(info[0]), (name, got[name])
    for rel, (size, seed) in files.items():
        fstl_pass(f"verify {node}/{rel} {size} -s {seed} -b 1000")


# ROMFS


def _romfs(imgdir: Path, links: bool = False) -> None:
    """Make ``romfs.img`` from a host tree, attach and mount it.

    :param imgdir: host directory of the images
    :param links: add the symbolic links
    """
    if not kv("CONFIG_FS_ROMFS"):
        pytest.skip("no CONFIG_FS_ROMFS")
    tree = imgdir.parent.parent / "romfs-tree"
    if tree.exists():
        shutil.rmtree(tree)
    _populate(tree, ROMFS_FILES)
    for rel in ROMFS_DIRS:
        (tree / rel).mkdir(parents=True, exist_ok=True)
    if links:
        os.symlink("big.bin", tree / "lnk")
        os.symlink("../one", tree / "d1" / "up")
    _host("genromfs", "-f", str(imgdir / "romfs.img"), "-d", str(tree))
    shutil.rmtree(tree)
    _attach("romfs.img", "romfs", "-r ")


def test_romfs_image_tree(imgdir: Path) -> None:
    """A ROMFS image holds the directories and files of the host tree.

    POSIX readdir(): "The type DIR, which is defined in the <dirent.h>
    header, represents a directory stream, which is an ordered sequence
    of all the directory entries in a particular directory."  read():
    the files hold the bytes the host wrote (sizes 0 to 70001, around
    the 32-byte and 512-byte boundaries of the format).  The image is
    unmounted and the loop device released afterwards.
    """
    _romfs(imgdir)
    _check_tree(MNT, ROMFS_FILES, ROMFS_DIRS)
    _detach()


def test_romfs_image_symlink(imgdir: Path) -> None:
    """lstat() of a ROMFS symbolic link describes the link.

    POSIX lstat(): "The lstat() function shall be equivalent to stat(),
    except when path refers to a symbolic link. In that case lstat()
    shall return information about the link, while stat() shall return
    information about the file the link references."  "The value of the
    st_size member shall be set to the length of the pathname contained
    in the symbolic link not including any terminating null byte."
    """
    _romfs(imgdir, links=True)
    ents = _entries(MNT, len([f for f in ROMFS_FILES if "/" not in f]) + 3)
    assert ents["lnk"]["type"] == "10", ents["lnk"]
    assert int(ents["lnk"]["mode"], 8) & 0o170000 == 0o120000, ents["lnk"]
    assert ents["lnk"]["size"] == str(len("big.bin")), ents["lnk"]
    ents = _entries(f"{MNT}/d1", 3)
    assert ents["up"]["type"] == "10", ents["up"]
    assert ents["up"]["size"] == str(len("../one")), ents["up"]
    _detach()


@pytest.mark.xfail(strict=True, reason=ROMFS_READLINK_BUG)
def test_romfs_image_readlink(imgdir: Path) -> None:
    """readlink() returns the target of a ROMFS symbolic link.

    POSIX readlink(): "The readlink() function shall place the contents
    of the symbolic link referred to by path in the buffer buf which has
    size bufsize."  "Upon successful completion, these functions shall
    return the count of bytes placed in the buffer."
    """
    _romfs(imgdir, links=True)
    try:
        out = run(f"fstl err readlink {MNT}/lnk OK")
        assert "fstl: PASS" in out, out
        assert "len=7 target=big.bin" in out, out
        out = run(f"fstl err readlink {MNT}/d1/up OK")
        assert "fstl: PASS" in out, out
        assert "len=6 target=../one" in out, out
    finally:
        _detach()


@pytest.mark.xfail(strict=True, reason=ROMFS_FOLLOW_BUG)
def test_romfs_image_symlink_open(imgdir: Path) -> None:
    """open() of a ROMFS symbolic link opens the file it names.

    POSIX lstat(): "In that case lstat() shall return information about
    the link, while stat() shall return information about the file the
    link references."  The link in the root names a file beside it, the
    link in ``d1`` a file in the parent directory.
    """
    _romfs(imgdir, links=True)
    try:
        size, seed = ROMFS_FILES["big.bin"]
        assert fstl_pass(f"stat {MNT}/lnk")["size"] == str(size)
        fstl_pass(f"verify {MNT}/lnk {size} -s {seed}")
        fstl_pass(f"verify {MNT}/d1/up 1 -s 2")
    finally:
        _detach()


READ_ONLY_CASES = [
    ("open-wronly", "oflag wronly big.bin", ROMFS_EROFS_BUG),
    ("open-rdwr", "oflag rdwr big.bin", ROMFS_EROFS_BUG),
    ("open-trunc", "oflag wrtrunc big.bin", ROMFS_EROFS_BUG),
    ("open-append", "oflag wrappend big.bin", ROMFS_EROFS_BUG),
    ("open-creat-missing", "oflag rdcreat nope", ROMFS_CREAT_BUG),
    ("open-wrcreat-missing", "oflag wrcreat nope", ROMFS_EROFS_BUG),
    ("truncate", "oflag truncate big.bin", ROMFS_EROFS_BUG),
    ("unlink", "err unlink big.bin", VFS_EROFS_BUG),
    ("mkdir", "err mkdir newdir", VFS_EROFS_BUG),
    ("rmdir", "err rmdir hollow", VFS_EROFS_BUG),
    ("rename", "err rename one two", VFS_EROFS_BUG),
]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            call,
            id=case,
            marks=[pytest.mark.xfail(strict=True, reason=bug)] if bug else [],
        )
        for case, call, bug in READ_ONLY_CASES
    ],
)
def test_romfs_image_read_only(imgdir: Path, call: str) -> None:
    """Calls that would change a ROMFS volume fail with EROFS.

    POSIX open(): "[EROFS] The named file resides on a read-only file
    system and either O_WRONLY, O_RDWR, O_CREAT (if the file does not
    exist), or O_TRUNC is set in the oflag argument."  truncate():
    "[EROFS] The named file resides on a read-only file system."
    unlink(): "[EROFS] The directory entry to be unlinked is part of a
    read-only file system."  mkdir(): "[EROFS] The parent directory
    resides on a read-only file system."  rmdir(): "[EROFS] The
    directory entry to be removed resides on a read-only file system."
    rename(): "[EROFS] The requested operation requires writing in a
    directory on a read-only file system."  The tree is unchanged.
    """
    _romfs(imgdir)
    check, op, *paths = call.split()
    args = " ".join(f"{MNT}/{path}" for path in paths)
    try:
        fstl_pass(f"{check} {op} {args} EROFS")
    finally:
        _check_tree(MNT, ROMFS_FILES, ROMFS_DIRS)
        _detach()


def test_romfs_image_open_existing(imgdir: Path) -> None:
    """O_RDONLY, also with O_CREAT, opens an existing ROMFS file.

    POSIX open(): "[EROFS] The named file resides on a read-only file
    system and either O_WRONLY, O_RDWR, O_CREAT (if the file does not
    exist), or O_TRUNC is set in the oflag argument.": not for O_CREAT
    of a file that exists.
    """
    _romfs(imgdir)
    fstl_pass(f"oflag rdonly {MNT}/big.bin OK")
    fstl_pass(f"oflag rdcreat {MNT}/big.bin OK")
    _detach()


# FAT


def _mkfat(imgdir: Path, bits: int) -> Path:
    """Make an empty FAT image of one FAT type on the host.

    :param imgdir: host directory of the images
    :param bits: 12, 16 or 32
    :return: host path of ``fat.img``
    """
    for opt in ("CONFIG_FS_FAT", "CONFIG_FAT_LFN", "CONFIG_FAT_LCNAMES"):
        if not kv(opt):
            pytest.skip(f"no {opt}")
    size, cluster = FAT_GEOMETRY[bits]
    image = imgdir / "fat.img"
    with open(image, "wb") as file:
        file.truncate(size)
    _host("mkfs.vfat", "-F", str(bits), "-s", str(cluster), str(image))
    assert f"{bits} bit entries" in _fsck(image), _fsck(image)
    return image


def _fsck(image: Path) -> str:
    """Check a FAT image on the host without changing it.

    :param image: host path of the image
    :return: ``fsck.vfat -n -v`` output; the check must find no fault
    """
    return _host("fsck.vfat", "-n", "-v", str(image))


def _host_tree(image: Path) -> Dict[str, int]:
    """Return the files and directories of a FAT image (``mdir``).

    :param image: host path of the image
    :return: size by path for files, -1 for directories
    """
    tree: Dict[str, int] = {}
    out = _host("mdir", "-i", str(image), "-/", "-b", "::")
    for line in out.splitlines():
        path = line.strip()
        if not path.startswith("::/"):
            continue
        rel = path[3:].rstrip("/")
        if path.endswith("/"):
            tree[rel] = -1
        else:
            data = _host_read(image, rel)
            tree[rel] = len(data)
    return tree


def _host_read(image: Path, rel: str) -> bytes:
    """Read a file of a FAT image on the host (``mcopy``).

    :param image: host path of the image
    :param rel: path in the image
    :return: file contents
    """
    out = image.parent / "mcopy.out"
    _host("mcopy", "-n", "-i", str(image), f"::/{rel}", str(out))
    data = out.read_bytes()
    out.unlink()
    return data


@pytest.mark.parametrize("bits", [12, 16, 32])
def test_fat_image_read(imgdir: Path, bits: int) -> None:
    """The node reads a FAT12/16/32 volume made and filled by the host.

    POSIX readdir(): "The type DIR, which is defined in the <dirent.h>
    header, represents a directory stream, which is an ordered sequence
    of all the directory entries in a particular directory."  read():
    the files hold the bytes the host wrote.  Names: 8.3, long (VFAT)
    and mixed case, directories two levels deep.
    """
    image = _mkfat(imgdir, bits)
    tree = imgdir / "tree"
    _populate(tree, FAT_FILES)
    for rel in FAT_DIRS:
        (tree / rel).mkdir(parents=True, exist_ok=True)
        _host("mmd", "-i", str(image), f"::/{rel}")
    for rel in FAT_FILES:
        _host("mcopy", "-i", str(image), str(tree / rel), f"::/{rel}")
    shutil.rmtree(tree)
    _attach("fat.img", "vfat")
    _check_tree(MNT, FAT_FILES, FAT_DIRS)
    _detach()
    _fsck(image)


@pytest.mark.parametrize("bits", [12, 16, 32])
def test_fat_image_write(imgdir: Path, bits: int) -> None:
    """The host reads what the node wrote to a FAT12/16/32 volume.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."  After umount the host finds the volume consistent
    (``fsck.vfat -n``) and reads the same names and bytes (``mtools``):
    files with 8.3 and long names, in the root and in directories, one
    appended to, one renamed, one unlinked.
    """
    image = _mkfat(imgdir, bits)
    _attach("fat.img", "vfat")
    fstl_pass(f"write {MNT}/ZERO 0")
    fstl_pass(f"write {MNT}/NODE.BIN 70000 -s 1")
    fstl_pass(f"err mkdir {MNT}/DIR OK")
    fstl_pass(f"err mkdir {MNT}/DIR/long_dir_from_node OK")
    fstl_pass(f"write {MNT}/DIR/Long_Name.from.node.bin 5000 -s 2")
    fstl_pass(f"write {MNT}/DIR/long_dir_from_node/APP.BIN 3000 -s 3")
    fstl_pass(f"write {MNT}/DIR/long_dir_from_node/APP.BIN 4000 -s 3 -a")
    fstl_pass(f"write {MNT}/OLD.BIN 600 -s 4")
    fstl_pass(f"err rename {MNT}/OLD.BIN {MNT}/DIR/renamed_by_node.bin OK")
    fstl_pass(f"write {MNT}/GONE.BIN 9000 -s 5")
    fstl_pass(f"err unlink {MNT}/GONE.BIN OK")
    _detach()
    _fsck(image)
    want = {
        "NODE.BIN": (70000, 1),
        "DIR/Long_Name.from.node.bin": (5000, 2),
        "DIR/long_dir_from_node/APP.BIN": (7000, 3),
        "DIR/renamed_by_node.bin": (600, 4),
        "ZERO": (0, 0),
    }
    tree = _host_tree(image)
    dirs = {"DIR": -1, "DIR/long_dir_from_node": -1}
    assert tree == {**dirs, **{rel: size for rel, (size, _) in want.items()}}
    for rel, (size, seed) in want.items():
        assert _host_read(image, rel) == pattern(0, size, seed), rel


@pytest.mark.xfail(strict=True, reason=FAT_UMOUNT_BUG)
@pytest.mark.parametrize("bits", [12, 16, 32])
def test_fat_image_create_umount(imgdir: Path, bits: int) -> None:
    """An empty file created just before umount is on the FAT volume.

    POSIX open(), [EROFS]: "O_CREAT (if the file does not exist)" is a
    change of the file system; POSIX has no umount: the reference is the
    host, which must find the name the node created (``mtools``) on a
    consistent volume (``fsck.vfat -n``).
    """
    image = _mkfat(imgdir, bits)
    _attach("fat.img", "vfat")
    fstl_pass(f"oflag wrcreat {MNT}/LAST.BIN OK")
    assert set(_entries(MNT, 1)) == {"LAST.BIN"}
    _detach()
    _fsck(image)
    assert _host_tree(image) == {"LAST.BIN": 0}
