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

"""CROMFS images made by the host program gencromfs.

``tools/gencromfs.c`` of the NuttX tree is built with the host compiler;
its C output is turned into the binary image that ``fstl cromload``
makes the CROMFS image of the build.  Expectations are quoted from
Documentation/os/filesystem/cromfs.rst, fs/cromfs/cromfs.h and
POSIX.1-2024.
"""

import re
import struct
import zlib
from pathlib import Path
from typing import Dict

import pytest
from _fs_common import fstl_pass, run
from _fs_misc import (
    VFS_EROFS_BUG,
    WORK,
    Tree,
    bug,
    check_tree,
    entries,
    fstl_or_bug,
    host,
    mounts,
    nsh,
    populate,
)

MNT = "/mnt/crom"
CROMFS_MAGIC = 0x4D4F5243
OPEN_BUG = (
    "fs/cromfs/fs_cromfs.c:769: cromfs_open() fails an open with write "
    "access with EACCES, also the one truncate() makes; POSIX: [EROFS] on "
    "a read-only file system"
)
SEEK_BUG = (
    "fs/cromfs/fs_cromfs.c g_cromfs_operations has no seek operation and "
    "fs/vfs/fs_lseek.c:110 fails SEEK_END with ENOSYS then"
)
UMOUNT_BUG = (
    "fs/cromfs/fs_cromfs.c:1460: cromfs_unbind() returns OK with open "
    "files; nx_umount2() (fs/mount/fs_umount2.c) then clears i_mops, so "
    "the open file fails with EBADF and its buffers are never freed"
)
SOURCE = Path("external/nuttx/tools/gencromfs.c")

# Sizes around the 512-byte block of the format

FILES: Tree = {
    "empty": (0, 1),
    "one": (1, 2),
    "s511": (511, 3),
    "s512": (512, 4),
    "s513": (513, 5),
    "s1024": (1024, 6),
    "big.bin": (70001, 7),
    "d1/f1": (1000, 8),
    "d1/d2/f2": (2000, 9),
}
DIRS = ("hollow", "d1/hollow")


def _load(share: Path, extra: Dict[str, bytes]) -> bytes:
    """Make an image of the test tree and mount it.

    :param share: host work directory
    :param extra: content of further files of the root directory
    :return: image
    """
    tree = share / "tree"
    populate(tree, FILES, DIRS)
    for name, data in extra.items():
        (tree / name).write_bytes(data)
    (tree / "one").chmod(0o444)
    (tree / "s511").chmod(0o755)
    tool = share / "gencromfs"
    host("cc", "-o", str(tool), str(SOURCE.resolve()))
    host(str(tool), str(tree), str(share / "crom.c"))
    text = (share / "crom.c").read_text().split("g_cromfs_image[] =")[1]
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    image = bytes(int(b, 16) for b in re.findall(r"0x([0-9a-f]{2})", text))
    (share / "crom.img").write_bytes(image)
    got = fstl_pass(f"cromload {WORK}/crom.img")
    assert got["size"] == str(len(image)), got
    nsh(f"mount -t cromfs {MNT}")
    assert mounts().get(MNT) == "cromfs"
    return image


def test_cromfs_tree(share: Path) -> None:
    """The mounted image holds the directories and files of the host.

    cromfs.rst: "It uses LZF decompression on data only"; the files hold
    the bytes the host wrote, whatever their size.

    :param share: host work directory
    """
    _load(share, {})
    check_tree(MNT, FILES, DIRS)
    nsh(f"umount {MNT}")
    assert MNT not in mounts()


def test_cromfs_compressed(share: Path) -> None:
    """Compressible data is smaller in the image and reads back equal.

    :param share: host work directory
    """
    line = b"The quick brown fox jumps over the lazy dog. "
    extra = {
        "zeros": bytes(100000),
        "text": line * 1500,
        "mixed": b"".join(line * (i % 9) + bytes([i]) * i for i in range(256)),
    }
    image = _load(share, extra)
    assert len(image) < sum(len(data) for data in extra.values())
    for name, data in extra.items():
        for bufsize in (100, 512, 4096):
            got = fstl_pass(f"crc {MNT}/{name} -b {bufsize}")
            assert int(got["size"]) == len(data), (name, got)
            assert int(got["crc"], 16) == zlib.crc32(data), (name, got)


def test_cromfs_attributes(share: Path) -> None:
    """stat() and statfs() report what the image holds.

    cromfs.h: st_blksize: "Return cv_bsize from the volume header."
    st_blocks: "Return (cn_size + (cv_bsize - 1)) / cv_bsize".  f_type:
    "Return cv_magic (CROMFS_MAGIC)", f_blocks: "Return cv_nblocks",
    f_files: "Return cv_nnodes", f_bfree, f_bavail, f_ffree: "Return 0".

    :param share: host work directory
    """
    image = _load(share, {})
    magic, nodes, blocks, _, _, bsize = struct.unpack_from("<IHHIII", image)
    assert magic == CROMFS_MAGIC
    got = fstl_pass(f"statfs {MNT}")
    want = {"bsize": bsize, "blocks": blocks, "files": nodes}
    want.update({"bfree": 0, "bavail": 0, "ffree": 0})
    assert int(got["type"], 16) == magic, got
    assert {key: int(got[key]) for key in want} == want
    for name in ("empty", "one", "s512", "s513", "big.bin"):
        size = FILES[name][0]
        got = fstl_pass(f"stat {MNT}/{name}")
        assert int(got["size"]) == size, (name, got)
        assert int(got["blksize"]) == bsize, (name, got)
        assert int(got["blocks"]) == (size + bsize - 1) // bsize, (name, got)
    ents = entries(MNT)
    assert int(ents["one"]["mode"], 8) == 0o100444, ents["one"]
    assert int(ents["s511"]["mode"], 8) & 0o170500 == 0o100500, ents["s511"]


