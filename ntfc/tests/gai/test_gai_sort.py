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

"""Order of the ``getaddrinfo()`` results, RFC 6724 section 6.

Node 0 resolves a name with ``nettl -q`` (``getaddrinfo()`` with
``AF_UNSPEC``), which prints the addresses in the order of the result.
The test gives the interface the IPv6 candidate source addresses of its
case; the IPv4 source is always 10.42.0.10, on the subnet of the DNS
server.  A default router is set, so a destination outside the prefixes
of the node is reachable (``connect()`` sends no packet, the router does
not have to exist).

- RFC 6724 2.1: "it SHOULD operate according to the algorithms specified
  here in conjunction with the following default policy table" (::1/128
  50 0, ::/0 40 1, ::ffff:0:0/96 35 4, fc00::/7 3 13, ...).
- RFC 6724 6: "The algorithm sorts together both IPv6 and IPv4
  addresses.  To find the attributes of an IPv4 address in the policy
  table, the IPv4 address MUST be represented as an IPv4-mapped
  address."
- RFC 6724 6: "The pair-wise comparison of destination addresses consists
  of ten rules, which MUST be applied in order."
"""

import re
from typing import Any, Iterator, List, Sequence, Tuple

import pytest
from _host_services import DnsServer
from _net_common import HOST_IP, VERDICT_RE

pytestmark = [
    pytest.mark.dep_config(
        "CONFIG_NETDB_GETADDRINFO_SORT", "CONFIG_NETDEV_MULTIPLE_IPv6"
    ),
    pytest.mark.cmd_check("nettl_main"),
]

NODE = 0
IFNAME = "eth0"
NAME = "sort.gai.testlab"
NODE_ULA = "fc00::10/64"
GATEWAY = "fe80::fffe"
_ADDR_RE = re.compile(r"nettl: addr ([0-9a-fA-F.:]+)")
_IFADDR_RE = re.compile(r"inet6 addr:\s*([0-9a-fA-F:]+/\d+)")
_ROUTER_RE = re.compile(r"inet6 DRaddr:\s*([0-9a-fA-F:]+)")


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _ifconfig() -> str:
    """Return the ``ifconfig`` output of the interface.

    :return: command output
    """
    ret = _core().sendCommandReadUntilPattern(
        f"ifconfig {IFNAME}; echo tl-end",
        pattern=r"[\r\n]tl-end[\r\n]",
        timeout=10,
    )
    return str(ret.output)


def _ifaddrs() -> List[str]:
    """Return the IPv6 addresses of the interface.

    :return: ``address/prefixlen`` of each
    """
    return [
        a for a in _IFADDR_RE.findall(_ifconfig()) if not a.startswith("::/")
    ]


def _gateway(addr: str) -> None:
    """Set the IPv6 default router of the interface.

    :param addr: router address, ``::`` for none
    """
    _core().sendCommand(f"ifconfig {IFNAME} inet6 gw {addr}", timeout=10)


def _ifchange(action: str, addrs: Sequence[str]) -> None:
    """Add or remove IPv6 addresses of the interface.

    :param action: ``add`` or ``del``
    :param addrs: ``address/prefixlen`` list
    """
    for addr in addrs:
        _core().sendCommand(
            f"ifconfig {IFNAME} inet6 {action} {addr}", timeout=10
        )


@pytest.fixture
def sources(request: pytest.FixtureRequest) -> Iterator[None]:
    """Set the IPv6 addresses of the node, restore them afterwards.

    :param request: ``request.param`` is the list of the addresses
    :return: nothing
    """
    original = _ifaddrs()
    assert original
    router = _ROUTER_RE.search(_ifconfig())
    assert router
    try:
        _ifchange("del", original)
        _ifchange("add", request.param)
        assert len(_ifaddrs()) == len(request.param)
        _gateway(GATEWAY)
        yield
    finally:
        _ifchange("del", _ifaddrs())
        _ifchange("add", original)
        _gateway(router.group(1))


