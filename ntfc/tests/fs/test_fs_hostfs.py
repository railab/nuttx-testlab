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
"""hostfs tests: a host directory mounted at ``/mnt/host``.

The simulator reaches the host directory with host system calls
(``CONFIG_SIM_HOSTFS``), QEMU targets through semihosting
(``CONFIG_ARM64_SEMIHOSTING_HOSTFS``, ``CONFIG_RISCV_SEMIHOSTING_HOSTFS``,
QEMU ``-semihosting``).  Each test works in its own directory, created
empty on the host, and checks the host side directly.  Semihosting has
no directory, truncate or attribute calls ("This doesn't support some
directory operations like readdir because of the limitations of
semihosting mechanism", arch Kconfig), so those tests and the errno
tests run on the simulator only.  Expectations are quoted
from POSIX (pubs.opengroup.org).
"""

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Iterator, Optional, Tuple

import pytest
from _fs_common import core, fields, fstl_pass, kv, pattern, run

MNT = "/mnt/host"
UNLINK_DIR_BUG = (
    "fs/hostfs/hostfs.c:1255: hostfs_unlink() calls host_unlink() "
    "without checking the file type and returns the error of the host "
    "(arch/sim/src/sim/posix/sim_hostfs.c:706, EISDIR on Linux); POSIX "
    "unlink() fails with [EPERM] for a directory"
)
SEMIHOST_STAT_BUG = (
    "arch/arm64/src/common/arm64_hostfs.c:367 and "
    "arch/risc-v/src/common/riscv_hostfs.c:365: the semihosting "
    "host_stat() reports every path it cannot open, also one that does "
    "not exist, as a directory; rename() (fs/vfs/fs_rename.c "
    "mountptrename()) then takes the new name for an existing directory "
    "and fails"
)
SEMIHOSTING = (
    "CONFIG_ARM64_SEMIHOSTING_HOSTFS",
    "CONFIG_RISCV_SEMIHOSTING_HOSTFS",
)


def _full() -> bool:
    """Tell whether hostfs has the whole host file interface.

    :return: True on the simulator, False with semihosting
    """
    return bool(kv("CONFIG_SIM_HOSTFS"))


def _need_full() -> None:
    """Skip a test that needs calls semihosting does not have."""
    if not _full():
        pytest.skip("semihosting has no directory, truncate, stat calls")


@pytest.fixture(scope="module")
def hostdir() -> Iterator[Path]:
    """Mount a new host directory at ``/mnt/host``.

    :return: host path of the directory
    """
    if not kv("CONFIG_FS_HOSTFS"):
        pytest.skip("no CONFIG_FS_HOSTFS")
    if not _full():
        if not any(kv(opt) for opt in SEMIHOSTING):
            pytest.skip("no hostfs backend")
        if "-semihosting" not in str(core().conf.exec_args):
            pytest.skip("QEMU runs without -semihosting")
    root = Path(tempfile.mkdtemp(prefix="tlhostfs"))
    root.chmod(0o777)
    if f"{MNT} type hostfs" in run("mount"):
        run(f"umount {MNT}")
    out = run(f"mount -t hostfs -o fs={root} {MNT}")
    assert "failed" not in out, out
    assert f"{MNT} type hostfs" in run("mount")
    yield root
    run(f"umount {MNT}")
    shutil.rmtree(root)


@pytest.fixture
def work(request: pytest.FixtureRequest, hostdir: Path) -> Tuple[Path, str]:
    """Create an empty work directory for the test on the host.

    :param request: pytest request
    :param hostdir: host path of the mounted directory
    :return: host path and node path of the directory
    """
    name = "t" + hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:10]
    host = hostdir / name
    host.mkdir()
    host.chmod(0o777)
    return host, f"{MNT}/{name}"


# Data


def test_hostfs_host_to_node(work: Tuple[Path, str]) -> None:
    """The node reads a file the host wrote.

    POSIX lstat(): "stat() shall return information about the file the
    link references": the file is the host file, so read() returns its
    bytes.  300 KiB plus an odd tail, read 20000 bytes at a time.
    """
    host, node = work
    size = 300 * 1024 + 4099
    (host / "h.bin").write_bytes(pattern(0, size, 3))
    fstl_pass(f"verify {node}/h.bin {size} -s 3 -b 20000", timeout=300)


def test_hostfs_node_to_host(work: Tuple[Path, str]) -> None:
    """The host reads a file the node wrote (write()).

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."
    """
    host, node = work
    size = 300 * 1024
    fstl_pass(f"write {node}/n.bin {size} -s 2 -b 65536", timeout=300)
    assert (host / "n.bin").read_bytes() == pattern(0, size, 2)
    fstl_pass(f"verify {node}/n.bin {size} -s 2 -b 65536", timeout=300)
    assert fstl_pass(f"stat {node}/n.bin")["size"] == str(size)


