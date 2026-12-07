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
"""Host files of the ``virtio-blk-rng`` scenario and ``fstl`` checksums.

``testenv/virtio-blk-rng.sh`` creates the disk images and entropy files
that the product's QEMU arguments name under
``build/virtio-blk-rng/<product>/``.
"""

import re
import zlib
from pathlib import Path

from _fs_common import core


def host_file(name: str) -> Path:
    """Return the host path of a file QEMU was given.

    :param name: file name, e.g. ``data.img``
    :return: path, resolved like QEMU resolves it
    """
    args = str(core().conf.exec_args)
    found = re.search(
        r"[=,]([^=,\s]+/" + re.escape(name) + r")(?=[,\s]|$)", args
    )
    assert found, f"no {name} in {args!r}"
    cwd = Path(str(core().conf.exec_cwd or "."))
    return (cwd / found.group(1)).resolve()


def crc32(data: bytes) -> int:
    """Return the checksum that the NuttX CRC-32 function gives.

    :param data: bytes to sum
    :return: CRC-32, initial value 0, no final XOR
    """
    return zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF
