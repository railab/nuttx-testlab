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

"""NuttX DNS resolver against DNS servers on the host.

Node 0 resolves names with ``nettl -q`` (``getaddrinfo()`` with
``AF_UNSPEC``, POSIX: "A value of AF_UNSPEC for ai_family means that the
caller shall accept any address family.") through
:class:`_host_services.DnsServer`.

- RFC 1035 4.1.1: "TC TrunCation - specifies that this message was
  truncated due to length greater than that permitted on the
  transmission channel."
- RFC 1123 6.1.3.2: "If the Answer section of the response is truncated
  and if the requester supports TCP, it SHOULD try the query again using
  TCP."
- RFC 7766 5: "Stub resolver implementations (e.g., an operating
  system's DNS resolution library) MUST support TCP since to do
  otherwise would limit the interoperability between their own clients
  and upstream servers."
- RFC 3596 2.3: "An AAAA query for a specified domain name in the
  Internet class returns all associated AAAA resource records in the
  answer section of a response."
- RFC 1123 6.1.1 (B): "At a minimum, the stub resolver MUST be capable
  of directing its requests to redundant recursive name servers."
  "Stub resolvers MAY implement caching if they choose, but if so, MUST
  timeout cached information."
- RFC 1035 3.2.1: "TTL a 32 bit signed integer that specifies the time
  interval that the resource record may be cached before the source of
  the information should again be consulted."
- NuttX ``CONFIG_NETDB_DNSCLIENT_ENTRIES``: "entries will be cached and
  if the name mapping can be found in that cache, the network query can
  be avoid."  ``CONFIG_NETDB_DNSCLIENT_LIFESEC``: "Cached entries in the
  name resolution cache older than this will not be used."
- NuttX ``CONFIG_NETDB_HOSTFILE``: "Enable network host table look ups
  via gethostbyname() and gethostbyaddr()."
"""

import re
import time
from typing import Any, Set, Tuple

import pytest
from _host_services import DnsServer
from _net_common import HOST_IP, HOST_IP6, VERDICT_RE

pytestmark = [
    pytest.mark.dep_config("CONFIG_NETDB_DNSCLIENT", "CONFIG_NET_UDP"),
    pytest.mark.cmd_check("nettl_main"),
]

NODE = 0
WORKDIR = "/tl"
HOSTS_FILE = f"{WORKDIR}/hosts"
SHORT_TTL = 3
LONG_TTL = 3600
LIFESEC_MAX = 30
A = DnsServer.QTYPE_A
AAAA = DnsServer.QTYPE_AAAA
_ADDR_RE = re.compile(r"nettl: addr ([0-9a-fA-F.:]+)")
_NAME_RE = re.compile(r"nettl: name (\S+)")


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _nettl(args: str, timeout: int = 60) -> Tuple[str, str]:
    """Run nettl on the node.

    :param args: nettl arguments
    :param timeout: command timeout in seconds
    :return: verdict line (empty when missing) and the whole output
    """
    ret = _core().sendCommandReadUntilPattern(
        f"nettl {args}", pattern=VERDICT_RE, timeout=timeout
    )
    found = re.search(VERDICT_RE, ret.output)
    return (found.group(0).rstrip("\r\n") if found else "", ret.output)


def _lookup(name: str, server: str = "", timeout: int = 60) -> Set[str]:
    """Resolve a name on the node with ``getaddrinfo(AF_UNSPEC)``.

    :param name: host name
    :param server: name server added for this lookup, after the
     configured one
    :param timeout: command timeout in seconds
    :return: addresses the node printed; empty when the lookup failed
    """
    args = f"-q {name}" + (f" -a {server}" if server else "")
    verdict, output = _nettl(args, timeout)
    assert verdict, output
    if not verdict.startswith("nettl: PASS"):
        return set()
    return set(_ADDR_RE.findall(output))


def _conf_int(name: str, default: int) -> int:
    """Return an integer Kconfig value of the node.

    :param name: ``CONFIG_`` symbol
    :param default: value when the symbol is not in the configuration
    :return: the value
    """
    value = _core().conf.kv_check(name)
    return int(value) if value not in (None, False, "") else default


