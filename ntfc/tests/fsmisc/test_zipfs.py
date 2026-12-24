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

"""zipfs and wzipfs against the zip implementation of the host.

Archives are written and read by Python's ``zipfile``.  Expectations are
quoted from Documentation/os/filesystem/zipfs.rst and POSIX.1-2024.
"""

import io
import re
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Callable, Dict

import pytest
from _fs_common import fstl, fstl_pass, kv, pattern, run
from _fs_misc import (
    VFS_EROFS_BUG,
    WORK,
    Tree,
    bug,
    fstl_or_bug,
    known,
    mounts,
    nsh,
)

MNT = "/mnt/zip"
ZIPFS_MAGIC = 0x504B
OPEN_BUG = (
    "fs/zipfs/zip_vfs.c:679: zipfs_open() does not look at oflags: an "
    "open with write access succeeds, one with O_CREAT of a missing file "
    "fails with ENOENT; POSIX: [EROFS] on a read-only file system"
)
SEEK_BUG = (
    "fs/zipfs/zip_vfs.c:775: zipfs_seek() can only skip data: an offset "
    "behind the end is limited to the file size, a negative one becomes 0"
)
UMOUNT_BUG = (
    "fs/zipfs/zip_vfs.c:1186: zipfs_unbind() returns OK with open files; "
    "nx_umount2() (fs/mount/fs_umount2.c) then clears i_mops, so the open "
    "file fails with EBADF and its archive reader is never freed"
)
LOCALE_BUG = (
    "fs/zipfs/Kconfig: FS_ZIPFS_WRITE does not need LIBC_LOCALE, but "
    "without it libarchive has no iconv (config.h of "
    "apps/system/libarchive), the hdrcharset option that "
    "fs/zipfs/wzip_vfs.c:468 sets fails and every mount gives EPERM"
)
STORED = zipfile.ZIP_STORED
DEFLATED = zipfile.ZIP_DEFLATED
METHODS = pytest.mark.parametrize(
    "method", [STORED, DEFLATED], ids=["stored", "deflated"]
)

FILES: Tree = {
    "empty": (0, 1),
    "one": (1, 2),
    "a/1": (1000, 3),
    "a/2": (4096, 4),
    "a/b/c/deep": (513, 5),
    "big.bin": (70001, 6),
}


class _Pipe(io.RawIOBase):
    """Output without seek(): zipfile then writes data descriptors."""

    def __init__(self) -> None:
        """Start with no data."""
        super().__init__()
        self.data = b""

    def writable(self) -> bool:
        """Tell that the stream can be written.

        :return: True
        """
        return True

    def write(self, data: bytes) -> int:  # type: ignore[override]
        """Append data.

        :param data: bytes to append
        :return: number of bytes
        """
        self.data += bytes(data)
        return len(data)


def _zip(method: int, files: Tree = FILES) -> bytes:
    """Make an archive of pattern files.

    :param method: compression method
    :param files: size and seed by name
    :return: archive
    """
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as arc:
        for name, (size, seed) in files.items():
            arc.writestr(name, pattern(0, size, seed))
    return out.getvalue()


def _mount(share: Path, data: bytes) -> None:
    """Mount an archive.

    :param share: host work directory
    :param data: archive
    """
    (share / "a.zip").write_bytes(data)
    nsh(f"mount -t zipfs -o {WORK}/a.zip {MNT}")
    assert mounts().get(MNT) == "zipfs"


def _check(files: Tree = FILES) -> None:
    """Compare the mounted archive with its files.

    :param files: size and seed by name
    """
    listed = re.findall(r"^ (\S+)\r*$", nsh(f"ls {MNT}"), re.M)
    assert sorted(listed) == sorted(files)
    for name, (size, seed) in files.items():
        fstl_pass(f"verify {MNT}/{name} {size} -s {seed} -b 1000", 120)
        got = fstl_pass(f"stat {MNT}/{name}")
        assert int(got["size"]) == size, (name, got)
        assert int(got["mode"], 8) & 0o170000 == 0o100000, (name, got)