def test_cromfs_dot_paths(share: Path) -> None:
    """Paths through "." and ".." work.

    cromfs.rst: "The "." and ".." hard links also work".

    :param share: host work directory
    """
    _load(share, {})
    fstl_pass(f"verify {MNT}/hollow/../d1/f1 1000 -s 8")
    fstl_pass(f"verify {MNT}/d1/./d2/../f1 1000 -s 8")
    fstl_pass(f"verify {MNT}/d1/hollow/../../one 1 -s 2")


def test_cromfs_path_errors(share: Path) -> None:
    """Paths that name nothing or go through a file fail.

    POSIX open(): "[ENOENT] O_CREAT is not set and a component of path
    does not name an existing file"; opendir(): "[ENOTDIR] A component
    of dirname names an existing file that is neither a directory nor a
    symbolic link to a directory."

    :param share: host work directory
    """
    _load(share, {})
    for name in ("on", "onee", "d1/none", "none/f1"):
        fstl_pass(f"err open {MNT}/{name} ENOENT")
        fstl_pass(f"err stat {MNT}/{name} ENOENT")
    fstl_pass(f"err opendir {MNT}/one ENOTDIR")


def test_cromfs_path_through_file(share: Path) -> None:
    """A path that uses a file as a directory fails with ENOTDIR.

    POSIX stat(): "[ENOTDIR] A component of the path prefix names an
    existing file that is neither a directory nor a symbolic link to a
    directory".

    :param share: host work directory
    """
    _load(share, {})
    fstl_pass(f"err stat {MNT}/one/x ENOTDIR")


def test_cromfs_trailing_slash(share: Path) -> None:
    """A directory path may end with a slash.

    POSIX, Pathname Resolution: a pathname with trailing slashes is
    resolved if "the last pathname component before the trailing <slash>
    characters resolves" "to an existing directory".

    :param share: host work directory
    """
    _load(share, {})
    assert set(entries(f"{MNT}/d1/")) == {"f1", "d2", "hollow"}
    fstl_pass(f"err stat {MNT}/d1/d2/ OK")


@pytest.mark.parametrize(
    "case",
    [
        "set",
        "cur",
        pytest.param("end", marks=bug(SEEK_BUG)),
        "beyond",
        "neg",
        "pread",
        "dup",
    ],
)
def test_cromfs_offset(share: Path, case: str) -> None:
    """File offsets work in a compressed file.

    POSIX lseek(): "If whence is SEEK_SET, the file offset shall be set
    to offset bytes.  If whence is SEEK_CUR, the file offset shall be
    set to its current location plus offset.  If whence is SEEK_END, the
    file offset shall be set to the size of the file plus offset."
    "[EINVAL]" "the resulting file offset would be negative for a
    regular file".  dup(): both descriptors "refer to the same open file
    description".

    :param share: host work directory
    :param case: ``fstl rdpos`` case
    """
    _load(share, {})
    fstl_or_bug(f"rdpos {case} {MNT}/big.bin 70001 -s 7", "errno=ENOSYS")


@pytest.mark.parametrize(
    "case,got",
    [
        pytest.param(case, got, marks=bug(reason), id=case.split()[1])
        for case, got, reason in (
            ("err wronly {m}/one", "EACCES", OPEN_BUG),
            ("oflag rdwr {m}/one", "EACCES", OPEN_BUG),
            ("oflag wrtrunc {m}/one", "EACCES", OPEN_BUG),
            ("oflag truncate {m}/one", "EACCES", OPEN_BUG),
            ("err creat {m}/new", "EACCES", OPEN_BUG),
            ("err unlink {m}/one", "ENOSYS", VFS_EROFS_BUG),
            ("err mkdir {m}/new", "ENOSYS", VFS_EROFS_BUG),
            ("err rmdir {m}/hollow", "ENOSYS", VFS_EROFS_BUG),
            ("err rename {m}/one {m}/two", "EPERM", VFS_EROFS_BUG),
        )
    ],
)
def test_cromfs_read_only(share: Path, case: str, got: str) -> None:
    """Changing a CROMFS fails with EROFS.

    cromfs.rst: a "read-only" "file system".  POSIX open(): "[EROFS] The
    named file resides on a read-only file system and either O_WRONLY,
    O_RDWR, O_CREAT (if the file does not exist), or O_TRUNC is set in
    the oflag argument."  unlink(), mkdir(), rmdir(), rename() and
    truncate() have [EROFS] for a read-only file system, too.

    :param share: host work directory
    :param case: ``fstl`` check without the errno
    :param got: errno of the known bug
    """
    _load(share, {})
    fstl_or_bug(f"{case.format(m=MNT)} EROFS", f"errno={got} ")
    fstl_pass(f"verify {MNT}/one 1 -s 2")


def test_cromfs_concurrent(share: Path) -> None:
    """Threads read one file at different offsets at the same time.

    :param share: host work directory
    """
    _load(share, {})
    fstl_pass(f"rdconc {MNT}/big.bin 70001 -n 8 -s 7", 120)


@bug(UMOUNT_BUG)
def test_cromfs_umount_busy(share: Path) -> None:
    """umount() with an open file fails, the file reads on.

    fs/mount/fs_umount2.c: "EBUSY The target could not be unmounted
    because it is busy."  NSH documentation, umount: "``-f``  Force
    unmounting of the filesystem even if it is busy."

    :param share: host work directory
    """
    _load(share, {})
    fstl_or_bug(f"busy {MNT} {MNT}/big.bin 70001 -s 7", "umount errno=OK")
    assert MNT not in run("mount")
