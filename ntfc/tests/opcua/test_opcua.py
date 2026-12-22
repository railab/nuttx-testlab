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

"""OPC UA: the S2OPC server (examples/s2opc) on node 0, asyncua on the host.

Expected results are quoted from OPC 10000-4 (services), OPC 10000-5
(information model) and OPC 10000-6 (mappings).
"""

import asyncio
import re
import socket
import struct
import time
from typing import Any, Awaitable, Callable, List, Tuple

import pytest
from _net_common import NODE_IPS
from asyncua import Client, ua

pytestmark = [pytest.mark.dep_config("CONFIG_EXAMPLES_S2OPC")]

PORT = 4841
URL = f"opc.tcp://{NODE_IPS[0]}:{PORT}"
TIMEOUT = 20
STATE_ID = 2259  # Server_ServerStatus_State
TIME_ID = 2258  # Server_ServerStatus_CurrentTime

# OPC 10000-6 status codes

BAD_TYPE_INVALID = 0x807E0000  # Bad_TcpMessageTypeInvalid
BAD_URL_INVALID = 0x80830000  # Bad_TcpEndpointUrlInvalid


RESTART_BUG = (
    "apps/examples/s2opc/s2opc_main.c: SOPC_AddressSpace_Delete() clears "
    "the static SOPC_Embedded_VariableVariant array; in a flat build the "
    "next run has an empty NamespaceArray and exits with status 1"
)


def _run(cmd: str, pattern: str = r"nsh> ", timeout: int = 20) -> str:
    """Run a command on the node until a pattern appears.

    :param cmd: NSH command line
    :param pattern: regex to wait for
    :param timeout: seconds to wait
    :return: command output
    """
    ret = (
        pytest.products[0]
        .core(0)
        .sendCommandReadUntilPattern(cmd, pattern=pattern, timeout=timeout)
    )
    return str(ret.output)


def _listening() -> bool:
    """Check that the server accepts a TCP connection.

    :return: True when the port is open
    """
    try:
        with socket.create_connection((NODE_IPS[0], PORT), timeout=5):
            return True
    except OSError:
        return False


def _start_server() -> None:
    """Start the server in the background and wait for its port."""
    _run(f"s2opc {URL} &", pattern=r"Ctrl-C", timeout=30)
    end = time.monotonic() + TIMEOUT
    while not _listening():
        assert time.monotonic() < end, "server port not open"
        time.sleep(0.2)


@pytest.fixture
def server() -> None:
    """Have the server running (it survives between tests)."""
    if not _listening():
        _start_server()


def _session(body: Callable[[Client], Awaitable[Any]]) -> Any:
    """Run a coroutine in an anonymous session.

    :param body: coroutine function of the connected client
    :return: its result
    """

    async def run() -> Any:
        async with Client(URL, timeout=TIMEOUT) as client:
            return await body(client)

    return asyncio.run(run())


def _var(client: Client, name: str) -> Any:
    """Return a writable variable of the server's address space.

    :param client: connected client
    :param name: string identifier in namespace 1
    :return: node
    """
    return client.get_node(ua.NodeId(name, 1))


