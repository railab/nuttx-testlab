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

"""FUSE over ``/dev/fuse``: a userspace server and its client.

``fusetl`` (``apps/fusetl``) is an in-memory FUSE server.  ``fusetl
<check>`` mounts it at ``/mnt/fuse`` from a thread of its own and checks
one behaviour; ``fusetl serve <dir> &`` serves other programs until the
file system is unmounted.  FUSE has no standard: unless a test says
otherwise, expectations are the Linux interface (fuse(4), the libfuse
API documentation).
"""

import re
from typing import Iterator

import pytest
from _fs_common import fstl, fstl_pass, kv, run, verdict_of

VERDICT_RE = r"fusetl: (PASS|FAIL) [^\r\n]*(?=[\r\n])"
MNT = "/mnt/fuse"

INIT_LEN_BUG = (
    "fs/fuse/fuse.c: fuse_init_done() fails every request with EIO unless "
    "the INIT reply has the full size of the current fuse_init_out"
)
FSYNC_BUG = (
    "fs/fuse/fuse.c: fuse_sync() returns the ENOSYS of the server; Linux "
    "treats it as success"
)
FLUSH_BUG = "fs/fuse/fuse.c: fuse_close() never sends FUSE_FLUSH"
FORGET_BUG = (
    "fs/fuse/fuse.c never sends FUSE_FORGET: the server's lookup counts "
    "only grow until umount"
)
CREATE_BUG = (
    "fs/fuse/fuse.c: fuse_open() returns the ENOSYS of FUSE_CREATE "
    "instead of using FUSE_MKNOD and FUSE_OPEN"
)
TRUNC_BUG = (
    "fs/fuse/fuse.c: fuse_open() leaves O_TRUNC in the FUSE_OPEN flags and "
    "sends no FUSE_SETATTR, though it never negotiates FUSE_ATOMIC_O_TRUNC"
)
EPERM_BUG = (
    "fs/fuse/fuse_dev.c: fuse_dev_readv() waits (EAGAIN) on a device no "
    "file system is attached to"
)
LEN_BUG = (
    "fs/fuse/fuse_dev.c: fuse_dev_writev() accepts a reply whose header "
    "length is shorter than the data written"
)
NOTIFY_BUG = (
    "fs/fuse/fuse.c: fuse_notify() returns ENOTSUP for an unknown code; "
    "Linux returns EINVAL"
)
REVENTS_BUG = (
    "fs/fuse/fuse.c: fuse_poll_wakeup() reports every requested event "
    "without asking the server which are ready"
)
POLL_NOSYS_BUG = (
    "fs/fuse/fuse.c: fuse_poll_setup() returns the ENOSYS of a server "
    "without FUSE_POLL: poll() reports POLLERR"
)
KERNEL_BUG = (
    "fs/fuse/fuse_dev.c: fuse_dev_readv()/fuse_dev_writev() copy the "
    "request and reply buffers, user addresses of the calling process, in "
    "the address space of the server process"
)
IOCTL_BUG = (
    "fs/fuse/fuse.c: fuse_ioctl() sends and expects the argument in both "
    "directions whatever _IOC_DIR() of the command says"
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_FS_FUSE_DEV"),
    pytest.mark.cmd_check("fusetl_main"),
]


class KnownBugError(Exception):
    """The check failed with the signature of a known upstream bug."""


def _check(name: str, known: str = "") -> None:
    """Run one ``fusetl`` check.

    :param name: check name
    :param known: ``KnownBugError`` is raised if the verdict detail matches
    """
    ret = pytest.product.core(0).sendCommandReadUntilPattern(
        f"fusetl {name}", pattern=VERDICT_RE, timeout=60
    )
    verdict = verdict_of(str(ret.output), VERDICT_RE)
    if known and re.fullmatch(
        rf"fusetl: FAIL {name} line=\d+ {known}", verdict
    ):
        raise KnownBugError(verdict)
    assert verdict == f"fusetl: PASS {name}", verdict


def _skip_kernel() -> None:
    """Skip where serving another process corrupts memory."""
    if kv("CONFIG_BUILD_KERNEL"):
        pytest.skip(KERNEL_BUG)


# Protocol


def test_fuse_basic() -> None:
    """Files, directories and links of a server behave like any.

    Data written is what the server holds and what is read back; rename,
    hard link, symbolic link, readdir types, removal and statfs
    (``f_type`` FUSE_SUPER_MAGIC 0x65735546, statfs(2)).
    """
    _check("basic")


