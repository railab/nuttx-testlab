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

"""uIP web server (netutils/webserver) with files served by sendfile().

The server answers with ``HTTP/1.0``: RFC 1945 is its protocol, RFC 9110
holds for every version of HTTP.  Client: raw sockets and curl on the
host.
"""

import socket
import struct
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Iterator, List

import pytest
from _net_common import HOST_IP
from _net_raw import (
    BRIDGE,
    ETH_P_IP,
    HOST_MAC,
    BridgeCapture,
    mac_bytes,
    node_mac,
)
from _web_common import (
    DOCROOT,
    NODE,
    SECRET,
    UIP_PORT,
    Response,
    broken_by,
    bug,
    build,
    check_content,
    connect,
    content,
    core,
    exchange,
    in_parallel,
    no_leak,
    reboot,
    recv_all,
    request,
    reset,
    serve,
    settle,
    signature,
    tasks,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_WEBTL"),
    pytest.mark.dep_config("CONFIG_NETUTILS_HTTPD_SENDFILE"),
    pytest.mark.cmd_check("webtl_main"),
]

#: Around the TCP segment, the 3-segment buffer of the server and 64 KiB
SIZES = [1, 1459, 1460, 1461, 4379, 4380, 4381, 65535, 65536, 65537, 200000]

FILES = {f"{size}.bin": content(size) for size in SIZES}
FILES["empty.bin"] = b""
FILES["a.txt"] = b"a.txt of the test\n"

#: ``CONFIG_NETUTILS_HTTPD_MAXPATH`` with the terminating null
MAXPATH = 64

#: A served file whose path has the longest length the server takes
LONGEST = "/f/" + "n" * (MAXPATH - 1 - len(DOCROOT) - len("/f/"))
FILES[LONGEST[3:]] = b"longest name\n"

ETH_P_ARP = 0x0806

#: Host port of ``webtl sendfile``
SENDFILE_PORT = 5680

#: Listen backlog of the server
CLIENTS = 5

#: ``CONFIG_NETUTILS_HTTPD_TIMEOUT``
RECV_TIMEOUT = 3


SENDFILE_BUG = bug(
    "net/tcp/tcp_sendfile.c: sendfile_eventhandler() does not add the bytes "
    "to conn->sent, so the next send() repeats their sequence numbers "
    "(psock_send_eventhandler())"
)
SENDFILE_RACE_BUG = bug(
    "net/tcp/tcp_sendfile.c: tcp_sendfile() looks for a lost connection "
    "before it takes the lock, then waits for ever for the events of a "
    "connection that the peer has reset"
)
SPLIT_BUG = bug(
    "netutils/webserver/httpd.c: httpd_parse() answers 400 when CR is the "
    "last byte received so far"
)
HEAD_BUG = bug("netutils/webserver/httpd.c: httpd_parse() knows only GET")
EMPTY_BUG = bug(
    "netutils/webserver/httpd.c: httpd_sendfile() sends 204 with a "
    "Content-Length field"
)
EMPTY_FIELD_BUG = bug(
    "netutils/webserver/httpd.c: httpd_parse() answers 400 to a field "
    "without a value"
)
DECODE_BUG = bug(
    "netutils/webserver/httpd.c: httpd_parse() does not decode the URI"
)
SIMPLE_BUG = bug(
    "netutils/webserver/httpd.c: httpd_parse() answers 505 to a request "
    "without a version"
)
TRAVERSAL_BUG = bug(
    "netutils/webserver/httpd_sendfile.c: httpd_sendfile_open() opens a "
    "path with '..' below the document root"
)
EOF_BUG = bug(
    "netutils/webserver/httpd.c: httpd_handler() sends a response after "
    "httpd_parse() returned ERROR for the end of the connection"
)
TIMEOUT_BUG = bug(
    "netutils/netlib/netlib_server.c: netlib_server() does not set the "
    "receive timeout, only single_server() of httpd.c does"
)


