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

"""SPIFFS images made and read on the host.

The on-FLASH layout is the one of the ESP-IDF tool ``spiffsgen.py`` with
2-byte object, span, page and block indexes, little-endian:

- the first page of each block is the object lookup: the object id of
  every other page of the block, 0xffff for a free and 0 for a deleted
  page, optionally a magic number in the entry before the last one;
- an index page has bit 15 of its object id set and lists the data pages
  of the object; the first one of an object (span 0) also has its size,
  type and name;
- each page starts with the object id, the span index and a flags byte
  whose bits are cleared one by one: used, final, index, deleted.
"""

import struct
from typing import Dict, List, Tuple

PAGE = 256
BLOCK = 4096
NAME_LEN = 33  # CONFIG_SPIFFS_NAME_MAX + 1

PAGES_PER_BLOCK = BLOCK // PAGE
HEADER = struct.Struct("<HHB")
DATA_LEN = PAGE - HEADER.size
INDEX_TABLE = 8  # Header and padding of an index page
HEAD_TABLE = INDEX_TABLE + 4 + 1 + NAME_LEN
INDEX_FLAG = 0x8000
FLAGS_INDEX = 0xF8
FLAGS_DATA = 0xFC
FLAG_FINAL = 0x02
FLAG_DELETED = 0x80
FLAG_INDEX_DELETED = 0x40
TYPE_FILE = 1
MAGIC = 0x20140529


def _table_offset(span: int) -> int:
    """Return where the page table of an index page starts.

    :param span: span index of the index page
    :return: offset in the page
    """
    return HEAD_TABLE if span == 0 else INDEX_TABLE


