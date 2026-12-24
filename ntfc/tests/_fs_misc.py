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

"""Host share, images and tree checks of the fs-misc scenario.

The node reaches a host directory at ``/mnt/host``: host file system
calls on the simulator (hostfs), virtio 9P on QEMU (v9fs).  Images and
archives are made there by host programs.  Files hold the ``fstl``
pattern; a tree is a dict of (size, seed) by relative path.
"""

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, Iterable, Set, Tuple

import pytest
from _fs_common import fields, fstl, fstl_pass, pattern, run

HOST = "/mnt/host"

VFS_EROFS_BUG = (
    "fs/vfs/fs_unlink.c:145, fs_mkdir.c:125 and fs_rmdir.c:130 fail with "
    "ENOSYS, fs_rename.c mountptrename() with EPERM, if the mounted file "
    "system has no such operation; POSIX: [EROFS] on a read-only file "
    "system"
)
WORK = f"{HOST}/t"

Tree = Dict[str, Tuple[int, int]]


class KnownBugError(Exception):
    """A result matched the signature of a known upstream bug."""


def known(hit: bool, what: str) -> None:
    """Raise ``KnownBugError`` if a result has the signature of a bug.

    :param hit: the signature matches
    :param what: the result
    """
    if hit:
        raise KnownBugError(what)


def bug(reason: str) -> pytest.MarkDecorator:
    """Mark a test or a parameter that hits a known upstream bug.

    :param reason: file, function and effect of the bug
    :return: strict xfail for ``KnownBugError`` only
    """
    return pytest.mark.xfail(strict=True, raises=KnownBugError, reason=reason)


def fstl_or_bug(args: str, signature: str, timeout: int = 60) -> None:
    """Run ``fstl``: PASS, or ``KnownBugError`` for one kind of FAIL.

    :param args: check name and arguments
    :param signature: text of the FAIL verdict the bug gives
    :param timeout: seconds to wait for the verdict
    """
    verdict = fstl(args, timeout)
    known("FAIL" in verdict and signature in verdict, verdict)
    assert verdict.startswith("fstl: PASS"), f"fstl {args}: {verdict!r}"


def host(*cmd: str) -> str:
    """Run a host tool that must succeed and return its output.

    :param cmd: command and arguments
    :return: standard output
    """
    assert shutil.which(cmd[0]), f"{cmd[0]} is not installed on the host"
    done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert done.returncode == 0, f"{cmd}: {done.stdout}{done.stderr}"
    return done.stdout


def nsh(cmd: str, timeout: int = 60) -> str:
    """Run an NSH command that must not fail.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: output
    """
    out = run(cmd, timeout)
    assert "failed" not in out and "nsh:" not in out, out
    return out


def mounts() -> Dict[str, str]:
    """Return the mounted file systems.

    :return: file system type by mount point, in ``mount`` order
    """
    return dict(re.findall(r"(/\S+) type (\w+)", run("mount")))


def subdirs(files: Tree, dirs: Iterable[str] = ()) -> Set[str]:
    """Return every directory of a tree, without the root.

    :param files: files of the tree
    :param dirs: directories to add, for empty ones
    :return: relative paths
    """
    found = set(dirs)
    for rel in list(files) + list(dirs):
        parts = rel.split("/")[:-1]
        found |= {"/".join(parts[: i + 1]) for i in range(len(parts))}
    return found


def populate(root: Path, files: Tree, dirs: Iterable[str] = ()) -> None:
    """Create a tree in a host directory.

    :param root: host directory, created if missing
    :param files: files of the tree
    :param dirs: empty directories
    """
    root.mkdir(parents=True, exist_ok=True)
    for rel in subdirs(files, dirs):
        (root / rel).mkdir(parents=True, exist_ok=True)
    for rel, (size, seed) in files.items():
        (root / rel).write_bytes(pattern(0, size, seed))


def entries(path: str, rewind: bool = True) -> Dict[str, Dict[str, str]]:
    """List a node directory with ``fstl dirents``.

    :param path: node directory
    :param rewind: fail if ``rewinddir()`` changes the number of entries
    :return: ``type``, ``mode`` and ``size`` by name
    """
    out = run(f"fstl dirents {path} -L", 60)
    whole = "fstl: PASS dirents" in out
    if not rewind:
        whole = whole or "fstl: FAIL dirents rewind" in out
    assert whole, out
    ents: Dict[str, Dict[str, str]] = {}
    for name, rest in re.findall(r"fstl: ent (\S+) ([^\r\n]*)", out):
        assert name not in ents, f"{path}: {name} listed twice"
        ents[name] = fields(rest)
    return ents


