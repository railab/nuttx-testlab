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

"""The ``MRT_*`` socket interface: errors, ownership and IGMP reports.

Expected errors are those of Linux ``ip_mroute_setsockopt()`` for a task
with ``CAP_NET_ADMIN``.
"""

import threading
from typing import List, Tuple

import pytest
from _mroute_common import GROUP, GROUP6, Receiver, daemon, mr
from _router_common import HOSTS, core

pytestmark = pytest.mark.dep_config("CONFIG_NET_IPFORWARD_MULTICAST")

#: name, operations that must pass, last operation, its errno.
#: ``{a}``/``{b}`` are the node interfaces, ``{g}`` a multicast group.
ERRORS: List[Tuple[str, List[str], str, str]] = [
    ("init_twice", ["init"], "init", "EADDRINUSE"),
    ("second_socket", ["init"], "other init", "EADDRINUSE"),
    ("udp_socket", [], "udp init", "EOPNOTSUPP"),
    ("done_without_init", [], "done", "EACCES"),
    ("done_not_owner", ["init"], "other done", "EACCES"),
    ("vif_in_use", ["init", "addvif 0 {a}"], "addvif 0 {b}", "EADDRINUSE"),
    ("vif_range", ["init"], "addvif 32 {a}", "ENFILE"),
    ("vif_bad_device", ["init"], "addvif 0 #99", "EADDRNOTAVAIL"),
    ("delvif_missing", ["init"], "delvif 0", "EADDRNOTAVAIL"),
    ("delmfc_missing", ["init"], "delmfc {g} 0", "ENOENT"),
    ("parent_range", ["init"], "addmfc {g} 32 1,1", "ENFILE"),
]

FAMILIES = [pytest.param(False, id="ipv4"), pytest.param(True, id="ipv6")]


@pytest.mark.parametrize("ipv6", FAMILIES)
@pytest.mark.parametrize(
    "setup,op,error",
    [case[1:] for case in ERRORS],
    ids=[case[0] for case in ERRORS],
)
def test_mrouter_errno(
    router_ifs: List[str],
    setup: List[str],
    op: str,
    error: str,
    ipv6: bool,
) -> None:
    """Each wrong request fails with the errno of Linux."""
    names = {"a": router_ifs[0], "b": router_ifs[1]}
    names["g"] = GROUP6 if ipv6 else GROUP
    with daemon(ipv6):
        for step in setup:
            assert mr(step.format(**names)) == "PASS"
        assert mr(op.format(**names)) == error


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mrouter_version(router_ifs: List[str], ipv6: bool) -> None:
    """``MRT_VERSION`` reads 0x0305, the value of Linux."""
    with daemon(ipv6):
        ret = core().sendCommandReadUntilPattern(
            'echo "version" > /dev/routetl',
            pattern=r"routetl: (PASS|FAIL) version[^\n]*\n",
            timeout=15,
        )
    assert "routetl: version 0x0305" in str(ret.output), ret.output


@pytest.mark.parametrize("ipv6", FAMILIES)
def test_mrouter_reinit(router_ifs: List[str], ipv6: bool) -> None:
    """After ``MRT_DONE`` or a close another socket can become router."""
    with daemon(ipv6):
        assert mr("init") == "PASS"
        assert mr("done") == "PASS"
        assert mr("other init") == "PASS"
        assert mr("init") == "EADDRINUSE"
        assert mr("other done") == "PASS"
        assert mr("init") == "PASS"
        assert mr("reopen") == "PASS"
        assert mr("init") == "PASS"


def test_mrouter_igmp_report(router_ifs: List[str]) -> None:
    """The router socket receives the membership reports of other hosts.

    Linux: a multicast router gets all IGMP messages of its links, also
    for groups it did not join.
    """
    group = "239.2.2.2"
    report = rf"routetl: igmp type 0x(16|22) from {HOSTS[1]} group {group}"
    found: List[Receiver] = []
    join = threading.Timer(1, lambda: found.append(Receiver(1, group, 5801)))
    with daemon():
        assert mr("init") == "PASS"
        # join while the console is read, or the line is lost
        join.start()
        try:
            ret = core().sendCommandReadUntilPattern(
                "sleep 4", pattern=report + r"\s", timeout=10
            )
        finally:
            join.join()
            for receiver in found:
                receiver.sock.close()
    assert ret.status == 0, ret.output
