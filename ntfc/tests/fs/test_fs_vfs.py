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
"""VFS, tmpfs and FAT behaviour on the node, checked by ``fstl``.

Pipes and FIFOs live in the pseudo file system, tmpfs is mounted at
``/mnt/tmp`` and a FAT volume is made on a RAM disk (``mkrd``,
``mkfatfs``) and mounted at ``/mnt/fat``.  Expectations are quoted from
POSIX.1-2024 (pubs.opengroup.org); where POSIX says nothing (umount),
the Linux interface is the reference.  Checks with a second task group
start it with ``task_create()`` (flat builds) or ``posix_spawnp()`` of
``fstl`` (kernel builds).
"""

import pytest
from _fs_common import fstl_pass, kv, run

TMP = "/mnt/tmp"
FAT = "/mnt/fat"
RAMDISK_MINOR = 7
RAMDISK_SECTORS = 2048  # 1 MiB of 512-byte sectors
CWD_MNT = "/mnt/tlcwd"
SHM_NAME = "/tlshm"
SHM_OBJECT = 65536  # fstl FSTL_SHM_SIZE

FAT_CACHE_BUG = (
    "fs/fat/fs_fat32.h:949: every open of a file has its own sector "
    "cache (struct fat_file_s ff_buffer). fs/fat/fs_fat32.c:1673 "
    "fat_write() keeps a partial-sector write in the writer's ff_buffer "
    "and fs_fat32.c:1572 writes whole sectors to the volume, neither "
    "updating nor invalidating the caches of the other opens, and "
    "fs/fat/fs_fat32util.c:1951 fat_ffcacheread() serves fat_read() "
    "(fs_fat32.c:1403) from its own cached sector, so the other opens "
    "read stale data"
)
FAT_RMDIR_BUG = (
    "fs/fat/fs_fat32dirent.c fat_remove(): a directory whose last cluster "
    "is full of deleted entries (no DIR0_ALLEMPTY entry) is scanned to "
    "the end of its cluster chain and rmdir() fails with ENOSPC instead "
    "of removing the empty directory"
)
TMPFS_MAP_GROW_BUG = (
    "fs/tmpfs/fs_tmpfs.c:446: tmpfs_realloc_file() returns -ENOMEM while "
    "the file is mapped (tfo_maps > 0) and the new size is above the "
    "current allocation (tfo_alloc), so ftruncate() cannot extend a "
    "mapped file; POSIX ftruncate() has no ENOMEM error"
)
TMPFS_KERNEL_MMAP_BUG = (
    "fs/tmpfs/fs_tmpfs.c:2605: tmpfs_mmap() returns the kernel heap "
    "address of the file data (tfo_data) as the mapping; in a kernel "
    "build the process cannot access it and gets a page fault on the "
    "first reference, which NTFC takes as a crash and reboots the node"
)
SHM_GROW_BUG = (
    "fs/shm/shmfs.c:357: shmfs_truncate() returns -EBUSY whenever the "
    "object is mapped (nmaps > 0), so ftruncate() cannot set the size of "
    "a mapped shared memory object; POSIX ftruncate() has no EBUSY error"
)


def _mounted(path: str, fstype: str) -> bool:
    """Tell whether ``mount`` lists a mount point of a type.

    :param path: mount point
    :param fstype: file system type as printed by ``mount``
    :return: True if mounted
    """
    return f"{path} type {fstype}" in run("mount")


@pytest.fixture(scope="module")
def tmpfs() -> str:
    """Mount tmpfs at ``/mnt/tmp`` once.

    :return: node path of the mount point
    """
    if not kv("CONFIG_FS_TMPFS"):
        pytest.skip("no CONFIG_FS_TMPFS")
    if not _mounted(TMP, "tmpfs"):
        run(f"mount -t tmpfs {TMP}")
    assert _mounted(TMP, "tmpfs"), run("mount")
    return TMP


@pytest.fixture(scope="module")
def fat() -> str:
    """Make a FAT volume on a RAM disk and mount it at ``/mnt/fat`` once.

    :return: node path of the mount point
    """
    for opt in (
        "CONFIG_FS_FAT",
        "CONFIG_BOARDCTL_MKRD",
        "CONFIG_FSUTILS_MKFATFS",
    ):
        if not kv(opt):
            pytest.skip(f"no {opt}")
    if not _mounted(FAT, "vfat"):
        dev = f"/dev/ram{RAMDISK_MINOR}"
        if dev not in run("ls /dev"):
            out = run(f"mkrd -m {RAMDISK_MINOR} -s 512 {RAMDISK_SECTORS}")
            assert "error" not in out.lower(), out
        out = run(f"mkfatfs {dev}")
        assert "error" not in out.lower(), out
        run(f"mount -t vfat {dev} {FAT}")
    assert _mounted(FAT, "vfat"), run("mount")
    return FAT


@pytest.fixture
def tmpdir(request: pytest.FixtureRequest, tmpfs: str) -> str:
    """Return an empty per-test directory on tmpfs.

    :param request: pytest request
    :param tmpfs: tmpfs mount point
    :return: node path
    """
    path = f"{tmpfs}/{request.node.name[:24].replace('[', '_').rstrip(']')}"
    run(f"rm -rf {path}")
    run(f"mkdir {path}")
    return path


@pytest.fixture
def fatdir(request: pytest.FixtureRequest, fat: str) -> str:
    """Return an empty per-test directory on the FAT volume.

    :param request: pytest request
    :param fat: FAT mount point
    :return: node path
    """
    name = request.node.name.split("[")[0].replace("test_fat_", "")[:8]
    path = f"{fat}/{name.upper()}"
    run(f"rm -rf {path}")
    run(f"mkdir {path}")
    return path


# Pipes and FIFOs


@pytest.mark.dep_config("CONFIG_PIPES")
@pytest.mark.parametrize("op", ["seekpipe", "preadpipe", "pwritepipe"])
def test_vfs_pipe_espipe(op: str) -> None:
    """lseek(), pread() and pwrite() on a pipe fail with ESPIPE.

    POSIX lseek(): "[ESPIPE] The fildes argument is associated with a
    pipe, FIFO, or socket."  pread(): "[ESPIPE] fildes is associated
    with a pipe or FIFO."  pwrite(): "[ESPIPE] fildes is associated with
    a pipe or FIFO."
    """
    fstl_pass(f"err {op} - ESPIPE")


@pytest.mark.dep_config("CONFIG_PIPES")
def test_vfs_fifo_espipe() -> None:
    """lseek() on a FIFO fails with ESPIPE (POSIX lseek(), [ESPIPE])."""
    fstl_pass("err seekfifo /tlfifo ESPIPE")
    assert "tlfifo" not in run("ls /")


@pytest.mark.dep_config("CONFIG_PIPES")
@pytest.mark.parametrize("op", ["piperdwrite", "pipewrread"])
def test_vfs_pipe_wrong_end(op: str) -> None:
    """A write to a pipe's read end or a read from its write end fails.

    POSIX pipe(): "fildes[0] for the read end of the pipe, and fildes[1]
    for the write end of the pipe"; write(): "[EBADF] The fildes argument
    is not a valid file descriptor open for writing."  read(): "[EBADF]
    The fildes argument is not a valid file descriptor open for reading."
    """
    fstl_pass(f"err {op} - EBADF")


# Directory opens


@pytest.mark.parametrize(
    "op,expect",
    [
        pytest.param("rdwrdir", "EISDIR", id="rdwr-directory"),
        pytest.param("wrdirflag", "EISDIR", id="wronly-directory"),
        pytest.param("wronly", "EISDIR", id="wronly"),
        pytest.param("tmpfile", "EOPNOTSUPP", id="tmpfile"),
    ],
)
def test_tmpfs_open_dir_write(tmpdir: str, op: str, expect: str) -> None:
    """Opening a directory for writing fails and changes nothing.

    POSIX open(): "[EISDIR] The named file is a directory and oflag
    includes O_WRONLY or O_RDWR, or includes O_CREAT without
    O_DIRECTORY."  O_TMPFILE is a Linux extension: open(2) gives
    EOPNOTSUPP when "the filesystem containing pathname does not support
    O_TMPFILE".
    """
    before = run(f"ls {tmpdir}")
    fstl_pass(f"err {op} {tmpdir} {expect}")
    assert run(f"ls {tmpdir}") == before


# tmpfs