@pytest.fixture(autouse=True)
def server() -> None:
    """Run the server."""
    serve("webtl", UIP_PORT, FILES, "/f/a.txt")


def _alive() -> None:
    """Check that the server still sends a file."""
    check_content(request(UIP_PORT, "/f/a.txt"), FILES["a.txt"])


def _pipe(sock: socket.socket, data: bytes) -> Response:
    """Send a request and read one response with a Content-Length.

    :param sock: connected socket
    :param data: request bytes
    :return: response with exactly its content in ``rest``
    """
    sock.sendall(data)
    raw = b""
    while True:
        chunk = sock.recv(65536)
        assert chunk, f"closed after {raw[:200]!r}"
        raw += chunk
        if b"\r\n\r\n" in raw:
            resp = Response(raw)
            assert resp.length is not None, resp
            if len(resp.rest) >= resp.length:
                assert len(resp.rest) == resp.length, resp
                return resp


@pytest.mark.parametrize("version", ["1.0", "1.1"])
@pytest.mark.parametrize("size", SIZES)
def test_uip_get(size: int, version: str) -> None:
    """GET returns every byte of a file with its size and closes.

    RFC 1945 7.2.2: "When an Entity-Body is included with a message, the
    length of that body may be determined in one of two ways."
    """
    resp = request(UIP_PORT, f"/f/{size}.bin", version=version)
    check_content(resp, FILES[f"{size}.bin"])
    assert resp.length == size


@EMPTY_BUG
def test_uip_get_empty() -> None:
    """An empty file is no error and has no content.

    RFC 9110 8.6: "A server MUST NOT send a Content-Length header field
    in any response with a status code of 1xx (Informational) or 204 (No
    Content)."
    """
    resp = request(UIP_PORT, "/f/empty.bin")
    assert resp.status in (200, 204), resp
    assert resp.rest == b""
    with signature(r"HTTP/1.0 204 .*'Content-Length', '0'"):
        assert resp.status != 204 or resp.length is None, resp


@pytest.mark.parametrize("http", ["--http1.0", "--http1.1"])
def test_uip_curl(http: str) -> None:
    """The curl program downloads a file.

    :param http: HTTP version option of curl
    """
    ret = subprocess.run(  # noqa: S603
        [
            "curl",
            "-sSf",
            "-m",
            "30",
            http,
            f"http://{NODE}/f/200000.bin",
        ],  # noqa: S607,E501
        capture_output=True,
        timeout=60,
    )
    assert ret.returncode == 0, ret.stderr
    assert ret.stdout == FILES["200000.bin"]


@SENDFILE_BUG
def test_uip_curl_keepalive() -> None:
    """Curl gets three files over one kept-alive HTTP/1.0 connection.

    Kconfig: "Keep-alive permits a client to make multiple requests over
    the same connection".
    """
    names = ["a.txt", "1460.bin", "65536.bin"]
    ret = subprocess.run(  # noqa: S603
        ["curl", "-sSf", "-m", "30", "--http1.0",  # noqa: S607
         "-H", "Connection: keep-alive", "-w", "%{stderr}%{num_connects} "]
        + [f"http://{NODE}/f/{name}" for name in names],
        capture_output=True,
        timeout=60,
    )  # fmt: skip
    assert ret.stdout.startswith(FILES[names[0]]), ret.stderr
    with broken_by("second response"):
        assert ret.stdout == b"".join(
            FILES[name] for name in names
        ), "second response"
    assert ret.returncode == 0, ret.stderr
    assert ret.stderr.split() == [b"1", b"0", b"0"]


@HEAD_BUG
@pytest.mark.parametrize("name", ["1461.bin", "missing"])
def test_uip_head(name: str) -> None:
    """HEAD is answered like GET, without content.

    RFC 9110 9.1: "All general-purpose servers MUST support the methods
    GET and HEAD."  RFC 1945 8.2: "The HEAD method is identical to GET
    except that the server must not return any Entity-Body in the
    response."
    """
    get = request(UIP_PORT, f"/f/{name}")
    head = request(UIP_PORT, f"/f/{name}", method="HEAD")
    with signature(r"HTTP/1\.0 501 "):
        assert head.rest == b"", head
    assert head.status == get.status, head
    assert head.length in (None, get.length), head


