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

"""virtio 9P (v9fs) file system tests.

QEMU exports the host directory ``build/v9fs/<target>`` (``-fsdev local``,
``security_model=none``) with mount tag ``tlshare``; the node mounts it
at ``/mnt/v9fs``. Each test works in its own directory ``tl/t<hash>``,
created empty on the host, and checks the host side directly. The
loadable programs of the build (``elftl``, ``elfsym``, ``elfproc``) are
copied to ``bin/``, which is the node's ``PATH``.
"""

import hashlib
import os
import re
import shutil
import stat
import struct
import time
from pathlib import Path
from typing import Iterator, Optional, Tuple

import pytest
from _fs_common import (
    VERDICT_RE,
    core,
    fields,
    fstl,
    fstl_pass,
    kv,
    pattern,
    run,
    verdict_of,
)

MNT = "/mnt/v9fs"
TAG = "tlshare"
OPTS = f"trans=virtio,tag={TAG}"
V9FS_MAGIC = 0x01021997
ELF_PROGS = ("elftl", "elfsym", "elfproc")

EXCL_BUG = (
    "fs/v9fs/v9fs.c: v9fs_vfs_open() opens an existing file with Tlopen "
    "even for O_CREAT|O_EXCL; the server drops O_CREAT, so the open "
    "succeeds instead of failing with EEXIST"
)
QID_TYPE_BUG = (
    "fs/v9fs/client.c:1883: v9fs_client_walk_impl() turns every partial "
    "walk (Rwalk with nwqid < nwname) into ENOENT without looking at the "
    "type of the last qid: a file used as a directory gives ENOENT, not "
    "ENOTDIR"
)
SEEK_BUG = (
    "fs/v9fs/v9fs.c: v9fs_vfs_seek() returns a negative resulting offset "
    "as the error code, so lseek(fd, -1, SEEK_SET) fails with errno 1 "
    "(EPERM) instead of EINVAL"
)
APPEND_BUG = (
    "fs/v9fs/v9fs.c: O_APPEND only sets f_pos at open; writes use f_pos, "
    "so after a seek the file offset is wrong (POSIX: each write first "
    "moves the offset to the end of the file)"
)
WALK_BUG = (
    "fs/v9fs/client.c: v9fs_client_walk() sends all path elements in one "
    "Twalk; 9P allows at most 16 (MAXWELEM), so paths with more than 16 "
    "elements below the mount fail with EINVAL"
)
TRANS_ERRNO_BUG = (
    "fs/v9fs/transport.c:107: v9fs_transport_create() returns ENOENT for "
    "a trans= value that is not in g_transport_ops_map; the Linux 9P "
    "client returns EINVAL"
)
TAG_ERRNO_BUG = (
    "fs/v9fs/virtio_9p.c:204: virtio_9p_create() returns ENODEV whenever "
    "virtio_register_driver() bound no device: the tag of no device "
    "(virtio_9p_probe() fails at virtio_9p.c:400; Linux 9P virtio "
    "transport: ENOENT) or a tag that is mounted (the bound device is "
    "skipped at drivers/virtio/virtio.c:427; Linux: EBUSY)"
)
PCI_RESET_BUG = (
    "drivers/virtio/virtio-pci.c: virtio_pci_reset_device() calls "
    "set_features(VIRTIO_CONFIG_STATUS_RESET) instead of set_status(), so "
    "the device is never reset; after umount the next probe sets up new "
    "queues on a running device and QEMU stops on a malformed request"
)
OFFSET_BUG = (
    "fs/v9fs/client.c:1253: v9fs_client_convertdir() stores the opaque "
    "64-bit 9P directory offset in an off_t (struct v9fs_vfs_dirent_s "
    "offset, fs/v9fs/v9fs.c:78; Treaddir argument, client.c:1140); "
    "without CONFIG_FS_LARGEFILE (32-bit off_t) the offset of the last "
    "entry is truncated and the next Treaddir fails, so readdir() "
    "reports an error at the end of the directory"
)
SPAWN_SIGIGN_BUG = (
    "sched/task/task_start.c:83: nxtask_start() gives every new task "
    "the default action for all signals (nxsig_default_initialize(), "
    "sched/signal/sig_default.c:615), and exec_module() "
    "(binfmt/binfmt_execmodule.c) never copies the signals the caller "
    "ignores (only fork() does: nxsig_dupactions(), "
    "sched/task/task_fork.c:479), so a signal the caller of "
    "posix_spawn() ignores is at SIG_DFL in the child"
)
SPAWN_CLOEXEC_BUG = (
    "sched/task/task_spawnparms.c:374: spawn_file_is_duplicateable() "
    "gives the child a descriptor with FD_CLOEXEC if a dup2 file action "
    "reads it; fdlist_copy() installs it without the flag "
    "(fs/inode/fs_files.c:869) and spawn_file_actions() "
    "(task_spawnparms.c:287) does not close it after the actions, so it "
    "stays open in the new process"
)
UNLINK_DIR_BUG = (
    "fs/v9fs/v9fs.c:791: v9fs_vfs_unlink() sends Tunlinkat without "
    "checking the file type and returns the server's error EISDIR; POSIX "
    "unlink() fails with [EPERM] for a directory"
)


class MountErrnoError(Exception):
    """A failed mount returned the errno of a known upstream bug."""


def _share_root() -> Path:
    """Return the host directory QEMU exports as ``tlshare`` (``tlfs``).

    :return: path, a relative path resolved against the QEMU working
     directory (NTFC uses the build directory for kernel builds)
    """
    args = str(core().conf.exec_args)
    found = re.search(r"-fsdev\s+local,id=tlfs,\S*?path=([^,\s]+)", args)
    assert found, f"no -fsdev path in {args!r}"
    cwd = Path(str(core().conf.exec_cwd or "."))
    return (cwd / found.group(1)).resolve()