def test_tmpfs_inode_numbers(tmpdir: str) -> None:
    """Every tmpfs file and directory has its own nonzero st_ino.

    POSIX <sys/stat.h>: "The st_ino and st_dev fields taken together
    uniquely identify the file within the system."  readdir(): d_ino
    is "File serial number", the same number.
    """
    for name in ("a", "b", "c"):
        fstl_pass(f"write {tmpdir}/{name} 16 -s {ord(name)}")
    run(f"mkdir {tmpdir}/d")
    inos = {
        name: int(fstl_pass(f"stat {tmpdir}/{name}")["ino"])
        for name in ("a", "b", "c", "d")
    }
    assert 0 not in inos.values(), inos
    assert len(set(inos.values())) == 4, inos
    assert int(fstl_pass(f"stat {tmpdir}")["ino"]) not in inos.values()
    assert fstl_pass(f"ls {tmpdir} -n 4 -q")["n"] == "4"


def test_tmpfs_pread_pwrite(tmpdir: str) -> None:
    """pread/pwrite, lseek and a write past the end on tmpfs.

    POSIX write(): after an lseek past the end "the gap shall be
    filled with zero bytes" (lseek(): "subsequently read in the gap ...
    shall return bytes with value 0 until data is actually written into
    the gap"); pread()/pwrite() do not change the file offset.
    """
    fstl_pass(f"pio {tmpdir}/p.bin")


def test_tmpfs_two_descriptors(tmpdir: str) -> None:
    """A read through one descriptor returns what another one wrote.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."
    """
    fstl_pass(f"twofd {tmpdir}/t.bin")


def test_tmpfs_write_verify(tmpdir: str) -> None:
    """70000 bytes of pattern read back from tmpfs (write(), read())."""
    fstl_pass(f"write {tmpdir}/w.bin 70000 -s 3")
    assert fstl_pass(f"stat {tmpdir}/w.bin")["size"] == "70000"
    fstl_pass(f"verify {tmpdir}/w.bin 70000 -s 3")


def test_tmpfs_truncate(tmpdir: str) -> None:
    """ftruncate(), truncate() and O_TRUNC on tmpfs.

    POSIX ftruncate(): "If the file size is increased, the extended
    area shall appear as if it were zero-filled."
    """
    fstl_pass(f"trunc {tmpdir}/t.bin")


def test_tmpfs_extend_after_seek(tmpdir: str) -> None:
    """ftruncate() extension after a seek to the start keeps the data.

    POSIX ftruncate(): "If the file size is increased, the extended
    area shall appear as if it were zero-filled"; the file offset is
    not changed.
    """
    fstl_pass(f"extend {tmpdir}/e.bin")


def test_tmpfs_readv_writev(tmpdir: str) -> None:
    """readv() and writev() on tmpfs.

    POSIX readv(): "The readv() function shall always fill an area
    completely before proceeding to the next."  writev(): "The writev()
    function shall always write a complete area before proceeding to the
    next."  Both "shall fail if: [EINVAL] The sum of the iov_len values in
    the iov array" overflowed (readv) / "would overflow" (writev) "an
    ssize_t"; a failed writev() returns -1 and "the file-pointer shall
    remain unchanged".  read()/write() [EBADF]: not open for reading /
    writing.
    """
    fstl_pass(f"iov {tmpdir}/v.bin")


def test_tmpfs_append(tmpdir: str) -> None:
    """O_APPEND writes land at the end regardless of the offset.

    POSIX open(): "If set, the file offset shall be set to the end of
    the file prior to each write."
    """
    fstl_pass(f"append {tmpdir}/a.bin")


def test_tmpfs_rmdir_deleted_full(tmpdir: str) -> None:
    """rmdir() of a directory whose entries were all unlinked succeeds.

    POSIX rmdir(): "The rmdir() function shall remove a directory whose
    name is given by path. The directory shall be removed only if it is
    an empty directory."
    """
    fstl_pass(f"fillrm {tmpdir}/full 40")


def test_tmpfs_umount_inside(tmpfs: str, tmpdir: str) -> None:
    """umount() of a path inside the volume fails and keeps it mounted.

    POSIX has no umount; Linux umount(2): "[EINVAL] target is not a
    mount point."
    """
    fstl_pass(f"umount {tmpdir} EINVAL")
    assert _mounted(tmpfs, "tmpfs"), run("mount")
    assert fstl_pass(f"stat {tmpdir}")