def _sources(*addrs: str) -> Any:
    """Parametrize the :func:`sources` fixture with one address list.

    :param addrs: ``address/prefixlen`` of the node
    :return: the mark
    """
    return pytest.mark.parametrize(
        "sources", [list(addrs)], ids=["src"], indirect=True
    )


def _order(records: Tuple[str, ...]) -> List[str]:
    """Resolve a name with the given records on the node.

    :param records: addresses in the order the server returns them; the
     node asks for the AAAA records before the A records
    :return: addresses in the order of the result, without repeats
    """
    with DnsServer(HOST_IP, {NAME: list(records)}):
        ret = _core().sendCommandReadUntilPattern(
            f"nettl -q {NAME}", pattern=VERDICT_RE, timeout=60
        )
    assert "nettl: PASS" in ret.output, ret.output
    return list(dict.fromkeys(_ADDR_RE.findall(ret.output)))


@_sources(NODE_ULA)
def test_sort_matching_label(sources: None) -> None:
    """A ULA source puts IPv4 before a global IPv6 destination (rule 5).

    RFC 6724 6, Rule 5: "If Label(Source(DA)) = Label(DA) and
    Label(Source(DB)) <> Label(DB), then prefer DA."  The IPv6 source is
    fc00::10 (label 13), the destination 2001:db8:1::1 has label 1, the
    IPv4 source and destination both label 4.  PASS: IPv4, then IPv6.
    """
    order = _order(
        (
            "2001:db8:1::1",
            "198.51.100.121",
        )
    )
    assert order == ["198.51.100.121", "2001:db8:1::1"]


@_sources(NODE_ULA)
def test_sort_precedence_ula(sources: None) -> None:
    """IPv4 comes before a ULA destination (rule 6).

    RFC 6724 6, Rule 6: "If Precedence(DA) > Precedence(DB), then prefer
    DA."  fc00::/7 has precedence 3, ::ffff:0:0/96 has 35; scope and
    label match for both.  PASS: IPv4, then IPv6.
    """
    order = _order(
        (
            "fc00::97",
            "10.42.0.97",
        )
    )
    assert order == ["10.42.0.97", "fc00::97"]


@_sources("2001:db8:1::2/64", "fe80::1/64")
def test_sort_precedence_global_ipv6(sources: None) -> None:
    """A global IPv6 destination comes before IPv4 (rule 6).

    RFC 6724 10.2: "Candidate Source Addresses: 2001:db8:1::2 or fe80::1
    or 10.1.2.4 ... Result: 2001:db8:1::1 (src 2001:db8:1::2) then
    10.1.2.3 (src 10.1.2.4) (prefer higher precedence)".  PASS: that
    order, with the IPv4 addresses of the testlab.
    """
    order = _order(
        (
            "198.51.100.121",
            "2001:db8:1::1",
        )
    )
    assert order == ["2001:db8:1::1", "198.51.100.121"]


@_sources("fe80::1/64")
def test_sort_matching_scope(sources: None) -> None:
    """With only a link-local IPv6 source IPv4 comes first (rule 2).

    RFC 6724 10.2: "Candidate Source Addresses: fe80::1 or
    198.51.100.117 Destination Address List: 2001:db8:1::1 or
    198.51.100.121 Result: 198.51.100.121 (src 198.51.100.117) then
    2001:db8:1::1 (src fe80::1) (prefer matching scope)".
    """
    order = _order(
        (
            "2001:db8:1::1",
            "198.51.100.121",
        )
    )
    assert order == ["198.51.100.121", "2001:db8:1::1"]


@_sources()
def test_sort_unusable(sources: None) -> None:
    """A destination without a source address comes last (rule 1).

    RFC 6724 6, Rule 1: "If DB is known to be unreachable or if
    Source(DB) is undefined, then prefer DA."  The node has no IPv6
    address.  PASS: IPv4, then IPv6.
    """
    order = _order(
        (
            "2001:db8:1::1",
            "198.51.100.121",
        )
    )
    assert order == ["198.51.100.121", "2001:db8:1::1"]


