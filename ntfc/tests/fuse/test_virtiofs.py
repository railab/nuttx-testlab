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

"""virtio-fs: host directories served by ``virtiofsd``.

``ntfc/tests/_virtiofs.py`` exports ``build/virtiofs/<product>/a`` and
``b`` over vhost-user with the tags ``tlfs`` and ``tlfs2``.  The node
mounts ``tlfs`` at ``/mnt/vfs``.  Each test works in its own directory,
created empty on the host, and checks the host side directly.
"""

import hashlib
import os
import re
import shutil
import stat
import time
from pathlib import Path
from typing import Iterator, Tuple

import pytest
from _fs_common import (
    core,
    fstl,
    fstl_pass,
    pattern,
    run,
    verdict_of,
)

MNT = "/mnt/vfs"
MNT2 = "/mnt/vfs2"
TAG = "tlfs"
FUSE_MAGIC = 0x65735546
TOOL_RE = r"fusetl: (PASS|FAIL) [^\r\n]*(?=[\r\n])"
SEEK_BUG = (
    "fs/fuse/fuse.c: fuse_seek() sends SEEK_CUR in FUSE_LSEEK; the server "
    "does not know the client's file position, so it is taken as 0 (Linux "
    "resolves SEEK_CUR in the kernel)"
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_FS_VIRTIOFS"),
    pytest.mark.cmd_check("fstl_main"),
]


class KnownBugError(Exception):
    """The check failed with the signature of a known upstream bug."""


def _shares() -> Path:
    """Return the host directory holding the shares ``a`` and ``b``.

    :return: path, a relative one resolved against the QEMU working
     directory
    """
    args = str(core().conf.exec_args)
    found = re.search(r"--share\s+(\S+)/a\s", args)
    assert found, f"no --share in {args!r}"
    cwd = Path(str(core().conf.exec_cwd or "."))
    return (cwd / found.group(1)).resolve()


def _mounted(mnt: str = MNT) -> bool:
    """Tell whether something is mounted on a directory.

    :param mnt: mount point
    :return: True if ``mount`` lists it
    """
    return re.search(rf"^\s*{mnt} type ", run("mount"), re.M) is not None


def _mount(tag: str = TAG, mnt: str = MNT) -> None:
    """Mount a share.

    :param tag: device tag
    :param mnt: mount point
    """
    out = run(f"mount -t virtiofs -o tag={tag} {mnt}")
    assert "failed" not in out, out
    assert _mounted(mnt)


def _umount(mnt: str = MNT) -> None:
    """Unmount a share.

    :param mnt: mount point
    """
    out = run(f"umount {mnt}")
    assert "failed" not in out, out
    assert not _mounted(mnt)


@pytest.fixture(scope="module")
def shares() -> Iterator[Path]:
    """Empty the shares; unmount them after the module.

    :return: host path of the directory holding ``a`` and ``b``
    """
    base = _shares()
    for name in ("a", "b"):
        root = base / name
        assert root.is_dir(), f"{root} missing"
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
    yield base
    for mnt in (MNT, MNT2):
        if _mounted(mnt):
            run(f"umount {mnt}")


@pytest.fixture(autouse=True)
def mounted(shares: Path) -> None:
    """Mount the first share before each test if it is not mounted.

    :param shares: host path of the shares
    """
    if not _mounted():
        _mount()


@pytest.fixture
def work(request: pytest.FixtureRequest, shares: Path) -> Tuple[Path, str]:
    """Create an empty work directory for the test on the host.

    The name is short: NAME_MAX of the node is 32.

    :param request: pytest request
    :param shares: host path of the shares
    :return: host path and node path of the directory
    """
    name = "t" + hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:10]
    host = shares / "a" / name
    if host.exists():
        shutil.rmtree(host)
    host.mkdir()
    return host, f"{MNT}/{name}"


def _tool(args: str, known: str = "") -> None:
    """Run a ``fusetl`` directory check.

    :param args: check name and directory
    :param known: ``KnownBugError`` is raised if the verdict detail matches
    """
    if not core().conf.kv_check("CONFIG_TESTLAB_FUSETL"):
        pytest.skip("fusetl not built")
    ret = core().sendCommandReadUntilPattern(
        f"fusetl {args}", pattern=TOOL_RE, timeout=60
    )
    verdict = verdict_of(str(ret.output), TOOL_RE)
    name = args.split()[0]
    if known and re.fullmatch(
        rf"fusetl: FAIL {name} line=\d+ {known}", verdict
    ):
        raise KnownBugError(verdict)
    assert verdict == f"fusetl: PASS {name}", verdict