class _Builder:
    """Pages of an image, allocated one after the other."""

    def __init__(self, size: int) -> None:
        """Start an erased image.

        :param size: image size, a multiple of ``BLOCK``
        """
        self.image = bytearray(b"\xff" * size)
        self.next = 0

    def add(self, objid: int, span: int, body: bytes, flags: int) -> int:
        """Write a page to the next free place.

        :param objid: object id, with ``INDEX_FLAG`` for an index page
        :param span: span index
        :param body: page contents after the header
        :param flags: flags byte
        :return: page number
        """
        if self.next % PAGES_PER_BLOCK == 0:
            self.next += 1
        page = self.next
        self.next += 1
        assert page * PAGE < len(self.image), "image full"
        data = HEADER.pack(objid, span, flags) + body
        self.image[page * PAGE : page * PAGE + len(data)] = data
        block, entry = divmod(page, PAGES_PER_BLOCK)
        struct.pack_into(
            "<H", self.image, block * BLOCK + (entry - 1) * 2, objid
        )
        return page

    def add_file(self, objid: int, name: str, data: bytes) -> None:
        """Write a file: index pages, each followed by its data pages.

        :param objid: object id
        :param name: object name
        :param data: contents
        """
        encoded = name.encode()
        assert len(encoded) < NAME_LEN
        span = 0
        pos = 0
        while pos < len(data) or span == 0:
            body = b"\xff" * (INDEX_TABLE - HEADER.size)
            if span == 0:
                body += struct.pack("<IB", len(data), TYPE_FILE)
                body += encoded.ljust(NAME_LEN, b"\0")
            index = self.add(objid | INDEX_FLAG, span, body, FLAGS_INDEX)
            offset = index * PAGE + _table_offset(span)
            while pos < len(data) and offset + 2 <= (index + 1) * PAGE:
                chunk = data[pos : pos + DATA_LEN]
                page = self.add(objid, pos // DATA_LEN, chunk, FLAGS_DATA)
                struct.pack_into("<H", self.image, offset, page)
                offset += 2
                pos += DATA_LEN
            span += 1


def build(files: Dict[str, bytes], size: int, magic: bool) -> bytes:
    """Return a SPIFFS image.

    :param files: contents by object name
    :param size: image size, a multiple of ``BLOCK``
    :param magic: write the magic number, which depends on the image size
    :return: image
    """
    builder = _Builder(size)
    for objid, (name, data) in enumerate(files.items(), 1):
        builder.add_file(objid, name, data)
    blocks = size // BLOCK
    if magic:
        for block in range(blocks):
            value = (MAGIC ^ PAGE ^ (blocks - block)) & 0xFFFF
            struct.pack_into(
                "<H", builder.image, block * BLOCK + PAGE - 4, value
            )
    return bytes(builder.image)


def interrupt_move(image: bytes) -> bytes:
    """Return the image as a power loss in the update of a file leaves it.

    A new copy of the index page of the last object is in the first free
    page, not final yet; its entry in the object lookup is still free.

    :param image: image with at least one file
    :return: changed image
    """
    source = max(p for p, objid, _ in _live_pages(image) if objid > INDEX_FLAG)
    for page in range(len(image) // PAGE):
        block, entry = divmod(page, PAGES_PER_BLOCK)
        lookup = block * BLOCK + (entry - 1) * 2
        if entry and image[lookup : lookup + 2] == b"\xff\xff":
            break
    out = bytearray(image)
    copy = bytearray(image[source * PAGE : (source + 1) * PAGE])
    copy[4] |= FLAG_FINAL
    out[page * PAGE : (page + 1) * PAGE] = copy
    return bytes(out)


def _live_pages(image: bytes) -> List[Tuple[int, int, int]]:
    """Return the pages in use, from the object lookup of each block.

    :param image: image
    :return: page number, object id and span index of each
    """
    pages = []
    for page in range(len(image) // PAGE):
        block, entry = divmod(page, PAGES_PER_BLOCK)
        if entry == 0:
            continue
        (objid,) = struct.unpack_from(
            "<H", image, block * BLOCK + (entry - 1) * 2
        )
        head, span, flags = HEADER.unpack_from(image, page * PAGE)
        if objid in (0, 0xFFFF) or not flags & FLAG_DELETED:
            continue
        assert head == objid, f"page {page}: id {head:#x}, lookup {objid:#x}"
        if objid & INDEX_FLAG and not flags & FLAG_INDEX_DELETED:
            continue
        pages.append((page, objid, span))
    return pages


def parse(image: bytes) -> Dict[str, bytes]:
    """Return the files of a SPIFFS image.

    :param image: image
    :return: contents by object name
    """
    live = _live_pages(image)
    index = {
        (objid & ~INDEX_FLAG, span): page
        for page, objid, span in live
        if objid & INDEX_FLAG
    }
    data = {
        page: (objid, span)
        for page, objid, span in live
        if not objid & INDEX_FLAG
    }
    files = {}
    for (objid, span), page in index.items():
        if span != 0:
            continue
        base = page * PAGE + INDEX_TABLE
        size, _ = struct.unpack_from("<IB", image, base)
        name = image[base + 5 : base + 5 + NAME_LEN].split(b"\0")[0].decode()
        size = 0 if size == 0xFFFFFFFF else size
        files[name] = _contents(image, objid, size, index, data)
    return files


def _contents(
    image: bytes,
    objid: int,
    size: int,
    index: Dict[Tuple[int, int], int],
    data: Dict[int, Tuple[int, int]],
) -> bytes:
    """Return the contents of an object, read through its index pages.

    :param image: image
    :param objid: object id
    :param size: object size
    :param index: index page by object id and span index
    :param data: object id and span index by data page
    :return: contents
    """
    table: List[int] = []
    count = (size + DATA_LEN - 1) // DATA_LEN
    span = 0
    while len(table) < count:
        page = index[(objid, span)]
        start = page * PAGE + _table_offset(span)
        room = ((page + 1) * PAGE - start) // 2
        table += struct.unpack_from(f"<{room}H", image, start)
        span += 1
    out = b""
    for number, page in enumerate(table[:count]):
        assert data.get(page) == (objid, number), f"{objid}: page {page}"
        start = page * PAGE + HEADER.size
        out += image[start : start + DATA_LEN]
    return out[:size]