@METHODS
def test_zipfs_read(share: Path, method: int) -> None:
    """Files of an archive are listed by full name and read back.

    zipfs.rst: "This allows users to read files while decompressing
    them"; its ``ls`` example lists ``a/1`` and ``a/2`` at the root.

    :param share: host work directory
    :param method: compression method
    """
    _mount(share, _zip(method))
    _check()
    got = fstl_pass(f"statfs {MNT}")
    assert int(got["type"], 16) == ZIPFS_MAGIC, got
    nsh(f"umount {MNT}")
    assert MNT not in mounts()


@METHODS
def test_zipfs_streamed(share: Path, method: int) -> None:
    """An archive written to a pipe, sizes after the data, reads back.

    :param share: host work directory
    :param method: compression method
    """
    out = _Pipe()
    with zipfile.ZipFile(out, "w", method) as arc:  # type: ignore[arg-type]
        for name, (size, seed) in FILES.items():
            arc.writestr(name, pattern(0, size, seed))
    assert struct.unpack_from("<H", out.data, 6)[0] & 8, "no data descriptor"
    _mount(share, out.data)
    _check()


@pytest.mark.parametrize("extra", ["comment", "prepended", "zip64"])
def test_zipfs_variants(share: Path, extra: str) -> None:
    """Archives with a comment, data in front or ZIP64 sizes work.

    :param share: host work directory
    :param extra: what the archive has
    """
    out = io.BytesIO()
    if extra == "prepended":
        out.write(b"#!/bin/sh\nexit 0\n" * 100)
    with zipfile.ZipFile(out, "a", DEFLATED) as arc:
        for name, (size, seed) in FILES.items():
            with arc.open(name, "w", force_zip64=extra == "zip64") as member:
                member.write(pattern(0, size, seed))
        if extra == "comment":
            arc.comment = b"archive comment " * 100
    _mount(share, out.getvalue())
    _check()


def test_zipfs_empty_archive(share: Path) -> None:
    """An archive without files mounts and lists nothing.

    :param share: host work directory
    """
    _mount(share, _zip(STORED, {}))
    _check({})
    fstl_pass(f"err open {MNT}/none ENOENT")


def test_zipfs_large(share: Path) -> None:
    """Highly compressed and incompressible megabytes read back.

    :param share: host work directory
    """
    data = {"zeros": bytes(3 << 20), "pattern": pattern(0, 1 << 20, 9)}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", DEFLATED) as arc:
        for name, content in data.items():
            arc.writestr(name, content)
    _mount(share, out.getvalue())
    for name, content in data.items():
        got = fstl_pass(f"crc {MNT}/{name}", 180)
        assert int(got["size"]) == len(content), (name, got)
        assert int(got["crc"], 16) == zlib.crc32(content), (name, got)


@METHODS
@pytest.mark.parametrize(
    "case",
    [
        "set",
        "cur",
        "end",
        pytest.param("beyond", marks=bug(SEEK_BUG)),
        pytest.param("neg", marks=bug(SEEK_BUG)),
        "pread",
        "dup",
    ],
)
def test_zipfs_offset(share: Path, method: int, case: str) -> None:
    """File offsets work in a stored and in a deflated file.

    POSIX lseek(): "If whence is SEEK_SET, the file offset shall be set
    to offset bytes.  If whence is SEEK_CUR, the file offset shall be
    set to its current location plus offset.  If whence is SEEK_END, the
    file offset shall be set to the size of the file plus offset."
    "The lseek() function shall allow the file offset to be set beyond
    the end of the existing data in the file."  "[EINVAL]" "the
    resulting file offset would be negative for a regular file".
    dup(): both descriptors "refer to the same open file description".

    :param share: host work directory
    :param method: compression method
    :param case: ``fstl rdpos`` case
    """
    _mount(share, _zip(method))
    sign = {"beyond": "lseek=70001 ", "neg": "lseek=0 "}.get(case, "no bug")
    fstl_or_bug(f"rdpos {case} {MNT}/big.bin 70001 -s 6", sign, 120)