async def _write(node: Any, value: Any, vtype: Any) -> None:
    """Write a value without status and timestamps.

    The variables do not permit writing those (AccessLevel bits).

    :param node: variable
    :param value: value
    :param vtype: its type
    """
    await node.write_attribute(
        ua.AttributeIds.Value, ua.DataValue(ua.Variant(value, vtype))
    )


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Receive exactly ``size`` bytes, or less if the peer closes.

    :param sock: socket
    :param size: bytes wanted
    :return: received bytes
    """
    data = b""
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            break
        data += part
    return data


def _uacp(msg_type: bytes, url: bytes, bufsize: int) -> Tuple[bytes, bytes]:
    """Send one connection protocol message and read the answer.

    :param msg_type: 3-byte MessageType
    :param url: EndpointUrl
    :param bufsize: requested receive and send buffer size
    :return: answer (header and body), bytes received after it
    """
    body = struct.pack("<IIIIIi", 0, bufsize, bufsize, 0, 0, len(url)) + url
    head = msg_type + b"F" + struct.pack("<I", 8 + len(body))
    with socket.create_connection((NODE_IPS[0], PORT), TIMEOUT) as sock:
        sock.sendall(head + body)
        answer = _recv_exact(sock, 8)
        assert len(answer) == 8, "closed without an answer"
        size = struct.unpack("<I", answer[4:])[0]
        answer += _recv_exact(sock, size - 8)
        if answer[:3] != b"ERR":
            return answer, b""
        return answer, sock.recv(1)


@pytest.mark.usefixtures("server")
@pytest.mark.parametrize("bufsize", [8192, 65535, 1000000])
def test_opcua_hello_ack(bufsize: int) -> None:
    """The Acknowledge buffers do not exceed what the Hello asked for.

    OPC 10000-6 7.1.2.4: "This value shall not be larger than the
    SendBufferSize requested in the Hello Message." (and the same for
    SendBufferSize), "Shall be at least 8192 bytes if the SendBufferSize
    requested in the Hello Message is >= 8192 bytes."

    :param bufsize: requested buffer size
    """
    answer, _ = _uacp(b"HEL", URL.encode(), bufsize)
    assert answer[:4] == b"ACKF", answer
    _, recv, send = struct.unpack("<III", answer[8:20])
    assert 8192 <= recv <= bufsize
    assert 8192 <= send <= bufsize


@pytest.mark.usefixtures("server")
@pytest.mark.parametrize(
    "msg_type,url,code",
    [
        (b"XYZ", URL.encode(), BAD_TYPE_INVALID),
        (b"HEL", URL.encode() + b"/" + b"a" * 4096, BAD_URL_INVALID),
    ],
    ids=["message-type", "url-too-long"],
)
def test_opcua_uacp_error(msg_type: bytes, url: bytes, code: int) -> None:
    """A protocol error gets an Error message and the connection closes.

    OPC 10000-6 7.1.5: "When a protocol level error occurs that cannot
    be recovered, the Server shall send an Error Message to the Client";
    7.1.2.3: "Servers shall return a Bad_TcpEndpointUrlInvalid Error
    Message and close the connection if the length exceeds 4096".

    :param msg_type: MessageType sent
    :param url: EndpointUrl sent
    :param code: expected StatusCode
    """
    answer, rest = _uacp(msg_type, url, 65535)
    assert answer[:4] == b"ERRF", answer
    assert struct.unpack("<I", answer[8:12])[0] == code, answer
    assert rest == b""
    _session(lambda c: c.get_node(ua.NodeId(STATE_ID)).read_value())


@pytest.mark.usefixtures("server")
def test_opcua_get_endpoints() -> None:
    """The one configured endpoint is returned by GetEndpoints.

    OPC 10000-4 5.5.4.1: "This Service returns the Endpoints supported by
    a Server".  The example offers SecurityPolicy None with anonymous
    users only.
    """

    async def run() -> List[Any]:
        client = Client(URL, timeout=TIMEOUT)
        return await client.connect_and_get_server_endpoints()

    endpoints = asyncio.run(run())
    assert len(endpoints) == 1, endpoints
    assert endpoints[0].EndpointUrl == URL
    assert endpoints[0].SecurityMode == ua.MessageSecurityMode.None_
    assert [t.TokenType for t in endpoints[0].UserIdentityTokens] == [
        ua.UserTokenType.Anonymous
    ]


@pytest.mark.usefixtures("server")
def test_opcua_username_rejected() -> None:
    """A user name token is refused by an anonymous-only endpoint.

    OPC 10000-4 5.7.3.2: "The EndpointDescription specifies what
    UserIdentityTokens the Server shall accept."
    """

    async def run() -> None:
        client = Client(URL, timeout=TIMEOUT)
        client.set_user("user")
        client.set_password("secret")
        async with client:
            pass

    with pytest.raises(ua.UaStatusCodeError) as err:
        asyncio.run(run())
    assert err.value.code in (
        ua.StatusCodes.BadIdentityTokenInvalid,
        ua.StatusCodes.BadIdentityTokenRejected,
    ), err.value


@pytest.mark.usefixtures("server")
def test_opcua_server_status() -> None:
    """The server reports Running and its current time advances.

    OPC 10000-5 12.6: RUNNING (0) "The Server is running normally."
    """

    async def run(client: Client) -> None:
        now = client.get_node(ua.NodeId(TIME_ID))
        assert await client.get_node(ua.NodeId(STATE_ID)).read_value() == 0
        first = await now.read_value()
        await asyncio.sleep(2)
        delta = (await now.read_value() - first).total_seconds()
        assert 1 <= delta <= 5, delta

    _session(run)


@pytest.mark.usefixtures("server")
@pytest.mark.parametrize(
    "name,value,vtype",
    [
        ("PubBool", False, ua.VariantType.Boolean),
        ("PubByte", 200, ua.VariantType.Byte),
        ("PubInt16", -12345, ua.VariantType.Int16),
        ("PubUInt32", 0xDEADBEEF, ua.VariantType.UInt32),
        ("PubString", "nuttx-testlab", ua.VariantType.String),
        ("PubString", "0123456789abcdef" * 3750, ua.VariantType.String),
    ],
    ids=["bool", "byte", "int16", "uint32", "string", "string-60000"],
)
def test_opcua_write_read(name: str, value: Any, vtype: Any) -> None:
    """A written value is read back.

    OPC 10000-4 5.11.4.1: "The values are written to the data source".
    The 60000-byte string spans many TCP segments in both directions.

    :param name: variable
    :param value: value written
    :param vtype: its type
    """

    async def write(client: Client) -> None:
        await _write(_var(client, name), value, vtype)

    _session(write)
    assert _session(lambda c: _var(c, name).read_value()) == value


@pytest.mark.usefixtures("server")
def test_opcua_write_type_mismatch() -> None:
    """A write with another type fails and keeps the value.

    OPC 10000-4 5.11.4.2: "A Server shall return a Bad_TypeMismatch error
    if the data type of the written value is not the same type or
    subtype".
    """

    async def run(client: Client) -> None:
        node = _var(client, "PubInt16")
        before = await node.read_value()
        with pytest.raises(ua.uaerrors.BadTypeMismatch):
            await _write(node, "x", ua.VariantType.String)
        assert await node.read_value() == before

    _session(run)


@pytest.mark.usefixtures("server")
def test_opcua_read_errors() -> None:
    """Unknown nodes and attributes give their status codes.

    OPC 10000-4 Table 179: Bad_NodeIdUnknown "The node id refers to a
    node that does not exist in the Server address space.",
    Bad_AttributeIdInvalid "The attribute is not supported for the
    specified node."
    """

    async def run(client: Client) -> None:
        with pytest.raises(ua.uaerrors.BadNodeIdUnknown):
            await _var(client, "NoSuchNode").read_value()
        with pytest.raises(ua.uaerrors.BadAttributeIdInvalid):
            await client.get_node(ua.NodeId(85)).read_value()

    _session(run)


@pytest.mark.usefixtures("server")
def test_opcua_browse_next() -> None:
    """What did not fit in a Browse comes with BrowseNext.

    OPC 10000-4 5.9.3.1: BrowseNext is used when "the number of results
    to return exceeds the maximum number of results to return that was
    specified" by the Client.
    """

    async def run(client: Client) -> None:
        folder = client.get_node(ua.NodeId("PubVars", 1))
        total = {c.nodeid for c in await folder.get_children()}
        desc = ua.BrowseDescription(
            NodeId=folder.nodeid,
            BrowseDirection=ua.BrowseDirection.Forward,
            ReferenceTypeId=ua.NodeId(ua.ObjectIds.HierarchicalReferences),
            IncludeSubtypes=True,
            ResultMask=ua.BrowseResultMask.All,
        )
        params = ua.BrowseParameters(
            RequestedMaxReferencesPerNode=1, NodesToBrowse=[desc]
        )
        result = (await client.uaclient.browse(params))[0]
        found = []
        while True:
            assert len(result.References) <= 1
            found += [r.NodeId for r in result.References]
            if not result.ContinuationPoint:
                break
            result = (
                await client.uaclient.browse_next(
                    ua.BrowseNextParameters(
                        ReleaseContinuationPoints=False,
                        ContinuationPoints=[result.ContinuationPoint],
                    )
                )
            )[0]
        assert len(total) > 1
        assert len(found) == len(total) and set(found) == total

    _session(run)


class _Changes:
    """Subscription handler queueing the notified values."""

    def __init__(self) -> None:
        """Create the queue."""
        self.values: "asyncio.Queue[Any]" = asyncio.Queue()

    def datachange_notification(self, node: Any, val: Any, data: Any) -> None:
        """Queue one value.

        :param node: monitored node
        :param val: value
        :param data: raw notification
        """
        self.values.put_nowait(val)


@pytest.mark.usefixtures("server")
def test_opcua_subscription() -> None:
    """A monitored item reports its first sample and each change.

    OPC 10000-4 5.13.1.3: for an enabled item "the Server shall report
    the first sample as soon as possible"; 5.13.1.1: "Variable values are
    monitored for a change in value or a change in their status."
    """

    async def run(client: Client) -> None:
        node = _var(client, "PubUInt32")
        await _write(node, 1, ua.VariantType.UInt32)
        changes = _Changes()
        sub = await client.create_subscription(100, changes)
        await sub.subscribe_data_change(node)
        assert await asyncio.wait_for(changes.values.get(), 10) == 1
        for value in range(2, 7):
            await _write(node, value, ua.VariantType.UInt32)
            assert await asyncio.wait_for(changes.values.get(), 10) == value
        await sub.delete()

    _session(run)


@pytest.mark.usefixtures("server")
def test_opcua_concurrent_sessions() -> None:
    """Five sessions are served at the same time."""

    async def one(barrier: asyncio.Barrier) -> None:
        async with Client(URL, timeout=TIMEOUT) as client:
            await barrier.wait()
            for _ in range(20):
                node = client.get_node(ua.NodeId(STATE_ID))
                assert await node.read_value() == 0

    async def run() -> None:
        barrier = asyncio.Barrier(5)
        await asyncio.wait_for(
            asyncio.gather(*(one(barrier) for _ in range(5))), 60
        )

    asyncio.run(run())


@pytest.mark.usefixtures("server")
def test_opcua_client_abort() -> None:
    """The server goes on after clients drop without closing."""

    async def abort() -> None:
        client = Client(URL, timeout=TIMEOUT)
        await client.connect()
        sock = client.uaclient.protocol.transport.get_extra_info("socket")
        sock.setsockopt(
            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
        )
        client.uaclient.protocol.transport.abort()

    for _ in range(3):
        asyncio.run(abort())
    _session(lambda c: c.get_node(ua.NodeId(STATE_ID)).read_value())


def _used() -> int:
    """Return the used bytes of the node's user heap.

    :return: bytes
    """
    match = re.search(r"(\d+)\s+(\d+)\s+(\d+).*Umem", _run("free"))
    assert match, "no Umem line"
    return int(match.group(2))


@pytest.mark.usefixtures("server")
def test_opcua_session_leak() -> None:
    """Closed sessions give their memory back."""

    def cycle(count: int) -> int:
        for _ in range(count):
            _session(lambda c: c.get_node(ua.NodeId(STATE_ID)).read_value())
        time.sleep(5)
        return _used()

    before = cycle(20)
    after = cycle(20)
    assert after - before < 8192, f"{before} -> {after}"


@pytest.mark.xfail(strict=True, reason=RESTART_BUG)
@pytest.mark.usefixtures("server")
def test_opcua_server_restart() -> None:
    """SIGINT stops the server and it starts again on the same port."""
    for _ in range(2):
        pid = re.search(r"^\s*(\d+)\s.*\bs2opc ", _run("ps"), re.M)
        assert pid, "s2opc not in ps"
        _run(f"kill -2 {pid.group(1)}")
        end = time.monotonic() + TIMEOUT
        while re.search(r"\bs2opc ", _run("ps")):
            assert time.monotonic() < end, "server did not exit"
            time.sleep(1)
        _start_server()
        _session(lambda c: c.get_node(ua.NodeId(STATE_ID)).read_value())
