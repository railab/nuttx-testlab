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

"""Host side of the ``ext4`` scenario: e2fsprogs images and checks.

The node's disk is a host file: ``disk0.img`` of virtio-blk on QEMU, a
file of a hostfs directory behind ``/dev/loop0`` on the simulator.  A
test makes a file system with ``mke2fs`` while it is not mounted, and
checks it with ``e2fsck`` and ``debugfs`` after the node unmounted it.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from _fs_common import core, fstl_pass, kv, run
from _virtio_common import host_file

MNT = "/mnt/ext4"
HOSTMNT = "/mnt/host"
IMAGE_SIZE = 64 * 1024 * 1024

# mke2fs arguments of each image profile

PROFILES = {
    "ext4": ["-t", "ext4"],
    "ext4-1k": ["-t", "ext4", "-b", "1024", "-O", "^64bit,^metadata_csum"],
    "ext3": ["-t", "ext3"],
    "ext2": ["-t", "ext2"],
}


def tool(*args: str, ok: Sequence[int] = (0,)) -> str:
    """Run a host e2fsprogs program.

    :param args: program and arguments
    :param ok: accepted exit codes
    :return: standard output
    """
    ret = subprocess.run(args, capture_output=True, check=False)
    out = ret.stdout.decode(errors="replace")
    err = ret.stderr.decode(errors="replace")
    assert ret.returncode in ok, f"{args}: {ret.returncode}\n{out}{err}"
    return out


class Disk:
    """The block device of the node and the host file behind it."""

    def __init__(self, workdir: Path) -> None:
        """Set up the disk of the build.

        :param workdir: host directory for scratch files and, on the
         simulator, the image
        """
        self.sim = bool(kv("CONFIG_DEV_LOOP"))
        self.work = workdir
        if self.sim:
            self.dev = "/dev/loop0"
            self.image = workdir / "disk0.img"
        else:
            self.dev = "/dev/virtblk0"
            self.image = host_file("disk0.img")

    def mkfs(
        self,
        profile: str,
        tree: Optional[Path] = None,
        index_dirs: bool = False,
    ) -> None:
        """Make a new file system on the unmounted disk.

        :param profile: key of ``PROFILES``
        :param tree: host directory to copy into the file system
        :param index_dirs: build hash tree indexes (``e2fsck -D``)
        """
        assert not mounted(), "mkfs of a mounted disk"
        new = self.work / "mkfs.img"
        new.unlink(missing_ok=True)
        with open(new, "wb") as image:
            image.truncate(IMAGE_SIZE)
        args = ["mke2fs", "-q", "-F", *PROFILES[profile]]
        if tree is not None:
            args += ["-d", str(tree)]
        tool(*args, str(new))
        if index_dirs:
            tool("e2fsck", "-fyD", str(new), ok=(0, 1))
        shutil.copyfile(new, self.image)
        new.unlink()

    def attach(self) -> None:
        """Make the block device of the node show the image."""
        if not self.sim:
            return
        if f" {HOSTMNT} type hostfs" not in run("mount"):
            out = run(f"mount -t hostfs -o fs={self.work} {HOSTMNT}")
            assert "failed" not in out, out
        run(f"losetup -d {self.dev}")
        out = run(f"losetup {self.dev} {HOSTMNT}/{self.image.name}")
        assert "failed" not in out, out

    def mount(self, options: str = "") -> None:
        """Mount the disk at ``MNT``.

        NSH ``mount -o ro`` turns ``ro`` into ``MS_RDONLY``; the file
        system gets the option only as the data of ``mount()``, which
        ``fstl mountdev`` passes.

        :param options: data of ``mount()``
        """
        self.attach()
        if options:
            fstl_pass(f"mountdev {self.dev} ext4 {MNT} {options} OK", 60)
        else:
            out = run(f"mount -t ext4 {self.dev} {MNT}", 60)
            assert "failed" not in out, out
        assert mounted(), run("mount")

    def umount(self) -> None:
        """Unmount ``MNT``."""
        out = run(f"umount {MNT}", 60)
        assert "failed" not in out and not mounted(), out

    def fsck(self, image: Optional[Path] = None) -> None:
        """Require a file system without errors (``e2fsck -fn``).

        :param image: image file, the disk by default
        """
        tool("e2fsck", "-fn", str(image or self.image))

    def fsck_report(self) -> str:
        """Return what ``e2fsck -fn`` says about a broken file system.

        :return: output, empty if it finds no error
        """
        ret = subprocess.run(
            ["e2fsck", "-fn", str(self.image)],
            capture_output=True,
            check=False,
        )
        return ret.stdout.decode(errors="replace") if ret.returncode else ""

    def debugfs(self, request: str) -> str:
        """Run one read only ``debugfs`` request on the image.

        :param request: request line
        :return: its output
        """
        return tool("debugfs", "-R", request, str(self.image))

    def debugfs_write(self, requests: List[str]) -> None:
        """Run ``debugfs`` requests that change the image.

        :param requests: request lines
        """
        script = self.work / "debugfs.cmd"
        script.write_text("\n".join(requests) + "\n")
        tool("debugfs", "-w", "-f", str(script), str(self.image))

    def inode(self, path: str) -> Dict[str, int]:
        """Return the inode of a path as ``debugfs stat`` shows it.

        :param path: path in the file system
        :return: ``ino``, ``mode``, ``uid``, ``gid``, ``links``,
         ``size``, ``atime``, ``mtime`` and ``ctime``
        """
        out = self.debugfs(f"stat {path}")

        def num(regex: str, base: int = 10) -> int:
            found = re.search(regex, out)
            assert found, f"stat {path}: no {regex}\n{out}"
            return int(found.group(1), base)

        return {
            "ino": num(r"Inode:\s*(\d+)"),
            "mode": num(r"Mode:\s*([0-7]+)", 8),
            "uid": num(r"User:\s*(\d+)"),
            "gid": num(r"Group:\s*(\d+)"),
            "links": num(r"Links:\s*(\d+)"),
            "size": num(r"Size:\s*(\d+)"),
            "atime": num(r"atime:\s*0x([0-9a-f]+)", 16),
            "mtime": num(r"mtime:\s*0x([0-9a-f]+)", 16),
            "ctime": num(r"ctime:\s*0x([0-9a-f]+)", 16),
        }

    def superblock(self) -> Dict[str, str]:
        """Return the superblock fields ``dumpe2fs -h`` prints.

        :return: values by field name
        """
        out = tool("dumpe2fs", "-h", str(self.image))
        return dict(re.findall(r"^([^:\n]+):[ \t]*(.*)$", out, re.M))

    def extract(self) -> Path:
        """Copy the whole file system out of the image (``rdump``).

        :return: host directory with the content of the root
        """
        out = self.work / "rdump"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()
        self.debugfs(f"rdump / {out}")
        return out


def mounted() -> bool:
    """Tell whether ``MNT`` is mounted as ext4.

    :return: True if ``mount`` lists it
    """
    return f" {MNT} type ext4" in run("mount")


def node(cmd: str, timeout: int = 60) -> str:
    """Run an NSH command that must not report an error.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: output
    """
    out = run(cmd, timeout)
    assert not re.search(r"nsh: |failed|FAIL", out), out
    return out


def tree_of(root: Path) -> Dict[str, str]:
    """Return the names, types and content of a host directory tree.

    ``lost+found`` of the root is left out.

    :param root: directory
    :return: description of every entry by its relative path
    """
    found: Dict[str, str] = {}
    for dirpath, dirs, files in os.walk(root):
        if Path(dirpath) == root and "lost+found" in dirs:
            dirs.remove("lost+found")
        for name in dirs + files:
            path = Path(dirpath, name)
            rel = str(path.relative_to(root))
            if path.is_symlink():
                found[rel] = f"link {os.readlink(path)}"
            elif path.is_dir():
                found[rel] = "dir"
            else:
                found[rel] = f"file {path.read_bytes()!r}"
    return found


def qemu_log() -> bool:
    """Tell whether the node is a QEMU with a console log file.

    :return: True if a power loss can be made
    """
    return "logfile=" in str(core().conf.exec_args)