@pytest.mark.parametrize(
    "case,got",
    [
        pytest.param(case, got, marks=bug(reason), id=case.split()[1])
        for case, got, reason in (
            ("err wronly {m}/one", "OK", OPEN_BUG),
            ("oflag rdwr {m}/one", "OK", OPEN_BUG),
            ("oflag wrtrunc {m}/one", "OK", OPEN_BUG),
            ("err creat {m}/new", "ENOENT", OPEN_BUG),
            ("err unlink {m}/one", "ENOSYS", VFS_EROFS_BUG),
            ("err mkdir {m}/new", "ENOSYS", VFS_EROFS_BUG),
            ("err rename {m}/one {m}/two", "EPERM", VFS_EROFS_BUG),
        )
    ]
    + [pytest.param("oflag truncate {m}/one", "no bug", id="truncate")],
)
def test_zipfs_read_only(share: Path, case: str, got: str) -> None:
    """Changing a mounted archive fails with EROFS.

    zipfs.rst: "Zipfs is a read only file system".  POSIX open():
    "[EROFS] The named file resides on a read-only file system and
    either O_WRONLY, O_RDWR, O_CREAT (if the file does not exist), or
    O_TRUNC is set in the oflag argument."  unlink(), mkdir(), rename()
    and truncate() have [EROFS] for a read-only file system, too.

    :param share: host work directory
    :param case: ``fstl`` check without the errno
    :param got: errno of the known bug
    """
    _mount(share, _zip(STORED))
    fstl_or_bug(f"{case.format(m=MNT)} EROFS", f"errno={got} ")
    fstl_pass(f"verify {MNT}/one 1 -s 2")


@METHODS
def test_zipfs_concurrent(share: Path, method: int) -> None:
    """Threads read one file at different offsets at the same time.

    :param share: host work directory
    :param method: compression method
    """
    _mount(share, _zip(method, {"f": (9000, 3)}))
    fstl_pass(f"rdconc {MNT}/f 9000 -n 4 -s 3", 180)


@bug(UMOUNT_BUG)
def test_zipfs_umount_busy(share: Path) -> None:
    """umount() with an open file fails, the file reads on.

    fs/mount/fs_umount2.c: "EBUSY The target could not be unmounted
    because it is busy."  NSH documentation, umount: "``-f``  Force
    unmounting of the filesystem even if it is busy."

    :param share: host work directory
    """
    _mount(share, _zip(DEFLATED))
    fstl_or_bug(f"busy {MNT} {MNT}/big.bin 70001 -s 6", "umount errno=OK")
    assert MNT not in mounts()


def _patch(data: bytes, offset: int, new: bytes) -> bytes:
    """Overwrite bytes of an archive.

    :param data: archive
    :param offset: first byte
    :param new: new bytes
    :return: changed archive
    """
    return data[:offset] + new + data[offset + len(new) :]


def _central(data: bytes) -> int:
    """Return the offset of the first central directory header.

    :param data: archive
    :return: offset
    """
    return data.index(b"PK\x01\x02")


def _payload(data: bytes) -> int:
    """Return the offset of the data of the first file.

    :param data: archive
    :return: offset
    """
    name, extra = struct.unpack_from("<HH", data, 26)
    return 30 + name + extra


# Damage of an archive with the one file "f": function of the archive