def _mounted() -> bool:
    """Tell whether the share is mounted on the node.

    :return: True if ``mount`` lists ``/mnt/v9fs`` as v9fs
    """
    return f"{MNT} type v9fs" in run("mount")


def _mount() -> None:
    """Mount the share with the default options."""
    out = run(f"mount -t v9fs -o {OPTS} {MNT}")
    assert "failed" not in out, out
    assert _mounted()


def _umount() -> None:
    """Unmount the share."""
    out = run(f"umount {MNT}")
    assert "failed" not in out, out
    assert not _mounted()


def _mount_fails(data: str, expect: str, known: str = "") -> None:
    """Require a mount to fail with an errno; the share stays mounted.

    :param data: mount options
    :param expect: errno name the mount must fail with
    :param known: errno name of a known bug: ``MountErrnoError`` is
     raised for it instead of failing the assertion
    """
    verdict = fstl(f"mount v9fs /mnt/bad {data} {expect}")
    assert _mounted()
    _mount_verdict(verdict, expect, known)


def _mount_verdict(verdict: str, expect: str, known: str) -> None:
    """Check the verdict of a mount that must fail.

    :param verdict: ``fstl mount`` verdict line
    :param expect: errno name the mount must fail with
    :param known: errno name of a known bug: ``MountErrnoError`` is
     raised for it instead of failing the assertion
    """
    if known and verdict == (
        f"fstl: FAIL mount v9fs errno={known} want={expect}"
    ):
        raise MountErrnoError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict


@pytest.fixture(scope="module")
def share() -> Path:
    """Empty the shared host directory and install the test programs.

    :return: host path of the share
    """
    root = _share_root()
    assert root.is_dir(), f"{root} missing (testenv/v9fs.sh start)"
    if _mounted():
        run(f"umount {MNT}")
    for child in root.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    (root / "tl").mkdir()
    (root / "bin").mkdir()
    bindir = Path(str(core().conf.elf_path)).parent / "bin"
    for prog in ELF_PROGS:
        if (bindir / prog).is_file():
            shutil.copy(bindir / prog, root / "bin" / prog)
    return root


@pytest.fixture(autouse=True)
def mounted(share: Path) -> Iterator[None]:
    """Mount the share before each test if it is not mounted.

    :param share: host path of the share
    """
    if not _mounted():
        _mount()
    yield


@pytest.fixture
def work(request: pytest.FixtureRequest, share: Path) -> Tuple[Path, str]:
    """Create an empty work directory for the test on the host.

    The name is short: NAME_MAX of the node is 32.

    :param request: pytest request
    :param share: host path of the share
    :return: host path and node path of the directory
    """
    name = "t" + hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:10]
    host = share / "tl" / name
    if host.exists():
        shutil.rmtree(host)
    host.mkdir()
    return host, f"{MNT}/tl/{name}"


def _skip_remount() -> None:
    """Skip a test that unmounts the share where umount breaks the node."""
    if kv("CONFIG_DRIVERS_VIRTIO_PCI"):
        pytest.skip(PCI_RESET_BUG)


def _xfail_readdir_off_t(request: pytest.FixtureRequest) -> None:
    """Expect readdir to fail at the end of a directory with 32-bit off_t.

    :param request: pytest request
    """
    if not kv("CONFIG_FS_LARGEFILE"):
        request.applymarker(pytest.mark.xfail(strict=True, reason=OFFSET_BUG))


def _elf(share: Path, prog: str) -> None:
    """Skip the test if a loadable program was not built.

    :param share: host path of the share
    :param prog: program name
    """
    if not (share / "bin" / prog).is_file():
        pytest.skip(f"{prog} is not built as a loadable module")


def _prog(cmd: str, regex: str, timeout: int = 30) -> str:
    """Run a program from NSH and return its verdict line.

    :param cmd: command line
    :param regex: verdict line pattern
    :param timeout: seconds to wait for the prompt
    :return: verdict line, empty if there is none
    """
    return verdict_of(run(cmd, timeout), regex)


def _ino(path: str) -> int:
    """Return the node's ``st_ino`` of a path (``fstl stat``).

    :param path: node path
    :return: inode number
    """
    return int(fstl_pass(f"stat {path}")["ino"])


# Mount


def test_v9fs_mount_umount(work: Tuple[Path, str]) -> None:
    """Unmount and mount the share; a host file is readable after."""
    _skip_remount()
    host, node = work
    (host / "probe.txt").write_text("mounted again\n")
    out = run(f"umount {MNT}")
    assert "failed" not in out, out
    assert not _mounted()
    _mount()
    assert "mounted again" in run(f"cat {node}/probe.txt")


@pytest.mark.parametrize(
    "opts",
    [
        pytest.param(f"tag={TAG},trans=virtio", id="tag-first"),
        pytest.param(f"trans=virtio,tag={TAG},msize=16384", id="tag-middle"),
        pytest.param(f"trans=virtio,msize=32768,tag={TAG}", id="tag-last"),
        pytest.param(f"trans=virtio,tag={TAG},", id="trailing-comma"),
        pytest.param(
            f"uname=nuttx,trans=virtio,aname=/,tag={TAG}", id="uname-aname"
        ),
    ],
)
def test_v9fs_mount_options(work: Tuple[Path, str], opts: str) -> None:
    """Mount with the tag at any position and extra options."""
    _skip_remount()
    host, node = work
    (host / "probe.txt").write_text(f"opts {opts}\n")
    _umount()
    fstl_pass(f"mount v9fs {MNT} {opts} OK")
    assert f"opts {opts}" in run(f"cat {node}/probe.txt")
    fstl_pass(f"write {node}/data.bin 200000 -s 5 -b 65536")
    assert (host / "data.bin").read_bytes() == pattern(0, 200000, 5)


# Mount errors


