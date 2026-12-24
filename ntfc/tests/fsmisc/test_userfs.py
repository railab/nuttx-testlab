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

"""userfs: a daemon serves a directory of the host share.

``uftl`` forwards every operation to the served directory, or answers
one operation with a given error.  The host checks the data on its side.
Expectations are quoted from include/nuttx/fs/userfs.h and POSIX.1-2024.
The API as such is covered by apps/examples/userfs.
"""

import re
from pathlib import Path
from typing import Iterator

import pytest
from _fs_common import core, fstl_pass, pattern, verdict_of
from _fs_misc import (
    Tree,
    bug,
    check_tree,
    entries,
    fstl_or_bug,
    known,
    mounts,
    nsh,
    populate,
    serve,
)

MNT = "/mnt/ufs"

RUN_BUG = (
    "libs/libc/userfs/lib_userfs.c: userfs_destroy_dispatch() ends the "
    "loop of userfs_run() with ENOTCONN, which userfs_run() returns after "
    "an unmount; include/nuttx/fs/userfs.h: OK"
)
READ_BUG = (
    "libs/libc/userfs/lib_userfs.c:233: userfs_read_dispatch() adds a "
    "negated errno of the read method to the size of its response.  A "
    "small errno gives a response that userfs_read() takes for a broken "
    "one (EIO); a larger one gives a negative size, sendto() fails, "
    "userfs_run() ends and the reader waits for its response for ever"
)
IOBUFFER_BUG = (
    "fs/userfs/fs_userfs.c:60: IOBUFFER_SIZE is 64 + mxwrite, also for "
    "responses: with a small mxwrite the stat response does not fit, is "
    "cut and fails with EIO"
)
MXWRITE = 2048

FILES: Tree = {
    "empty": (0, 1),
    "one": (1, 2),
    "big.bin": (70001, 3),
    "d1/f1": (2047, 4),
    "d1/d2/f2": (2049, 5),
}
ERRNOS = {"EACCES": 13, "ENOSPC": 28, "EROFS": 30, "EIO": 5}


@pytest.fixture
def served(share: Path) -> Iterator[Path]:
    """Create the served host directory; stop the daemon afterwards.

    :param share: host work directory
    :return: host path of the served directory
    """
    populate(share / "ufs", FILES, ("hollow",))
    yield share / "ufs"


def _stop() -> str:
    """Unmount and return the verdict line of the daemon.

    :return: ``uftl`` verdict line
    """
    ret = core().sendCommandReadUntilPattern(
        f"umount {MNT}",
        pattern=r"uftl: (PASS|FAIL)[^\r\n]*[\r\n]",
        timeout=20,
    )
    found = re.search(r"uftl: (PASS|FAIL)[^\r\n]*", str(ret.output))
    assert found, ret.output
    assert MNT not in mounts()
    return found.group(0)


def test_userfs_read_tree(served: Path) -> None:
    """The node sees the tree the host made.

    :param served: host path of the served directory
    """
    serve("ufs")
    check_tree(MNT, FILES, ("hollow",))


def test_userfs_write_tree(served: Path) -> None:
    """The host sees what the node writes, renames and removes.

    :param served: host path of the served directory
    """
    serve("ufs")
    fstl_pass(f"write {MNT}/new.bin 100000 -s 9 -b {MXWRITE}", 120)
    fstl_pass(f"write {MNT}/one 100 -s 10 -a -b 7")
    nsh(f"mkdir {MNT}/nd")
    fstl_pass(f"write {MNT}/nd/f 5 -s 11")
    nsh(f"mv {MNT}/d1/f1 {MNT}/nd/moved")
    nsh(f"rm {MNT}/empty")
    nsh(f"rmdir {MNT}/hollow")
    assert (served / "new.bin").read_bytes() == pattern(0, 100000, 9)
    one = (served / "one").read_bytes()
    assert one == pattern(0, 1, 2) + pattern(1, 100, 10)
    assert (served / "nd/f").read_bytes() == pattern(0, 5, 11)
    assert (served / "nd/moved").read_bytes() == pattern(0, 2047, 4)
    names = {str(p.relative_to(served)) for p in served.rglob("*")}
    assert names == {
        "one",
        "big.bin",
        "d1",
        "d1/d2",
        "d1/d2/f2",
        "new.bin",
        "nd",
        "nd/f",
        "nd/moved",
    }


@bug(RUN_BUG)
def test_userfs_run_returns(served: Path) -> None:
    """The daemon ends with OK when its file system is unmounted.

    userfs.h, userfs_run(): "This function does not return unless the
    file system is unmounted (OK) or unless an error is encountered.  In
    the event of an error, the returned value is a negated errno value".

    :param served: host path of the served directory
    """
    serve("ufs")
    fstl_pass(f"verify {MNT}/one 1 -s 2")
    verdict = _stop()
    known("ret=-107 open=0" in verdict, verdict)
    assert verdict == "uftl: PASS ret=0 open=0"


