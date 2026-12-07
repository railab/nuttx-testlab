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

"""INPUT chain rules with the tcp ``--syn`` and the ``limit`` matches.

Semantics from iptables-extensions(8); the NuttX ``iptables`` command
documents the same options (Documentation/applications/system/iptables).
"""

import socket
from typing import Iterator, List

import pytest
from _net_common import pattern
from _router_common import NODES, core, iptables, netns

pytestmark = [
    pytest.mark.dep_config("CONFIG_NET_IPFILTER", "CONFIG_SYSTEM_IPTABLES"),
    pytest.mark.usefixtures("router_ifs"),
]


@pytest.fixture
def rules() -> Iterator[List[str]]:
    """Delete the INPUT rules a test appended, in reverse order.

    :return: list the test fills with the appended rule specifications
    """
    added: List[str] = []
    yield added
    for rule in reversed(added):
        iptables(f"-D INPUT {rule}")


def _echo(sock: socket.socket, offset: int, nbytes: int) -> bool:
    """Echo ``nbytes`` of the nettl pattern over a connected socket.

    :param sock: TCP socket connected to a ``nettl -s`` server
    :param offset: stream offset of the first byte
    :param nbytes: bytes to send
    :return: True when every echoed byte matches
    """
    end = offset + nbytes
    while offset < end:
        chunk = pattern(offset, min(512, end - offset))
        sock.sendall(chunk)
        echo = b""
        while len(echo) < len(chunk):
            data = sock.recv(len(chunk) - len(echo))
            if not data:
                return False
            echo += data
        if echo != chunk:
            return False
        offset += len(chunk)
    return True


def _connect(port: int, timeout: float) -> socket.socket:
    """Open a TCP connection from host A to the node's A address.

    :param port: node port
    :param timeout: connect and I/O timeout in seconds
    :return: connected socket
    """
    with netns(0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((NODES[0], port))
    except OSError:
        sock.close()
        raise
    return sock


def test_filter_syn_drop(rules: List[str]) -> None:
    """A ``--syn`` DROP rule blocks new connections, not open ones.

    iptables-extensions(8), tcp, ``--syn``: "Only match TCP packets with
    the SYN bit set and the ACK,RST and FIN bits cleared.  Such packets
    are used to request TCP connection initiation; for example, blocking
    such packets coming in an interface will prevent incoming TCP
    connections, but outgoing TCP connections will be unaffected."

    A connection opened before the rule carries no such segment, so it
    keeps echoing; a connect() after the rule gets no answer.
    """
    port = 5760
    ret = core().sendCommand(
        f"nettl -s -C 2 -p {port} -t 30 &", "listening", timeout=10
    )
    assert ret == 0
    first = _connect(port, 10)
    with first:
        assert _echo(first, 0, 16 * 1024)
        rule = f"-p tcp --syn --dport {port} -j DROP"
        iptables(f"-A INPUT {rule}")
        rules.append(rule)
        with pytest.raises(socket.timeout):
            _connect(port, 3).close()
        assert _echo(first, 16 * 1024, 16 * 1024)
        iptables(f"-D INPUT {rule}")
        rules.remove(rule)
        second = _connect(port, 10)
        with second:
            assert _echo(second, 0, 16 * 1024)
