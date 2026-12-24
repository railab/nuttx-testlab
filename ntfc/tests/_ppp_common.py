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

"""Node side of the PPP tests: ``ppptl`` on the node's serial line."""

import os
import re
import signal
import threading
import time
from contextlib import contextmanager, suppress
from typing import Any, Callable, Iterator, NamedTuple

import pytest
from _ppp_peer import CONF_REQ, ECHO_REP, ECHO_REQ, LCP, Frame, Peer

HOST_DEV = "/dev/ttyTL1"

USER = "user"
PASSWORD = "pass"

READY_RE = r"ppptl: ready pid=(\d+)"
CHAT_RE = r"ppptl: (PASS|FAIL) chat ret=-?\d+ ms=(\d+)[\r\n]"

#: The node's end of the serial line
NODE_DEVS = {
    "CONFIG_ARCH_SIM": "/dev/ttyTL0",
    "CONFIG_ARCH_ARM64": "/dev/ttyS2",
    "CONFIG_ARCH_RISCV": "/dev/ttyS1",
    "CONFIG_ARCH_X86_64": "/dev/ttyS1",
}


class KnownBugError(Exception):
    """The node shows the behaviour described by a ``*_BUG`` reason."""


def bug(reason: str) -> pytest.MarkDecorator:
    """Return the mark of a test that fails with :class:`KnownBugError`.

    :param reason: the defect that makes the test fail
    :return: mark
    """
    return pytest.mark.xfail(strict=True, raises=KnownBugError, reason=reason)


def core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def node_dev() -> str:
    """Return the node's end of the serial line.

    :return: device path
    """
    conf = core().conf
    return next(dev for key, dev in NODE_DEVS.items() if conf.kv_check(key))


def node(cmd: str, pattern: str, timeout: int = 15) -> str:
    """Run a shell command and wait for a pattern.

    :param cmd: shell command
    :param pattern: regular expression to wait for
    :param timeout: seconds
    :return: node output
    """
    ret = core().sendCommandReadUntilPattern(
        cmd, pattern=pattern, timeout=timeout
    )
    out = str(ret.output)
    assert re.search(pattern, out), f"{cmd!r}: {out!r}"
    return out


def ppptl(args: str) -> int:
    """Start ``ppptl`` in the background.

    :param args: arguments
    :return: process id
    """
    found = re.search(READY_RE, node(f"ppptl {args} &", READY_RE))
    assert found
    return int(found.group(1))


def restart_node() -> None:
    """Restart a node that crashed or hangs.

    Its last output, which may not be text, goes to the console log.  Then
    the emulator is killed, so the reboot reads no more of it.
    """
    device = core().device
    if not device.notalive:
        with suppress(UnicodeDecodeError):
            core().sendCommand("echo", timeout=2)
        os.kill(device.pid, signal.SIGKILL)
        end = time.monotonic() + 10
        while not device.notalive and time.monotonic() < end:
            time.sleep(0.05)
    assert device.notalive, "node still running after SIGKILL"
    assert pytest.products[0].reboot(), "reboot failed"


def script(text: str) -> str:
    """Encode a chat script for the ``ppptl`` command line.

    :param text: script
    :return: hexadecimal digits
    """
    return text.encode().hex() or "-"


class Link:
    """``ppptl pppd`` on the node and the host end of the line."""

    def __init__(self, peer: Peer, args: str = "") -> None:
        """Start the PPP client.

        :param peer: host end of the line
        :param args: ``ppptl pppd`` options, with a space at the end
        """
        self.peer = peer
        #: the node was rebooted, the client is gone
        self.gone = False
        self.pid = ppptl(f"pppd -u {USER} -p {PASSWORD} {args}{node_dev()}")

    def close(self) -> None:
        """End the PPP client."""
        if not self.gone:
            node(f"kill -15 {self.pid}", r"ppptl: PASS pppd stopped")

    @contextmanager
    def survives(self) -> Iterator[None]:
        """Report a client that crashed or hangs, and reboot the node.

        :return: context whose assertions fail if there is no answer
        """
        try:
            yield
        except AssertionError as err:
            self.gone = True
            restart_node()
            raise KnownBugError(str(err)) from err

    def request(self, timeout: float = 30.0) -> Frame:
        """Wait for the next LCP Configure-Request of the node.

        :param timeout: seconds
        :return: frame
        """
        return self.peer.expect(LCP, CONF_REQ, timeout=timeout)

    def wait_open(self, timeout: float = 120.0) -> None:
        """Wait until IPCP is opened on both sides.

        The node handles frames in order: once it answers an Echo-Request
        it has seen the Configure-Acks sent before.

        :param timeout: seconds
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.peer.wait_open(20):
                self.peer.send(LCP, ECHO_REQ, 0xEE, bytes(4))
                got = self.peer.wait(
                    lambda f: f.code == ECHO_REP and f.ident == 0xEE
                )
                assert got, "no Echo-Reply"
                return
            # A silent node counts as hung
            core().sendCommand("echo", timeout=10)
        last = [(hex(f.proto), f.info.hex()) for f in self.peer.seen()[-8:]]
        pytest.fail(f"IPCP not opened within {timeout} s, last: {last}")


class ChatResult(NamedTuple):
    """Outcome of a chat script."""

    passed: bool
    #: duration in seconds, by the node's clock
    seconds: float
    output: str


def run_chat(
    text: str,
    modem: Callable[[threading.Event], None],
    opts: str = "-t 5",
) -> ChatResult:
    """Run one chat script on the node.

    :param text: script
    :param modem: plays the other side in a thread; its argument is set
        when the script has ended
    :param opts: ``ppptl chat`` options
    :return: outcome
    """
    ended = threading.Event()
    thread = threading.Thread(target=modem, args=(ended,), daemon=True)
    thread.start()
    try:
        out = node(
            f"ppptl chat {opts} {node_dev()} {script(text)}", CHAT_RE, 40
        )
    finally:
        ended.set()
        thread.join()
    found = re.search(CHAT_RE, out)
    assert found
    return ChatResult(
        found.group(1) == "PASS", int(found.group(2)) / 1000, out
    )