@pytest.mark.parametrize(
    "op",
    ["rdwrite", "rdpwrite", "rdfwrite", "wrread", "wrpread", "wrfread"],
)
def test_tmpfs_wrong_access_mode(tmpdir: str, op: str) -> None:
    """A read or write in the wrong access mode fails with EBADF.

    The file is open for reading only and written, or open for writing
    only and read.  POSIX write() and pwrite(): "[EBADF] The fildes
    argument is not a valid file descriptor open for writing."  read()
    and pread(): "[EBADF] The fildes argument is not a valid file
    descriptor open for reading."
    fwrite() and fread() fail as fputc() and fgetc() do: "[EBADF] The
    file descriptor underlying stream is not a valid file descriptor open
    for writing" (for reading); "the error indicator for the stream shall
    be set".  A file open for reading only is not changed.
    """
    if op[2] == "f" and not kv("CONFIG_FILE_STREAM"):
        pytest.skip("no CONFIG_FILE_STREAM")
    fstl_pass(f"write {tmpdir}/m.bin 16 -s 9")
    fstl_pass(f"err {op} {tmpdir}/m.bin EBADF")
    if op.startswith("rd"):
        fstl_pass(f"verify {tmpdir}/m.bin 16 -s 9")


# FAT on a RAM disk


def test_fat_write_verify(fatdir: str) -> None:
    """70000 bytes of pattern read back from FAT (write(), read())."""
    fstl_pass(f"write {fatdir}/W.BIN 70000 -s 5")
    assert fstl_pass(f"stat {fatdir}/W.BIN")["size"] == "70000"
    fstl_pass(f"verify {fatdir}/W.BIN 70000 -s 5")


def test_fat_pread_pwrite(fatdir: str) -> None:
    """pread/pwrite, lseek and a write past the end on FAT.

    POSIX lseek(): bytes in a gap "shall return bytes with value 0 until
    data is actually written into the gap".
    """
    fstl_pass(f"pio {fatdir}/P.BIN")


@pytest.mark.xfail(strict=True, reason=FAT_CACHE_BUG)
def test_fat_two_descriptors(fatdir: str) -> None:
    """A read through one descriptor returns what another one wrote.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."  The second descriptor has read the sector before: for a
    write of 100 bytes of it and for a write of whole sectors.
    """
    fstl_pass(f"twofd {fatdir}/T.BIN")


def test_fat_extend_after_seek(fatdir: str) -> None:
    """ftruncate() extension after a seek to the start keeps the data.

    POSIX ftruncate(): "If the file size is increased, the extended
    area shall appear as if it were zero-filled"; the data before the
    old end is unchanged and the file offset is not moved.
    """
    fstl_pass(f"extend {fatdir}/E.BIN")


def test_fat_readv_writev(fatdir: str) -> None:
    """readv() and writev() on FAT.

    POSIX readv(): "The readv() function shall always fill an area
    completely before proceeding to the next."  writev(): "The writev()
    function shall always write a complete area before proceeding to the
    next."  Both "shall fail if: [EINVAL] The sum of the iov_len values in
    the iov array" overflowed (readv) / "would overflow" (writev) "an
    ssize_t"; a failed writev() returns -1 and "the file-pointer shall
    remain unchanged".  read()/write() [EBADF]: not open for reading /
    writing.
    """
    fstl_pass(f"iov {fatdir}/V.BIN")


@pytest.mark.xfail(strict=True, reason=FAT_RMDIR_BUG)
def test_fat_rmdir_deleted_full(fat: str, fatdir: str) -> None:
    """rmdir() of a directory whose cluster is full of deleted entries.

    As many 8.3 files as fit in the directory's cluster beside ``.`` and
    ``..`` are created and unlinked again.  POSIX rmdir(): "The
    directory shall be removed only if it is an empty directory."
    """
    bsize = int(fstl_pass(f"statfs {fat}")["bsize"])
    entries = bsize // 32 - 2
    fstl_pass(f"fillrm {fatdir}/FULL {entries}")


def test_fat_rmdir_deleted_partial(fatdir: str) -> None:
    """rmdir() of a directory with a few unlinked entries succeeds.

    POSIX rmdir(): "The directory shall be removed only if it is an
    empty directory."
    """
    fstl_pass(f"fillrm {fatdir}/PART 3")


def test_fat_umount_inside(fat: str, fatdir: str) -> None:
    """umount() of a path inside the FAT volume fails with EINVAL.

    Linux umount(2): "[EINVAL] target is not a mount point."
    """
    fstl_pass(f"umount {fatdir} EINVAL")
    assert _mounted(fat, "vfat"), run("mount")


def test_fat_statfs(fat: str) -> None:
    """statfs() of the FAT volume reports its block size and blocks.

    POSIX fstatvfs(): f_bsize "File system block size", f_blocks "Total
    number of blocks on file system in units of f_frsize".
    """
    got = fstl_pass(f"statfs {fat}")
    assert int(got["bsize"]) % 512 == 0 and int(got["bsize"]) > 0, got
    assert 0 < int(got["blocks"]) <= RAMDISK_SECTORS, got
    assert int(got["bfree"]) <= int(got["blocks"]), got


# tmpfs file offsets and references


def test_tmpfs_offset_limits(tmpdir: str) -> None:
    """lseek() and pwrite() at the off_t limits fail and change nothing.

    POSIX lseek(): "[EINVAL] ... the resulting file offset would be
    negative for a regular file"; "[EOVERFLOW] The resulting file offset
    would be a value which cannot be represented correctly in an object of
    type off_t"; on error "the file offset shall remain unchanged".
    pwrite(): "[EFBIG] The file is a regular file, nbyte is greater than
    0, and the starting position is greater than or equal to the offset
    maximum established in the open file description associated with
    fildes."  The file size is unchanged.
    """
    fstl_pass(f"offs {tmpdir}/o.bin")


def test_tmpfs_unlink_256_opens(tmpdir: str) -> None:
    """A file open 256 times by two tasks survives unlink() and reuse.

    Two task groups open the file 128 times each, it is unlinked and a
    new file of the same name is created.  POSIX unlink(): "If one or
    more processes have such a reference to the file when the last link
    is removed, the link shall be removed before unlink() returns, but
    the removal of the file contents shall be postponed until there are
    no such references to the file."  <sys/stat.h>: "The st_nlink value
    shall be the number of hard links to the file within the file system
    in which the file resides."
    """
    fstl_pass(f"refs {tmpdir}/r.bin")


# Memory mappings


def _skip_tmpfs_mmap() -> None:
    """Skip a tmpfs mapping test where the mapping faults the process."""
    if kv("CONFIG_BUILD_KERNEL"):
        pytest.skip(TMPFS_KERNEL_MMAP_BUG)


def test_mmap_anon_partial_unmap() -> None:
    """munmap() of the last page of an anonymous mapping keeps the rest.

    Three pages ``MAP_PRIVATE|MAP_ANONYMOUS``.  POSIX munmap(): "The
    munmap() function shall remove any mappings for those entire pages
    containing any part of the address space of the process starting at
    addr and continuing for len bytes."  The pages before addr are not
    part of that range and keep their contents.
    """
    fstl_pass("anonunmap")


def test_tmpfs_munmap_shared_page(tmpdir: str) -> None:
    """munmap() of one page of a shared file mapping keeps the file size.

    POSIX munmap(): it removes "any mappings for those entire pages
    containing any part of the address space ... starting at addr and
    continuing for len bytes"; mmap(): "The mmap() function shall add an
    extra reference to the file associated with the file descriptor
    fildes ... This reference shall be removed when there are no more
    mappings to the file."  Removing a mapping does not change the file.
    """
    _skip_tmpfs_mmap()
    fstl_pass(f"mapshrink {tmpdir}/s.bin")


@pytest.mark.xfail(strict=True, reason=TMPFS_MAP_GROW_BUG)
def test_tmpfs_grow_mapped(tmpdir: str) -> None:
    """A file with a 4 KiB shared mapping grows to 64 KiB.

    POSIX ftruncate(): "If the file previously was smaller than this
    size, ftruncate() shall increase the size of the file. If the file
    size is increased, the extended area shall appear as if it were
    zero-filled." (its errors list no ENOMEM).  A pwrite() at 32 KiB
    succeeds; mmap(): "If MAP_SHARED is specified, write references
    shall change the underlying object", so read() returns what was
    stored through the mapping.
    """
    _skip_tmpfs_mmap()
    fstl_pass(f"mapgrow {tmpdir}/g.bin")


