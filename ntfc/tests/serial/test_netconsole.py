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

"""NSH on the netdev console (``CONFIG_CONSOLE_NETDEV``).

NuttX drivers/serial/Kconfig: ``CONSOLE_NETDEV`` "Use the netdev as a
console device"; ``CONSOLE_NETDEV_PORT`` "For UDP: UDP port for CONSOLE
input/output.  For CAN ISO-TP: TX CAN ID.  The RX CAN ID is derived as
CONSOLE_NETDEV_PORT + 1."

The node has no other console: NTFC reads and writes NSH through the
transport given by ``netconsole`` in the session's config.yaml (UDP or
ISO-TP), one datagram per at most 128 bytes of input.  The driver sends
its transmit buffer (``CONSOLE_NETDEV_TXBUFSIZE``) in one datagram and
receives one datagram into ``CONSOLE_NETDEV_RXBUFSIZE`` bytes.
"""

import re
import time
from typing import Any, List

import pytest

pytestmark = pytest.mark.dep_config("CONFIG_CONSOLE_NETDEV")

PROMPT = r"nsh> "

LOCK_BUG = (
    "drivers/serial/serial.c uart_writev() and uart_readv() call "
    "uart_dmatxavail() and uart_dmarxfree() with uart_spinlock() held; "
    "netdev_console_dmasend() and netdev_console_dmareceive() "
    "(drivers/serial/netdev_console.c) then call psock_send(), "
    "psock_recv() and nxsig_sleep(), which can sleep: on SMP the console "
    "stops in the middle of long output or input"
)

INTR_BUG = (
    "drivers/serial/netdev_console.c netdev_console_poll(): a received "
    "datagram only wakes a reader, it is pulled (and INTR recognized) only "
    "from uart_readv(); while the foreground program does not read the "
    "console, Ctrl-C stays in the socket and no SIGINT is sent"
)

#: File dumped by the long output test, bytes (16 per hexdump line).
DUMP_FILE = "/tmp/nc.bin"
DUMP_SIZE = 4096

#: Characters of the long input lines: no NSH metacharacters.
ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.product.core(0)


