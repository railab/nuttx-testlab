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

"""Minimal host-side servers used as Linux peers by NTFC tests.

Each server runs in a daemon thread on the host bridge address and is
used as a context manager. Standard ports are used, so the tests need
root (the Docker runner).
"""

import re
import socket
import socketserver
import struct
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import (
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
    TypeVar,
    Union,
)

NTP_EPOCH_OFFSET = 2208988800  # seconds from 1900-01-01 to 1970-01-01

_P = TypeVar("_P", bound="_LoggedProcess")


class _UdpServer:
    """Base class: UDP socket served by a thread until closed."""

    def __init__(
        self, addr: str, port: int, device: Optional[str] = None
    ) -> None:
        """Bind the socket.

        :param addr: host address to bind (IPv4 or IPv6)
        :param port: UDP port
        :param device: network interface to bind to (for broadcasts)
        """
        domain = socket.AF_INET6 if ":" in addr else socket.AF_INET
        self.sock = socket.socket(domain, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if device:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self.sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_BINDTODEVICE, device.encode()
            )
        self.sock.bind((addr, port))
        self.sock.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.requests = 0

    def __enter__(self) -> "_UdpServer":
        """Start serving.

        :return: this server
        """
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop serving and close the socket.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self._stop.set()
        self._thread.join(timeout=5)
        self.sock.close()

    def _loop(self) -> None:
        """Receive datagrams and dispatch them to :meth:`handle`."""
        while not self._stop.is_set():
            try:
                data, peer = self.sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            self.requests += 1
            self.handle(data, peer)

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Handle one datagram.

        :param data: received datagram
        :param peer: sender address
        """
        raise NotImplementedError


class UdpEchoServer(_UdpServer):
    """UDP server echoing every datagram; records the senders."""

    def __init__(self, addr: str, port: int) -> None:
        """Bind the socket.

        :param addr: host address to bind (IPv4 or IPv6)
        :param port: UDP port
        """
        super().__init__(addr, port)
        self.peers: List[Tuple[str, int]] = []

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Send the datagram back.

        :param data: received datagram
        :param peer: sender address
        """
        if peer[:2] not in self.peers:
            self.peers.append(peer[:2])
        self.sock.sendto(data, peer)