@pytest.mark.parametrize(
    "data,known",
    [
        pytest.param("trans=virtio", "", id="no-tag"),
        pytest.param(
            f"trans=nosuch,tag={TAG}",
            "ENOENT",
            id="unknown-trans",
            marks=pytest.mark.xfail(
                strict=True, reason=TRANS_ERRNO_BUG, raises=MountErrnoError
            ),
        ),
    ],
)
def test_v9fs_mount_bad_options(data: str, known: str) -> None:
    """Mount without a tag or with an unknown transport fails with EINVAL.

    No standard covers 9P mount options; the errnos are those of the
    Linux 9P client: no device name (tag) and an unknown ``trans=``
    both give EINVAL.
    """
    _mount_fails(data, "EINVAL", known)


def test_v9fs_mount_long_uname(work: Tuple[Path, str]) -> None:
    """A uname= value of 40 characters mounts the share.

    No standard covers 9P mount options; the limit is that of the
    protocol.  9P2000.L: "size[4] Tattach tag[2] fid[4] afid[4]
    uname[s] aname[s] n_uname[4]"; 9P intro: "The notation string[s]
    (using a literal s character) is shorthand for s[2] followed by s
    bytes of UTF-8 text", so a name of up to 65535 bytes is valid.
    """
    _skip_remount()
    host, node = work
    (host / "probe.txt").write_text("long uname\n")
    _umount()
    fstl_pass(f"mount v9fs {MNT} {OPTS},uname={'u' * 40} OK")
    assert "long uname" in run(f"cat {node}/probe.txt")


@pytest.mark.xfail(strict=True, reason=TAG_ERRNO_BUG, raises=MountErrnoError)
@pytest.mark.parametrize("then", ["use", "remount"])
def test_v9fs_mount_busy_tag(work: Tuple[Path, str], then: str) -> None:
    """A second mount of the mounted tag fails with EBUSY.

    EBUSY is the errno of the Linux 9P virtio transport for a tag in
    use (no standard covers it).  The share stays usable (``use``) and
    can be unmounted and mounted again (``remount``).
    """
    if then == "remount":
        _skip_remount()
    host, node = work
    (host / "probe.txt").write_text("busy\n")
    verdict = fstl(f"mount v9fs /mnt/again {OPTS} EBUSY")
    assert _mounted()
    if then == "remount":
        _umount()
        _mount()
    assert "busy" in run(f"cat {node}/probe.txt")
    _mount_verdict(verdict, "EBUSY", "ENODEV")


@pytest.mark.xfail(strict=True, reason=TAG_ERRNO_BUG, raises=MountErrnoError)
@pytest.mark.parametrize("state", ["mounted", "unmounted"])
def test_v9fs_mount_wrong_tag(work: Tuple[Path, str], state: str) -> None:
    """A tag no device has fails with ENOENT; the share still works.

    ENOENT is the errno of the Linux 9P virtio transport for a tag no
    device has (no standard covers it).  With the share mounted, or
    unmounted before and mounted after the failed mount.
    """
    if state == "unmounted":
        _skip_remount()
    host, node = work
    (host / "probe.txt").write_text("after wrong tag\n")
    if state == "unmounted":
        _umount()
    verdict = fstl("mount v9fs /mnt/bad trans=virtio,tag=nosuch ENOENT")
    if state == "unmounted":
        _mount()
    assert _mounted()
    assert "after wrong tag" in run(f"cat {node}/probe.txt")
    fstl_pass(f"write {node}/after.bin 100000 -s 9")
    assert (host / "after.bin").read_bytes() == pattern(0, 100000, 9)
    _mount_verdict(verdict, "ENOENT", "ENODEV")


# Data


def test_v9fs_shell_text(work: Tuple[Path, str]) -> None:
    """``echo``/``cat`` text files written on either side."""
    host, node = work
    run(f"echo node text > {node}/n.txt")
    assert (host / "n.txt").read_text() == "node text\n"
    (host / "h.txt").write_text("host text\n")
    assert "host text" in run(f"cat {node}/h.txt")


def test_v9fs_write_small(work: Tuple[Path, str]) -> None:
    """The node writes 1000 pattern bytes; the host reads them."""
    host, node = work
    fstl_pass(f"write {node}/small.bin 1000 -s 1")
    assert (host / "small.bin").read_bytes() == pattern(0, 1000, 1)
    fstl_pass(f"verify {node}/small.bin 1000 -s 1")


def test_v9fs_large_node_to_host(work: Tuple[Path, str]) -> None:
    """The node writes 5 MiB (many msize-limited requests)."""
    host, node = work
    size = 5 * 1024 * 1024
    fstl_pass(f"write {node}/big.bin {size} -s 2 -b 65536", timeout=300)
    assert (host / "big.bin").read_bytes() == pattern(0, size, 2)
    fstl_pass(f"verify {node}/big.bin {size} -s 2 -b 65536", timeout=300)


def test_v9fs_large_host_to_node(work: Tuple[Path, str]) -> None:
    """The host writes 5 MiB plus an odd tail; the node reads it."""
    host, node = work
    size = 5 * 1024 * 1024 + 4099
    (host / "big.bin").write_bytes(pattern(0, size, 3))
    fstl_pass(f"verify {node}/big.bin {size} -s 3 -b 20000", timeout=300)


def test_v9fs_append_reopen(work: Tuple[Path, str]) -> None:
    """Data appended by reopening at the end continues the file."""
    host, node = work
    fstl_pass(f"write {node}/a.bin 3000 -s 4")
    fstl_pass(f"write {node}/a.bin 5000 -s 4 -a")
    assert (host / "a.bin").read_bytes() == pattern(0, 8000, 4)


def test_v9fs_pread_pwrite(work: Tuple[Path, str]) -> None:
    """pread/pwrite keep the offset; lseek; past-end reads; holes."""
    host, node = work
    fstl_pass(f"pio {node}/pio.bin")
    data = (host / "pio.bin").read_bytes()
    assert len(data) == 10004
    assert data[:1000] == pattern(0, 1000)
    assert data[1000:1100] == b"\xa5" * 100
    assert data[4096:8192] == bytes(4096)


@pytest.mark.xfail(strict=True, reason=SEEK_BUG)
def test_v9fs_lseek_negative(work: Tuple[Path, str]) -> None:
    """lseek() to a negative offset fails with EINVAL."""
    host, node = work
    (host / "f").write_bytes(b"x" * 100)
    fstl_pass(f"err seekneg {node}/f EINVAL")


def test_v9fs_truncate(work: Tuple[Path, str]) -> None:
    """Shrink and extend with ftruncate, truncate(), O_TRUNC."""
    host, node = work
    fstl_pass(f"trunc {node}/t.bin")
    assert (host / "t.bin").stat().st_size == 0


@pytest.mark.xfail(strict=True, reason=APPEND_BUG)
def test_v9fs_append(work: Tuple[Path, str]) -> None:
    """O_APPEND writes land at the end and move the offset there."""
    host, node = work
    fstl_pass(f"append {node}/ap.bin")
    assert (host / "ap.bin").read_bytes() == pattern(0, 1500)


def test_v9fs_fsync(work: Tuple[Path, str]) -> None:
    """fsync/fdatasync succeed; the host sees the data."""
    host, node = work
    fstl_pass(f"sync {node}/s.bin")
    assert (host / "s.bin").read_bytes() == pattern(0, 65536)


# Name space


def test_v9fs_mkdir_rmdir(work: Tuple[Path, str]) -> None:
    """``mkdir``/``rmdir`` from NSH show up on the host."""
    host, node = work
    run(f"mkdir {node}/newdir")
    assert (host / "newdir").is_dir()
    run(f"rmdir {node}/newdir")
    assert not (host / "newdir").exists()


def test_v9fs_nested_dirs(work: Tuple[Path, str]) -> None:
    """A file 16 path elements below the mount point (12 nested)."""
    host, node = work
    fstl_pass(f"deep {node}/n 12")
    leaf = host / "n" / Path(*(["d"] * 12)) / "f"
    assert leaf.read_bytes() == pattern(0, 1000, 12)


@pytest.mark.xfail(strict=True, reason=WALK_BUG)
def test_v9fs_deep_path(work: Tuple[Path, str]) -> None:
    """A file 18 path elements below the mount point."""
    host, node = work
    fstl_pass(f"deep {node}/n 14")
    leaf = host / "n" / Path(*(["d"] * 14)) / "f"
    assert leaf.read_bytes() == pattern(0, 1000, 14)


def test_v9fs_rename_file(work: Tuple[Path, str]) -> None:
    """``mv`` of a file keeps its data and inode."""
    host, node = work
    (host / "old.bin").write_bytes(pattern(0, 3000, 6))
    ino = _ino(f"{node}/old.bin")
    run(f"mv {node}/old.bin {node}/new.bin")
    assert not (host / "old.bin").exists()
    assert (host / "new.bin").read_bytes() == pattern(0, 3000, 6)
    assert _ino(f"{node}/new.bin") == ino


def test_v9fs_rename_dir(work: Tuple[Path, str]) -> None:
    """``mv`` of a directory with contents to another directory."""
    host, node = work
    (host / "src" / "sub").mkdir(parents=True)
    (host / "src" / "sub" / "f").write_bytes(pattern(0, 500, 7))
    (host / "dst").mkdir()
    fstl_pass(f"err rename {node}/src {node}/dst/moved OK")
    assert not (host / "src").exists()
    assert (host / "dst/moved/sub/f").read_bytes() == pattern(0, 500, 7)


def test_v9fs_rename_replace(work: Tuple[Path, str]) -> None:
    """rename() onto an existing file replaces it."""
    host, node = work
    (host / "a").write_bytes(b"new contents")
    (host / "b").write_bytes(b"old")
    fstl_pass(f"err rename {node}/a {node}/b OK")
    assert not (host / "a").exists()
    assert (host / "b").read_bytes() == b"new contents"


def test_v9fs_rename_hardlink(work: Tuple[Path, str]) -> None:
    """rename() between two links of one file does nothing (POSIX)."""
    host, node = work
    (host / "a").write_bytes(b"linked")
    os.link(host / "a", host / "b")
    assert _ino(f"{node}/a") == _ino(f"{node}/b")
    fstl_pass(f"err rename {node}/a {node}/b OK")
    assert (host / "a").read_bytes() == b"linked"
    assert (host / "b").read_bytes() == b"linked"


def test_v9fs_unlink(work: Tuple[Path, str]) -> None:
    """``rm`` of a file removes it on the host."""
    host, node = work
    (host / "gone").write_bytes(b"x")
    run(f"rm {node}/gone")
    assert not (host / "gone").exists()


def test_v9fs_readdir_large(
    request: pytest.FixtureRequest, work: Tuple[Path, str]
) -> None:
    """600 entries: all listed once, the end is not an error."""
    _xfail_readdir_off_t(request)
    host, node = work
    for i in range(600):
        (host / f"entry_with_a_long_name_{i:04d}").write_bytes(b"")
    fstl_pass(f"ls -q -n 600 {node}", timeout=180)


def test_v9fs_readdir_entries(
    request: pytest.FixtureRequest, work: Tuple[Path, str]
) -> None:
    """Names, types and d_ino of a mixed directory."""
    _xfail_readdir_off_t(request)
    host, node = work
    (host / "file").write_bytes(b"12345")
    (host / "dir").mkdir()
    (host / "link").symlink_to("file")
    out = run(f"fstl ls -n 3 {node}")
    assert verdict_of(out).startswith("fstl: PASS ls n=3"), out
    ents = {
        name: fields(rest)
        for name, rest in re.findall(r"fstl: ent (\S+) ([^\r\n]*)", out)
    }
    assert set(ents) == {"file", "dir", "link"}
    assert ents["file"]["type"] == "8" and ents["file"]["size"] == "5"
    assert ents["dir"]["type"] == "4"
    assert ents["link"]["type"] == "10"
    inos = {ent["d_ino"] for ent in ents.values()}
    assert len(inos) == 3 and "0" not in inos


def test_v9fs_inode_numbers(work: Tuple[Path, str]) -> None:
    """st_ino: stable, distinct per file, shared by hard links."""
    host, node = work
    for name in ("a", "b", "c"):
        (host / name).write_bytes(name.encode())
    os.link(host / "c", host / "c2")
    inos = {name: _ino(f"{node}/{name}") for name in ("a", "b", "c", "c2")}
    assert len({inos["a"], inos["b"], inos["c"]}) == 3
    assert inos["c"] == inos["c2"]
    assert _ino(f"{node}/a") == inos["a"]
    assert _ino(node) not in inos.values()


def test_v9fs_stat_fields(work: Tuple[Path, str]) -> None:
    """The stat size, mode, times, links and owner match the host."""
    host, node = work
    path = host / "s.bin"
    path.write_bytes(b"y" * 12345)
    path.chmod(0o640)
    os.utime(path, (1500000000, 1600000000))
    st = path.stat()
    got = fstl_pass(f"stat {node}/s.bin")
    assert int(got["size"]) == 12345
    assert int(got["mode"], 8) == st.st_mode
    assert int(got["mtime"]) == 1600000000
    assert int(got["atime"]) == 1500000000
    assert int(got["nlink"]) == st.st_nlink
    assert int(got["uid"]) == st.st_uid and int(got["gid"]) == st.st_gid
    dirst = fstl_pass(f"stat {node}")
    assert stat.S_ISDIR(int(dirst["mode"], 8))


def test_v9fs_statfs(share: Path) -> None:
    """The statfs fields describe the host file system.

    The server may report larger blocks (a multiple of the host block
    size, up to msize) with the total size kept.
    """
    got = fstl_pass(f"statfs {MNT}")
    vfs = os.statvfs(share)
    bsize = int(got["bsize"])
    assert int(got["type"], 16) == V9FS_MAGIC
    assert bsize % vfs.f_bsize == 0
    assert abs(bsize * int(got["blocks"]) - vfs.f_bsize * vfs.f_blocks) < bsize
    assert int(got["namelen"]) == vfs.f_namemax


@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("600", id="600"),
        pytest.param("644", id="644"),
        pytest.param("755", id="755"),
    ],
)
def test_v9fs_chmod(work: Tuple[Path, str], mode: str) -> None:
    """chmod() sets the permission bits on the host."""
    host, node = work
    (host / "m").write_bytes(b"")
    fstl_pass(f"chmod {node}/m {mode}")
    assert stat.S_IMODE((host / "m").stat().st_mode) == int(mode, 8)


def test_v9fs_utimens(work: Tuple[Path, str]) -> None:
    """utimens() sets atime and mtime on the host."""
    host, node = work
    (host / "t").write_bytes(b"")
    fstl_pass(f"utime {node}/t 1000000000")
    assert int((host / "t").stat().st_mtime) == 1000000000


def test_v9fs_symlink(work: Tuple[Path, str]) -> None:
    """symlink() makes a host symlink; readlink, open and unlink use it."""
    host, node = work
    (host / "f").write_bytes(pattern(0, 1000, 9))
    fstl_pass(f"err symlink f {node}/lnk OK")
    assert (host / "lnk").is_symlink()
    assert os.readlink(host / "lnk") == "f"
    out = run(f"fstl err readlink {node}/lnk OK")
    assert verdict_of(out).startswith("fstl: PASS"), out
    assert re.search(r"^fstl: link len=1 target=f\s*$", out, re.M), out
    fstl_pass(f"verify {node}/lnk 1000 -s 9")
    assert _ino(f"{node}/lnk") == _ino(f"{node}/f")
    fstl_pass(f"err symlink f {node}/f EEXIST")
    fstl_pass(f"err unlink {node}/lnk OK")
    assert not os.path.lexists(host / "lnk")
    assert (host / "f").read_bytes() == pattern(0, 1000, 9)


def test_v9fs_open_nofollow(work: Tuple[Path, str]) -> None:
    """open(O_NOFOLLOW) of a symbolic link fails with ELOOP, 20 times.

    POSIX open(): "[ELOOP] O_NOFOLLOW was specified and the path
    argument names a symbolic link."  The target still opens.
    """
    host, node = work
    (host / "f").write_bytes(pattern(0, 1000, 9))
    os.symlink("f", host / "lnk")
    for _ in range(20):
        fstl_pass(f"err nofollow {node}/lnk ELOOP")
    fstl_pass(f"err nofollow {node}/f OK")
    fstl_pass(f"verify {node}/lnk 1000 -s 9")


def test_v9fs_open_nofollow_umount(work: Tuple[Path, str]) -> None:
    """The share unmounts after 20 failed open(O_NOFOLLOW) of a link.

    POSIX open(): "[ELOOP] O_NOFOLLOW was specified and the path
    argument names a symbolic link."  The failed opens hold nothing, so
    umount() does not fail with EBUSY.
    """
    _skip_remount()
    host, node = work
    (host / "f").write_bytes(pattern(0, 1000, 9))
    os.symlink("f", host / "lnk")
    for _ in range(20):
        fstl_pass(f"err nofollow {node}/lnk ELOOP")
    fstl_pass(f"umount {MNT} OK")
    assert not _mounted()
    _mount()
    fstl_pass(f"verify {node}/lnk 1000 -s 9")


