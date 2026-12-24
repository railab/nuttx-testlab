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

"""unionfs over FAT, ROMFS and tmpfs.

The FAT and ROMFS images are made on the host.  Expectations are quoted from
the NuttX documentation (Documentation/os/filesystem/unionfs.rst) and
POSIX.1-2024.
"""

import re
from pathlib import Path

import pytest
from _fs_common import fstl, fstl_pass, pattern, run
from _fs_misc import (
    Tree,
    bug,
    check_tree,
    entries,
    errno_of,
    fat,
    fstl_or_bug,
    host,
    known,
    mounts,
    nsh,
    populate,
    romfs,
    serve,
    tmpfs,
)

MNT = "/mnt/u"

LSTAT_BUG = (
    "fs/unionfs/fs_unionfs.c:794: unionfs_trylstat() fails with ENOSYS if "
    "the contained file system has no lstat operation (FAT, ROMFS, "
    "CROMFS, littlefs, ...) instead of using its stat operation as "
    "fs/vfs/fs_stat.c does, and unionfs_lstat() does not know prefix "
    "directories, which unionfs_stat() handles"
)
RENAME_LSTAT_BUG = (
    "fs/vfs/fs_rename.c mountptrename() asks unionfs_lstat() for the old "
    "name; fs/unionfs/fs_unionfs.c:794 unionfs_trylstat() fails with "
    "ENOSYS for a contained file system without the lstat operation, so "
    "no file of it can be renamed"
)
TMPFS_BUG = (
    "fs/unionfs/fs_unionfs.c: unionfs_read() and unionfs_write() return "
    "EPERM if the contained file system has no read and write operation; "
    "tmpfs (fs/tmpfs/fs_tmpfs.c g_tmpfs_operations) has only readv and "
    "writev, which unionfs does not use"
)
PREFIX_LIST_BUG = (
    "fs/unionfs/fs_unionfs.c: unionfs_opendir() clears fu_prefix[1] if "
    "file system 1 has a prefix entry, so with two different prefixes "
    "the root directory lists only the first one"
)
REWIND_BUG = (
    "fs/unionfs/fs_unionfs.c:2110: unionfs_rewinddir() does not clear "
    "fu_eod, which unionfs_readdir() sets after a prefix entry, so the "
    "directory stays at its end"
)
OFFSETPATH_BUG = (
    "fs/unionfs/fs_unionfs.c:324: unionfs_offsetpath() compares only the "
    "first strlen(prefix) characters, not a whole path component: with "
    "prefix p the path pdir is the directory dir of the file system"
)
OPEN_LOWER_BUG = (
    "fs/unionfs/fs_unionfs.c:1061: unionfs_open() passes O_CREAT to file "
    "system 1 without looking for the file in file system 2, so an empty "
    "file is created that hides the existing one"
)
LOWER_DIR_BUG = (
    "fs/unionfs/fs_unionfs.c:1061: unionfs_open() creates a file only if "
    "its directory exists in the writable file system; in a directory of "
    "the read-only one every open for writing fails"
)
READONLY_UPPER_BUG = (
    "fs/unionfs/fs_unionfs.c:1061: unionfs_open() tries file system 2 "
    "after any error of file system 1, also EACCES of an existing file: "
    "the data goes to a new file that the old one hides"
)
TYPE_BUG = (
    "fs/unionfs/fs_unionfs.c:1061: unionfs_open() tries file system 2 "
    "after any error of file system 1, also EISDIR, so a file that is "
    "hidden by a directory opens"
)
RENAME_DIR_BUG = (
    "fs/unionfs/fs_unionfs.c:2573: unionfs_rename() looks for regular "
    "files only (unionfs_trystatfile()), so renaming a directory fails "
    "with ENOENT"
)
RENAME_OVER_BUG = (
    "fs/unionfs/fs_unionfs.c:2573: unionfs_rename() renames a file of "
    "file system 2 there and leaves a file of the new name in file "
    "system 1, which hides it; if the rename fails with EEXIST there, "
    "fs/vfs/fs_rename.c mountptrename() unlinks the new name, which "
    "removes the file of file system 1, and the rename fails again"
)
ROMFS_SEEK_BUG = (
    "fs/romfs/fs_romfs.c:626: romfs_seek() limits the file offset to the "
    "file size"
)
UMOUNT_BUG = (
    "fs/unionfs/fs_unionfs.c:2220: unionfs_unbind() returns OK with open "
    "files; nx_umount2() (fs/mount/fs_umount2.c) then clears i_mops, so "
    "the open file fails with EBADF, its close never gets to unionfs and "
    "the block devices of the contained file systems stay busy for ever"
)
GETMOUNT_BUG = (
    "fs/unionfs/fs_unionfs.c:2973: unionfs_getmount() does not check "
    "desc.relpath, so a directory in a mounted volume is taken for its "
    "mount point"
)
USERFS_OPENDIR_BUG = (
    "fs/userfs/fs_userfs.c:1487: userfs_opendir() allocates and returns "
    "the directory also if the daemon answers with an error (never freed); "
    "unionfs_opendir() (fs_unionfs.c:1625) then takes a file system "
    "without the directory for opened and reads or rewinds it"
)
NO_OPTIONS_BUG = (
    "fs/unionfs/fs_unionfs.c:2168: unionfs_bind() calls strlen(data) "
    "with the NULL data of a mount without options"
)