def _ino(path: str) -> int:
    """Return the node's ``st_ino`` of a path (``fstl stat``).

    :param path: node path
    :return: inode number
    """
    return int(fstl_pass(f"stat {path}")["ino"])


# Mount


def test_virtiofs_mount_umount(work: Tuple[Path, str]) -> None:
    """Unmount and mount the share; a host file is readable after."""
    host, node = work
    (host / "probe").write_text("mounted again\n")
    for _ in range(3):
        _umount()
        _mount()
    assert "mounted again" in run(f"cat {node}/probe")


@pytest.mark.parametrize("first", ["tlfs", "tlfs2"])
def test_virtiofs_two_devices(shares: Path, first: str) -> None:
    """Two devices are mounted by their tags, in either order."""
    _umount()
    (shares / "a" / "which").write_text("share a\n")
    (shares / "b" / "which").write_text("share b\n")
    order = [("tlfs", MNT), ("tlfs2", MNT2)]
    if first == "tlfs2":
        order.reverse()
    for tag, mnt in order:
        _mount(tag, mnt)
    assert "share a" in run(f"cat {MNT}/which")
    assert "share b" in run(f"cat {MNT2}/which")
    fstl_pass(f"write {MNT2}/from_node 3000 -s 8")
    assert (shares / "b" / "from_node").read_bytes() == pattern(0, 3000, 8)
    assert not (shares / "a" / "from_node").exists()
    _umount(MNT2)


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse_virtio.c: fuse_virtio_connect() returns ENODEV "
    "for a tag no device has; the Linux virtio-fs driver returns EINVAL",
)
def test_virtiofs_wrong_tag(work: Tuple[Path, str]) -> None:
    """Mounting a tag no device has fails with EINVAL; the rest works.

    No standard covers it: EINVAL is the errno of the Linux driver
    (``virtio-fs: tag <nosuch> not found``).
    """
    host, node = work
    (host / "probe").write_text("after wrong tag\n")
    verdict = fstl("mount virtiofs /mnt/bad tag=nosuch EINVAL")
    assert "after wrong tag" in run(f"cat {node}/probe")
    if verdict == "fstl: FAIL mount virtiofs errno=ENODEV want=EINVAL":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


def test_virtiofs_statfs(shares: Path) -> None:
    """statfs() describes the host file system.

    ``f_type`` is FUSE_SUPER_MAGIC (statfs(2)).
    """
    got = fstl_pass(f"statfs {MNT}")
    vfs = os.statvfs(shares / "a")
    assert int(got["type"], 16) == FUSE_MAGIC
    assert int(got["blocks"]) * int(got["bsize"]) == pytest.approx(
        vfs.f_blocks * vfs.f_frsize, rel=0.01
    )
    assert int(got["namelen"]) == vfs.f_namemax


# Data


def test_virtiofs_shell_text(work: Tuple[Path, str]) -> None:
    """``echo``/``cat`` text files written on either side."""
    host, node = work
    run(f"echo node text > {node}/n.txt")
    assert (host / "n.txt").read_text() == "node text\n"
    (host / "h.txt").write_text("host text\n")
    assert "host text" in run(f"cat {node}/h.txt")


@pytest.mark.parametrize("size", [1, 4096, 5 * 1024 * 1024 + 4099])
def test_virtiofs_node_to_host(work: Tuple[Path, str], size: int) -> None:
    """Data the node writes is what the host reads."""
    host, node = work
    fstl_pass(f"write {node}/f {size} -s 2 -b 65536", timeout=300)
    assert (host / "f").read_bytes() == pattern(0, size, 2)
    fstl_pass(f"verify {node}/f {size} -s 2 -b 20000", timeout=300)


def test_virtiofs_host_to_node(work: Tuple[Path, str]) -> None:
    """Data the host writes is what the node reads, also after a change."""
    host, node = work
    size = 3 * 1024 * 1024 + 17
    (host / "f").write_bytes(pattern(0, size, 3))
    fstl_pass(f"verify {node}/f {size} -s 3 -b 65536", timeout=300)
    (host / "f").write_bytes(pattern(0, 5000, 4))
    fstl_pass(f"verify {node}/f 5000 -s 4")


@pytest.mark.parametrize("check", ["trunc", "iov"])
def test_virtiofs_file_ops(work: Tuple[Path, str], check: str) -> None:
    """Truncation and readv/writev (POSIX)."""
    _, node = work
    fstl_pass(f"{check} {node}/f")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=SEEK_BUG)
