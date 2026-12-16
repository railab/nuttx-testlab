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

"""``/proc/rpmsg`` of the two rpmsg nodes.

Kconfig ``RPMSG_PROCFS``: "Add /proc/rpmsg, which lists the local and
the remote CPU of every registered rpmsg device."
"""

import re

import pytest
from _rpmsg_common import core, cpuname, run

CLIENT_RE = r"rpsocktl: (PASS|FAIL) (?!server)[^\r\n]*(?=[\r\n])"

STOP_PEER_BUG = (
    "drivers/rptun/rptun_ivshmem.c:848 rptun_ivshmem_stop() returns 0 "
    "without telling the remote, so rptun_stop() (drivers/rptun/"
    "rptun.c:305) never sends RPTUN_STATUS_STOP: the remote keeps its "
    "rpmsg device and a recv() on a connected socket there stays blocked"
)


def _linked(node: int) -> bool:
    """Tell whether ``/proc/rpmsg`` of a node lists the other node.

    :param node: product index
    :return: True if a line names this CPU and the other one
    """
    out = run(node, "cat /proc/rpmsg")
    line = rf"^{cpuname(node)}\s+{cpuname(1 - node)}\s*$"
    return re.search(line, out.replace("\r", ""), re.MULTILINE) is not None


def test_rpmsg_procfs_cpus() -> None:
    """``/proc/rpmsg`` of each node lists its CPU and the other node's."""
    assert _linked(0), run(0, "cat /proc/rpmsg")
    assert _linked(1), run(1, "cat /proc/rpmsg")


@pytest.mark.xfail(strict=True, reason=STOP_PEER_BUG)
def test_rptun_stop_ends_peer_connection(reboot_after_failure: None) -> None:
    """``rptun stop`` on the master ends the connections of the remote.

    NuttX Documentation/os/drivers/special/rptun/api_reference.rst, "NSH
    Commands": "``rptun stop`` Stop the remote core."  Node 1's client
    waits in recv() on a connection to node 0's server when node 0 runs
    ``rptun stop``.  No command runs on node 1: its recv() must end,
    recv(): "If no messages are available to be received and the peer
    has performed an orderly shutdown, recv() shall return 0." or
    "[ECONNRESET] A connection was forcibly closed by a peer."; its
    send() then fails, send(): "[EPIPE] The socket is shut down for
    writing, or the socket is connection-mode and is no longer
    connected." or "[ECONNRESET] A connection was forcibly closed by a
    peer."
    """
    ret = core(0).sendCommand(
        "rpsocktl -s -t 60 tl-stop &", "listening", timeout=10
    )
    assert ret == 0, "rpsocktl server did not start"
    ret = core(1).sendCommand(
        f"rpsocktl -c {cpuname(0)} -m hangup -t 20 tl-stop &",
        "rpsocktl: connected",
        timeout=10,
    )
    assert ret == 0, "rpsocktl client did not connect"

    run(0, f"rptun stop /dev/rptun/{cpuname(1)}")
    out = str(core(1).readUntilPattern(CLIENT_RE, timeout=30).output)
    found = re.search(CLIENT_RE, out)
    assert found, out
    assert found.group(0).startswith("rpsocktl: PASS hangup"), found.group(0)