def test_fuse_init() -> None:
    """FUSE_INIT comes first and nothing else before its reply.

    fuse(4): "This is the first request sent by the kernel to the daemon.
    It is used to negotiate the protocol version".  A stat() issued while
    the reply is delayed completes after it.
    """
    _check("init")


def test_fuse_header() -> None:
    """A request carries the caller's pid, uid and gid.

    fuse(4), struct fuse_in_header: "Total size of the data, including
    this header", "PID of the requesting process".
    """
    _check("header")


def test_fuse_errors() -> None:
    """The error of a reply is the errno of the system call.

    fuse(4), struct fuse_out_header: "Any error that occurred (0 if
    none)".  open, create, mkdir, unlink, rename, lookup, statfs, write,
    read, getattr and fsync.
    """
    _check("errors")


def test_fuse_umask() -> None:
    """The mode of a new file and directory has the umask applied.

    POSIX open(): "all bits in the file mode whose corresponding bit in
    the file mode creation mask is set are cleared".
    """
    _check("umask")


def test_fuse_excl() -> None:
    """O_CREAT | O_EXCL on an existing file fails with EEXIST (POSIX)."""
    _check("excl")


def test_fuse_release() -> None:
    """A dup'ed descriptor releases the file once, after both closes.

    libfuse: "Release is called when there are no more references to an
    open file".
    """
    _check("release")


def test_fuse_nonblock() -> None:
    """A non-blocking /dev/fuse: poll, EAGAIN and ENODEV after umount.

    The queued INIT request makes the descriptor readable.  With no
    request a read fails with EAGAIN.  fuse(4): "ENODEV Returned from
    read(2) and write(2) if the FUSE filesystem was unmounted."
    """
    _check("nonblock")


def test_fuse_bad_reply() -> None:
    """Replies with an unknown unique id or a short header fail.

    fuse(4): "basic mistakes, such as short replies or an incorrect
    unique value, are detected."
    """
    _check("badreply")


def test_fuse_notify() -> None:
    """An inode invalidation notification is accepted."""
    _check("notify")


def test_fuse_server_dies() -> None:
    """Closing the device fails the waiting and every later request.

    Linux fails them with ECONNABORTED or ENOTCONN ("Transport endpoint
    is not connected"); the file system can then be unmounted.
    """
    _check("abort")


def test_fuse_poll_notify() -> None:
    """poll() sleeps until the server's poll notification.

    FUSE_POLL reports nothing, then the server sends NOTIFY_POLL with the
    handle of the request (libfuse: "notify when all future IO readiness
    events occur by calling fuse_lowlevel_notify_poll()").
    """
    _check("poll")


def test_fuse_poll_ready() -> None:
    """poll() returns at once the events the server reports ready."""
    _check("pollready")


def test_fuse_ioctl() -> None:
    """A _IOWR ioctl reaches the server and its data comes back."""
    _check("ioctl")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=INIT_LEN_BUG)
def test_fuse_old_minor() -> None:
    """A server with an older minor protocol version works.

    The server speaks 7.22 and replies with its 24 byte INIT structure.
    fuse(4): "The negotiated minor version is considered to be the
    minimum of the minor versions provided by the daemon and the kernel
    and both parties should use the protocol corresponding to said minor
    version."
    """
    _check("oldminor", r"errno=5")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=FSYNC_BUG)
def test_fuse_fsync_enosys() -> None:
    """fsync() succeeds with a server that has no FSYNC.

    libfuse: "If this request is answered with an error code of ENOSYS,
    this is treated as success".
    """
    _check("fsync", r"errno=38")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=FLUSH_BUG)
def test_fuse_flush_on_close() -> None:
    """Every close() sends FUSE_FLUSH.

    libfuse: "This is called on each close() of the opened file."
    """
    _check("flush", r"flushes=0")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=FORGET_BUG)
def test_fuse_forget() -> None:
    """An unlinked file is forgotten.

    libfuse: "Calls to unlink, rmdir or rename will be followed closely
    by forget unless the file or directory is open".
    """
    _check("forget", r"lookups=\d+ forgotten=0")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=CREATE_BUG)
def test_fuse_create_enosys() -> None:
    """Without FUSE_CREATE a new file is made with MKNOD and OPEN.

    libfuse: "If this method is not implemented or under Linux kernel
    versions earlier than 2.6.15, the mknod() and open() methods will be
    called instead."
    """
    _check("mknod", r"errno=38")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=TRUNC_BUG)