def check_tree(
    node: str, files: Tree, dirs: Iterable[str] = (), rewind: bool = True
) -> None:
    """Compare a mounted tree with the expected one.

    Every directory lists exactly its entries, once, with their types
    and file sizes; every file holds its pattern.

    :param node: mount point
    :param files: expected files
    :param dirs: expected directories without files
    :param rewind: check ``rewinddir()``, too
    """
    alldirs = subdirs(files, dirs)
    for parent in [""] + sorted(alldirs):
        want = {
            rel.rpartition("/")[2]: files.get(rel)
            for rel in list(files) + sorted(alldirs)
            if rel.rpartition("/")[0] == parent
        }
        got = entries(f"{node}/{parent}".rstrip("/"), rewind)
        assert set(got) == set(want), (parent, sorted(got), sorted(want))
        for name, info in want.items():
            kind = "4" if info is None else "8"
            assert got[name]["type"] == kind, (parent, name, got[name])
            if info is not None:
                assert got[name]["size"] == str(info[0]), (name, got[name])
    for rel, (size, seed) in files.items():
        fstl_pass(f"verify {node}/{rel} {size} -s {seed} -b 1000", 120)


def errno_of(args: str) -> str:
    """Run an ``fstl err`` or ``fstl oflag`` case and return the errno.

    :param args: check, operation and paths, without the expected errno
    :return: errno name, ``OK`` if the call succeeded
    """
    verdict = fstl(f"{args} OK")
    got = fields(verdict).get("errno", "")
    assert got, f"fstl {args}: {verdict!r}"
    return got


def romfs(share: Path, name: str, files: Tree, minor: int = 0) -> str:
    """Make a ROMFS image on the host and mount it.

    :param share: host work directory
    :param name: image and mount point name
    :param files: files of the image
    :param minor: loop device to use
    :return: mount point
    """
    tree = share / f"{name}.d"
    populate(tree, files)
    host("genromfs", "-f", str(share / f"{name}.img"), "-d", str(tree))
    shutil.rmtree(tree)
    nsh(f"losetup -r /dev/loop{minor} {WORK}/{name}.img")
    nsh(f"mount -t romfs /dev/loop{minor} /mnt/{name}")
    return f"/mnt/{name}"


def tmpfs(name: str, files: Tree, dirs: Iterable[str] = ()) -> str:
    """Mount a tmpfs and fill it.

    :param name: mount point name
    :param files: files to write
    :param dirs: empty directories
    :return: mount point
    """
    nsh(f"mount -t tmpfs /mnt/{name}")
    for rel in sorted(subdirs(files, dirs)):
        nsh(f"mkdir /mnt/{name}/{rel}")
    for rel, (size, seed) in files.items():
        fstl_pass(f"write /mnt/{name}/{rel} {size} -s {seed}")
    return f"/mnt/{name}"


def fat(
    share: Path,
    name: str,
    files: Tree,
    dirs: Iterable[str] = (),
    minor: int = 0,
) -> str:
    """Make a FAT12 image on the host and mount it.

    :param share: host work directory
    :param name: image and mount point name
    :param files: files of the image
    :param dirs: empty directories
    :param minor: loop device to use
    :return: mount point
    """
    image = share / f"{name}.img"
    with open(image, "wb") as out:
        out.truncate(1024 * 1024)
    host("mkfs.vfat", "-F", "12", "-s", "1", str(image))
    if files or dirs:
        tree = share / f"{name}.d"
        populate(tree, files, dirs)
        tops = [str(path) for path in tree.iterdir()]
        host("mcopy", "-s", "-Q", "-i", str(image), *tops, "::")
        shutil.rmtree(tree)
    nsh(f"losetup /dev/loop{minor} {WORK}/{name}.img")
    nsh(f"mount -t vfat /dev/loop{minor} /mnt/{name}")
    return f"/mnt/{name}"


def serve(name: str, mxwrite: int = 2048, fail: str = "") -> str:
    """Serve a directory of the share by userfs and wait for its mount.

    :param name: directory of the share and mount point name
    :param mxwrite: largest write request
    :param fail: operation and errno number that fails
    :return: mount point
    """
    run(f"uftl {WORK}/{name} /mnt/{name} {mxwrite} {fail} &")
    deadline = time.time() + 10
    while mounts().get(f"/mnt/{name}") != "userfs":
        assert time.time() < deadline, f"/mnt/{name}: no userfs mount"
    return f"/mnt/{name}"