def test_uip_not_found() -> None:
    """A missing file is 404 (Not Found).

    RFC 1945 9.4: "The server has not found anything matching the
    Request-URI."
    """
    for target in ("/f/missing", "/missing/a.txt", "/f/a.txt/x"):
        resp = request(UIP_PORT, target)
        assert resp.status == 404, (target, resp)
        assert resp.length in (None, len(resp.rest)), resp
    _alive()


@pytest.mark.parametrize("method", ["BREW", "get", "DELETE", "TRACE"])
def test_uip_method_unknown(method: str) -> None:
    """A method that the server does not implement is 501.

    RFC 1945 9.5: "This is the appropriate response when the server does
    not recognize the request method and is not capable of supporting it
    for any resource."
    """
    assert request(UIP_PORT, "/f/a.txt", method=method).status == 501
    _alive()


MALFORMED = {
    "nothing": b"\r\n\r\n",
    "word": b"GARBAGE\r\n\r\n",
    "no-target": b"GET\r\n\r\n",
    "no-version-digits": b"GET /f/a.txt HTTP/x.y\r\n\r\n",
    "other-protocol": b"GET /f/a.txt ICAP/1.0\r\n\r\n",
    "no-colon": b"GET /f/a.txt HTTP/1.0\r\nnocolon\r\n\r\n",
    "bare-cr": b"GET /f/a.txt HTTP/1.0\r\nX-A: b\rc\r\n\r\n",
    "nul": b"GET /f/a.txt\0 HTTP/1.0\r\n\r\n",
    "binary": bytes(range(128, 256)) * 2 + b"\r\n\r\n",
}


@pytest.mark.parametrize("case", list(MALFORMED))
def test_uip_malformed(case: str) -> None:
    """A malformed request is refused and the server keeps serving.

    RFC 1945 9.4, 400: "The request could not be understood by the server
    due to malformed syntax."  Another 4xx or 5xx code and closing the
    connection are accepted too.
    """
    raw = exchange(UIP_PORT, MALFORMED[case])
    if raw:
        assert Response(raw).status >= 400, raw
    _alive()


@pytest.mark.parametrize(
    "split",
    [
        pytest.param("bytes", marks=SPLIT_BUG),
        "line",
        pytest.param("cr-lf", marks=SPLIT_BUG),
        "end",
    ],
)
def test_uip_split_request(split: str) -> None:
    """A request arrives in any number of TCP segments.

    RFC 1945 3.1: "HTTP/1.0 servers must: [...] understand any valid
    request in the format of HTTP/0.9 or HTTP/1.0".
    """
    data = build("/f/a.txt", headers=[("X-Test", "split")])
    line = data.index(b"\r\n")
    cuts: List[int] = {
        "bytes": list(range(1, len(data))),
        "line": [10, line + 2, line + 8],
        "cr-lf": [line + 1],
        "end": [len(data) - 2],
    }[split]
    pause = 0.02 if split == "bytes" else 0.5
    resp = Response(exchange(UIP_PORT, data, cuts, pause))
    with signature(r"HTTP/1\.0 400 "):
        check_content(resp, FILES["a.txt"])


def test_uip_uri_longest() -> None:
    """The longest path that ``NETUTILS_HTTPD_MAXPATH`` allows is served.

    Kconfig: "This is the maximum size of a PATH used in the web server."
    """
    assert len(DOCROOT + LONGEST) == MAXPATH - 1
    check_content(request(UIP_PORT, LONGEST), FILES[LONGEST[3:]])