@pytest.mark.parametrize("check,step", [("pio", 1), ("extend", 3)])
def test_virtiofs_file_position(
    work: Tuple[Path, str], check: str, step: int
) -> None:
    """pread/pwrite and ftruncate keep the file position.

    POSIX lseek(): with SEEK_CUR the offset is "its current location plus
    offset".
    """
    _, node = work
    verdict = fstl(f"{check} {node}/f")
    if verdict == f"fstl: FAIL {check} step={step} errno=OK":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_writev() writes at filep->f_pos and "
    "fuse_open() ignores O_APPEND, so appends start at offset 0 (Linux "
    "sends the end of the file as the offset)",
)
def test_virtiofs_shell_append(work: Tuple[Path, str]) -> None:
    """``>>`` appends to the host file.

    POSIX write(): "If the O_APPEND flag of the file status flags is set,
    the file offset shall be set to the end of the file prior to each
    write".
    """
    host, node = work
    (host / "f").write_text("first\n")
    run(f"echo second >> {node}/f")
    run(f"echo third >> {node}/f")
    data = (host / "f").read_text()
    if data == "third\n\n":
        raise KnownBugError(repr(data))
    assert data == "first\nsecond\nthird\n"


def test_virtiofs_concurrent(work: Tuple[Path, str]) -> None:
    """Eight threads write their own files at once."""
    host, node = work
    fstl_pass(f"conc {node} 8 262144", timeout=300)
    files = [p for p in host.iterdir() if p.is_file()]
    assert len(files) == 8
    assert all(p.stat().st_size == 262144 for p in files)


def test_virtiofs_sync(work: Tuple[Path, str]) -> None:
    """fsync() succeeds."""
    _, node = work
    fstl_pass(f"sync {node}/f")


# Attributes


def test_virtiofs_stat(work: Tuple[Path, str]) -> None:
    """stat() matches the host file."""
    host, node = work
    path = host / "s"
    path.write_bytes(b"y" * 12345)
    path.chmod(0o640)
    os.utime(path, (1500000000, 1600000000))
    st = path.stat()
    got = fstl_pass(f"stat {node}/s")
    assert int(got["size"]) == 12345
    assert int(got["mode"], 8) == st.st_mode
    assert int(got["mtime"]) == 1600000000
    assert int(got["atime"]) == 1500000000
    assert int(got["nlink"]) == 1
    assert int(got["uid"]) == st.st_uid and int(got["gid"]) == st.st_gid


@pytest.mark.parametrize("mode", ["600", "755"])
def test_virtiofs_chmod(work: Tuple[Path, str], mode: str) -> None:
    """chmod() sets the permission bits on the host."""
    host, node = work
    (host / "m").write_bytes(b"")
    fstl_pass(f"chmod {node}/m {mode}")
    assert stat.S_IMODE((host / "m").stat().st_mode) == int(mode, 8)


def test_virtiofs_utime(work: Tuple[Path, str]) -> None:
    """utimens() sets atime and mtime on the host."""
    host, node = work
    (host / "t").write_bytes(b"")
    fstl_pass(f"utime {node}/t 1000000000")
    assert int((host / "t").stat().st_mtime) == 1000000000


# Names


def test_virtiofs_host_changes(work: Tuple[Path, str]) -> None:
    """Files the host creates, renames and removes are seen at once."""
    host, node = work
    (host / "one").write_bytes(b"1")
    assert int(fstl_pass(f"stat {node}/one")["size"]) == 1
    (host / "one").rename(host / "two")
    fstl_pass(f"err stat {node}/one ENOENT")
    assert int(fstl_pass(f"stat {node}/two")["size"]) == 1
    (host / "two").unlink()
    fstl_pass(f"err stat {node}/two ENOENT")


def test_virtiofs_mkdir_rename_remove(work: Tuple[Path, str]) -> None:
    """Directory operations of the node happen on the host."""
    host, node = work
    run(f"mkdir {node}/d")
    run(f"echo x > {node}/d/f")
    (host / "dst").mkdir()
    ino = _ino(f"{node}/d/f")
    fstl_pass(f"err rename {node}/d {node}/dst/moved OK")
    assert not (host / "d").exists()
    assert (host / "dst/moved/f").read_text() == "x\n"
    assert _ino(f"{node}/dst/moved/f") == ino
    fstl_pass(f"err rmdir {node}/dst/moved ENOTEMPTY|EEXIST")
    run(f"rm {node}/dst/moved/f")
    run(f"rmdir {node}/dst/moved")
    assert list((host / "dst").iterdir()) == []