def test_fuse_o_trunc() -> None:
    """O_TRUNC truncates for a server without FUSE_ATOMIC_O_TRUNC.

    libfuse: "If disabled, and an application specifies O_TRUNC, fuse
    first calls truncate() and then open() with O_TRUNC filtered out."
    """
    _check("otrunc", r"size=100")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=EPERM_BUG)
def test_fuse_eperm_unmounted() -> None:
    """Reading /dev/fuse before a mount fails with EPERM.

    fuse(4): "EPERM Returned from operations on a /dev/fuse file
    descriptor that has not been mounted."
    """
    _check("eperm", r"ret=-1 errno=11 want=1")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=LEN_BUG)
def test_fuse_reply_length() -> None:
    """A reply whose header length differs from the write fails.

    fuse(4), struct fuse_out_header: "Total size of data written to the
    file descriptor"; "basic mistakes, such as short replies [...] are
    detected" with EINVAL.
    """
    _check("replylen", r"write errno=0")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=NOTIFY_BUG)
def test_fuse_notify_unknown() -> None:
    """An unknown notification code fails with EINVAL (as in Linux)."""
    _check("notifybad", r"notify=-138 want=-22")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=REVENTS_BUG)
def test_fuse_poll_events() -> None:
    """After a notification poll() reports what the server says is ready.

    POSIX poll(): revents reports the events that are true.  The server
    becomes readable only; POLLIN | POLLOUT was asked for.
    """
    _check("pollevents", r"revents=5")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=POLL_NOSYS_BUG)
def test_fuse_poll_enosys() -> None:
    """A regular file of a server without FUSE_POLL is always ready.

    POSIX poll(): "Regular files shall always poll TRUE for reading and
    writing."
    """
    _check("pollnosys", r"revents=8")


@pytest.mark.xfail(strict=True, raises=KnownBugError, reason=IOCTL_BUG)
def test_fuse_ioctl_direction() -> None:
    """_IOW sends data only, _IOR receives only.

    Linux passes a restricted ioctl's argument as input if the command
    has _IOC_WRITE and as output if it has _IOC_READ.
    """
    _check("ioctldir", r"IOW in=16 out=16")


# Served to other programs


@pytest.fixture(scope="module")
def served() -> Iterator[str]:
    """Run ``fusetl serve`` in the background for the module.

    At the end the umount stops it and it must report PASS.

    :return: mount point
    """
    core = pytest.product.core(0)
    ret = core.sendCommandReadUntilPattern(
        f"fusetl serve {MNT} &", pattern="fusetl: ready", timeout=30
    )
    assert "fusetl: ready" in str(ret.output), ret.output
    yield MNT
    ret = core.sendCommandReadUntilPattern(
        f"umount {MNT}", pattern=VERDICT_RE, timeout=30
    )
    assert "fusetl: PASS serve" in str(ret.output), ret.output


@pytest.mark.cmd_check("fstl_main")
def test_fuse_serve_data(request: pytest.FixtureRequest, served: str) -> None:
    """Another program writes and reads files of the server."""
    if kv("CONFIG_BUILD_KERNEL"):
        request.applymarker(
            pytest.mark.xfail(
                strict=True, raises=KnownBugError, reason=KERNEL_BUG
            )
        )
    fstl_pass(f"write {served}/a.bin 30000 -s 3 -b 7000")
    verdict = fstl(f"verify {served}/a.bin 30000 -s 3 -b 999")
    if verdict == "fstl: FAIL verify data good=0 want=30000":
        raise KnownBugError(verdict)
    assert verdict.startswith("fstl: PASS"), verdict
    run(f"rm {served}/a.bin")


@pytest.mark.cmd_check("fstl_main")
def test_fuse_serve_threads(served: str) -> None:
    """Four threads of another program write their own files at once."""
    _skip_kernel()
    run(f"mkdir {served}/conc")
    fstl_pass(f"conc {served}/conc 4 16384", timeout=120)


def test_fuse_serve_shell(served: str) -> None:
    """NSH ``mkdir``, ``echo``, ``cat``, ``ls``, ``mv`` and ``rm``."""
    _skip_kernel()
    run(f"mkdir {served}/sh")
    run(f"echo served text > {served}/sh/f")
    assert "served text" in run(f"cat {served}/sh/f")
    run(f"mv {served}/sh/f {served}/sh/g")
    assert re.search(r"^\s*g\s*$", run(f"ls {served}/sh"), re.M)
    run(f"rm {served}/sh/g")
    out = run(f"rmdir {served}/sh")
    assert "failed" not in out, out
    assert "No such file" in run(f"ls {served}/sh") or "failed" in run(
        f"ls {served}/sh"
    )
