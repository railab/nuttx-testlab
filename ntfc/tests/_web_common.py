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

"""Host HTTP client and node setup for the web server tests.

The client sends requests as raw bytes over a socket, so a test controls
every byte, the way the request is split into segments and how the
connection ends.
"""

import re
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
)

import pytest
from _host_services import TftpServer
from _net_common import HOST_IP, NODE_IPS, pattern
from _tls_common import HeapCheck, heap_used

NODE = NODE_IPS[0]
UIP_PORT = 80
THTTPD_PORT = 8080

#: ``CONFIG_NETUTILS_HTTPD_PATH`` and ``CONFIG_THTTPD_PATH``
DOCROOT = "/web/www"

#: Directory next to the document root
PRIVATE = "/web/priv"
SECRET = b"outside the document root\n"

#: Seconds without data after which a response counts as hung
TIMEOUT = 20.0

#: Seconds to wait for connections and threads of the node to end
SETTLE_S = 60.0

#: Repetitions of a workload that all grow the heap when it leaks
LEAK_ROUNDS = 5

#: ``tcpstateflags`` of TIME_WAIT
TCP_TIME_WAIT = 0x09

Header = Tuple[str, str]

_TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"  # noqa: S105 - RFC 9110 5.6.2
_STATUS_RE = re.compile(rb"HTTP/(\d)\.(\d) (\d{3}) ([^\r\n]*)")
_FIELD_RE = re.compile(rf"({_TOKEN}):[ \t]*([^\r\n]*?)[ \t]*")


class KnownBugError(Exception):
    """The check failed with the signature of a known upstream bug."""


def bug(reason: str) -> pytest.MarkDecorator:
    """Mark a test or a case that a known upstream bug breaks.

    :param reason: file, function and effect of the bug
    :return: strict xfail that takes nothing but :class:`KnownBugError`
    """
    return pytest.mark.xfail(strict=True, raises=KnownBugError, reason=reason)


@contextmanager
def signature(pattern_: str) -> Iterator[None]:
    """Turn a failure that looks like the known bug into KnownBugError.

    :param pattern_: regular expression for ``<exception type>: <text>``
    :raises KnownBugError: the block failed that way
    """
    try:
        yield
    except (AssertionError, OSError) as exc:
        text = f"{type(exc).__name__}: {exc}"
        if re.search(pattern_, text, re.S) is None:
            raise
        raise KnownBugError(text[:600]) from exc


class MalformedError(AssertionError):
    """The response does not match the HTTP message grammar."""


class Response:
    """A parsed HTTP response.

    ``version`` is ``major.minor``, ``headers`` the field lines in order,
    ``rest`` everything after the header section.
    """

    def __init__(self, raw: bytes) -> None:
        """Parse a status line and a header section.

        :param raw: bytes received
        :raises MalformedError: the bytes are no HTTP response
        """
        self.raw = raw
        head, sep, self.rest = raw.partition(b"\r\n\r\n")
        if not sep:
            raise MalformedError(
                f"no end of the header section: {raw[:600]!r}"
            )
        lines = head.split(b"\r\n")
        found = _STATUS_RE.fullmatch(lines[0])
        if not found:
            raise MalformedError(f"bad status line: {lines[0]!r}")
        self.version = f"{int(found.group(1))}.{int(found.group(2))}"
        self.status = int(found.group(3))
        self.headers: List[Header] = []
        for line in lines[1:]:
            field = _FIELD_RE.fullmatch(line.decode("latin-1"))
            if not field:
                raise MalformedError(f"bad field line {line!r} in {head!r}")
            self.headers.append((field.group(1), field.group(2)))

    def get(self, name: str) -> Optional[str]:
        """Return the value of a header field.

        :param name: field name, any case
        :return: value, None when the field is absent
        """
        vals = [v for n, v in self.headers if n.lower() == name.lower()]
        assert len(vals) <= 1, f"{name} sent {len(vals)} times: {vals}"
        return vals[0] if vals else None

    @property
    def length(self) -> Optional[int]:
        """Return the ``Content-Length`` value, None when absent."""
        value = self.get("Content-Length")
        if value is None:
            return None
        assert re.fullmatch(r"\d+", value), f"Content-Length {value!r}"
        return int(value)

    def __repr__(self) -> str:
        """Return a short description for failure messages.

        :return: status, headers and the start of the rest
        """
        return (
            f"<HTTP/{self.version} {self.status} {self.headers} "
            f"+{len(self.rest)} bytes {self.rest[:80]!r}>"
        )