# Two trees with common files and directories, different content

TOP: Tree = {
    "both.bin": (3000, 1),
    "top.bin": (5000, 2),
    "dir/both": (700, 3),
    "dir/top": (10, 4),
    "tdir/x": (1, 5),
}
LOW: Tree = {
    "both.bin": (9000, 11),
    "low.bin": (70001, 12),
    "dir/both": (100, 13),
    "dir/low": (513, 14),
    "ldir/sub/y": (2000, 15),
}


def _union(fs1: str, fs2: str, prefix1: str = "", prefix2: str = "") -> None:
    """Mount the union of two mount points.

    :param fs1: mount point of file system 1
    :param fs2: mount point of file system 2
    :param prefix1: prefix of file system 1
    :param prefix2: prefix of file system 2
    """
    opts = [f"fspath1={fs1}", f"fspath2={fs2}"]
    opts += [f"prefix1={prefix1}"] if prefix1 else []
    opts += [f"prefix2={prefix2}"] if prefix2 else []
    nsh(f"mount -t unionfs -o {','.join(opts)} {MNT}")
    assert mounts().get(MNT) == "unionfs"


def _two(share: Path, top: Tree, low: Tree) -> None:
    """Mount the union of two FAT volumes.

    :param share: host work directory
    :param top: files of file system 1
    :param low: files of file system 2
    """
    _union(fat(share, "a", top), fat(share, "b", low, minor=1))


def _overlay(share: Path, prefix1: str = "", prefix2: str = "") -> None:
    """Mount the union of ``TOP`` on FAT over ``LOW`` in ROMFS.

    :param share: host work directory
    :param prefix1: prefix of the FAT volume
    :param prefix2: prefix of the ROMFS
    """
    low = romfs(share, "b", LOW, 1)
    _union(fat(share, "a", TOP), low, prefix1, prefix2)


@pytest.mark.parametrize("upper", ["fat", "romfs"])
def test_unionfs_merge(share: Path, upper: str) -> None:
    """A union shows both trees, file system 1 in front.

    unionfs.rst: the two mount points "will disappear and be replaced by
    the single mountpoint ``/mnt/unionfs``.  The previous contents"
    "will appear merged under ``/mnt/unionfs``.  Files at the same
    relative path in file system1 will take presence. If another file of
    the same name and same relative location exists in file system 2, it
    will not be visible because it will be occluded by the file in file
    system1."

    :param share: host work directory
    :param upper: type of file system 1, the other one is file system 2
    """
    if upper == "fat":
        top, low = fat(share, "a", TOP), romfs(share, "b", LOW, 1)
    else:
        top, low = romfs(share, "a", TOP), fat(share, "b", LOW, minor=1)
    _union(top, low)
    assert top not in mounts() and low not in mounts(), mounts()
    check_tree(MNT, {**LOW, **TOP})