class SntpServer(_UdpServer):
    """SNTP server (stratum 1) reporting a fixed wall-clock time."""

    def __init__(self, addr: str, unix_time: int, port: int = 123) -> None:
        """Bind the socket.

        :param addr: host address to bind
        :param unix_time: time reported at start, seconds since 1970
        :param port: UDP port
        """
        super().__init__(addr, port)
        self.unix_time = unix_time
        self._start = time.monotonic()

    def _now(self) -> bytes:
        """Return the current NTP timestamp.

        :return: 64-bit NTP timestamp
        """
        now = self.unix_time + time.monotonic() - self._start
        secs = int(now)
        frac = int((now - secs) * (1 << 32)) & 0xFFFFFFFF
        return struct.pack(">II", secs + NTP_EPOCH_OFFSET, frac)

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Answer a client (mode 3) request.

        :param data: received datagram
        :param peer: sender address
        """
        if len(data) < 48 or data[0] & 0x7 != 3:
            return
        version = (data[0] >> 3) & 0x7
        now = self._now()
        reply = (
            bytes([(version << 3) | 4, 1, data[2], 0xEC])
            + struct.pack(">II", 0, 0)
            + b"TLAB"
            + now
            + data[40:48]
            + now
            + self._now()
        )
        self.sock.sendto(reply, peer)


class DnsServer(_UdpServer):
    """DNS server answering A and AAAA queries from a fixed table."""

    QTYPE_A = 1
    QTYPE_AAAA = 28

    def __init__(
        self,
        addr: str,
        records: Mapping[str, Union[str, Sequence[str]]],
        port: int = 53,
        ttl: int = 60,
        truncate: bool = False,
        silent: bool = False,
        tcp: bool = False,
        delays: Optional[Mapping[str, float]] = None,
    ) -> None:
        """Bind the sockets.

        :param addr: host address to bind (IPv4 or IPv6)
        :param records: map of lower-case host name to its IPv4 and
         IPv6 addresses (one address or a list)
        :param port: UDP (and TCP) port
        :param ttl: TTL of the answers in seconds
        :param truncate: a UDP response that would carry answers is
         sent with the TC bit and no answers (RFC 1035 4.1.1)
        :param silent: count the queries, never answer
        :param tcp: also serve TCP on the same address and port
         (RFC 1035 4.2.2)
        :param delays: seconds to hold back the UDP answer of a name
        """
        super().__init__(addr, port)
        self.records = records
        self.ttl = ttl
        self.truncate = truncate
        self.silent = silent
        self.delays = delays or {}
        self._timers: List[threading.Timer] = []
        self.queries: List[Tuple[str, int, str]] = []
        self._tcp: Optional[socket.socket] = None
        self._tcp_thread = threading.Thread(target=self._tcp_loop, daemon=True)
        if tcp:
            self._tcp = socket.socket(self.sock.family, socket.SOCK_STREAM)
            self._tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._tcp.bind((addr, port))
            self._tcp.listen(4)
            self._tcp.settimeout(0.2)

    def __enter__(self) -> "DnsServer":
        """Start serving.

        :return: this server
        """
        super().__enter__()
        if self._tcp is not None:
            self._tcp_thread.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop serving and close the sockets.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        super().__exit__(exc_type, exc, tb)
        for timer in self._timers:
            timer.cancel()
        if self._tcp is not None:
            self._tcp_thread.join(timeout=5)
            self._tcp.close()

    def asked(self, name: str, transport: str) -> List[int]:
        """Return the query types received for a name.

        :param name: lower-case host name
        :param transport: ``udp`` or ``tcp``
        :return: QTYPE of every such query, in order of arrival
        """
        return [
            q[1] for q in self.queries if q[0] == name and q[2] == transport
        ]

    @staticmethod
    def _qname(data: bytes) -> Tuple[str, int]:
        """Decode the question name.

        :param data: DNS query
        :return: name and offset just past it
        """
        labels = []
        pos = 12
        while pos < len(data) and data[pos]:
            size = data[pos]
            labels.append(data[pos + 1 : pos + 1 + size].decode())
            pos += 1 + size
        return ".".join(labels).lower(), pos + 1

    def _rdata(self, name: str, qtype: int) -> Optional[List[bytes]]:
        """Return the addresses of a name for a query type.

        :param name: lower-case host name
        :param qtype: QTYPE of the query
        :return: RDATA of each record, None for an unknown name
        """
        record = self.records.get(name)
        if record is None:
            return None
        addrs = [record] if isinstance(record, str) else list(record)
        if qtype == self.QTYPE_A:
            return [socket.inet_aton(a) for a in addrs if ":" not in a]
        if qtype == self.QTYPE_AAAA:
            return [
                socket.inet_pton(socket.AF_INET6, a) for a in addrs if ":" in a
            ]
        return []

    def response(self, data: bytes, transport: str) -> Optional[bytes]:
        """Build the response to a single-question query.

        :param data: DNS query message
        :param transport: ``udp`` or ``tcp``
        :return: response message, None for no response
        """
        if len(data) < 17:
            return None
        name, pos = self._qname(data)
        qtype, _qclass = struct.unpack(">HH", data[pos : pos + 4])
        self.queries.append((name, qtype, transport))
        if self.silent:
            return None
        question = data[12 : pos + 4]
        flags = 0x8180
        rdata = self._rdata(name, qtype)
        if rdata is None:
            flags |= 3  # RCODE 3: name error
            rdata = []
        if rdata and self.truncate and transport == "udp":
            flags |= 0x0200  # TC
            rdata = []
        header = data[:2] + struct.pack(">HHHHH", flags, 1, len(rdata), 0, 0)
        answer = b"".join(
            struct.pack(">HHHIH", 0xC00C, qtype, 1, self.ttl, len(item)) + item
            for item in rdata
        )
        return header + question + answer

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Answer a UDP query.

        :param data: received datagram
        :param peer: sender address
        """
        reply = self.response(data, "udp")
        if reply is None:
            return
        delay = self.delays.get(self.queries[-1][0], 0)
        if not delay:
            self.sock.sendto(reply, peer)
            return
        timer = threading.Timer(delay, self.sock.sendto, (reply, peer))
        timer.daemon = True
        timer.start()
        self._timers.append(timer)

    @staticmethod
    def _tcp_read(conn: socket.socket, size: int) -> bytes:
        """Read exactly ``size`` bytes from a TCP connection.

        :param conn: connection
        :param size: number of bytes
        :return: the bytes, fewer when the peer closed first
        """
        data = b""
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                break
            data += chunk
        return data

    def _tcp_serve(self, conn: socket.socket) -> None:
        """Answer the queries of one TCP connection.

        RFC 1035 4.2.2: "The message is prefixed with a two byte length
        field which gives the message length, excluding the two byte
        length field."

        :param conn: accepted connection
        """
        conn.settimeout(5)
        while True:
            prefix = self._tcp_read(conn, 2)
            if len(prefix) < 2:
                return
            (size,) = struct.unpack(">H", prefix)
            reply = self.response(self._tcp_read(conn, size), "tcp")
            if reply is not None:
                conn.sendall(struct.pack(">H", len(reply)) + reply)

    def _tcp_loop(self) -> None:
        """Accept TCP connections and serve them one at a time."""
        assert self._tcp is not None
        while not self._stop.is_set():
            try:
                conn, _peer = self._tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                try:
                    self._tcp_serve(conn)
                except OSError:
                    pass  # the client gave up