DAMAGE: Dict[str, Callable[[bytes], bytes]] = {
    "zero-length": lambda z: b"",
    "garbage": lambda z: pattern(0, 5000, 77),
    "one-byte": lambda z: z[:1],
    "cut-in-header": lambda z: z[:20],
    "cut-in-data": lambda z: z[: len(z) // 2],
    "bad-data": lambda z: _patch(z, _payload(z) + 200, b"\xff" * 64),
    "bad-crc": lambda z: _patch(
        _patch(z, 14, b"\1\2\3\4"), _central(z) + 16, b"\1\2\3\4"
    ),
    "local-header": lambda z: _patch(z, 0, b"XXXX"),
    "header-offset": lambda z: _patch(z, _central(z) + 42, b"\xf0\xff\xff"),
    "directory-offset": lambda z: _patch(
        z, len(z) - 6, struct.pack("<I", 0x7FFFFFF0)
    ),
    "method": lambda z: _patch(
        _patch(z, 8, b"\x63\0"), _central(z) + 10, b"\x63\0"
    ),
    "encrypted": lambda z: _patch(
        _patch(z, 6, b"\1\0"), _central(z) + 8, b"\1\0"
    ),
}


@METHODS
@pytest.mark.parametrize("damage", list(DAMAGE))
def test_zipfs_damaged(share: Path, damage: str, method: int) -> None:
    """A damaged archive gives an error or its file, never a crash.

    Mounting, opening or reading fails; a read that reaches the end of
    the file without an error returned the data of the host.  POSIX
    read() has "[EIO] A physical I/O error has occurred."  An intact
    archive works afterwards.

    :param share: host work directory
    :param damage: what is broken
    :param method: compression method
    """
    good = _zip(method, {"f": (20000, 3)})
    (share / "bad.zip").write_bytes(DAMAGE[damage](good))
    out = run(f"mount -t zipfs -o {WORK}/bad.zip {MNT}")
    if "failed" not in out:
        run(f"ls -l {MNT}")
        verdict = fstl(f"crc {MNT}/f")
        crc = zlib.crc32(pattern(0, 20000, 3))
        assert verdict.startswith("fstl: FAIL crc") or verdict.endswith(
            f"size=20000 crc={crc:08x}"
        ), verdict
        nsh(f"umount {MNT}")
    assert MNT not in mounts()
    _mount(share, good)
    _check({"f": (20000, 3)})


@pytest.mark.parametrize("method", ["store", "deflate"])
def test_wzipfs_host_reads(
    request: pytest.FixtureRequest, share: Path, method: str
) -> None:
    """The host reads an archive written through wzipfs.

    zipfs.rst: "``write`` -- stream data into the current entry."
    "``mkdir`` -- create a directory entry (trailing ``/``,
    ``AE_IFDIR``)."  "Empty files become a zero-byte STORE entry."
    "The method applies to every entry written during the mount."

    :param request: pytest request
    :param share: host work directory
    :param method: ``method=`` mount option
    """
    files = {"f1": (1000, 1), "d/f2": (70001, 2), "one": (1, 3)}
    if not kv("CONFIG_LIBC_LOCALE"):
        request.applymarker(bug(LOCALE_BUG))
    out = run(f"mount -t wzipfs -o src={WORK}/o.zip,method={method} {MNT}")
    known("mount failed: 1\r" in out and not kv("CONFIG_LIBC_LOCALE"), out)
    assert mounts().get(MNT), out
    nsh(f"mkdir {MNT}/d")
    for name, (size, seed) in files.items():
        fstl_pass(f"write {MNT}/{name} {size} -s {seed}", 120)
    fstl_pass(f"write {MNT}/empty 0")
    nsh(f"umount {MNT}")
    with zipfile.ZipFile(share / "o.zip") as arc:
        assert arc.testzip() is None
        assert sorted(arc.namelist()) == sorted([*files, "d/", "empty"])
        assert arc.getinfo("d/").is_dir()
        assert arc.read("empty") == b""
        for name, (size, seed) in files.items():
            assert arc.read(name) == pattern(0, size, seed), name
            want = STORED if method == "store" else DEFLATED
            assert arc.getinfo(name).compress_type == want, name


def test_wzipfs_existing_archive(share: Path) -> None:
    """A backing file that holds data is not touched by wzipfs.

    zipfs.rst: "If it is a regular file with ``st_size > 0``, mount
    fails with ``-EEXIST``".

    :param share: host work directory
    """
    data = _zip(STORED)
    (share / "o.zip").write_bytes(data)
    fstl_pass(f"mount wzipfs {MNT} src={WORK}/o.zip EEXIST")
    assert MNT not in mounts()
    assert (share / "o.zip").read_bytes() == data