@bug(LSTAT_BUG)
def test_unionfs_lstat(share: Path) -> None:
    """lstat() of a file that is no symbolic link equals stat().

    POSIX lstat(): "The lstat() function shall be equivalent to stat(),
    except when path refers to a symbolic link."

    :param share: host work directory
    """
    _overlay(share, "", "q")
    for path, count in ((f"{MNT}/dir", 2), (f"{MNT}/q", 4), (MNT, 5)):
        out = run(f"fstl dirents {path} -n {count}")
        known(bool(re.search("lstat .*(ENOENT|ENOSYS)", out)), out)
        assert "fstl: PASS dirents" in out, out


def test_unionfs_many(share: Path) -> None:
    """Large directories merge without a lost or a repeated entry.

    unionfs.rst: "The previous contents" "will appear merged"; an
    occluded file "will not be visible".

    :param share: host work directory
    """
    low = {f"d/f{i:03d}": (i, i) for i in range(30, 130)}
    top = {f"d/f{i:03d}": (200 + i, i) for i in range(0, 80, 2)}
    _union(fat(share, "top", top), romfs(share, "low", low, 1))
    got = entries(f"{MNT}/d")
    want = {**low, **top}
    assert {f"d/{n}": int(e["size"]) for n, e in got.items()} == {
        name: size for name, (size, _) in want.items()
    }


@pytest.mark.parametrize(
    "prefix1,prefix2",
    [
        ("p", ""),
        ("", "q"),
        pytest.param("p", "q", marks=bug(PREFIX_LIST_BUG)),
        ("p", "p"),
        ("", "dir"),
    ],
    ids=["first", "second", "both", "same", "existing-dir"],
)
def test_unionfs_prefix(share: Path, prefix1: str, prefix2: str) -> None:
    """The tree of a file system with a prefix appears below the prefix.

    unionfs.rst: with a file system 2 "with prefix ==" its name, the
    content of file system 1 "would appear at ``/mnt/www`` and the
    content of the BINFS file system would appear at" the prefix below
    ``/mnt/www``.

    :param share: host work directory
    :param prefix1: prefix of file system 1
    :param prefix2: prefix of file system 2
    """
    want = {}
    for prefix, files in ((prefix2, LOW), (prefix1, TOP)):
        for rel, info in files.items():
            want[f"{prefix}/{rel}".lstrip("/")] = info
    _overlay(share, prefix1, prefix2)
    known(prefix2 == "q" and set(entries(MNT, False)) == {"p"}, "only p")
    check_tree(MNT, want, rewind=False)


@bug(REWIND_BUG)
@pytest.mark.parametrize(
    "prefix1,prefix2,count",
    [("p", "", 5), ("", "q", 5), ("p", "q", 2)],
    ids=["first", "second", "both"],
)
def test_unionfs_prefix_rewinddir(
    share: Path, prefix1: str, prefix2: str, count: int
) -> None:
    """rewinddir() of a directory with a prefix entry starts again.

    POSIX rewinddir(): "The rewinddir() function shall reset the
    position of the directory stream to which dirp refers to the
    beginning of the directory."

    :param share: host work directory
    :param prefix1: prefix of file system 1
    :param prefix2: prefix of file system 2
    :param count: entries of the root directory
    """
    _overlay(share, prefix1, prefix2)
    out = run(f"fstl dirents {MNT} -L")
    known("FAIL dirents rewind" in out, out)
    assert len(entries(MNT)) == count