@pytest.mark.parametrize("length", [MAXPATH, 1000, 4000, 9000])
def test_uip_uri_too_long(length: int) -> None:
    """A URI longer than the server takes is a client error.

    RFC 9110 15.5.15: "The 414 (URI Too Long) status code indicates that
    the server is refusing to service the request because the target URI
    is longer than the server is willing to interpret."
    """
    target = LONGEST + "n" * (length - len(LONGEST))
    resp = Response(exchange(UIP_PORT, build(target)))
    assert 400 <= resp.status < 500, resp
    _alive()


def test_uip_header_many() -> None:
    """A header section larger than the receive buffer is no error.

    The server reads one line at a time and has a buffer of three
    segments.
    """
    headers = [(f"X-Test-{i}", "v" * 60) for i in range(200)]
    resp = request(UIP_PORT, "/f/a.txt", headers=headers)
    check_content(resp, FILES["a.txt"])


def test_uip_header_too_long() -> None:
    """A header line larger than the receive buffer is a client error.

    RFC 9110 5.4: "A server that receives a request header field line,
    field value, or set of fields larger than it wishes to process MUST
    respond with an appropriate 4xx (Client Error) status code."
    """
    resp = request(UIP_PORT, "/f/a.txt", headers=[("X-Test", "v" * 9000)])
    assert 400 <= resp.status < 500, resp
    _alive()


@EMPTY_FIELD_BUG
def test_uip_header_empty_value() -> None:
    """A header field may have an empty value.

    RFC 1945 4.2: ``HTTP-header = field-name ":" [ field-value ] CRLF``;
    RFC 9110 5.5: ``field-value = *field-content``.
    """
    resp = request(UIP_PORT, "/f/a.txt", headers=[("X-Test", "")])
    with signature(r"HTTP/1\.0 400 "):
        check_content(resp, FILES["a.txt"])


@pytest.mark.parametrize(
    "path", ["", "f/", "f/./"], ids=["root", "dir", "deep"]
)
@pytest.mark.parametrize(
    "dots", [pytest.param("..", marks=TRAVERSAL_BUG), "%2e%2e"]
)
def test_uip_traversal(dots: str, path: str) -> None:
    """``..`` does not lead out of the document root.

    RFC 1945 12.5: "On such a system, an HTTP server must disallow any
    such construct in the Request-URI if it would otherwise allow access
    to a resource outside those intended to be accessible via the HTTP
    server."
    """
    up = f"{dots}/" * (path.count("/") - path.count("./") + 1)
    raw = exchange(UIP_PORT, build(f"/{path}{up}priv/secret.txt"))
    with signature("outside the document root"):
        assert SECRET not in raw, raw
    if raw:
        assert Response(raw).status >= 400, raw


@DECODE_BUG
@pytest.mark.parametrize("name", ["%61.txt", "a%2Etxt"])
def test_uip_uri_decode(name: str) -> None:
    """An escaped Request-URI names the same file.

    RFC 1945 5.1.2: "The origin server must decode the Request-URI in
    order to properly interpret the request."
    """
    resp = request(UIP_PORT, f"/f/{name}")
    with signature(r"HTTP/1\.0 404 "):
        check_content(resp, FILES["a.txt"])


@SIMPLE_BUG
def test_uip_simple_request() -> None:
    """An HTTP/0.9 request gets the file alone.

    RFC 1945 5: "If an HTTP/1.0 server receives a Simple-Request, it must
    respond with an HTTP/0.9 Simple-Response."
    """
    raw = exchange(UIP_PORT, b"GET /f/a.txt\r\n")
    with signature(r"HTTP/1\.0 505 "):
        assert raw == FILES["a.txt"], raw


KEEP = [("Connection", "keep-alive")]


@SENDFILE_BUG
def test_uip_keepalive() -> None:
    """A kept-alive connection serves files until a request without it.

    RFC 9112 9.3: "If the received protocol is HTTP/1.0, the "keep-alive"
    connection option is present, [...] the connection will persist after
    the current response".
    """
    names = ["65537.bin", "a.txt", "4380.bin"]
    with connect(UIP_PORT, timeout=10) as sock:
        first = _pipe(sock, build("/f/1.bin", headers=KEEP))
        check_content(first, FILES["1.bin"])
        assert first.get("Connection") == "keep-alive", first
        with broken_by("."):
            for name in names:
                resp = _pipe(sock, build(f"/f/{name}", headers=KEEP))
                check_content(resp, FILES[name])
            sock.sendall(build("/f/a.txt"))
            last = Response(recv_all(sock))
            check_content(last, FILES["a.txt"])
            assert last.get("Connection") == "close", last


