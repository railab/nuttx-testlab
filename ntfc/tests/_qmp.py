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

"""Minimal QEMU Machine Protocol (QMP) client.

QEMU docs/interop/qmp-spec.rst: the server sends a greeting, the client
leaves capabilities negotiation with ``qmp_capabilities``; every command
gets one ``return`` or ``error`` reply, and asynchronous ``event``
messages may come in between.  The node's QEMU listens on a UNIX socket
(``-qmp unix:<path>,server=on,wait=off``).
"""

import json
import socket
import time
from typing import Any, Dict, List, Optional


class QmpError(Exception):
    """A QMP command returned an ``error`` reply."""


class Qmp:
    """One QMP connection.

    :param path: UNIX socket path of the QMP server
    :param timeout: seconds to wait for a reply
    """

    def __init__(self, path: str, timeout: float = 10.0) -> None:
        """Connect and leave capabilities negotiation."""
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        self._sock.connect(path)
        self._buf = b""
        self.events: List[Dict[str, Any]] = []
        greeting = self._recv()
        assert "QMP" in greeting, greeting
        self.cmd("qmp_capabilities")

    def close(self) -> None:
        """Close the connection."""
        self._sock.close()

    def _recv(self) -> Dict[str, Any]:
        """Return the next JSON message from the server.

        :return: decoded message
        """
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("QMP connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def cmd(self, name: str, **args: Any) -> Any:
        """Execute a command and return its ``return`` value.

        :param name: command name
        :param args: command arguments
        :return: the ``return`` member of the reply
        :raises QmpError: on an ``error`` reply
        """
        msg: Dict[str, Any] = {"execute": name}
        if args:
            msg["arguments"] = args
        self._sock.sendall(json.dumps(msg).encode() + b"\n")
        while True:
            reply = self._recv()
            if "event" in reply:
                self.events.append(reply)
                continue
            if "error" in reply:
                raise QmpError(f"{name}: {reply['error']}")
            return reply.get("return")

    def wait_event(
        self, name: str, timeout: float, **data: Any
    ) -> Optional[Dict[str, Any]]:
        """Wait for an event whose ``data`` contains the given members.

        :param name: event name, e.g. ``DEVICE_DELETED``
        :param timeout: seconds to wait
        :param data: required ``data`` members
        :return: the event, None on timeout
        """

        def match(ev: Dict[str, Any]) -> bool:
            got = ev.get("data", {})
            return ev["event"] == name and all(
                got.get(k) == v for k, v in data.items()
            )

        end = time.monotonic() + timeout
        while True:
            for ev in self.events:
                if match(ev):
                    self.events.remove(ev)
                    return ev
            remain = end - time.monotonic()
            if remain <= 0:
                return None
            self._sock.settimeout(remain)
            try:
                self.events.append(self._recv())
            except socket.timeout:
                return None
            finally:
                self._sock.settimeout(10.0)