def _shared_cache() -> None:
    """Skip a cache test where every lookup has a cache of its own.

    Each lookup is one ``nettl`` process; in a kernel build the cache
    is part of the process, so no lookup sees the answer of another.
    """
    if _core().conf.kv_check("CONFIG_BUILD_KERNEL"):
        pytest.skip("the DNS cache is per process in kernel builds")


@pytest.mark.dep_config("CONFIG_NET_TCP")
def test_dns_truncated_retry_tcp() -> None:
    """A truncated UDP response makes the node ask again over TCP.

    RFC 1123 6.1.3.2: "If the Answer section of the response is
    truncated and if the requester supports TCP, it SHOULD try the query
    again using TCP."  RFC 7766 5: "Stub resolver implementations (e.g.,
    an operating system's DNS resolution library) MUST support TCP".
    The host server answers every UDP query with the TC bit and no
    answer, and serves TCP (RFC 1035 4.2.2 two byte length prefix).
    PASS: the node resolves the name to the address of the TCP answer,
    after an A query over UDP and an A query over TCP.
    """
    name = "trunc.testlab"
    records = {name: "10.42.0.98"}
    with DnsServer(HOST_IP, records, truncate=True, tcp=True) as server:
        addrs = _lookup(name)
    assert A in server.asked(name, "udp")
    assert A in server.asked(name, "tcp")
    assert addrs == {"10.42.0.98"}


@pytest.mark.dep_config("CONFIG_NET_IPv6")
def test_dns_aaaa_and_a() -> None:
    """A name with an A and an AAAA record resolves to both addresses.

    RFC 3596 2.3: "An AAAA query for a specified domain name in the
    Internet class returns all associated AAAA resource records in the
    answer section of a response."  POSIX getaddrinfo(): "A value of
    AF_UNSPEC for ai_family means that the caller shall accept any
    address family."  PASS: the node sends an AAAA and an A query and
    ``getaddrinfo()`` returns the IPv4 and the IPv6 address.
    """
    name = "dual.testlab"
    records = {name: ["10.42.0.97", "fc00::97"]}
    with DnsServer(HOST_IP, records) as server:
        addrs = _lookup(name)
    assert AAAA in server.asked(name, "udp")
    assert A in server.asked(name, "udp")
    assert addrs == {"10.42.0.97", "fc00::97"}


@pytest.mark.dep_config("CONFIG_NET_IPv6")
def test_dns_second_nameserver() -> None:
    """The node asks the second name server when the first is dead.

    RFC 1123 6.1.1 (B): "At a minimum, the stub resolver MUST be capable
    of directing its requests to redundant recursive name servers."
    The configured server (the host IPv4 address) receives the queries
    and never answers; the second server (the host IPv6 address, added
    with ``dns_add_nameserver()``) knows the name.  PASS: the first
    server got a query for the name and the node resolves the name to
    the address of the second server.
    """
    if _conf_int("CONFIG_NETDB_DNSSERVER_NAMESERVERS", 1) < 2:
        pytest.skip("needs CONFIG_NETDB_DNSSERVER_NAMESERVERS >= 2")
    name = "second.testlab"
    with DnsServer(HOST_IP, {}, silent=True) as dead:
        with DnsServer(HOST_IP6, {name: "10.42.0.96"}) as live:
            addrs = _lookup(name, server=HOST_IP6, timeout=170)
    assert dead.asked(name, "udp")
    assert A in live.asked(name, "udp")
    assert addrs == {"10.42.0.96"}


def test_dns_cache_ttl() -> None:
    """A cached answer is used for its TTL and not longer.

    NuttX ``CONFIG_NETDB_DNSCLIENT_ENTRIES``: "entries will be cached
    and if the name mapping can be found in that cache, the network
    query can be avoid."  RFC 1035 3.2.1: "TTL a 32 bit signed integer
    that specifies the time interval that the resource record may be
    cached before the source of the information should again be
    consulted."  RFC 1123 6.1.1 (B): "Stub resolvers MAY implement
    caching if they choose, but if so, MUST timeout cached information."
    The server answers with a TTL of 3 s.  PASS: a second lookup right
    after the first sends no query; a third lookup 5 s later sends a
    query again; every lookup returns the address.
    """
    if _conf_int("CONFIG_NETDB_DNSCLIENT_ENTRIES", 8) == 0:
        pytest.skip("needs the DNS cache (CONFIG_NETDB_DNSCLIENT_ENTRIES)")
    _shared_cache()
    name = "ttl.testlab"
    with DnsServer(HOST_IP, {name: "10.42.0.95"}, ttl=SHORT_TTL) as server:
        first = _lookup(name)
        asked = len(server.queries)
        second = _lookup(name)
        cached = len(server.queries)
        time.sleep(SHORT_TTL + 2)
        third = _lookup(name)
        expired = len(server.queries)
    assert first == second == third == {"10.42.0.95"}
    assert asked > 0
    assert cached == asked
    assert expired > cached