@pytest.mark.parametrize(
    "args",
    [
        "open {d}/none ENOENT",
        "stat {d}/none ENOENT",
        "excl {d}/f EEXIST",
        "mkdir {d}/dir EEXIST",
        "rmdir {d}/f ENOTDIR",
        "opendir {d}/f ENOTDIR",
        "wronly {d}/dir EISDIR",
        "unlink {d}/none ENOENT",
    ],
    ids=lambda a: a.split()[0] + "-" + a.split()[-1],
)
def test_virtiofs_errno(work: Tuple[Path, str], args: str) -> None:
    """Failing calls report the POSIX errno."""
    host, node = work
    (host / "f").write_bytes(b"x")
    (host / "dir").mkdir()
    fstl_pass("err " + args.format(d=node))


def test_virtiofs_readdir(work: Tuple[Path, str]) -> None:
    """300 entries of the host are each listed once."""
    host, node = work
    for i in range(300):
        (host / f"entry_{i:04d}").write_bytes(b"")
    out = run(f"ls {node}", timeout=180)
    names = re.findall(r"entry_\d{4}", out)
    assert sorted(names) == [f"entry_{i:04d}" for i in range(300)], out


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_readdir() does not set d_ino; the VFS "
    "fills it with a hash of the path",
)
def test_virtiofs_readdir_ino(work: Tuple[Path, str]) -> None:
    """The d_ino of an entry is the st_ino of the file.

    POSIX readdir(): "The value of the structure's d_ino member shall be
    set to the file serial number of the file named by the d_name member."
    """
    host, node = work
    (host / "f").write_bytes(b"")
    verdict = fstl(f"ls -q -n 1 {node}")
    if verdict.startswith("fstl: FAIL ls ino f d_ino="):
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_readdir() asks for one entry of at most "
    "NAME_MAX bytes; at a longer name the server returns none and the "
    "listing ends there",
)
def test_virtiofs_readdir_long_name(work: Tuple[Path, str]) -> None:
    """Names longer than NAME_MAX do not hide the other entries.

    POSIX readdir(): the directory stream holds "all the directory
    entries in a particular directory".  The node cannot represent the
    long names (NAME_MAX 32); the 20 short names are all listed.
    """
    host, node = work
    for i in range(20):
        (host / f"short{i:02d}").write_bytes(b"")
        (host / (f"{i:02d}" + "x" * 98)).write_bytes(b"")
    out = run(f"ls {node}", timeout=60)
    missing = [i for i in range(20) if f"short{i:02d}" not in out]
    if missing:
        raise KnownBugError(f"missing {missing}")


def test_virtiofs_deep_path(work: Tuple[Path, str]) -> None:
    """A file 14 directories below the work directory."""
    host, node = work
    fstl_pass(f"deep {node}/n 14")
    leaf = host / "n" / Path(*(["d"] * 14)) / "f"
    assert leaf.read_bytes() == pattern(0, 1000, 14)


def test_virtiofs_path(work: Tuple[Path, str]) -> None:
    """F_GETPATH reports the path the file was opened with."""
    host, node = work
    (host / "d").mkdir()
    (host / "d" / "f").write_bytes(b"")
    verdict = fstl(f"path {node}/d/f")
    assert verdict == f"fstl: PASS path {node}/d/f", verdict


# Links


def test_virtiofs_symlink(work: Tuple[Path, str]) -> None:
    """symlink() makes a host symlink; readlink and open use it."""
    host, node = work
    (host / "f").write_bytes(pattern(0, 1000, 9))
    fstl_pass(f"err symlink f {node}/lnk OK")
    assert os.readlink(host / "lnk") == "f"
    out = run(f"fstl err readlink {node}/lnk OK")
    assert re.search(r"^fstl: link len=1 target=f\s*$", out, re.M), out
    fstl_pass(f"verify {node}/lnk 1000 -s 9")
    fstl_pass(f"err unlink {node}/lnk OK")
    assert not os.path.lexists(host / "lnk")
    assert (host / "f").exists()