@pytest.mark.parametrize(
    "name", ["px", pytest.param("pdir", marks=bug(OFFSETPATH_BUG))]
)
def test_unionfs_prefix_lookalike(share: Path, name: str) -> None:
    """A name that only starts with the prefix does not exist.

    POSIX stat(): "[ENOENT] A component of path does not name an
    existing file or path is an empty string."

    :param share: host work directory
    :param name: root entry that starts with the prefix ``p``
    """
    _overlay(share, "p", "q")
    fstl_or_bug(f"err stat {MNT}/{name}/top ENOENT", "errno=OK")
    fstl_pass(f"err open {MNT}/{name}/top ENOENT")
    fstl_pass(f"err stat {MNT}/{name} ENOENT")


def test_unionfs_write_upper(share: Path) -> None:
    """A FAT volume over ROMFS takes new, changed and removed files.

    unionfs.rst: "Another use case might be to overlay a read-only file
    system like ROMFS with a writable file system (like a RAM disk).
    This should then give to a readable/write-able file system with some
    fixed content."

    :param share: host work directory
    """
    _overlay(share)
    fstl_pass(f"write {MNT}/new 40000 -s 21")
    fstl_pass(f"write {MNT}/dir/new 77 -s 22")
    fstl_pass(f"write {MNT}/top.bin 8192 -s 23")
    nsh(f"mkdir {MNT}/ndir")
    fstl_pass(f"write {MNT}/ndir/f 500 -s 24")
    nsh(f"rm {MNT}/tdir/x")
    nsh(f"rmdir {MNT}/tdir")
    want = {**LOW, **TOP}
    del want["tdir/x"]
    want.update(
        {
            "new": (40000, 21),
            "dir/new": (77, 22),
            "top.bin": (8192, 23),
            "ndir/f": (500, 24),
        }
    )
    check_tree(MNT, want)


@bug(TMPFS_BUG)
def test_unionfs_tmpfs(share: Path) -> None:
    """A tmpfs over ROMFS can be read and written.

    unionfs.rst: "Another use case might be to overlay a read-only file
    system like ROMFS with a writable file system (like a RAM disk).
    This should then give to a readable/write-able file system with some
    fixed content."

    :param share: host work directory
    """
    _union(tmpfs("top", TOP), romfs(share, "low", LOW))
    fstl_pass(f"verify {MNT}/low.bin 70001 -s 12")
    fstl_or_bug(f"verify {MNT}/top.bin 5000 -s 2", "read ret=-1 errno=EPERM")
    fstl_pass(f"write {MNT}/new 40000 -s 21")
    fstl_pass(f"verify {MNT}/new 40000 -s 21")


@bug(LOWER_DIR_BUG)
def test_unionfs_write_lower_dir(share: Path) -> None:
    """A file can be created in a directory of the read-only system.

    unionfs.rst: a writable file system over ROMFS "should then give to
    a readable/write-able file system with some fixed content."  POSIX
    open(), O_CREAT: "if O_DIRECTORY is not set the file shall be
    created as a regular file".

    :param share: host work directory
    """
    _overlay(share)
    fstl_or_bug(f"write {MNT}/ldir/new 100 -s 5", "open ret=-1 errno=EACCES")
    fstl_pass(f"verify {MNT}/ldir/new 100 -s 5")


def test_unionfs_fat_image(share: Path) -> None:
    """Writes to a FAT upper system are in its image, read by the host.

    unionfs.rst: writable over read-only file system; the ROMFS image
    stays as it was.

    :param share: host work directory
    """
    image = share / "fat.img"
    low = romfs(share, "low", LOW, 1)
    before = (share / "low.img").read_bytes()
    _union(fat(share, "fat", {}), low)
    fstl_pass(f"write {MNT}/up.bin 30000 -s 3", 120)
    fstl_pass(f"write {MNT}/both.bin 1234 -s 4")
    nsh(f"mkdir {MNT}/sub")
    fstl_pass(f"write {MNT}/sub/in.bin 600 -s 5")
    want = {"up.bin": (30000, 3), "both.bin": (1234, 4)}
    check_tree(MNT, {**LOW, **want, "sub/in.bin": (600, 5)})
    nsh(f"umount {MNT}")
    nsh("losetup -d /dev/loop0")
    host("fsck.vfat", "-n", str(image))
    for rel, (size, seed) in {**want, "sub/in.bin": (600, 5)}.items():
        out = share / "out"
        host("mcopy", "-n", "-i", str(image), f"::{rel}", str(out))
        assert out.read_bytes() == pattern(0, size, seed), rel
        out.unlink()
    assert (share / "low.img").read_bytes() == before


@bug(OPEN_LOWER_BUG)
def test_unionfs_creat_lower_file(share: Path) -> None:
    """O_CREAT leaves an existing file of file system 2 as it is.

    POSIX open(), O_CREAT: "If the file exists, this flag has no effect
    except as noted under O_EXCL below."

    :param share: host work directory
    """
    _two(share, TOP, LOW)
    fstl_pass(f"err creat {MNT}/low.bin OK")
    fstl_or_bug(f"verify {MNT}/low.bin 70001 -s 12", "st_size=0 ")


@bug(OPEN_LOWER_BUG)
def test_unionfs_excl_lower_file(share: Path) -> None:
    """O_CREAT | O_EXCL fails for a file of file system 2.

    POSIX open(), O_EXCL: "If O_CREAT and O_EXCL are set, open() shall
    fail if the file exists."

    :param share: host work directory
    """
    _two(share, TOP, LOW)
    fstl_pass(f"err excl {MNT}/both.bin EEXIST")
    fstl_or_bug(f"err excl {MNT}/low.bin EEXIST", "errno=OK")


def test_unionfs_readonly_upper(share: Path) -> None:
    """New files go to file system 2 if file system 1 is read-only.

    unionfs.rst: the union of a read-only and a writable file system is
    readable and writable.

    :param share: host work directory
    """
    _union(romfs(share, "top", TOP), fat(share, "low", LOW, minor=1))
    fstl_pass(f"write {MNT}/new 5000 -s 31")
    nsh(f"mkdir {MNT}/ndir")
    fstl_pass(f"write {MNT}/ndir/f 600 -s 32")
    fstl_pass(f"write {MNT}/low.bin 300 -s 33")
    want = {"new": (5000, 31), "ndir/f": (600, 32), "low.bin": (300, 33)}
    check_tree(MNT, {**LOW, **TOP, **want})


@bug(READONLY_UPPER_BUG)
def test_unionfs_readonly_upper_file(share: Path) -> None:
    """Data written to a file of a read-only file system 1 is not lost.

    POSIX open(): "[EROFS] The named file resides on a read-only file
    system and either O_WRONLY, O_RDWR, O_CREAT (if the file does not
    exist), or O_TRUNC is set in the oflag argument."  If open() and
    write() succeed, POSIX write(): "Any successful read() from each
    byte position in the file that was modified by that write shall
    return the data specified by the write() for that position".

    :param share: host work directory
    """
    _union(romfs(share, "top", TOP), fat(share, "low", LOW, minor=1))
    verdict = fstl(f"write {MNT}/top.bin 600 -s 34")
    if verdict.startswith("fstl: PASS"):
        fstl_or_bug(f"verify {MNT}/top.bin 600 -s 34", "st_size=5000 ")
    else:
        assert "open errno=EROFS" in verdict, verdict
        fstl_pass(f"verify {MNT}/top.bin 5000 -s 2")