def test_uip_keepalive_not_found() -> None:
    """A kept-alive connection survives 404 responses.

    Kconfig: "Keep-alive permits a client to make multiple requests over
    the same connection".
    """
    with connect(UIP_PORT) as sock:
        for _ in range(3):
            resp = _pipe(sock, build("/f/missing", headers=KEEP))
            assert resp.status == 404, resp
            if resp.get("Connection") != "keep-alive":
                return
        sock.sendall(build("/f/a.txt"))
        check_content(Response(recv_all(sock)), FILES["a.txt"])


@EOF_BUG
def test_uip_keepalive_end() -> None:
    """The client ends a kept-alive connection: no more data arrives.

    RFC 9112 9.2: "More than one response message per request only occurs
    when one or more informational responses (1xx; see Section 15.2 of
    [HTTP]) precede a final response to the same request."
    """
    with connect(UIP_PORT) as sock:
        resp = _pipe(sock, build("/f/missing", headers=KEEP))
        assert resp.status == 404, resp
        sock.shutdown(socket.SHUT_WR)
        extra = recv_all(sock)
    with signature(r"HTTP/1\.0 404 "):
        assert extra == b"", extra


@TIMEOUT_BUG
@pytest.mark.parametrize("sent", ["nothing", "half"])
def test_uip_timeout(sent: str) -> None:
    """A client that stops sending gets 408 after the receive timeout.

    Kconfig ``NETUTILS_HTTPD_TIMEOUT``: "An HTTP 408 error is generated
    if the timeout expires."
    """
    with connect(UIP_PORT, timeout=4 * RECV_TIMEOUT) as sock:
        start = time.monotonic()
        if sent == "half":
            sock.sendall(build("/f/a.txt")[:-2])
        with signature("^TimeoutError"):
            raw = recv_all(sock)
        resp = Response(raw)
        took = time.monotonic() - start
    assert resp.status == 408, resp
    assert took >= RECV_TIMEOUT - 0.5, took


@pytest.mark.parametrize("size", [0, 1, 256, 10000])
def test_uip_cgi(size: int) -> None:
    """A URL mapped to a CGI function returns what the function sends.

    Kconfig ``NETUTILS_HTTPD_CGIPATH``: "This option enables mappings
    from URLs to call CGI functions."
    """
    resp = request(UIP_PORT, f"/fn/bytes?{size}")
    check_content(resp, content(size))


def test_uip_parallel() -> None:
    """Clients at the same time get their own file, whole."""
    names = [f"{size}.bin" for size in SIZES] * 3
    answers = in_parallel(
        lambda n: request(UIP_PORT, f"/f/{n}"), names, CLIENTS
    )
    for name, resp in zip(names, answers):
        check_content(resp, FILES[name])


def _abort(kind: int) -> None:
    """Open a connection and end it before the request is complete.

    :param kind: 0 reset at once, 1 close at once, 2 reset within the
     request, 3 close within the request

    The server resets a client when connections that already ended fill
    its listen queue: that ends the connection early, too.
    """
    with suppress(ConnectionResetError):
        sock = connect(UIP_PORT)
        if kind >= 2:
            sock.sendall(build("/f/200000.bin")[:12])
        if kind % 2:
            sock.close()
        else:
            reset(sock)


def test_uip_abort() -> None:
    """Clients that end within the request end their server thread."""
    before = tasks()
    for _ in range(10):
        in_parallel(_abort, list(range(4)), CLIENTS)
    _alive()
    settle(lambda: tasks() <= before, "threads")