@pytest.mark.dep_config("CONFIG_FS_RAMMAP")
def test_fat_msync_readonly(fatdir: str) -> None:
    """msync(MS_SYNC) of a read-only shared mapping of a FAT file.

    The file is open ``O_RDONLY`` and mapped ``PROT_READ``,
    ``MAP_SHARED``.  POSIX msync(): "The msync() function shall write
    all modified data to permanent storage locations, if any"; "Upon
    successful completion, msync() shall return 0"; none of its errors
    applies.
    """
    fstl_pass(f"write {fatdir}/M.BIN 4096")
    fstl_pass(f"msyncro {fatdir}/M.BIN")


# Current directory


def test_vfs_fchdir_file(tmpdir: str) -> None:
    """fchdir() of a regular file fails with ENOTDIR.

    POSIX fchdir(): "[ENOTDIR] The open file descriptor fildes does not
    refer to a directory."
    """
    fstl_pass(f"write {tmpdir}/f 16")
    fstl_pass(f"err fchdir {tmpdir}/f ENOTDIR")


def test_vfs_cwd_rename_parent(tmpdir: str) -> None:
    """rename() of a parent of the current directory moves it.

    POSIX getcwd(): "The getcwd() function shall place an absolute
    pathname of the current working directory in the array pointed to by
    buf"; rename() changes the name of the parent, not the directory, so
    getcwd() gives the new path and relative paths resolve in it.
    """
    got = fstl_pass(f"cwdmv {tmpdir}")
    assert got["cwd"] == f"{tmpdir}/c/b", got


def test_tmpfs_umount_cwd(tmpfs: str) -> None:
    """umount() of a tmpfs that holds the current directory: EBUSY.

    POSIX has no umount; Linux umount(2): "[EBUSY] target could not be
    unmounted because it is busy."  The file system stays mounted and is
    unmounted once the current directory is elsewhere.
    """
    fstl_pass(f"cwdumount {CWD_MNT}")
    assert CWD_MNT not in run("mount")


# procfs


@pytest.mark.dep_config("CONFIG_FS_PROCFS")
def test_procfs_readdir_after_exit() -> None:
    """readdir() of /proc lists everything after a task has ended.

    /proc is opened while a child task runs; the child exits and is
    reaped before the directory is read.  POSIX readdir(): a directory
    stream is "an ordered sequence of all the directory entries in a
    particular directory"; "If a file is removed from or added to the
    directory after the most recent call to opendir() or rewinddir(),
    whether a subsequent call to readdir() returns an entry for that file
    is unspecified."  The other entries (the caller's PID, ``uptime``,
    ``meminfo``) are listed.
    """
    names = [
        name
        for name in ("uptime", "meminfo")
        if not kv(f"CONFIG_FS_PROCFS_EXCLUDE_{name.upper()}")
    ]
    fstl_pass(f"procrd {' '.join(names)}")


# Shared memory objects


@pytest.mark.dep_config("CONFIG_FS_SHMFS")
def test_shm_exit_mapped() -> None:
    """Processes that exit with a mapped, unlinked object free it.

    Each child creates a 64 KiB object, maps it, unlinks it and exits
    without munmap(); more rounds than the page pool holds all succeed.
    POSIX _exit(): "Memory mappings that were created in the process
    shall be unmapped before the process is destroyed."  shm_unlink():
    "If one or more references to the shared memory object exist when the
    object is unlinked, the name shall be removed before shm_unlink()
    returns, but the removal of the memory object contents shall be
    postponed until all open and map references to the shared memory
    object have been removed."
    """
    pool = int(kv("CONFIG_ARCH_PGPOOL_SIZE") or 0)
    if not pool:
        pool = 4 * 1024 * 1024
    rounds = pool // SHM_OBJECT + 8
    fstl_pass(f"shmexit {SHM_NAME} {rounds}", timeout=170)


@pytest.mark.dep_config("CONFIG_FS_SHMFS")
@pytest.mark.xfail(strict=True, reason=SHM_GROW_BUG)
def test_shm_grow_mapped() -> None:
    """ftruncate() of a mapped shared memory object to a larger size.

    POSIX ftruncate(): "If fildes refers to a shared memory object,
    ftruncate() shall set the size of the shared memory object to
    length."  Its errors list no EBUSY.  The mapping keeps its data.
    """
    fstl_pass(f"shmgrow {SHM_NAME}g")