def test_dns_cache_lifetime() -> None:
    """A cached answer is not used after the cache lifetime.

    NuttX ``CONFIG_NETDB_DNSCLIENT_LIFESEC``: "Cached entries in the
    name resolution cache older than this will not be used."  The
    server answers with a TTL of one hour; the node is built with a
    lifetime of at most 30 s.  PASS: a second lookup right after the
    first sends no query; a third lookup 2 s after the lifetime sends a
    query again; every lookup returns the address.
    """
    lifesec = _conf_int("CONFIG_NETDB_DNSCLIENT_LIFESEC", 3600)
    entries = _conf_int("CONFIG_NETDB_DNSCLIENT_ENTRIES", 8)
    if entries == 0 or not 0 < lifesec <= LIFESEC_MAX:
        pytest.skip(
            f"needs the DNS cache with a lifetime of 1 to {LIFESEC_MAX} s"
        )
    _shared_cache()
    name = "life.testlab"
    with DnsServer(HOST_IP, {name: "10.42.0.94"}, ttl=LONG_TTL) as server:
        first = _lookup(name)
        asked = len(server.queries)
        second = _lookup(name)
        cached = len(server.queries)
        time.sleep(lifesec + 2)
        third = _lookup(name)
        expired = len(server.queries)
    assert first == second == third == {"10.42.0.94"}
    assert asked > 0
    assert cached == asked
    assert expired > cached


@pytest.fixture
def hosts_file() -> Any:
    """Write the hosts file of the node on a tmpfs, remove it afterwards.

    The node is built with ``CONFIG_NETDB_HOSTCONF_PATH`` on the tmpfs
    that the test mounts.

    :return: nothing
    """
    path = str(_core().conf.kv_check("CONFIG_NETDB_HOSTCONF_PATH")).strip('"')
    if path != HOSTS_FILE:
        pytest.skip(f"needs CONFIG_NETDB_HOSTCONF_PATH={HOSTS_FILE}")
    if _core().sendCommand("mount", WORKDIR, timeout=10) != 0:
        _core().sendCommand(f"mount -t tmpfs {WORKDIR}", timeout=10)
        assert _core().sendCommand("mount", WORKDIR, timeout=10) == 0
    _core().sendCommand(
        f'echo "10.42.0.93 hosts.testlab" > {HOSTS_FILE}', timeout=10
    )
    assert _core().sendCommand(f"cat {HOSTS_FILE}", "hosts.testlab") == 0
    yield
    _core().sendCommand(f"rm {HOSTS_FILE}", timeout=10)


@pytest.mark.dep_config("CONFIG_NETDB_HOSTFILE")
def test_dns_hosts_file_first(hosts_file: None) -> None:
    """A name in the hosts file is not asked from the DNS server.

    NuttX ``CONFIG_NETDB_HOSTFILE``: "Enable network host table look ups
    via gethostbyname() and gethostbyaddr()."  RFC 1123 6.1.3.8 leaves
    the order open: "A host may use a local host table as a backup or
    supplement to the DNS.  This raises the question of which takes
    precedence, the DNS or the host table".  The test expects the host
    table first, the usual Linux setting (``hosts: files dns`` in
    nsswitch.conf).  The hosts file and the DNS server give different
    addresses for one name.  PASS: the node resolves the name
    to the address of the hosts file, the server gets no query, and
    ``getnameinfo()`` (``nettl -Q``) of that address returns the name.
    """
    name = "hosts.testlab"
    with DnsServer(HOST_IP, {name: "10.42.0.92"}) as server:
        addrs = _lookup(name)
        verdict, output = _nettl("-Q 10.42.0.93")
    assert server.queries == []
    assert addrs == {"10.42.0.93"}
    assert verdict.startswith("nettl: PASS"), output
    assert _NAME_RE.findall(output) == [name]