def connect(port: int, timeout: float = TIMEOUT) -> socket.socket:
    """Connect to a server of the node.

    :param port: TCP port
    :param timeout: socket timeout in seconds
    :return: connected socket that sends every write at once
    """
    sock = socket.create_connection((NODE, port), timeout=timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def recv_all(sock: socket.socket) -> bytes:
    """Read until the peer closes or resets the connection.

    :param sock: connected socket
    :return: bytes received
    """
    data = bytearray()
    while True:
        try:
            chunk = sock.recv(65536)
        except ConnectionResetError:
            break
        if not chunk:
            break
        data += chunk
    return bytes(data)


def reset(sock: socket.socket) -> None:
    """Close a socket with a TCP RST.

    :param sock: connected socket
    """
    sock.setsockopt(
        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
    )
    sock.close()


def exchange(
    port: int, data: bytes, pieces: Sequence[int] = (), pause: float = 0.0
) -> bytes:
    """Send bytes on a new connection and read until the server closes.

    :param port: TCP port
    :param data: bytes to send
    :param pieces: offsets at which ``data`` is split into segments
    :param pause: seconds between two segments
    :return: bytes received
    """
    with connect(port) as sock:
        cuts = [0, *pieces, len(data)]
        try:
            for start, end in zip(cuts, cuts[1:]):
                if start:
                    time.sleep(pause)
                sock.sendall(data[start:end])
        except (BrokenPipeError, ConnectionResetError):
            pass  # answered before the end of the request
        return recv_all(sock)


def build(
    target: str,
    method: str = "GET",
    version: str = "1.0",
    headers: Sequence[Header] = (),
    body: bytes = b"",
) -> bytes:
    """Build a request; HTTP/1.1 requests get a Host field.

    :param target: request target
    :param method: method
    :param version: HTTP version
    :param headers: header fields
    :param body: content, sent with a Content-Length field
    :return: request bytes
    """
    fields = list(headers)
    if version == "1.1" and not any(n.lower() == "host" for n, _ in fields):
        fields.insert(0, ("Host", NODE))
    if body:
        fields.append(("Content-Length", str(len(body))))
    lines = [f"{method} {target} HTTP/{version}"]
    lines += [f"{name}: {value}" for name, value in fields]
    return "\r\n".join([*lines, "", ""]).encode("latin-1") + body


def request(port: int, target: str, **kwargs: Any) -> Response:
    """Send one request on a new connection.

    :param port: TCP port
    :param target: request target
    :param kwargs: see :func:`build`
    :return: response, read until the server closed the connection
    """
    return Response(exchange(port, build(target, **kwargs)))


def dechunk(resp: Response) -> Response:
    """Decode the chunked transfer coding (RFC 9112 7.1).

    :param resp: response read until the connection closed
    :return: the response, with the content in ``rest``
    """
    if resp.get("Transfer-Encoding") != "chunked":
        return resp
    data, out = resp.rest, b""
    while True:
        line, sep, data = data.partition(b"\r\n")
        assert sep, f"chunk size cut after {len(out)} bytes: {line[:40]!r}"
        size = int(line, 16)
        if size == 0:
            assert data == b"\r\n", f"after the last chunk: {data[:80]!r}"
            resp.rest = out
            return resp
        assert data[size : size + 2] == b"\r\n", f"end of chunk {line!r}"
        out += data[:size]
        data = data[size + 2 :]


def differ(got: bytes, want: bytes) -> str:
    """Describe the first difference of two byte strings.

    :param got: received bytes
    :param want: expected bytes
    :return: empty string when they are equal
    """
    if got == want:
        return ""
    for pos, (one, two) in enumerate(zip(got, want)):
        if one != two:
            return f"byte {pos}: {got[pos:pos + 16]!r} for " + repr(
                want[pos : pos + 16]
            )
    return f"{len(got)} bytes for {len(want)}: {got[len(want):][:80]!r}"


def check_content(resp: Response, want: bytes, status: int = 200) -> None:
    """Check the status, the content and its declared length.

    RFC 9110 8.6: "Content-Length is used for message delimitation in
    HTTP/1.1".

    :param resp: response read until the connection closed
    :param want: expected content
    :param status: expected status code
    """
    assert resp.status == status, resp
    assert resp.length in (None, len(want)), resp
    assert resp.rest == want, differ(resp.rest, want)


def core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` instance
    """
    return pytest.products[0].core(0)


def run(cmd: str) -> str:
    """Run an NSH command.

    :param cmd: command line
    :return: console output up to the next prompt
    """
    ret = core().sendCommandReadUntilPattern(cmd, pattern=r"nsh> ", timeout=20)
    return str(ret.output)


def _mounted(path: str) -> bool:
    """Tell whether a file system is mounted on a directory.

    :param path: mount point
    :return: True if ``mount`` lists it
    """
    return re.search(rf"^\s*{path} type ", run("mount"), re.M) is not None


def _mount(fstype: str, path: str) -> None:
    """Mount a file system that needs no device, once.

    :param fstype: file system type
    :param path: mount point
    """
    if not _mounted(path):
        run(f"mount -t {fstype} {path}")
        assert _mounted(path), f"{fstype} not mounted on {path}"


def _answers(port: int, path: str) -> Optional[bool]:
    """Ask a server for a file.

    The response is read to its end: a close before that resets the
    connection.

    :param port: TCP port
    :param path: URI of a served file
    :return: True after a good response, False without a listener, None
     when a listener gives no good response
    """
    try:
        with connect(port, timeout=5) as sock:
            sock.sendall(build(path))
            return b" 200 " in recv_all(sock)[:100] or None
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def _install(files: Dict[str, bytes]) -> None:
    """Mount the document root and copy the served files over TFTP.

    :param files: content by file name
    """
    _mount("tmpfs", f"{DOCROOT}/f")
    _mount("tmpfs", PRIVATE)
    _mount("binfs", f"{DOCROOT}/cgi-bin")
    items = [(f"{DOCROOT}/f/{name}", data) for name, data in files.items()]
    items.append((f"{PRIVATE}/secret.txt", SECRET))
    with TftpServer(HOST_IP, {str(i): d for i, (_, d) in enumerate(items)}):
        for i, (path, _) in enumerate(items):
            ret = core().sendCommand(
                f"get -b -f {path} -h {HOST_IP} {i}", timeout=120
            )
            assert ret == 0, f"tftp get {path} failed"


def reboot() -> None:
    """Reboot the node: no server runs, no connection is left."""
    assert core().reboot(), "reboot failed"


@contextmanager
def broken_by(pattern_: str) -> Iterator[None]:
    """Like :func:`signature`, for a bug that leaves something behind.

    Threads or connections that never end would break the next tests:
    the node reboots after the bug.

    :param pattern_: see :func:`signature`
    :raises KnownBugError: the block failed that way
    """
    try:
        with signature(pattern_):
            yield
    except KnownBugError:
        reboot()
        raise


def serve(program: str, port: int, files: Dict[str, bytes], path: str) -> None:
    """Install the served files and start a server, unless it runs.

    ``files`` are copied over TFTP to ``DOCROOT``/f, ``SECRET`` to
    ``PRIVATE``/secret.txt; the CGI programs are at ``DOCROOT``/cgi-bin.
    The node is rebooted first when an earlier test left the server
    without an answer.

    :param program: server program
    :param port: port of the server
    :param files: content by file name
    :param path: URI of a served file
    """
    state = _answers(port, path)
    if state:
        return
    if state is None:
        reboot()
    if files:
        _install(files)
    core().sendCommand(f"{program} &", timeout=10)
    deadline = time.monotonic() + 20
    while not _answers(port, path):
        assert time.monotonic() < deadline, f"{program} does not answer"


def content(size: int) -> bytes:
    """Return the content of a served file.

    :param size: file size
    :return: pattern bytes
    """
    return pattern(0, size)


def in_parallel(
    func: Callable[[Any], Any], args: Sequence[Any], clients: int
) -> List[Any]:
    """Call a function for every argument from several threads.

    :param func: function
    :param args: arguments
    :param clients: number of threads, at most the listen backlog of the
     server: more connection requests at once may be refused
    :return: results in the order of ``args``
    """
    with ThreadPoolExecutor(max_workers=clients) as pool:
        return list(pool.map(func, args))


def tasks() -> int:
    """Return the number of threads of the node.

    :return: ``ps`` lines that start with a thread id
    """
    return len(re.findall(r"^\s*\d+\s+", run("ps"), re.M))


def open_conns() -> int:
    """Return the number of TCP connections that did not end.

    A connection that the client has reset counts until the server closes
    it.  Listeners are not in ``/proc/net/tcp``.

    :return: lines of ``/proc/net/tcp`` but TIME_WAIT
    """
    states = re.findall(
        r"^\s*\d+: ([0-9a-f]{2}) ", run("cat /proc/net/tcp"), re.M
    )
    return sum(int(s, 16) != TCP_TIME_WAIT for s in states)


def settle(done: Callable[[], bool], what: str) -> None:
    """Wait until something of the node ended.

    :param done: condition
    :param what: description for the failure message
    """
    deadline = time.monotonic() + SETTLE_S
    while not done():
        assert (
            time.monotonic() < deadline
        ), f"{what} left after {SETTLE_S:.0f} s: {run('ps')}"
        time.sleep(1)


def no_leak(load: Callable[[], None], net_leak: Any) -> None:
    """Check that a workload leaves nothing behind in a server.

    The connections and the threads of the workload end and every I/O
    buffer is free.  The server may keep buffers for the next connection,
    so the heap may grow at first: it leaks when it grows with each of
    ``LEAK_ROUNDS`` repetitions.  An SMP node skips the check of the heap,
    see :class:`HeapCheck`.

    :param load: workload
    :param net_leak: fixture of ``_netleak.py``
    """
    settle(lambda: open_conns() == 0, "open connections")
    before = tasks()
    load()
    grown: List[int] = []
    for _ in range(LEAK_ROUNDS):
        settle(lambda: open_conns() == 0, "open connections")
        settle(lambda: tasks() <= before, "threads")
        heap = HeapCheck()
        load()
        settle(lambda: open_conns() == 0, "open connections")
        settle(lambda: tasks() <= before, "threads")
        net_leak.check()
        if core().conf.kv_check("CONFIG_SMP"):
            heap.check()
        grown.append(heap_used() - heap.before)
        if grown[-1] <= 0:
            return
    raise AssertionError(f"heap grew with every load: {grown} bytes")
