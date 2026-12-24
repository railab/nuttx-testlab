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

"""Check that a network test gives back every I/O buffer."""

import re
import time
from typing import Any, Dict, List, Optional

import pytest
from _net_common import HOST_IP

#: ``nfree`` of an IOB pool in ``echo info > /proc/mempool``
MEMPOOL_IOB_RE = re.compile(r"\bg_iob\d+:\s+\d+\s+\d+\s+\d+\s+(\d+)")
#: ``nfree`` in ``/proc/iobinfo`` (NuttX before the IOB mempool)
IOB_RE = re.compile(r"^\s*(\d+)\s+(-?\d+)\s+(\d+)\s+(\d+)\s*$", re.MULTILINE)
STATS_RE = re.compile(r"\t(RX|TX):[^\n]*\n\t\s+([0-9a-fA-F ]+)")
SETTLE_S = 30.0

#: A leak this small (per node) is reported as :class:`IobCountLost`
COUNT_LOST_MAX = 2

#: Kicked samples per free count snapshot
SNAPSHOT_ROUNDS = 3


def _core(node: int) -> Any:
    """Return the NTFC core handler for a product.

    :param node: product index
    :return: ``ProductCore`` instance for the product's core 0
    """
    return pytest.products[node].core(0)


def iob_free_core(core: Any) -> int:
    """Return the number of free IOBs of a core.

    The IOB pools are mempools ``g_iob1``.. whose usage ``echo info >
    /proc/mempool`` prints through SYSLOG; NuttX before the IOB mempool
    has ``/proc/iobinfo`` instead.

    :param core: NTFC core handler
    :return: sum of ``nfree`` of the IOB pools
    """
    ret = core.sendCommandReadUntilPattern(
        "echo info > /proc/mempool", pattern=r"nsh> ", timeout=10
    )
    pools = MEMPOOL_IOB_RE.findall(str(ret.output))
    if pools:
        return sum(int(n) for n in pools)
    ret = core.sendCommandReadUntilPattern(
        "cat /proc/iobinfo", pattern=r"nsh> ", timeout=10
    )
    found = IOB_RE.search(str(ret.output))
    assert (
        found
    ), f"no IOB pool in /proc/mempool or /proc/iobinfo: {ret.output}"
    return int(found.group(2))


def iob_free(node: int) -> int:
    """Return the number of free IOBs of a node.

    :param node: product index
    :return: see :func:`iob_free_core`
    """
    return iob_free_core(_core(node))


def dev_stats(node: int, dev: str) -> Dict[str, List[int]]:
    """Return the driver counters of a network device.

    :param node: product index
    :param dev: interface name, e.g. ``eth0``
    :return: ``{"RX": [...], "TX": [...]}``, empty without
     ``CONFIG_NETDEV_STATISTICS``
    """
    ret = _core(node).sendCommandReadUntilPattern(
        f"cat /proc/net/{dev}", pattern=r"nsh> ", timeout=10
    )
    return {
        m.group(1): [int(v, 16) for v in m.group(2).split()]
        for m in STATS_RE.finditer(str(ret.output))
    }


def _kick(node: int, peer: str) -> None:
    """Send one ping so the driver reclaims buffers it frees lazily.

    A driver may hold transmitted packets until a later transmission
    (e.g. virtio-net): after a kick it holds the ping's own or, now and
    then, none, so the free count after a kick varies by one.  Reads up
    to the prompt, which the next command would take for its own.

    :param node: product index
    :param peer: address to ping
    """
    _core(node).sendCommandReadUntilPattern(
        f"ping -c 1 -W 1 {peer}",
        pattern=r"packet loss[\s\S]*nsh> ",
        timeout=10,
    )


def _free_all(nodes: List[int]) -> Dict[int, int]:
    """Return the free IOB count of every node.

    :param nodes: product indexes
    :return: free IOBs per node
    """
    return {node: iob_free(node) for node in nodes}


def _snapshot(nodes: List[int], peer: str) -> Dict[int, int]:
    """Return the highest free IOB count of each node after a kick.

    After a kick a driver that reclaims lazily may still hold the kick's
    own packet, so a sample can be one lower; the highest of the samples
    is the count with nothing in flight.  A lost IOB lowers every sample.

    :param nodes: product indexes
    :param peer: address to ping
    :return: highest free IOBs per node over ``SNAPSHOT_ROUNDS`` kicks
    """
    rounds = []
    for _ in range(SNAPSHOT_ROUNDS):
        for node in nodes:
            _kick(node, peer)
        rounds.append(_free_all(nodes))
    return {node: max(r[node] for r in rounds) for node in nodes}


class IobCountLost(AssertionError):
    """At most ``COUNT_LOST_MAX`` IOBs per node are missing."""


class LeakCheck:
    """Free IOB and driver counter snapshot taken before a test."""

    def __init__(self, dev: str, peer: str) -> None:
        """Take the snapshot on every node.

        :param dev: interface whose driver counters are printed
        :param peer: address pinged to make drivers reclaim TX buffers
        """
        self.dev = dev
        self.peer = peer
        self.nodes = list(range(len(pytest.products)))
        self.before = _snapshot(self.nodes, peer)
        self.stats = {node: dev_stats(node, dev) for node in self.nodes}

    def _print_stats(self) -> None:
        """Print the driver counter deltas of every node."""
        for node in self.nodes:
            now = dev_stats(node, self.dev)
            delta = {
                key: [
                    a - b
                    for a, b in zip(vals, self.stats[node].get(key, vals))
                ]
                for key, vals in now.items()
            }
            print(f"node{node} {self.dev} counters delta: {delta}")

    def check(self, nodes: Optional[List[int]] = None) -> None:
        """Fail when a node has fewer free IOBs than before the test.

        Both counts are :func:`_snapshot` values. Waits up to
        ``SETTLE_S`` for buffers still in flight. Raises
        :class:`IobCountLost` when no node misses more than
        ``COUNT_LOST_MAX`` IOBs, so an expected failure can name that
        case alone.

        :param nodes: nodes the test used (default all)
        """
        nodes = self.nodes if nodes is None else nodes
        deadline = time.monotonic() + SETTLE_S
        after = _snapshot(nodes, self.peer)
        while (
            any(after[n] < self.before[n] for n in nodes)
            and time.monotonic() < deadline
        ):
            time.sleep(2)
            after = _snapshot(nodes, self.peer)
        self._print_stats()
        leaked = {
            n: self.before[n] - after[n]
            for n in nodes
            if after[n] < self.before[n]
        }
        msg = f"leaked IOBs per node: {leaked}"
        if leaked and max(leaked.values()) <= COUNT_LOST_MAX:
            raise IobCountLost(msg)
        assert not leaked, msg


@pytest.fixture
def net_leak(request: pytest.FixtureRequest) -> LeakCheck:
    """Return a snapshot whose ``check()`` the test calls at its end.

    The check runs in the test's call phase, so an expected failure
    marker applies to it. The interface is ``request.module.LEAK_DEV``
    (default ``eth0``), the ping peer ``request.module.LEAK_PEER``
    (default the ip-pair host).

    :param request: pytest request
    :return: snapshot taken before the test
    """
    return LeakCheck(
        getattr(request.module, "LEAK_DEV", "eth0"),
        getattr(request.module, "LEAK_PEER", HOST_IP),
    )