class DhcpServer(_UdpServer):
    """DHCP server leasing one fixed address to every client."""

    MAGIC = b"\x63\x82\x53\x63"

    def __init__(
        self, device: str, server: str, lease: str, router: str, dns: str
    ) -> None:
        """Bind to the DHCP server port on ``device``.

        :param device: network interface (the clients have no IP yet)
        :param server: server identifier (host address on ``device``)
        :param lease: address offered to clients
        :param router: router option
        :param dns: DNS server option
        """
        super().__init__("0.0.0.0", 67, device)  # noqa: S104
        self.server = server
        self.lease = lease
        self.router = router
        self.dns = dns
        self.acked: Dict[bytes, str] = {}

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Answer DISCOVER with OFFER and REQUEST with ACK.

        :param data: received datagram
        :param peer: sender address
        """
        if len(data) < 240 or data[0] != 1 or data[236:240] != self.MAGIC:
            return
        mtype = self._option(data[240:], 53)
        if mtype not in (b"\x01", b"\x03"):
            return
        reply_type = 2 if mtype == b"\x01" else 5
        chaddr = data[28:44]
        options = (
            bytes([53, 1, reply_type])
            + self._addr_option(54, self.server)
            + bytes([51, 4])
            + struct.pack(">I", 3600)
            + self._addr_option(1, "255.255.255.0")
            + self._addr_option(3, self.router)
            + self._addr_option(6, self.dns)
            + b"\xff"
        )
        reply = (
            bytes([2, 1, 6, 0])
            + data[4:8]
            + b"\0\0"
            + data[10:12]
            + b"\0" * 4
            + socket.inet_aton(self.lease)
            + socket.inet_aton(self.server)
            + b"\0" * 4
            + chaddr
            + b"\0" * 192
            + self.MAGIC
            + options
        )
        self.sock.sendto(reply, ("255.255.255.255", 68))
        if reply_type == 5:
            self.acked[chaddr[:6]] = self.lease

    @staticmethod
    def _option(opts: bytes, code: int) -> Optional[bytes]:
        """Return the value of a DHCP option.

        :param opts: options after the magic cookie
        :param code: option code
        :return: option value or None
        """
        pos = 0
        while pos < len(opts) and opts[pos] != 255:
            if opts[pos] == 0:
                pos += 1
                continue
            size = opts[pos + 1]
            if opts[pos] == code:
                return opts[pos + 2 : pos + 2 + size]
            pos += 2 + size
        return None

    @staticmethod
    def _addr_option(code: int, addr: str) -> bytes:
        """Encode an IPv4 address option.

        :param code: option code
        :param addr: IPv4 address
        :return: encoded option
        """
        return bytes([code, 4]) + socket.inet_aton(addr)


class TftpServer(_UdpServer):
    """TFTP server (octet mode, lock-step) keeping files in memory."""

    BLOCK = 512

    def __init__(
        self, addr: str, files: Dict[str, bytes], port: int = 69
    ) -> None:
        """Bind the socket.

        :param addr: host address to bind
        :param files: served files; uploads are stored here too
        :param port: UDP port of the listening socket
        """
        super().__init__(addr, port)
        self.addr = addr
        self.files = files

    def handle(self, data: bytes, peer: Tuple[str, int]) -> None:
        """Start a transfer for a RRQ or WRQ.

        :param data: received datagram
        :param peer: sender address
        """
        opcode = struct.unpack(">H", data[:2])[0]
        name = data[2:].split(b"\0")[0].decode()
        target = self._read if opcode == 1 else self._write
        if opcode in (1, 2):
            threading.Thread(
                target=target, args=(name, peer), daemon=True
            ).start()

    def _socket(self) -> socket.socket:
        """Return a transfer socket on an ephemeral port.

        :return: bound UDP socket
        """
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((self.addr, 0))
        sock.settimeout(1.0)
        return sock

    @staticmethod
    def _error(sock: socket.socket, peer: Tuple[str, int], msg: str) -> None:
        """Send an ERROR packet.

        :param sock: transfer socket
        :param peer: client address
        :param msg: error message
        """
        sock.sendto(struct.pack(">HH", 5, 1) + msg.encode() + b"\0", peer)

    def _read(self, name: str, peer: Tuple[str, int]) -> None:
        """Serve a read request.

        :param name: requested file name
        :param peer: client address
        """
        with self._socket() as sock:
            data = self.files.get(name)
            if data is None:
                self._error(sock, peer, "not found")
                return
            block = 1
            while True:
                chunk = data[(block - 1) * self.BLOCK : block * self.BLOCK]
                pkt = struct.pack(">HH", 3, block & 0xFFFF) + chunk
                if not self._send_until_ack(sock, peer, pkt, block):
                    return
                if len(chunk) < self.BLOCK:
                    return
                block += 1

    def _send_until_ack(
        self,
        sock: socket.socket,
        peer: Tuple[str, int],
        pkt: bytes,
        block: int,
    ) -> bool:
        """Send a packet until the client acknowledges ``block``.

        :param sock: transfer socket
        :param peer: client address
        :param pkt: packet to (re)send
        :param block: block number to wait an ACK for
        :return: True when acknowledged
        """
        for _ in range(5):
            sock.sendto(pkt, peer)
            try:
                ack, _ = sock.recvfrom(16)
            except socket.timeout:
                continue
            if struct.unpack(">HH", ack[:4]) == (4, block & 0xFFFF):
                return True
        return False

    def _write(self, name: str, peer: Tuple[str, int]) -> None:
        """Serve a write request.

        :param name: uploaded file name
        :param peer: client address
        """
        with self._socket() as sock:
            data = b""
            block = 0
            ack = struct.pack(">HH", 4, 0)
            while True:
                pkt = None
                for _ in range(5):
                    sock.sendto(ack, peer)
                    try:
                        pkt, _ = sock.recvfrom(4 + self.BLOCK)
                        break
                    except socket.timeout:
                        continue
                if pkt is None:
                    return
                opcode, num = struct.unpack(">HH", pkt[:4])
                if opcode != 3:
                    return
                if num == (block + 1) & 0xFFFF:
                    data += pkt[4:]
                    block += 1
                ack = struct.pack(">HH", 4, num)
                if len(pkt) - 4 < self.BLOCK:
                    sock.sendto(ack, peer)
                    self.files[name] = data
                    return


class HttpServer:
    """HTTP server serving fixed in-memory files."""

    def __init__(self, addr: str, files: Dict[str, bytes], port: int) -> None:
        """Bind the server.

        :param addr: host address to bind
        :param files: map of URL path to body
        :param port: TCP port
        """
        served = files

        class Handler(BaseHTTPRequestHandler):
            """Serve ``files``, 404 for anything else."""

            def do_GET(self) -> None:  # noqa: N802
                """Answer a GET request."""
                body = served.get(self.path)
                if body is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                """Keep the test output quiet.

                :param args: ignored
                """

        self.server = ThreadingHTTPServer((addr, port), Handler)
        self.server.daemon_threads = True
        self._thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def __enter__(self) -> "HttpServer":
        """Start serving.

        :return: this server
        """
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop serving.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self.server.shutdown()
        self.server.server_close()


class _TcpServer6(socketserver.ThreadingTCPServer):
    """Threaded TCP server on an IPv6 address."""

    address_family = socket.AF_INET6


class TcpEchoServer:
    """Threaded TCP server echoing every connection; counts connections.

    ``peers`` lists the address and port of every accepted connection.
    """

    def __init__(
        self, addr: str, port: int, close_after: Optional[int] = None
    ) -> None:
        """Bind the server.

        :param addr: host address to bind (IPv4 or IPv6)
        :param port: TCP port
        :param close_after: close the connection first once this many
            bytes were echoed (default: echo until the peer closes)
        """
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            """Echo until the peer closes."""

            def handle(self) -> None:
                """Echo one connection."""
                with owner.lock:
                    owner.peers.append(self.client_address[:2])
                owner.accepted.set()
                echoed = 0
                while close_after is None or echoed < close_after:
                    data = self.request.recv(4096)
                    if not data:
                        break
                    self.request.sendall(data)
                    echoed += len(data)
                with owner.lock:
                    owner.connections += 1

        self.lock = threading.Lock()
        self.connections = 0
        self.peers: List[Tuple[str, int]] = []
        self.accepted = threading.Event()
        server = (
            _TcpServer6 if ":" in addr else socketserver.ThreadingTCPServer
        )
        server.allow_reuse_address = True
        self.server = server((addr, port), Handler)
        self.server.daemon_threads = True
        self._thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def __enter__(self) -> "TcpEchoServer":
        """Start serving.

        :return: this server
        """
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop serving.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self.server.shutdown()
        self.server.server_close()


class _LoggedProcess:
    """Host process whose output or log is kept in a file.

    Subclasses implement :meth:`start` and set ``self._proc``.
    """

    def __init__(self, prefix: str, log: str) -> None:
        """Create the directory for the log.

        :param prefix: temporary directory prefix
        :param log: log file name
        """
        self._dir = tempfile.TemporaryDirectory(prefix=prefix)
        self.log = Path(self._dir.name) / log
        self._proc: Optional[subprocess.Popen[bytes]] = None

    def start(self) -> None:
        """Start the process."""
        raise NotImplementedError

    def stop(self) -> None:
        """Stop the process."""
        if self._proc:
            self._proc.terminate()
            self._proc.wait(10)
            self._proc = None

    def mark(self) -> int:
        """Return the current log size, a start offset for :meth:`wait`.

        :return: log size in bytes
        """
        return self.log.stat().st_size if self.log.exists() else 0

    def text(self, since: int = 0) -> str:
        """Return the log written after an offset.

        :param since: offset returned by :meth:`mark`
        :return: log text
        """
        if not self.log.exists():
            return ""
        with self.log.open("rb") as log:
            log.seek(since)
            return log.read().decode(errors="replace")

    def wait(self, regex: str, since: int = 0, timeout: float = 20) -> str:
        """Wait for a log line written after an offset.

        :param regex: pattern searched in the log (multiline)
        :param since: offset returned by :meth:`mark`
        :param timeout: seconds to wait
        :return: matched text, empty string on timeout
        """
        deadline = time.monotonic() + timeout
        while True:
            found = re.search(regex, self.text(since), re.MULTILINE)
            if found:
                return found.group(0)
            if time.monotonic() > deadline:
                return ""
            time.sleep(0.1)

    def __enter__(self: _P) -> _P:
        """Start the process.

        :return: this process
        """
        self.start()
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop the process and remove its files.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self.stop()
        self._dir.cleanup()


class MosquittoBroker(_LoggedProcess):
    """Mosquitto MQTT broker process with its log kept in a file.

    Anonymous access, no persistence: a restart drops retained messages
    and sessions. The log (``log_type all``) shows every packet with its
    flags, e.g. ``Received PUBLISH from c (d0, q1, r0, m1, 't', ...``.
    """

    def __init__(
        self,
        addr: str,
        port: int = 1883,
        user: Optional[Tuple[str, str]] = None,
    ) -> None:
        """Write the broker configuration.

        :param addr: host address to listen on
        :param port: TCP port
        :param user: the only user name and password accepted; anonymous
            clients are accepted when None
        """
        super().__init__("tl-mqtt-", "mosquitto.log")
        self.addr = addr
        self.port = port
        self._conf = Path(self._dir.name) / "mosquitto.conf"
        auth = "allow_anonymous true\n"
        if user:
            passwd = Path(self._dir.name) / "passwd"
            subprocess.run(  # noqa: S603
                ["mosquitto_passwd", "-b", "-c", str(passwd), *user],  # noqa
                check=True,
            )
            auth = f"allow_anonymous false\npassword_file {passwd}\n"

        self._conf.write_text(
            f"listener {port} {addr}\n"
            f"{auth}"
            "persistence false\n"
            "user root\n"
            f"log_dest file {self.log}\n"
            "log_type all\n"
            "log_timestamp false\n"
        )

    def start(self) -> None:
        """Start the broker and wait until it accepts connections."""
        self._proc = subprocess.Popen(  # noqa: S603
            ["mosquitto", "-c", str(self._conf)],  # noqa: S607
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                socket.create_connection((self.addr, self.port), 1).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("mosquitto did not start")


class CoapServer(_LoggedProcess):
    """libcoap ``coap-server`` (no TLS) with its output kept in a file.

    Listens on all host addresses, IPv4 and IPv6, UDP port 5683.
    ``-d 10`` lets clients create up to 10 resources with PUT or POST.
    The log (``-v 7``) shows every PDU, e.g.
    ``v:1 t:CON c:PUT i:0001 {01} [ Uri-Path:tl, Uri-Path:a ] :: 'v1'``.
    """

    def __init__(self) -> None:
        """Prepare the log file."""
        super().__init__("tl-coap-", "coap-server.log")

    def start(self) -> None:
        """Start the server and wait until it listens."""
        with self.log.open("ab") as log:
            self._proc = subprocess.Popen(  # noqa: S603
                [  # noqa: S607
                    *("stdbuf", "-oL", "-eL"),
                    *("coap-server-notls", "-d", "10", "-v", "7"),
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        if not self.wait(r"created UDP\s+endpoint", timeout=10):
            raise RuntimeError("coap-server did not start")