@pytest.mark.parametrize(
    "mxwrite", [pytest.param(16, marks=bug(IOBUFFER_BUG)), 128, 512]
)
def test_userfs_small_mxwrite(served: Path, mxwrite: int) -> None:
    """A small write limit does not limit the other operations.

    userfs.h: "mxwrite  - The max size of a write data".

    :param served: host path of the served directory
    :param mxwrite: ``mxwrite`` of the daemon
    """
    serve("ufs", mxwrite)
    fstl_pass(f"write {MNT}/w 5000 -s 9 -b {mxwrite}", 120)
    assert (served / "w").read_bytes() == pattern(0, 5000, 9)
    fstl_or_bug(f"verify {MNT}/big.bin 70001 -s 3 -b 4096", "st_size=-5 ", 120)
    got = fstl_pass(f"stat {MNT}/big.bin")
    assert got["size"] == "70001", got
    assert set(entries(f"{MNT}/d1")) == {"f1", "d2"}


@pytest.mark.parametrize("name", list(ERRNOS))
@pytest.mark.parametrize(
    "fail,case",
    [
        ("open", "err open {m}/one"),
        ("opendir", "err opendir {m}/d1"),
        ("unlink", "err unlink {m}/one"),
        ("mkdir", "err mkdir {m}/new"),
        ("rmdir", "err rmdir {m}/hollow"),
        ("rename", "err rename {m}/one {m}/two"),
        ("stat", "err stat {m}/one"),
    ],
    ids=lambda value: value if " " not in value else "",
)
def test_userfs_daemon_error(
    served: Path, fail: str, case: str, name: str
) -> None:
    """The caller gets the error of the daemon.

    userfs.h: "the application response data" is sent back "to the
    waiting OS file system logic".

    :param served: host path of the served directory
    :param fail: failing operation
    :param case: ``fstl`` check without the errno
    :param name: errno the daemon answers
    """
    serve("ufs", fail=f"{fail} {ERRNOS[name]}")
    fstl_pass(f"{case.format(m=MNT)} {name}")


@pytest.mark.parametrize(
    "fail,name",
    [
        pytest.param(
            fail,
            name,
            marks=(
                [bug(READ_BUG)] if fail == "read" and name != "EIO" else []
            ),
        )
        for fail in ("read", "write", "sync")
        for name in ERRNOS
    ],
)
def test_userfs_daemon_io_error(served: Path, fail: str, name: str) -> None:
    """The caller of read(), write(), fsync() gets the daemon's error.

    userfs.h: "the application response data" is sent back "to the
    waiting OS file system logic".

    :param served: host path of the served directory
    :param fail: failing operation
    :param name: errno the daemon answers
    """
    serve("ufs", fail=f"{fail} {ERRNOS[name]}")
    case = {
        "read": "verify {m}/one 1 -s 2",
        "write": "write {m}/new 100",
        "sync": "sync {m}/new",
    }[fail]
    ret = core().sendCommandReadUntilPattern(
        f"fstl {case.format(m=MNT)}",
        pattern=r"(fstl|uftl): (PASS|FAIL)[^\r\n]*[\r\n]",
        timeout=60,
    )
    verdict = verdict_of(str(ret.output), r"(fstl|uftl): (PASS|FAIL)[^\r\n]*")
    if fail == "read" and name != "EIO":
        known("read ret=-5 errno=EIO" in verdict, verdict)
        known(verdict.startswith("uftl: FAIL ret=-"), verdict)
    assert verdict.startswith("fstl: FAIL"), verdict
    assert f"errno={name}" in verdict, verdict


def test_userfs_long_path(served: Path) -> None:
    """A path much longer than a small request buffer works.

    :param served: host path of the served directory
    """
    parts = [f"directory_{i:02d}" for i in range(12)]
    deep = "/".join(parts)
    populate(served, {f"{deep}/leaf": (300, 8)})
    serve("ufs", 512)
    nsh(f"cd {MNT}")
    for i in range(0, 12, 4):
        nsh(f"cd {'/'.join(parts[i : i + 4])}")
    fstl_pass("verify leaf 300 -s 8")
    fstl_pass("write new 400 -s 9")
    nsh("cd /")
    assert (served / deep / "new").read_bytes() == pattern(0, 400, 9)


def test_userfs_concurrent(served: Path) -> None:
    """Threads read one file and write their own files at once.

    :param served: host path of the served directory
    """
    serve("ufs", 4096)
    fstl_pass(f"rdconc {MNT}/big.bin 70001 -n 8 -s 3", 180)
    fstl_pass(f"conc {MNT}/d1 4 10000", 180)


def test_userfs_umount_refused(served: Path) -> None:
    """umount() fails while the daemon refuses it, the file reads on.

    fs/mount/fs_umount2.c: "EBUSY The target could not be unmounted
    because it is busy."  The daemon answers EBUSY as long as a file is
    open.

    :param served: host path of the served directory
    """
    serve("ufs")
    fstl_pass(f"busy {MNT} {MNT}/big.bin 70001 -s 3")
    assert MNT not in mounts()


def test_userfs_two_daemons(share: Path, served: Path) -> None:
    """Two daemons serve two mount points at the same time.

    userfs.h: each instance has its own port "0x83nn where nn is the
    value that was provided when file system was created".

    :param share: host work directory
    :param served: host path of the first served directory
    """
    populate(share / "ufs2", {"other": (3000, 7)})
    serve("ufs")
    serve("ufs2")
    check_tree("/mnt/ufs2", {"other": (3000, 7)})
    check_tree(MNT, FILES, ("hollow",))