def test_hostfs_append_reopen(work: Tuple[Path, str]) -> None:
    """Data appended after a reopen continues the file.

    POSIX open(), O_APPEND: "If set, the file offset shall be set to
    the end of the file prior to each write."
    """
    host, node = work
    fstl_pass(f"write {node}/a.bin 3000 -s 4")
    fstl_pass(f"write {node}/a.bin 5000 -s 4 -a")
    assert (host / "a.bin").read_bytes() == pattern(0, 8000, 4)


def test_hostfs_pread_pwrite(work: Tuple[Path, str]) -> None:
    """pread/pwrite, lseek and a write past the end.

    POSIX lseek(): "The lseek() function shall allow the file offset to
    be set beyond the end of the existing data in the file. If data is
    later written at this point, subsequent reads of data in the gap
    shall return bytes with the value 0 until data is actually written
    into the gap."  pread()/pwrite() do not change the file offset.
    """
    host, node = work
    fstl_pass(f"pio {node}/pio.bin")
    data = (host / "pio.bin").read_bytes()
    assert len(data) == 10004
    assert data[:1000] == pattern(0, 1000)
    assert data[1000:1100] == b"\xa5" * 100
    assert data[4096:8192] == bytes(4096)


def test_hostfs_two_descriptors(work: Tuple[Path, str]) -> None:
    """A read through one descriptor returns what another one wrote.

    POSIX write(): "After a write() to a regular file has successfully
    returned: Any successful read() from each byte position in the file
    that was modified by that write shall return the data specified by
    the write() for that position until such byte positions are again
    modified."
    """
    _, node = work
    fstl_pass(f"twofd {node}/t.bin")


# Name space


def test_hostfs_rename_file(
    request: pytest.FixtureRequest, work: Tuple[Path, str]
) -> None:
    """rename() of a file renames it on the host.

    POSIX rename(): "The rename() function shall change the name of a
    file."
    """
    if not _full():
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=SEMIHOST_STAT_BUG)
        )
    host, node = work
    (host / "old.bin").write_bytes(pattern(0, 3000, 6))
    fstl_pass(f"err rename {node}/old.bin {node}/new.bin OK")
    assert not (host / "old.bin").exists()
    assert (host / "new.bin").read_bytes() == pattern(0, 3000, 6)
    fstl_pass(f"verify {node}/new.bin 3000 -s 6")


def test_hostfs_unlink(work: Tuple[Path, str]) -> None:
    """unlink() of a file removes it on the host.

    POSIX open(): "[ENOENT] O_CREAT is not set and a component of path
    does not name an existing file": the result of an open() after the
    unlink().
    """
    host, node = work
    (host / "gone").write_bytes(b"x")
    fstl_pass(f"err unlink {node}/gone OK")
    assert not (host / "gone").exists()
    fstl_pass(f"err open {node}/gone ENOENT")


def test_hostfs_open_missing(work: Tuple[Path, str]) -> None:
    """open() without O_CREAT of a missing file fails with ENOENT.

    POSIX open(): "[ENOENT] O_CREAT is not set and a component of path
    does not name an existing file, or O_CREAT is set and a component of
    the path prefix of path does not name an existing file, or path
    points to an empty string."  Nothing is created on the host.  The
    O_CREAT case runs on the simulator only.
    """
    host, node = work
    fstl_pass(f"err open {node}/nope ENOENT")
    if _full():
        fstl_pass(f"err creat {node}/nodir/x ENOENT")
    assert list(host.iterdir()) == []


# The whole host file interface (simulator)


def test_hostfs_truncate(work: Tuple[Path, str]) -> None:
    """ftruncate(), truncate() and O_TRUNC.

    POSIX ftruncate(): "If the size of the file previously exceeded
    length, the extra data shall no longer be available to reads on the
    file."  "If the file size is increased, the extended area shall
    appear as if it were zero-filled."
    """
    _need_full()
    host, node = work
    fstl_pass(f"trunc {node}/t.bin")
    assert (host / "t.bin").stat().st_size == 0


def test_hostfs_append(work: Tuple[Path, str]) -> None:
    """O_APPEND writes land at the end regardless of the offset.

    POSIX write(): "If the O_APPEND flag of the file status flags is
    set, the file offset shall be set to the end of the file prior to
    each write and no intervening file modification operation shall
    occur between changing the file offset and the write operation."
    """
    _need_full()
    host, node = work
    fstl_pass(f"append {node}/ap.bin")
    assert (host / "ap.bin").read_bytes() == pattern(0, 1500)


def test_hostfs_fsync(work: Tuple[Path, str]) -> None:
    """fsync() and fdatasync() succeed; the host sees the data.

    POSIX fsync(): "The fsync() function shall not return until the
    system has completed that action or until an error is detected."
    """
    _need_full()
    host, node = work
    fstl_pass(f"sync {node}/s.bin")
    assert (host / "s.bin").read_bytes() == pattern(0, 65536)