@pytest.mark.parametrize(
    "front", ["file", pytest.param("dir", marks=bug(TYPE_BUG))]
)
def test_unionfs_type_conflict(share: Path, front: str) -> None:
    """A name is a file or a directory, whatever file system 2 has.

    unionfs.rst: "Files at the same relative path in file system1 will
    take presence."  POSIX opendir(): "[ENOTDIR] A component of dirname
    names an existing file that is neither a directory nor a symbolic
    link to a directory."  open(): "[EISDIR] The named file is a
    directory and oflag includes O_WRONLY or O_RDWR".

    :param share: host work directory
    :param front: type of the name in file system 1
    """
    file, tree = {"x": (100, 1)}, {"x/in": (50, 2)}
    _two(share, *((file, tree) if front == "file" else (tree, file)))
    got = entries(MNT)
    assert set(got) == {"x"}
    if front == "file":
        assert got["x"]["type"] == "8" and got["x"]["size"] == "100", got
        fstl_pass(f"verify {MNT}/x 100 -s 1")
        fstl_pass(f"err opendir {MNT}/x ENOTDIR")
    else:
        assert got["x"]["type"] == "4", got
        assert set(entries(f"{MNT}/x")) == {"in"}
        fstl_or_bug(f"err wronly {MNT}/x EISDIR", "errno=OK")


def _served(share: Path, top: Tree, low: Tree) -> None:
    """Mount the union of two host directories served by userfs.

    :param share: host work directory
    :param top: files of file system 1
    :param low: files of file system 2
    """
    populate(share / "a", top)
    populate(share / "b", low)
    _union(serve("a"), serve("b"))


@bug(USERFS_OPENDIR_BUG)
@pytest.mark.parametrize("owner", ["upper", "lower"])
def test_unionfs_userfs_one_dir(share: Path, owner: str) -> None:
    """A directory that one of two userfs volumes has lists its files.

    unionfs.rst: "The previous contents" "will appear merged".  POSIX
    rewinddir(): "The rewinddir() function shall reset the position of
    the directory stream to which dirp refers to the beginning of the
    directory."

    :param share: host work directory
    :param owner: file system that has the directory
    """
    one: Tree = {"d/a": (20, 2), "d/b": (30, 3)}
    other: Tree = {"f": (10, 1)}
    _served(share, *((one, other) if owner == "upper" else (other, one)))
    out = run(f"fstl dirents {MNT}/d -L")
    known("FAIL dirents end " in out and "errno=EBADF" in out, out)
    assert set(entries(f"{MNT}/d")) == {"a", "b"}


@bug(RENAME_LSTAT_BUG)
def test_unionfs_rename_fat(share: Path) -> None:
    """rename() moves a file of a FAT volume to a new name.

    POSIX rename(): "The rename() function shall change the name of a
    file."

    :param share: host work directory
    """
    _overlay(share)
    fstl_or_bug(f"err rename {MNT}/top.bin {MNT}/dir/moved OK", "errno=ENOSYS")
    fstl_pass(f"err stat {MNT}/top.bin ENOENT")
    fstl_pass(f"verify {MNT}/dir/moved 5000 -s 2")


def test_unionfs_rename(share: Path) -> None:
    """rename() moves files of both file systems, seen by the host.

    POSIX rename(): "The rename() function shall change the name of a
    file."

    :param share: host work directory
    """
    top = {name: TOP[name] for name in ("top.bin", "dir/both", "dir/top")}
    low = {name: LOW[name] for name in ("low.bin", "dir/both", "dir/low")}
    _served(share, top, low)
    fstl_pass(f"err rename {MNT}/top.bin {MNT}/dir/top2 OK")
    fstl_pass(f"err rename {MNT}/low.bin {MNT}/dir/low2 OK")
    want = {**low, **top, "dir/top2": (5000, 2), "dir/low2": (70001, 12)}
    del want["top.bin"], want["low.bin"]
    check_tree(MNT, want)
    assert (share / "a/dir/top2").read_bytes() == pattern(0, 5000, 2)
    assert (share / "b/dir/low2").read_bytes() == pattern(0, 70001, 12)