@_sources("2001:db8:1::2/64", "fe80::2/64")
def test_sort_smaller_scope(sources: None) -> None:
    """A link-local destination comes before a global one (rule 8).

    RFC 6724 10.2: "Candidate Source Addresses: 2001:db8:1::2 or fe80::2
    Destination Address List: 2001:db8:1::1 or fe80::1 Result: fe80::1
    (src fe80::2) then 2001:db8:1::1 (src 2001:db8:1::2) (prefer smaller
    scope)".  An IPv4 destination is added, last by precedence (rule 6).
    """
    order = _order(
        (
            "2001:db8:1::1",
            "fe80::1",
            "198.51.100.121",
        )
    )
    assert order == ["fe80::1", "2001:db8:1::1", "198.51.100.121"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo.c:ai_sort() returns early unless the "
        "result has IPv4 and IPv6 addresses"
    ),
)
@_sources("2001:db8:1::2/64", "fe80::2/64")
def test_sort_smaller_scope_ipv6_only(sources: None) -> None:
    """The rules also order a result with IPv6 addresses only.

    RFC 6724 10.2: "Candidate Source Addresses: 2001:db8:1::2 or fe80::2
    Destination Address List: 2001:db8:1::1 or fe80::1 Result: fe80::1
    (src fe80::2) then 2001:db8:1::1 (src 2001:db8:1::2) (prefer smaller
    scope)".  PASS: fe80::1, then 2001:db8:1::1.
    """
    order = _order(
        (
            "2001:db8:1::1",
            "fe80::1",
        )
    )
    assert order == ["fe80::1", "2001:db8:1::1"]


@_sources("2001:db8:1::2/64", "2001:db8:3f44::2/64", "fe80::2/64")
def test_sort_longest_prefix(sources: None) -> None:
    """Of two IPv6 destinations the closer one comes first (rule 9).

    RFC 6724 10.2: "Candidate Source Addresses: 2001:db8:1::2 or
    2001:db8:3f44::2 or fe80::2 Destination Address List: 2001:db8:1::1
    or 2001:db8:3ffe::1 Result: 2001:db8:1::1 (src 2001:db8:1::2) then
    2001:db8:3ffe::1 (src 2001:db8:3f44::2) (longest matching prefix)".
    An IPv4 destination is added, last by precedence (rule 6).
    """
    order = _order(
        (
            "2001:db8:3ffe::1",
            "2001:db8:1::1",
            "198.51.100.121",
        )
    )
    assert order == ["2001:db8:1::1", "2001:db8:3ffe::1", "198.51.100.121"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo.c:ai_getattr() counts the common prefix "
        "over all 128 bits, not up to the prefix length of the "
        "source"
    ),
)
@_sources(NODE_ULA)
def test_sort_prefix_up_to_source_prefix(sources: None) -> None:
    """The common prefix ends at the prefix of the source (rule 9).

    RFC 6724 2.2: "We define the common prefix length CommonPrefixLen(S,
    D) of a source address S and a destination address D as the length of
    the longest prefix ... that the two addresses have in common, up to
    the length of S's prefix".  Rule 10: "Otherwise, leave the order
    unchanged."  The source is fc00::10/64; fc00::f000:1 and fc00::11
    both share those 64 bits.  PASS: they keep the order of the server.
    """
    order = _order(
        (
            "fc00::f000:1",
            "fc00::11",
            "10.42.0.97",
        )
    )
    assert order == ["10.42.0.97", "fc00::f000:1", "fc00::11"]


@_sources(NODE_ULA)
def test_sort_keeps_order(sources: None) -> None:
    """Addresses that no rule orders keep the order of the lookup.

    RFC 6724 6, Rule 10: "If DA preceded DB in the original list, prefer
    DA.  Otherwise, prefer DB."  Two IPv4 addresses with the same
    attributes and a ULA, which rule 6 puts last.
    """
    order = _order(
        (
            "fc00::97",
            "198.51.100.122",
            "198.51.100.121",
        )
    )
    assert order == ["198.51.100.122", "198.51.100.121", "fc00::97"]