def test_v9fs_umount_inside(work: Tuple[Path, str]) -> None:
    """umount() of a directory inside the share fails with EINVAL.

    POSIX has no umount; Linux umount(2): "[EINVAL] target is not a
    mount point."  The share stays mounted and usable.
    """
    host, node = work
    (host / "d").mkdir()
    fstl_pass(f"umount {node}/d EINVAL")
    fstl_pass(f"umount {node} EINVAL")
    assert _mounted()
    fstl_pass(f"err stat {node}/d OK")


ERRNO_CASES = [
    ("open-missing", "open", "nope", None, "ENOENT", None),
    ("stat-missing", "stat", "nope", None, "ENOENT", None),
    ("unlink-missing", "unlink", "nope", None, "ENOENT", None),
    ("rename-missing", "rename", "nope", "z", "ENOENT", None),
    ("creat-no-parent", "creat", "nodir/x", None, "ENOENT", None),
    ("mkdir-exists-dir", "mkdir", "d", None, "EEXIST", None),
    ("mkdir-exists-file", "mkdir", "f", None, "EEXIST", None),
    ("rmdir-not-empty", "rmdir", "d", None, "ENOTEMPTY|EEXIST", None),
    ("rmdir-file", "rmdir", "f", None, "ENOTDIR", None),
    ("rename-dir-to-file", "rename", "d", "f", "ENOTDIR", None),
    ("mkdir-below-file", "mkdir", "f/x", None, "ENOTDIR", None),
    ("unlink-dir", "unlink", "d", None, "EPERM", UNLINK_DIR_BUG),
    ("rename-file-to-dir", "rename", "f", "d", "EISDIR", None),
    ("rename-into-self", "rename", "d", "d/sub", "EINVAL", None),
    ("excl-exists", "excl", "f", None, "EEXIST", EXCL_BUG),
    ("wronly-dir", "wronly", "d", None, "EISDIR", None),
    ("opendir-file", "opendir", "f", None, "ENOTDIR", None),
    ("open-below-file", "open", "f/x", None, "ENOTDIR", QID_TYPE_BUG),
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
                [pytest.mark.xfail(strict=True, reason=bug)] if bug else []
            ),
        )
        for case, op, path, path2, expect, bug in ERRNO_CASES
    ],
)
def test_v9fs_errno(
    work: Tuple[Path, str],
    op: str,
    path: str,
    path2: Optional[str],
    expect: str,
) -> None:
    """Failing calls return the POSIX errno and change nothing."""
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


def test_v9fs_concurrent_threads(work: Tuple[Path, str]) -> None:
    """Two threads write and read back their own files at once."""
    host, node = work
    size = 1024 * 1024
    fstl_pass(f"conc {node} 2 {size}", timeout=300)
    for i in range(2):
        data = (host / f"conc{i}.bin").read_bytes()
        assert data == pattern(0, size, i + 1)


def test_v9fs_concurrent_tasks(work: Tuple[Path, str]) -> None:
    """Two background tasks write their own files at once."""
    host, node = work
    size = 2 * 1024 * 1024
    out = ""
    for i in (1, 2):
        ret = core().sendCommandReadUntilPattern(
            f"fstl write {node}/task{i}.bin {size} -s {10 + i} &",
            pattern=r"fstl \[\d+:\d+\]",
            timeout=30,
        )
        out += str(ret.output)
    deadline = time.monotonic() + 300
    while len(re.findall(VERDICT_RE, out)) < 2:
        assert time.monotonic() < deadline, out
        ret = core().readUntilPattern(pattern=VERDICT_RE, timeout=60)
        out += str(ret.output)
    assert re.findall(VERDICT_RE, out) == ["PASS", "PASS"], out
    for i in (1, 2):
        data = (host / f"task{i}.bin").read_bytes()
        assert data == pattern(0, size, 10 + i)


def test_v9fs_remount_persistence(work: Tuple[Path, str]) -> None:
    """Files and directories written before umount are there after."""
    _skip_remount()
    host, node = work
    out = run(f"mkdir {node}/keep")
    assert "failed" not in out, out
    assert (host / "keep").is_dir()
    fstl_pass(f"write {node}/keep/p.bin 70000 -s 8")
    _umount()
    assert (host / "keep" / "p.bin").read_bytes() == pattern(0, 70000, 8)
    _mount()
    fstl_pass(f"verify {node}/keep/p.bin 70000 -s 8")
    assert "p.bin" in run(f"ls {node}/keep")


def test_v9fs_getpath(work: Tuple[Path, str]) -> None:
    """fcntl(F_GETPATH) returns the path of an open file."""
    host, node = work
    (host / "sub").mkdir()
    (host / "sub" / "file.txt").write_bytes(b"")
    fstl_pass(f"path {node}/sub/file.txt")


@pytest.mark.dep_config("CONFIG_FS_RAMMAP")
def test_v9fs_msync_readonly(work: Tuple[Path, str]) -> None:
    """msync(MS_SYNC) of a read-only shared mapping of a v9fs file.

    The file is open ``O_RDONLY`` and mapped ``PROT_READ``,
    ``MAP_SHARED``.  POSIX msync(): "The msync() function shall write
    all modified data to permanent storage locations, if any"; "Upon
    successful completion, msync() shall return 0"; none of its errors
    applies.  The host file is unchanged.
    """
    host, node = work
    data = pattern(0, 4096)
    (host / "m.bin").write_bytes(data)
    fstl_pass(f"msyncro {node}/m.bin")
    assert (host / "m.bin").read_bytes() == data


# Programs run from the share


def test_v9fs_elf_args(share: Path) -> None:
    """A loadable program run by path gets its arguments."""
    _elf(share, "elftl")
    verdict = _prog(f"{MNT}/bin/elftl args one two three", r"elftl: \S+.*")
    assert verdict == "elftl: PASS argc=5 args=one,two,three"