def test_hostfs_mkdir_rmdir(work: Tuple[Path, str]) -> None:
    """mkdir() and rmdir() make and remove a host directory.

    POSIX mkdir(): "The mkdir() function shall create a new directory
    with name path."  rmdir(): "The rmdir() function shall remove a
    directory whose name is given by path."
    """
    _need_full()
    host, node = work
    fstl_pass(f"err mkdir {node}/newdir OK")
    assert (host / "newdir").is_dir()
    fstl_pass(f"err rmdir {node}/newdir OK")
    assert not (host / "newdir").exists()


def test_hostfs_readdir(work: Tuple[Path, str]) -> None:
    """readdir() returns the host entries with their types and sizes.

    POSIX readdir(): "The type DIR, which is defined in the <dirent.h>
    header, represents a directory stream, which is an ordered sequence
    of all the directory entries in a particular directory."
    """
    _need_full()
    host, node = work
    for i in range(30):
        (host / f"file{i:02d}").write_bytes(b"z" * i)
    (host / "dir").mkdir()
    out = run(f"fstl dirents {node} -n 31", 60)
    assert "fstl: PASS dirents n=31" in out, out
    ents = {}
    for line in out.splitlines():
        if line.startswith("fstl: ent "):
            name, rest = line[len("fstl: ent ") :].split(" ", 1)
            ents[name] = fields(rest)
    assert set(ents) == {f"file{i:02d}" for i in range(30)} | {"dir"}
    assert ents["dir"]["type"] == "4", ents["dir"]
    for i in range(30):
        assert ents[f"file{i:02d}"]["type"] == "8"
        assert ents[f"file{i:02d}"]["size"] == str(i)


def test_hostfs_stat_fields(work: Tuple[Path, str]) -> None:
    """stat() gives the size, type, permissions and times of the host.

    POSIX lstat(): "stat() shall return information about the file the
    link references": the host file, whose st_size, st_mode, st_mtim and
    st_atim the host reads with its own stat().
    """
    _need_full()
    host, node = work
    path = host / "s.bin"
    path.write_bytes(b"y" * 12345)
    path.chmod(0o640)
    os.utime(path, (1500000000, 1600000000))
    got = fstl_pass(f"stat {node}/s.bin")
    assert int(got["size"]) == 12345
    assert int(got["mode"], 8) == path.stat().st_mode
    assert int(got["mtime"]) == 1600000000
    assert int(got["atime"]) == 1500000000
    assert stat.S_ISDIR(int(fstl_pass(f"stat {node}")["mode"], 8))


ERRNO_CASES = [
    ("stat-missing", "stat", "nope", None, "ENOENT"),
    ("unlink-missing", "unlink", "nope", None, "ENOENT"),
    ("rename-missing", "rename", "nope", "z", "ENOENT"),
    ("mkdir-exists-dir", "mkdir", "d", None, "EEXIST"),
    ("mkdir-exists-file", "mkdir", "f", None, "EEXIST"),
    ("rmdir-not-empty", "rmdir", "d", None, "ENOTEMPTY|EEXIST"),
    ("rmdir-file", "rmdir", "f", None, "ENOTDIR"),
    ("rename-dir-to-file", "rename", "d", "f", "ENOTDIR"),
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
        pytest.param(
            op,
            path,
            path2,
            expect,
            id=case,
            marks=(
                [pytest.mark.xfail(strict=True, reason=UNLINK_DIR_BUG)]
                if case == "unlink-dir"
                else []
            ),
        )
        for case, op, path, path2, expect in ERRNO_CASES
    ],
)
def test_hostfs_errno(
    work: Tuple[Path, str],
    op: str,
    path: str,
    path2: Optional[str],
    expect: str,
) -> None:
    """Failing calls return the POSIX errno and change nothing.

    POSIX open(): "[EEXIST] O_CREAT and O_EXCL are set, and the named
    file exists."; "[EISDIR] The named file is a directory and oflag
    includes O_WRONLY or O_RDWR, or includes O_CREAT without
    O_DIRECTORY."; "[ENOTDIR] A component of the path prefix names an
    existing file that is neither a directory nor a symbolic link to a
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
    that is not a directory."; "[EINVAL] The old pathname names an
    ancestor directory of the new pathname"; "[ENOENT] The old argument
    does not name an existing file"; [ENOTDIR]: "or the old argument
    names a directory and the new argument names a non-directory file".
    """
    _need_full()
    host, node = work
    (host / "f").write_bytes(b"file")
    (host / "d").mkdir()
    (host / "d" / "x").write_bytes(b"")
    before = sorted(str(p.relative_to(host)) for p in host.rglob("*"))
    second = f" {node}/{path2}" if path2 else ""
    fstl_pass(f"err {op} {node}/{path}{second} {expect}")
    after = sorted(str(p.relative_to(host)) for p in host.rglob("*"))
    assert after == before
    assert (host / "f").read_bytes() == b"file"
