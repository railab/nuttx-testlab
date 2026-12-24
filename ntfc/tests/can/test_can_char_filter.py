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

"""CAN character driver: software RX FIFO filter (``canopt``).

Runs on node 0 when it reaches the bus through ``/dev/can0`` (see
``_can_common.can_endpoint()``); skipped on a SocketCAN node.  The tests
send no remote frames, so that they also run on QEMU's SJA1000
(``QEMU_SJA1000_RTR_BUG`` in ``_can_common``), in a session where nothing
else is on the bus.
"""

import re
from typing import List, Tuple

import pytest
from _can_common import CAN_CHARDEV
from _canopt_common import (  # noqa: F401 - canopt_env is a fixture
    CAN_EFF_FLAG,
    MARKER_ID,
    Frame,
    canopt_env,
    canopt_start,
    canopt_verdict,
    chardev_node,
    host_send,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_CAN"),
    pytest.mark.cmd_check("canopt_main"),
    pytest.mark.usefixtures("canopt_env"),
]

#: Ends the frames the driver queued before the check (CANOPT_SYNC_ID)
SYNC_ID = 0x7FC


@pytest.fixture(autouse=True)
def chardev_only() -> None:
    """Skip unless node 0 uses the CAN character driver."""
    if not chardev_node(0):
        pytest.skip("node 0 reaches the bus over SocketCAN")


def _fifo_filter_run(
    args: str, frames: List[Frame]
) -> Tuple[List[int], List[int]]:
    """Run ``canopt cfifofilt`` while the host sends frames and a marker.

    The check drops what it reads up to the host's ``SYNC_ID`` frame
    (frames the controller took from the bus before the check) and
    prints ``canopt: synced``; the host sends only after that.

    :param args: ``-F id/mask`` and ``-E`` options for the check
    :param frames: host frames, sent before the end marker
    :return: IDs (with ``CAN_EFF_FLAG``) read on the filtered descriptor
     A and on the unfiltered descriptor B
    """
    canopt_start(0, f"cfifofilt {CAN_CHARDEV} {args}")
    host_send([Frame(SYNC_ID, 0)])
    core = pytest.products[0].core(0)
    ret = core.readUntilPattern("canopt: synced", timeout=10)
    assert "canopt: synced" in ret.output, ret.output
    host_send(frames + [Frame(MARKER_ID, 1)])
    ret = canopt_verdict(0)
    assert ret.startswith("canopt: PASS cfifofilt"), ret
    lists = dict(re.findall(r"\b(a|b)=(\S+)", ret))
    got = {
        name: [] if ids == "-" else [int(x, 16) for x in ids.split(",")]
        for name, ids in lists.items()
    }
    return got["a"], got["b"]


def test_can_char_fifo_filter() -> None:
    """CANIOC_SET_FIFO_FILTER filters one descriptor's RX FIFO only.

    include/nuttx/can/can.h: CANIOC_SET_FIFO_FILTER "Sets RX software
    FIFO filtering.  The filter applies only to the opened file
    descriptor used for the call, not to the other opened descriptors."
    and ``struct can_filter_s``: "reject = ((filter->id ^ id) &
    filter->id_mask);".  CANIOC_GET_FIFO_FILTER "Gets RX software FIFO
    settings for the file descriptor": the check compares it with what
    was set.

    ``/dev/can0`` is opened twice; descriptor A gets id 0x120, id_mask
    0x7F0, B none.  Of host frames 0x100, 0x125, 0x12F and 0x130, A
    reads only 0x125 and 0x12F, B all four, in order.
    """
    sent = [0x100, 0x125, 0x12F, 0x130]
    got_a, got_b = _fifo_filter_run(
        "-F 120/7f0", [Frame(can_id, 8) for can_id in sent]
    )
    assert got_a == [0x125, 0x12F]
    assert got_b == sent


@pytest.mark.dep_config("CONFIG_CAN_EXTID")
def test_can_char_fifo_filter_extid() -> None:
    """The FIFO filter matches 29-bit IDs and the EXTID flag.

    include/nuttx/can/can.h, ``struct can_filter_s``: "reject =
    ((filter->id ^ id) & filter->id_mask);  The same logic is applied
    to flags as well."  With ``CONFIG_CAN_EXTID`` ``id``/``id_mask``
    are 32-bit and ``extid``/``extid_mask`` exist.

    Descriptor A gets id 0x125, id_mask 0x1FFFFFFF, extid 1, extid_mask
    1, B none.  Of host frames 0x125 (standard), 0x125 (extended) and
    0x10000125 (extended), A reads only the extended 0x125, B all three.
    """
    sent = [0x125, CAN_EFF_FLAG | 0x125, CAN_EFF_FLAG | 0x10000125]
    got_a, got_b = _fifo_filter_run(
        "-F 125/1fffffff -E 1", [Frame(can_id, 8) for can_id in sent]
    )
    assert got_a == [CAN_EFF_FLAG | 0x125]
    assert got_b == sent