def _arp_reply(mac: bytes) -> bytes:
    """Build the ARP reply that gives the node the address of the host.

    :param mac: MAC address of the node
    :return: Ethernet frame
    """
    host = mac_bytes(HOST_MAC)
    return (
        mac
        + host
        + struct.pack("!HHHBBH", ETH_P_ARP, 1, ETH_P_IP, 6, 4, 2)
        + host
        + socket.inet_aton(HOST_IP)
        + mac
        + socket.inet_aton(NODE)
    )


def _is_arp_request(frame: bytes) -> bool:
    """Match an ARP request of the node for the host.

    :param frame: Ethernet frame
    :return: True for such a request
    """
    return (
        frame[20:22] == b"\x00\x01"
        and frame[28:32] == socket.inet_aton(NODE)
        and frame[38:42] == socket.inet_aton(HOST_IP)
    )


@contextmanager
def _no_arp_replies() -> Iterator[None]:
    """Keep the kernel of the host from answering ARP requests."""
    ctl = Path(f"/proc/sys/net/ipv4/conf/{BRIDGE}/arp_ignore")
    old = ctl.read_text()
    ctl.write_text("8")
    try:
        yield
    finally:
        ctl.write_text(old)


def _reset_sendfile(mac: bytes) -> str:
    """Reset a connection while sendfile() looks for the host's address.

    The node asks for the address inside sendfile().  It gets the RST
    first, then the ARP reply that ends its wait.

    :param mac: MAC address of the node
    :return: verdict of ``webtl sendfile``
    """
    with (
        socket.create_server((HOST_IP, SENDFILE_PORT)) as srv,
        BridgeCapture(ETH_P_ARP) as cap,
        ThreadPoolExecutor(1) as pool,
    ):
        srv.settimeout(20)
        verdict = pool.submit(
            core().sendCommandReadUntilPattern,
            f"webtl sendfile {HOST_IP} {SENDFILE_PORT} {DOCROOT}/f/4380.bin",
            pattern=r"webtl: (PASS|FAIL) .*",
            timeout=30,
        )
        sock = srv.accept()[0]
        with _no_arp_replies():
            sock.sendall(b"g")
            asked = cap.frames(10, _is_arp_request, count=1)
            reset(sock)
            cap.send(_arp_reply(mac))
            out = str(verdict.result().output)
    assert asked, f"no ARP request in sendfile(): {out}"
    return out


@SENDFILE_RACE_BUG
def test_uip_sendfile_reset() -> None:
    """sendfile() returns when the peer resets the connection.

    The reset comes while sendfile() waits for the hardware address of the
    peer.  RFC 9293 3.10.7.4: "If the RST bit is set, then any outstanding
    RECEIVEs and SEND should receive "reset" responses."  A host that
    answers after the last ARP retry (100 ms) gets another try.
    """
    serve("webtl", UIP_PORT, FILES, "/f/a.txt")
    mac = node_mac(core())
    with broken_by("sendfile\\(\\) does not return"):
        for _ in range(5):
            out = _reset_sendfile(mac)
            assert "webtl: " in out, f"sendfile() does not return: {out}"
            if "webtl: PASS" in out:
                return
        raise AssertionError(out)


def _errors() -> None:
    """Cause every kind of error response once."""
    for data in (
        *MALFORMED.values(),
        build("/f/missing"),
        build("/f/" + "n" * 100),
        build("/f/a.txt", method="BREW"),
        build("/f/a.txt", headers=[("X-Test", "v" * 9000)]),
    ):
        exchange(UIP_PORT, data)


def _load() -> None:
    """Run good, bad, parallel and unfinished requests."""
    test_uip_parallel()
    _errors()
    for _ in range(3):
        in_parallel(_abort, list(range(4)), CLIENTS)
    _alive()


def test_uip_leak(net_leak: object) -> None:
    """Good, bad and unfinished requests leave nothing behind.

    See :func:`_web_common.no_leak`.
    """
    reboot()
    serve("webtl", UIP_PORT, FILES, "/f/a.txt")
    no_leak(_load, net_leak)
