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

"""RPMsg character device tests between two nodes.

Node 1 creates ``/dev/rpmsg-<name>`` through ``/dev/rpmsg/<cpu>`` and
talks to ``rpchartl serve`` on node 0, which echoes every message.

NuttX has the interface of Linux's ``drivers/rpmsg/rpmsg_char.c``
(``RPMSG_CREATE_DEV_IOCTL``, ``RPMSG_DESTROY_EPT_IOCTL``); the
expectations quote that file.
"""

import errno
import re
from typing import List

import pytest
from _rpmsg_common import core, cpuname

VERDICT_RE = r"rpchartl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"

READERS_BUG = (
    "drivers/rpmsg/rpmsg_char.c: rpmsg_eptdev_read() keeps the buffer of "
    "one blocked reader in eptdev->rdbuf; a second reader overwrites it, "
    "so one reader returns a length with no data and a message is lost"
)
TRUNCATE_BUG = (
    "drivers/rpmsg/rpmsg_char.c: rpmsg_eptdev_write() passes a message "
    "longer than an rpmsg buffer to rpmsg_send(), which sends only the "
    "part that fits and returns its size"
)
DESTROY_BUG = (
    "drivers/rpmsg/rpmsg_char.c: rpmsg_eptdev_destroy() removes the node "
    "and the endpoint but never posts rxsem, so a blocked read() never "
    "returns"
)


def _check(name: str, mode: str) -> str:
    """Run one client check against an echo server on node 0.

    :param name: endpoint name, unique per test
    :param mode: client mode
    :return: client output
    """
    ret = core(0).sendCommand(
        f"rpchartl {cpuname(1)} {name} serve &", "ready", timeout=10
    )
    assert ret == 0, "rpchartl server did not start"
    ret = core(1).sendCommandReadUntilPattern(
        f"rpchartl {cpuname(0)} {name} {mode}",
        pattern=VERDICT_RE,
        timeout=60,
    )
    out = str(ret.output)
    found = re.search(VERDICT_RE, out)
    assert found and found.group(1) == "PASS", out
    return out


def _values(out: str, key: str) -> List[str]:
    """Return the values printed as ``rpchartl: <key>=``.

    :param out: command output
    :param key: value name
    :return: values in order
    """
    return re.findall(rf"rpchartl: {key}=([^\r\n]*)", out)


def test_rpmsg_char_message_boundaries() -> None:
    """Queue three messages, read with a buffer that holds them all.

    ``rpmsg_eptdev_read``: one read dequeues one message
    (``skb_dequeue``) and returns its length.
    """
    out = _check("tlbound", "boundaries")
    assert _values(out, "len") == [
        "1 data=same",
        "100 data=same",
        "400 data=same",
    ], out


def test_rpmsg_char_short_read_discards() -> None:
    """Read a 20 byte message with an 8 byte buffer.

    ``rpmsg_eptdev_read``: it copies ``min(count, skb->len)`` and frees
    the message (``kfree_skb``), so the next read gets the next one.
    """
    out = _check("tltrunc", "truncate")
    assert _values(out, "read") == ["01234567", "next"], out
    assert _values(out, "left") == ["0"], out


def test_rpmsg_char_nonblock_read() -> None:
    """Read an empty queue with ``O_NONBLOCK``.

    ``rpmsg_eptdev_read``: "if (filp->f_flags & O_NONBLOCK) return
    -EAGAIN;".
    """
    out = _check("tlnonb", "nonblock")
    assert _values(out, "empty") == [str(errno.EAGAIN)], out
    assert _values(out, "len") == ["4"], out


def test_rpmsg_char_poll() -> None:
    """Poll for input before, during and after a queued message.

    ``rpmsg_eptdev_poll``: ``EPOLLIN`` only while
    ``!skb_queue_empty(&eptdev->queue)``.
    """
    out = _check("tlpoll", "poll")
    assert _values(out, "before") == ["0"], out
    assert _values(out, "ready") == ["1"], out
    assert _values(out, "after") == ["0"], out


@pytest.mark.xfail(strict=True, reason=READERS_BUG)
def test_rpmsg_char_two_readers() -> None:
    """Block two threads in ``read()``, then receive two messages.

    ``rpmsg_eptdev_read``: every waiter dequeues a message of its own, so
    each thread returns one of the two with its bytes and length.
    """
    out = _check("tlread", "readers")
    assert sorted(_values(out, "reader")) == ["4:AAAA", "8:BBBBBBBB"], out


def test_rpmsg_char_burst_in_order() -> None:
    """Let 50 messages queue before reading them.

    ``rpmsg_eptdev``: received messages are appended to a queue and read
    in order (``skb_queue_tail``, ``skb_dequeue``).
    """
    out = _check("tlburst", "burst")
    assert _values(out, "inorder") == ["50"], out


@pytest.mark.xfail(strict=True, reason=TRUNCATE_BUG)
def test_rpmsg_char_oversized_write() -> None:
    """Write more than an rpmsg buffer holds.

    ``rpmsg_eptdev_write`` returns the error of ``rpmsg_sendto``, and
    ``virtio_rpmsg_bus.c`` rejects a message longer than the buffer with
    ``-EMSGSIZE`` ("message is too big").
    """
    out = _check("tlbig", "oversize")
    assert _values(out, "write") == [f"-1 errno={errno.EMSGSIZE}"], out
    assert _values(out, "len") == ["4"], out


@pytest.mark.xfail(strict=True, reason=DESTROY_BUG)
def test_rpmsg_char_destroy_wakes_reader() -> None:
    """Destroy the endpoint while a thread waits in ``read()``.

    ``rpmsg_eptdev_destroy`` sets ``eptdev->ept = NULL`` and wakes the
    readers, and ``rpmsg_eptdev_read``: "We lost the endpoint while
    waiting" returns ``-EPIPE``; the device node is removed.
    """
    out = _check("tldest", "destroy")
    assert _values(out, "reader") == [f"errno{errno.EPIPE}"], out
    assert _values(out, "node") == ["gone"], out


def test_rpmsg_char_release() -> None:
    """Release a device with ``RPMSG_RELEASE_DEV_IOCTL``.

    Linux ``include/uapi/linux/rpmsg.h``: ``RPMSG_RELEASE_DEV_IOCTL``
    releases the device that ``RPMSG_CREATE_DEV_IOCTL`` made.
    """
    _check("tlrel", "poll")
    ret = core(1).sendCommandReadUntilPattern(
        f"rpchartl {cpuname(0)} tlrel release",
        pattern=VERDICT_RE,
        timeout=20,
    )
    assert _values(str(ret.output), "node") == ["gone"], ret.output