@bug(RENAME_DIR_BUG)
def test_unionfs_rename_dir(share: Path) -> None:
    """rename() moves a directory of file system 1.

    POSIX rename(): "The rename() function shall change the name of a
    file. The old argument points to the pathname of the file to be
    renamed."  A directory is a file.

    :param share: host work directory
    """
    _served(share, {"d/f": (300, 1)}, {"other": (10, 2)})
    fstl_or_bug(f"err rename {MNT}/d {MNT}/e OK", "errno=ENOENT")
    check_tree(MNT, {"e/f": (300, 1), "other": (10, 2)})


@pytest.mark.parametrize(
    "old,new",
    [
        ("top.bin", "low.bin"),
        pytest.param("low.bin", "top.bin", marks=bug(RENAME_OVER_BUG)),
        pytest.param("low.bin", "both.bin", marks=bug(RENAME_OVER_BUG)),
    ],
    ids=["over-lower", "over-upper", "over-both"],
)
def test_unionfs_rename_over(share: Path, old: str, new: str) -> None:
    """After a rename the new name is the old file.

    POSIX rename(): "Otherwise, if the directory entry named by new
    exists, it shall be removed and old renamed to new."

    :param share: host work directory
    :param old: old name
    :param new: new name, an existing file
    """
    _served(share, TOP, LOW)
    size, seed = {**LOW, **TOP}[old]
    fstl_or_bug(f"err rename {MNT}/{old} {MNT}/{new} OK", "errno=EEXIST")
    fstl_pass(f"err stat {MNT}/{old} ENOENT")
    fstl_or_bug(f"verify {MNT}/{new} {size} -s {seed}", "st_size=5000 ")


def test_unionfs_rmdir_lower_files(share: Path) -> None:
    """rmdir() keeps a directory with files of file system 2.

    POSIX rmdir(): "The directory shall be removed only if it is an
    empty directory."

    :param share: host work directory
    """
    _two(share, {"d/top": (1, 1)}, {"d/low": (100, 2)})
    fstl_pass(f"err rmdir {MNT}/d ENOTEMPTY|EEXIST")
    nsh(f"rm {MNT}/d/top")
    fstl_pass(f"err rmdir {MNT}/d ENOTEMPTY|EEXIST")
    check_tree(MNT, {"d/low": (100, 2)})
    nsh(f"rm {MNT}/d/low")
    nsh(f"rmdir {MNT}/d")
    assert not entries(MNT)


@pytest.mark.parametrize("check", ["pio", "trunc", "append", "sync", "iov"])
def test_unionfs_io(share: Path, check: str) -> None:
    """File I/O through the union follows POSIX.

    The checks are those of ``fstl``: pread/pwrite/lseek,
    ftruncate/truncate/O_TRUNC, O_APPEND, fsync, readv/writev.

    :param share: host work directory
    :param check: ``fstl`` check
    """
    _overlay(share)
    fstl_pass(f"{check} {MNT}/dir/io")


def test_unionfs_concurrent(share: Path) -> None:
    """Threads write and read files of a union at the same time.

    :param share: host work directory
    """
    _overlay(share)
    fstl_pass(f"conc {MNT}/dir 4 20000", 120)
    fstl_pass(f"rdconc {MNT}/low.bin 70001 -n 4 -s 12", 120)


@pytest.mark.parametrize(
    "case",
    [
        "set",
        "cur",
        "end",
        pytest.param("beyond", marks=bug(ROMFS_SEEK_BUG)),
        "neg",
        "pread",
        "dup",
    ],
)
def test_unionfs_offset(share: Path, case: str) -> None:
    """File offsets work in a file of the lower ROMFS.

    POSIX lseek(): "If whence is SEEK_SET, the file offset shall be set
    to offset bytes.  If whence is SEEK_CUR, the file offset shall be
    set to its current location plus offset.  If whence is SEEK_END, the
    file offset shall be set to the size of the file plus offset."
    "[EINVAL]" "the resulting file offset would be negative for a
    regular file".  dup(): both descriptors
    "refer to the same open file description".

    :param share: host work directory
    :param case: ``fstl rdpos`` case
    """
    _overlay(share)
    fstl_or_bug(
        f"rdpos {case} {MNT}/low.bin 70001 -s 12", "beyond lseek=70001 "
    )


@bug(UMOUNT_BUG)
def test_unionfs_umount_busy(share: Path) -> None:
    """umount() of a union with an open file fails, the file reads on.

    fs/mount/fs_umount2.c: "EBUSY The target could not be unmounted
    because it is busy."  NSH documentation, umount: "``-f``  Force
    unmounting of the filesystem even if it is busy."

    :param share: host work directory
    """
    _overlay(share)
    fstl_or_bug(f"busy {MNT} {MNT}/low.bin 70001 -s 12", "umount errno=OK")
    assert MNT not in mounts()


def test_unionfs_umount_after_dup(share: Path) -> None:
    """A union whose dup'ed descriptors are closed can be unmounted.

    :param share: host work directory
    """
    _overlay(share)
    fstl_pass(f"rdpos dup {MNT}/low.bin 70001 -s 12")
    fstl_pass(f"verify {MNT}/low.bin 70001 -s 12")
    nsh(f"umount {MNT}")
    assert MNT not in mounts()


@pytest.mark.parametrize(
    "data",
    [
        "fspath1=/mnt/none,fspath2=/mnt/b",
        "fspath1=/mnt/a,fspath2=/mnt/none",
        pytest.param(
            "fspath1=/mnt/a,fspath2=/mnt/a/d", marks=bug(GETMOUNT_BUG)
        ),
        "fspath1=/mnt/a",
        "fspath1=/dev/null,fspath2=/mnt/b",
    ],
    ids=["no-first", "no-second", "directory", "one-path", "device"],
)
def test_unionfs_mount_error(share: Path, data: str) -> None:
    """A mount with a path that is no mount point fails.

    unionfs.rst: fspath1 and fspath2 name mounted file systems.  The
    failed mount leaves both of them mounted and intact.

    :param share: host work directory
    :param data: mount options
    """
    fat(share, "a", {"d/f": (100, 1)})
    fat(share, "b", {"g": (200, 2)}, minor=1)
    verdict = fstl(f"mount unionfs {MNT} {data} OK")
    known(data.endswith("/a/d") and "PASS" in verdict, verdict)
    assert "errno=" in verdict and "errno=OK" not in verdict, verdict
    assert {"/mnt/a", "/mnt/b"} <= set(mounts()) and MNT not in mounts()
    check_tree("/mnt/a", {"d/f": (100, 1)})
    check_tree("/mnt/b", {"g": (200, 2)})


@bug(NO_OPTIONS_BUG)
def test_unionfs_mount_no_options(share: Path) -> None:
    """A mount without options fails, the node goes on.

    unionfs.rst: the two contained file systems are given by options.

    :param share: host work directory
    """
    out = run(f"mount -t unionfs {MNT}", 20)
    if pytest.product.crash or pytest.product.notalive:
        assert pytest.product.reboot(), "reboot failed"
        known(True, f"crash: {out}")
    assert "failed" in out and "nsh> " in out, out
    assert MNT not in mounts()


def test_unionfs_remount(share: Path) -> None:
    """A union is unmounted and mounted again twenty times.

    :param share: host work directory
    """
    _two(share, {"f": (100, 1)}, {"g": (200, 2)})
    for _ in range(20):
        check_tree(MNT, {"f": (100, 1), "g": (200, 2)})
        nsh(f"umount {MNT}")
        nsh("mount -t vfat /dev/loop0 /mnt/a")
        nsh("mount -t vfat /dev/loop1 /mnt/b")
        _union("/mnt/a", "/mnt/b")
    nsh(f"umount {MNT}")
    assert errno_of(f"err stat {MNT}/f") == "ENOENT"