def test_v9fs_elf_exit_status(share: Path) -> None:
    """posix_spawn() of a program returns its exit status."""
    _elf(share, "elftl")
    fstl_pass(f"exec {MNT}/bin/elftl 7 exit 7")
    fstl_pass(f"exec {MNT}/bin/elftl 0 exit 0")


def test_v9fs_elf_path_search(share: Path) -> None:
    """A program in PATH runs by name from NSH and posix_spawnp()."""
    _elf(share, "elftl")
    verdict = _prog("elftl args x", r"elftl: \S+.*")
    assert verdict == "elftl: PASS argc=3 args=x"
    fstl_pass("exec elftl 3 exit 3")


def test_v9fs_elf_twice(share: Path) -> None:
    """The same program file runs twice in a row."""
    _elf(share, "elftl")
    for _ in range(2):
        verdict = _prog(f"{MNT}/bin/elftl libc", r"elftl: \S+.*")
        assert verdict == "elftl: PASS libc"


def test_v9fs_elf_relocations(share: Path) -> None:
    """320 functions called through a table of relocated pointers."""
    _elf(share, "elftl")
    verdict = _prog(f"{MNT}/bin/elftl relocs", r"elftl: \S+.*")
    assert verdict == "elftl: PASS relocs n=320 sum=371040"


def test_v9fs_elf_stack_priority(share: Path) -> None:
    """Stack size and priority come from nx_stacksize/nx_priority."""
    _elf(share, "elftl")
    verdict = _prog(f"{MNT}/bin/elftl stack", r"elftl: \S+.*")
    assert verdict.startswith("elftl: PASS stack"), verdict
    got = fields(verdict)
    want = int(kv("CONFIG_TESTLAB_ELFTL_STACKSIZE"))
    assert want - 256 <= int(got["size"]) <= want
    assert int(got["prio"]) == int(kv("CONFIG_TESTLAB_ELFTL_PRIORITY"))


def _corrupt_section(data: bytes, field: str) -> bytes:
    """Return an ELF image with one section header field made invalid.

    :param data: ELF file contents (ELFCLASS32 or ELFCLASS64, little
     endian)
    :param field: ``align`` (sh_addralign 3, not a power of two) or
     ``size`` (sh_size beyond the file)
    :return: patched image
    """
    assert data[:4] == b"\x7fELF" and data[5] == 1, "not a LE ELF"
    if data[4] == 2:  # ELFCLASS64
        (shoff,) = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
        off_size, off_align, fmt = 0x20, 0x30, "<Q"
    else:
        (shoff,) = struct.unpack_from("<I", data, 0x20)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x2E)
        off_size, off_align, fmt = 0x14, 0x20, "<I"
    out = bytearray(data)
    for i in range(1, shnum):
        base = shoff + i * shentsize
        sh_type = struct.unpack_from("<I", out, base + 4)[0]
        if sh_type == 1:  # SHT_PROGBITS: a loaded section
            if field == "align":
                struct.pack_into(fmt, out, base + off_align, 3)
            else:
                struct.pack_into(fmt, out, base + off_size, len(data) * 4)
            return bytes(out)
    raise AssertionError("no PROGBITS section")


ELF_EOF_ERRNO_BUG = (
    "libs/libc/elf/elf_read.c:122: libelf_read() returns ENODATA when "
    "the file ends before the data it reads, and only the read of the "
    "ELF header turns that into ENOEXEC (libs/libc/elf/elf_init.c:140 "
    "libelf_initialize()): a section whose sh_size reaches beyond the "
    "file fails the load (binfmt/elf.c:136 elf_loadbinary()) and "
    "posix_spawn() with ENODATA; POSIX exec: [ENOEXEC] 'has an "
    "unrecognized format'"
)


@pytest.mark.parametrize(
    "field",
    [
        "align",
        pytest.param(
            "size",
            marks=pytest.mark.xfail(strict=True, reason=ELF_EOF_ERRNO_BUG),
        ),
    ],
)
def test_v9fs_elf_bad_section(share: Path, field: str) -> None:
    """A program with an invalid section header does not load.

    ELF (TIS 1.2, 1-10): sh_addralign "must be 0 or a positive,
    integral power of 2"; sh_size gives the section's size in the
    file.  POSIX posix_spawn()/exec: "[ENOEXEC] The new process image
    file has the appropriate access permission but has an unrecognized
    format".  The node keeps running: a good program still starts.
    """
    _elf(share, "elftl")
    data = (share / "bin" / "elftl").read_bytes()
    (share / "bin" / f"elfbad{field}").write_bytes(
        _corrupt_section(data, field)
    )
    fstl_pass(f"exec {MNT}/bin/elfbad{field} ENOEXEC")
    fstl_pass(f"exec {MNT}/bin/elftl 0 exit 0")


def test_v9fs_elf_cwd(share: Path, work: Tuple[Path, str]) -> None:
    """A spawned program inherits the current directory.

    ``fstl`` changes its directory to the work directory and runs
    ``elftl`` with ``posix_spawnp()``; ``elftl`` checks ``getcwd()`` and
    reads a file by a relative path.  POSIX exec: "The new process shall
    inherit at least the following attributes from the calling process
    image: ... Current working directory"; posix_spawn(): "The tracked
    working directory shall begin with the current working directory of
    the parent process".
    """
    _elf(share, "elftl")
    host, node = work
    (host / "rel.txt").write_bytes(b"tl-cwd-data")
    fstl_pass(f"cwdexec {node} elftl 0 cwd {node} rel.txt tl-cwd-data")


def test_v9fs_elf_symbols(share: Path) -> None:
    """A program that calls getpid(), gettid() and putchar() runs."""
    _elf(share, "elfsym")
    verdict = _prog(f"{MNT}/bin/elfsym", r"elfsym: \S+.*")
    assert verdict.startswith("elfsym: PASS"), verdict