def _run(cmd: str, timeout: int = 30) -> str:
    """Run an NSH command and return its output up to the next prompt.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: console output, carriage returns removed
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=PROMPT, timeout=timeout
    )
    assert ret.status == 0, f"{cmd}: no prompt, output {ret.output!r}"
    return str(ret.output).replace("\r", "")


def _payload(length: int) -> str:
    """Return a printable line in which a lost or repeated chunk shows.

    :param length: characters
    :return: ``length`` characters from ``ALNUM``
    """
    return "".join(ALNUM[(i * 7 + i // 62) % 62] for i in range(length))


def _line_max() -> int:
    """Return the NSH line buffer size of the image.

    :return: ``CONFIG_LINE_MAX``
    """
    return int(_core().conf.kv_check("CONFIG_LINE_MAX") or 80)


def _dump_offsets(out: str) -> List[int]:
    """Return the file offsets of the hexdump lines of an all-zero file.

    Every line between the first header and the prompt must be a
    ``<file> at <base>:`` header or a ``<off>: 00 ... 00 ....`` line.

    :param out: ``hexdump`` output
    :return: absolute offset of each data line, in output order
    """
    header = re.compile(re.escape(DUMP_FILE) + r" at ([0-9a-f]{8}):$")
    data = re.compile(r"([0-9a-f]{4}): (?:00 ){16}\.{16}$")
    lines = out.split("\n")
    start = next(i for i, line in enumerate(lines) if header.match(line))
    base = 0
    offsets = []
    for line in lines[start:]:
        if line.startswith(PROMPT):
            break
        found = header.match(line)
        if found:
            base = int(found.group(1), 16)
            continue
        found = data.match(line)
        assert found, f"malformed hexdump line {line!r}"
        offsets.append(base + int(found.group(1), 16))
    return offsets


def test_netconsole_command() -> None:
    """NSH runs a command on the netdev console, the only console.

    PASS: ``hello`` prints its greeting and ``/dev`` has ``console``
    and no ``ttyS`` node.
    """
    assert "Hello, World!!" in _run("hello", timeout=10)
    words = _run("ls /dev", timeout=10).split()
    assert "console" in words, words
    assert not [w for w in words if w.startswith("ttyS")], words


def _skip_smp_lock_bug() -> None:
    """Skip on SMP until LOCK_BUG is fixed: the stall is a race."""
    if _core().conf.kv_check("CONFIG_SMP"):
        pytest.skip(LOCK_BUG)


def test_netconsole_long_output() -> None:
    """Output much larger than one datagram arrives complete and in order.

    POSIX write(): "If the O_NONBLOCK flag is clear, a write request may
    cause the thread to block, but on normal completion it shall return
    nbyte."  ``hexdump`` of a 4 KiB zero file prints about 18 KB, many
    times ``CONSOLE_NETDEV_TXBUFSIZE``.  PASS: one intact line for every
    16 bytes of the file, offsets in order, none missing or repeated.
    """
    _skip_smp_lock_bug()
    _run(f"dd if=/dev/zero of={DUMP_FILE} bs=512 count={DUMP_SIZE // 512}")
    out = _run(f"hexdump {DUMP_FILE}", timeout=120)
    assert _dump_offsets(out) == list(range(0, DUMP_SIZE, 16))
    _run(f"rm {DUMP_FILE}")


@pytest.mark.parametrize(
    "length",
    [
        100,
        127,
        128,
        129,
        255,
        256,
        257,
        500,
    ],
)
def test_netconsole_long_input(length: int) -> None:
    """A command line longer than one input datagram is read complete.

    POSIX XBD 11.1.5: "Each terminal device file has an input queue
    associated with it, into which incoming data is stored by the system
    before being read by a process."  NTFC splits the line into 128-byte
    datagrams; a 500-byte line is four datagrams, twice
    ``CONSOLE_NETDEV_RXBUFSIZE``.  PASS: ``echo`` prints the whole
    argument, unchanged.
    """
    if length == 500:
        _skip_smp_lock_bug()
    cmd = "echo " + _payload(length)
    if len(cmd) >= _line_max():
        pytest.skip(f"{len(cmd)} byte command exceeds CONFIG_LINE_MAX")
    lines = _run(cmd).split("\n")
    assert _payload(length) in lines, lines


def _blocking_cmd() -> str:
    """Return a builtin that waits 60 s for input that never comes.

    :return: command line printing ``listening`` when it waits
    """
    if _core().conf.kv_check("CONFIG_TESTLAB_CANTL"):
        return "cantl -r can0 -n 1 -t 60"
    return "nettl -s -u -p 5300 -t 60"


@pytest.mark.xfail(strict=True, reason=INTR_BUG)
def test_netconsole_ctrl_c() -> None:
    """Ctrl-C on the netdev console stops the foreground program.

    POSIX XBD 11.1.9: "INTR Special character on input, which is
    recognized if the ISIG flag is set.  Generates a SIGINT signal which
    is sent to all processes in the foreground process group for which
    the terminal is the controlling terminal."

    PASS: after Ctrl-C the prompt comes back within 10 s (the program
    would wait 60 s) and the console still runs commands.
    """
    core = _core()
    cmd = _blocking_cmd()
    assert core.sendCommand(cmd, "listening", timeout=10) == 0
    start = time.monotonic()
    core.sendCtrlCmd("C")
    ret = core.readUntilPattern(PROMPT, timeout=10)
    if ret.status != 0:
        # let the program end on its own before the next test
        core.readUntilPattern(PROMPT, timeout=70)
    assert ret.status == 0, f"no prompt after Ctrl-C: {ret.output!r}"
    assert time.monotonic() - start < 10
    assert "Hello, World!!" in _run("hello", timeout=10)