@pytest.mark.parametrize(
    "target,path",
    [
        pytest.param("sub/real", "l", id="child"),
        pytest.param("sub", "l/real", id="directory"),
        pytest.param("m", "l", id="chain"),
    ],
)
def test_virtiofs_host_symlink(
    work: Tuple[Path, str], target: str, path: str
) -> None:
    """A relative host symlink is followed (POSIX pathname resolution)."""
    host, node = work
    (host / "sub").mkdir()
    for name in ("top", "sub/real"):
        (host / name).write_bytes(pattern(0, 700, 5))
    (host / "m").symlink_to("top")
    (host / path.split("/real")[0]).symlink_to(target)
    fstl_pass(f"verify {node}/{path} 700 -s 5")


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_follow_link() sends FUSE_LOOKUP of '..' "
    "to the server, which only has to support it with "
    "FUSE_EXPORT_SUPPORT (never negotiated); virtiofsd fails it",
)
def test_virtiofs_symlink_dotdot(work: Tuple[Path, str]) -> None:
    """A host symlink to ``../top`` is followed (POSIX)."""
    host, node = work
    (host / "sub").mkdir()
    (host / "top").write_bytes(pattern(0, 700, 5))
    (host / "sub" / "l").symlink_to("../top")
    verdict = fstl(f"verify {node}/sub/l 700 -s 5")
    if verdict == "fstl: FAIL verify open ret=-1 errno=ENOENT":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_follow_link() returns ENOTSUP for a "
    "symbolic link with an absolute target",
)
def test_virtiofs_absolute_symlink(work: Tuple[Path, str]) -> None:
    """A link to an absolute path of the node is followed.

    POSIX pathname resolution: if the contents of a symbolic link begin
    with a slash, resolution continues from the root directory.
    """
    host, node = work
    (host / "f").write_bytes(pattern(0, 700, 5))
    fstl_pass(f"err symlink {node}/f {node}/abs OK")
    assert os.readlink(host / "abs") == f"{node}/f"
    verdict = fstl(f"verify {node}/abs 700 -s 5")
    if not verdict.startswith("fstl: PASS") and verdict.endswith("errno=138"):
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


def test_virtiofs_hardlink(work: Tuple[Path, str]) -> None:
    """``ln`` makes a second name of the same file."""
    host, node = work
    (host / "a").write_bytes(b"linked")
    out = run(f"ln {node}/a {node}/b")
    assert "failed" not in out, out
    assert (host / "a").stat().st_ino == (host / "b").stat().st_ino
    assert int(fstl_pass(f"stat {node}/b")["nlink"]) == 2
    assert _ino(f"{node}/a") == _ino(f"{node}/b")


# Open files


def test_virtiofs_unlink_open(work: Tuple[Path, str]) -> None:
    """An unlinked file stays readable through its descriptor (POSIX)."""
    _, node = work
    _tool(f"unlinkopen {node}")


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason=SEEK_BUG,
)
def test_virtiofs_seek_cur(work: Tuple[Path, str]) -> None:
    """lseek(SEEK_CUR) is relative to the current offset.

    POSIX lseek(): "If whence is SEEK_CUR, the file offset shall be set
    to its current location plus offset."
    """
    _, node = work
    _tool(f"seekcur {node}", r"SEEK_CUR=0 errno=\d+")


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c: fuse_poll_setup() returns the ENOSYS of a "
    "server without FUSE_POLL (virtiofsd): poll() reports POLLERR",
)
def test_virtiofs_poll_regular(work: Tuple[Path, str]) -> None:
    """A regular file is always ready.

    POSIX poll(): "Regular files shall always poll TRUE for reading and
    writing."
    """
    _, node = work
    _tool(f"pollreg {node}", r"revents=8")


def _held_deleted(path: str) -> int:
    """Count the deleted files under a share that are still open.

    :param path: host path of the share
    :return: descriptors of any process naming a deleted file there
    """
    count = 0
    for fd in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            name = os.readlink(fd)
        except OSError:
            continue
        count += name.startswith(path + "/") and name.endswith(" (deleted)")
    return count


@pytest.mark.xfail(
    strict=True,
    raises=KnownBugError,
    reason="fs/fuse/fuse.c never sends FUSE_FORGET: the server keeps every "
    "looked up file open, so a removed file's space is not freed until "
    "umount",
)
def test_virtiofs_unlink_frees_space(work: Tuple[Path, str]) -> None:
    """A removed file that nobody has open is released by the host.

    POSIX unlink(): "When the file's link count becomes 0 and no process
    has a reference to the file [...], the space occupied by the file
    shall be freed".
    """
    host, node = work
    for i in range(10):
        (host / f"f{i}").write_bytes(b"z" * 65536)
        fstl_pass(f"stat {node}/f{i}")
        run(f"rm {node}/f{i}")
        assert not (host / f"f{i}").exists()
    time.sleep(1)
    held = _held_deleted(str(host))
    if held == 10:
        raise KnownBugError(f"{held} removed files still open in virtiofsd")
    assert held == 0, f"{held} removed files still open"