# Processes started with posix_spawn() (kernel build)

PROC_RE = r"elfproc: \S+.*"


def _proc(share: Path, mode: str) -> str:
    """Run ``elfproc <mode>``, which spawns itself, and return its verdict.

    Only a kernel build loads every program as a process of its own.

    :param share: host path of the share
    :param mode: ``fds``, ``sig`` or ``argmax``
    :return: verdict line
    """
    if not kv("CONFIG_BUILD_KERNEL"):
        pytest.skip("only a kernel build starts each program as a process")
    _elf(share, "elfproc")
    path = f"{MNT}/bin/elfproc"
    return _prog(f"{path} {mode} {path}", PROC_RE, 60)


@pytest.mark.parametrize(
    "actions",
    [
        pytest.param("null", id="no-actions"),
        pytest.param(
            "actions",
            id="dup2-action",
            marks=pytest.mark.xfail(strict=True, reason=SPAWN_CLOEXEC_BUG),
        ),
    ],
)
def test_v9fs_proc_spawn_cloexec(share: Path, actions: str) -> None:
    """Descriptors with FD_CLOEXEC are closed in a spawned process.

    ``elfproc fds`` makes a pipe and a pipe with ``O_CLOEXEC`` and
    spawns itself twice; each child checks with ``fcntl(F_GETFD)`` and
    writes one byte (``k``, 107) that the parent reads back.  Without
    file actions the first pipe is open and the ``O_CLOEXEC`` one closed
    (``EBADF``); with a ``posix_spawn_file_actions_adddup2()`` of the
    ``O_CLOEXEC`` descriptor to 20, descriptor 20 is open without
    FD_CLOEXEC and the original is closed.

    POSIX posix_spawn(): "If file_actions is a null pointer, then file
    descriptors open in the calling process shall remain open in the
    child process, except for those whose FD_CLOEXEC or FD_CLOFORK flag
    is set"; with file actions, after they are done, "Any file
    descriptor that has its FD_CLOEXEC flag set shall be closed."
    posix_spawn_file_actions_adddup2(): the descriptor is duplicated "as
    if dup2(fildes, newfildes) had been called"; dup2(): "if fildes is
    not equal to fildes2, the FD_CLOEXEC and FD_CLOFORK flags associated
    with fildes2 shall be cleared".
    """
    verdict = _proc(share, "fds")
    assert verdict.startswith("elfproc: PASS fds"), verdict
    assert fields(verdict)[actions] == "0,107", verdict


def test_v9fs_proc_spawn_signals(share: Path) -> None:
    """A spawned process gets SIG_DFL for a caught signal and the mask.

    ``elfproc sig`` catches SIGUSR1, blocks SIGALRM and spawns itself;
    the child reads its action of SIGUSR1 with ``sigaction()`` and its
    mask with ``sigprocmask()``.

    POSIX posix_spawn(): "Signals set to be caught by the calling
    process shall be set to the default action in the child process.";
    "All process attributes, other than those influenced by the
    attributes set in the object referenced by attrp as specified above
    or by the file descriptor manipulations specified in file_actions,
    shall appear in the new process image as though fork() had been
    called to create a child process and then a member of the exec
    family of functions had been called by the child process".  exec:
    "The initial thread of the new process shall inherit at least the
    following attributes from the calling thread: Signal mask".
    """
    verdict = _proc(share, "sig")
    assert verdict.startswith("elfproc: PASS sig"), verdict
    assert fields(verdict)["caught"] == "default", verdict
    assert fields(verdict)["blocked"] == "yes", verdict


def test_v9fs_proc_spawn_sig_ignored(
    request: pytest.FixtureRequest, share: Path
) -> None:
    """A signal the caller ignores is ignored in a spawned process.

    ``elfproc sig`` sets SIGUSR2 to SIG_IGN and spawns itself; the child
    reads its action of SIGUSR2 with ``sigaction()``.  Without
    ``CONFIG_SIG_DEFAULT``, SIG_DFL and SIG_IGN are the same value.

    POSIX posix_spawn(): "Except for SIGCHLD, signals set to be ignored
    by the calling process image shall be set to be ignored by the child
    process, unless otherwise specified by the POSIX_SPAWN_SETSIGDEF
    flag being set in the spawn-flags attribute".
    """
    if kv("CONFIG_SIG_DEFAULT"):
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=SPAWN_SIGIGN_BUG)
        )
    verdict = _proc(share, "sig")
    assert verdict.startswith("elfproc: PASS sig"), verdict
    assert fields(verdict)["ignored"] == "ignored", verdict


def test_v9fs_proc_spawn_arg_max(share: Path) -> None:
    """Arguments and environment of {ARG_MAX} bytes reach the child.

    ``elfproc argmax`` spawns itself with an argument list and the
    environment ``TLA=1``, ``TLB=two words`` that take exactly
    ``sysconf(_SC_ARG_MAX)`` bytes, counted as NuttX documents it; the
    child checks every byte and that its environment is exactly those
    two strings.  The same lists with one byte more fail with E2BIG.

    POSIX posix_spawn(): "These strings constitute the environment for
    the new process image."; "The number of bytes available for the
    combined argument and environment lists of the child process is
    {ARG_MAX}."  exec: "[E2BIG] The number of bytes used by the new
    process image's argument list and environment list is greater than
    the system-imposed limit of {ARG_MAX} bytes."  NuttX
    (posix_spawn(), argv): the size is "counted as the bytes of the
    strings with their terminators and of the pointers to them. A
    larger list fails with E2BIG."
    """
    verdict = _proc(share, "argmax")
    arg_max = int(fields(verdict).get("max", "0"))
    assert arg_max >= 4096, verdict
    assert verdict == (
        f"elfproc: PASS argmax max={arg_max} status=0 big=E2BIG"
    ), verdict
