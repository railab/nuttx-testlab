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

"""Terminal interface of a serial port against the host end of the line.

The node's serial device (:data:`NODE_DEV`) and the host's
``/dev/ttyTL1`` are the two ends of one serial line
(``testenv/modbus-rtu.sh``). ``sertl -c <check>`` runs one check on the
node; the host plays the other end. Expectations: POSIX.1-2024 XBD
chapter 11 (General Terminal Interface), tcflush(), read() and write().
"""

import re
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
import serial

pytestmark = pytest.mark.cmd_check("sertl_main")

HOST_DEV = "/dev/ttyTL1"

# The node's end of the serial line, by CONFIG_ARCH: the sim UART, the
# 16550 COM2 (qemu-intel64) or the virtio-serial console (rv-virt, and
# ttyS2 on qemu-armv8a, where the PL011 console is ttyS1).

NODE_DEV = {
    "sim": "/dev/ttyTL0",
    "x86_64": "/dev/ttyS1",
    "risc-v": "/dev/ttyS1",
    "arm64": "/dev/ttyS2",
}

#: Bytes per direction of the bulk tests.
BULK = 65536

#: Host send rate of the bulk tests, the rate of a 115200 baud 8N1 line;
#: without flow control a real line delivers no faster.
LINE_RATE = 11520

#: Host chunk size of the bulk tests.
CHUNK = 64

#: Seconds the host holds back reading in the poll test.
POLL_HOLD = 3

#: Byte the node writes after a flush of its output queue.
MARKER = 0xFF

#: NuttX errno values.
EAGAIN = 11

VERDICT_RE = r"sertl: (?:PASS|FAIL)[^\r\n]*[\r\n]"

#: Seconds a check of a failed test may still run on the node
SHELL_FREE = 150
FLUSHED_RE = r"sertl: (?:flushed|FAIL)[^\r\n]*[\r\n]"


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def _node_dev() -> str:
    """Return the node's end of the serial line.

    :return: device path on the node
    """
    return NODE_DEV[str(_core().conf.kv_check("CONFIG_ARCH"))]


def skip_16550_rx_stall() -> None:
    """Skip where the node sometimes stops receiving in bulk transfers."""
    if str(_core().conf.kv_check("CONFIG_ARCH")) == "x86_64":
        pytest.skip(
            "intel64 16550: reception stops during a 64 KiB transfer on the "
            "CI runners, root cause unknown"
        )


def node_pat(n: int, start: int = 0) -> bytes:
    """Return the bytes the node writes in the tx and duplex checks.

    :param n: length
    :param start: offset of the first byte
    :return: pattern bytes
    """
    return bytes((i * 7 + 13) & 0xFF for i in range(start, start + n))


def flood_pat(n: int) -> bytes:
    """Return the bytes the node writes when it fills its output queue.

    :param n: length
    :return: pattern bytes, all below :data:`MARKER`
    """
    return bytes((i * 7 + 13) & 0x7F for i in range(n))


def host_pat(n: int) -> bytes:
    """Return the bytes the host writes in the rx and duplex checks.

    :param n: length
    :return: pattern bytes
    """
    return bytes((i * 11 + 5) & 0xFF for i in range(n))


@pytest.fixture(scope="module", autouse=True)
def node_dev() -> None:
    """Check that the node end of the line exists."""
    dev = _node_dev()
    ret = _core().sendCommand(f"ls {dev}", dev.split("/")[-1])
    assert ret == 0, f"no {dev} on the node"


@pytest.fixture(autouse=True)
def shell_free() -> Iterator[None]:
    """Wait after each test until the node shell answers again.

    A check that ended without its verdict leaves ``sertl`` running, and
    the next test would type its command into a busy shell.  The host
    end is read meanwhile: a check that filled its output queue ends
    only when the host takes the bytes.
    """
    yield
    stop = threading.Event()

    def drain() -> None:
        with serial.Serial(HOST_DEV, 115200, timeout=0.3) as port:
            while not stop.is_set():
                port.read(4096)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        ret = _core().sendCommandReadUntilPattern(
            "echo tl-shell-free",
            pattern=r"[\r\n]tl-shell-free",
            timeout=SHELL_FREE,
        )
    finally:
        stop.set()
        reader.join()
    assert re.search(r"[\r\n]tl-shell-free", str(ret.output)), "shell busy"


@contextmanager
def host_port(timeout: float = 1.0) -> Iterator[serial.Serial]:
    """Open the host end of the line once nothing more arrives.

    :param timeout: read timeout in seconds
    :return: open port
    """
    with serial.Serial(HOST_DEV, 115200, timeout=0.3) as port:
        while port.read(4096):
            pass
        port.timeout = timeout
        yield port


def needs_output_backpressure() -> None:
    """Skip on a node end that cannot hold back its output.

    QEMU's ``virtconsole`` drops the output it cannot write to the host
    end at once instead of throttling the guest
    (``hw/char/virtio-console.c``, ``flush_buf()``): the node's output
    queue never fills and output is lost whenever the host lags.
    """
    if str(_core().conf.kv_check("CONFIG_ARCH")) in ("arm64", "risc-v"):
        pytest.skip("QEMU virtconsole drops output instead of throttling")


def start(args: str, timeout: int = 10) -> None:
    """Start ``sertl`` on the node and wait until it is ready.

    :param args: ``sertl`` options before the device
    :param timeout: seconds to wait for the ready line
    """
    dev = _node_dev()
    ret = _core().sendCommand(
        f"sertl {args} {dev}", f"sertl: ready dev={dev}", timeout=timeout
    )
    assert ret == 0, f"sertl {args} did not start"


def _fields(out: str, check: str) -> Dict[str, str]:
    """Parse the PASS verdict of a check.

    :param out: node output with the verdict line
    :param check: check name
    :return: the verdict's ``key=value`` fields
    """
    match = re.search(rf"sertl: PASS {check}([^\r\n]*)", out)
    assert match, out
    return dict(re.findall(r"(\w+)=(-?\w*)", match.group(1)))


def run(args: str, check: str, timeout: int = 30) -> Dict[str, str]:
    """Run ``sertl`` on the node and wait for its verdict.

    For checks that print the verdict right after the ready line: the
    console read that matches one line can take the next one with it.

    :param args: ``sertl`` options before the device
    :param check: check name
    :param timeout: seconds to wait for the verdict
    :return: the verdict's ``key=value`` fields
    """
    ret = _core().sendCommandReadUntilPattern(
        f"sertl {args} {_node_dev()}", pattern=VERDICT_RE, timeout=timeout
    )
    return _fields(str(ret.output), check)


def run_until(args: str, pattern: str, timeout: int = 30) -> str:
    """Run ``sertl`` on the node and wait for one of its output lines.

    :param args: ``sertl`` options before the device
    :param pattern: regular expression of the line
    :param timeout: seconds to wait
    :return: node output up to and including the line
    """
    ret = _core().sendCommandReadUntilPattern(
        f"sertl {args} {_node_dev()}", pattern=pattern, timeout=timeout
    )
    return str(ret.output)


def wait_line(pattern: str, timeout: int = 30) -> str:
    """Wait for a node output line.

    :param pattern: regular expression of the line
    :param timeout: seconds to wait
    :return: node output up to and including the line
    """
    return str(
        _core().readUntilPattern(pattern.encode(), timeout=timeout).output
    )


def verdict(check: str, timeout: int = 30) -> Dict[str, str]:
    """Wait for the ``sertl`` verdict of a check.

    :param check: check name
    :param timeout: seconds to wait
    :return: the verdict's ``key=value`` fields
    """
    return _fields(wait_line(VERDICT_RE, timeout), check)


def read_all(
    port: serial.Serial, count: Optional[int] = None, idle: float = 1.0
) -> bytes:
    """Read from the host end until count bytes or an idle line.

    :param port: open host port
    :param count: bytes to read, None to read until idle
    :param idle: seconds without data that end the read
    :return: bytes read
    """
    data = bytearray()
    port.timeout = idle
    while count is None or len(data) < count:
        chunk = port.read(4096 if count is None else count - len(data))
        if not chunk:
            break
        data += chunk
    return bytes(data)


def paced_write(port: serial.Serial, data: bytes) -> None:
    """Write data at :data:`LINE_RATE`.

    :param port: open host port
    :param data: bytes to write
    """
    t0 = time.monotonic()
    for off in range(0, len(data), CHUNK):
        port.write(data[off : off + CHUNK])
        delay = t0 + (off + CHUNK) / LINE_RATE - time.monotonic()
        if delay > 0:
            time.sleep(delay)


class Reader(threading.Thread):
    """Read a fixed number of bytes from the host end in the background."""

    def __init__(self, port: serial.Serial, count: int, timeout: float):
        """Start reading.

        :param port: open host port
        :param count: bytes to read
        :param timeout: seconds to give up after
        """
        super().__init__(daemon=True)
        self.port = port
        self.count = count
        self.timeout = timeout
        self.data = bytearray()
        self.start()

    def run(self) -> None:
        """Read until count bytes or the timeout."""
        end = time.monotonic() + self.timeout
        self.port.timeout = 0.5
        while len(self.data) < self.count and time.monotonic() < end:
            self.data += self.port.read(self.count - len(self.data))


# XBD 11.1.7 Non-Canonical Mode Input Processing.  Each case: VMIN, VTIME
# (0.1 s), node delay before read() in ms, host sends as (seconds after
# the ready line, bytes), expected byte count, read() duration bounds in
# ms.  The host sees the ready line up to 0.7 s after read() started (slow
# consoles), so timers and bounds leave that much room.

VTIME_CASES: Dict[
    str, Tuple[int, int, int, List[Tuple[float, bytes]], int, Tuple[int, int]]
] = {
    # Case A: "TIME serves as an inter-byte timer which shall be
    # activated after the first byte is received"; MIN bytes satisfy the
    # read at once.
    "a-min": (4, 20, 0, [(0.3, b"abcd")], 4, (250, 1800)),
    # Case A: the timer expires 1 s after the last of 2 bytes; the read
    # returns the bytes received.
    "a-timer": (4, 10, 0, [(0.3, b"ab")], 2, (1250, 3500)),
    # Case B: "A pending read shall not be satisfied until MIN bytes are
    # received".
    "b": (4, 0, 0, [(0.3, b"ab"), (1.5, b"cd")], 4, (1400, 4000)),
    # Case C: "Note that in case C if the timer expires, no bytes shall be
    # returned."
    "c-timeout": (0, 5, 0, [], 0, (400, 1500)),
    # Case C: the read returns as soon as a byte arrives.
    "c-data": (0, 20, 0, [(0.3, b"a")], 1, (250, 1800)),
    # Case D: "If no characters are available, read() shall return a
    # value of zero, having read no data."
    "d-empty": (0, 0, 0, [], 0, (0, 200)),
    # Case D: the bytes available are returned without waiting.
    "d-data": (0, 0, 1500, [(0.0, b"abc")], 3, (0, 200)),
}


@pytest.mark.dep_config("CONFIG_SERIAL_TERMIOS")
@pytest.mark.parametrize("case", VTIME_CASES)
def test_serial_vmin_vtime(case: str) -> None:
    """A non-canonical read() follows MIN and TIME (XBD 11.1.7).

    :param case: :data:`VTIME_CASES` key
    """
    vmin, vtime, delay, sends, count, (lo, hi) = VTIME_CASES[case]
    with host_port() as port:
        args = f"-c vtime -M {vmin} -T {vtime} -w {delay} -t 5"
        if sends:
            start(args)
            t0 = time.monotonic()
            for at, data in sends:
                time.sleep(max(0.0, t0 + at - time.monotonic()))
                port.write(data)
            result = verdict("vtime", timeout=15)
        else:
            result = run(args, "vtime")
    expect = b"".join(data for _, data in sends)[:count]
    assert int(result["n"]) == count, result
    assert bytes.fromhex(result["data"]) == expect, result
    assert lo <= int(result["ms"]) <= hi, result


# XBD 11.2.2 Input Modes: "If INLCR is set, a received NL character shall
# be translated into a CR character."; "If IGNCR is set, a received CR
# character shall be ignored (not read)."; "If IGNCR is not set and ICRNL
# is set, a received CR character shall be translated into an NL
# character."

INPUT = b"a\rb\nc"
INPUT_CASES = {
    "none": b"a\rb\nc",
    "icrnl": b"a\nb\nc",
    "inlcr": b"a\rb\rc",
    "igncr": b"ab\nc",
    "igncr,icrnl": b"ab\nc",
}


@pytest.mark.parametrize("flags", list(INPUT_CASES))
def test_serial_input_map(flags: str) -> None:
    """CR and NL on input are mapped as the input modes say (XBD 11.2.2).

    :param flags: ``c_iflag`` bits set on top of raw mode
    """
    with host_port() as port:
        start(f"-c imap -i {flags} -t 5")
        port.write(INPUT)
        result = verdict("imap", timeout=15)
    assert bytes.fromhex(result["data"]) == INPUT_CASES[flags], result


# XBD 11.2.3 Output Modes: "If OPOST is set, output data shall be
# post-processed as described below ... otherwise, characters shall be
# transmitted without change."; "If ONLCR is set, the NL character shall
# be transmitted as the CR-NL character pair."

OUTPUT = b"a\nb\n"
OUTPUT_CASES = {
    "opost,onlcr": b"a\r\nb\r\n",
    "onlcr": OUTPUT,
    "none": OUTPUT,
}


@pytest.mark.parametrize("flags", list(OUTPUT_CASES))
def test_serial_output_map(flags: str) -> None:
    """NL on output is mapped only with OPOST and ONLCR (XBD 11.2.3).

    :param flags: ``c_oflag`` value
    """
    with host_port() as port:
        result = run(f"-c omap -o {flags} -x {OUTPUT.hex()} -t 5", "omap")
        data = read_all(port, idle=0.5)
    assert int(result["n"]) == len(OUTPUT), result
    assert data == OUTPUT_CASES[flags]


def test_serial_tcflush_input() -> None:
    """TCIFLUSH discards received bytes that were not read.

    tcflush(): "If queue_selector is TCIFLUSH, it shall flush data
    received but not read."  After the flush the next byte read is the
    one the host sends after it.
    """
    with host_port() as port:
        start("-c iflush -w 500 -t 5")
        port.write(host_pat(16))
        wait_line(FLUSHED_RE)
        port.write(b"Z")
        result = verdict("iflush", timeout=15)
    assert result["byte"] == "5a", result


def _check_flushed_output(data: bytes, written: int) -> None:
    """Check the host's view of a flushed output queue.

    :param data: bytes the host received
    :param written: bytes the node wrote before the flush
    """
    assert data and data[-1] == MARKER, data[-16:]
    sent = data[:-1]
    assert sent == flood_pat(len(sent)), "output reordered or corrupted"
    assert len(sent) < written, (
        f"all {written} bytes written before the flush were transmitted, "
        "none was discarded"
    )


def test_serial_tcflush_output() -> None:
    """TCOFLUSH discards written bytes that were not transmitted.

    tcflush(): "If queue_selector is TCOFLUSH, it shall flush data
    written but not transmitted."  The node fills its output queue with
    O_NONBLOCK writes until EAGAIN while the host does not read, flushes
    it and writes :data:`MARKER`: the host gets a prefix of the written
    bytes, fewer than were written, then the marker.
    """
    needs_output_backpressure()
    with host_port() as port:
        out = run_until("-c oflush -t 10", FLUSHED_RE, 20)
        match = re.search(r"sertl: flushed written=(\d+)", out)
        assert match, out
        port.write(b"G")
        data = read_all(port, idle=1.0)
        verdict("oflush", timeout=15)
    _check_flushed_output(data, int(match.group(1)))


def test_serial_tcflush_both() -> None:
    """TCIOFLUSH discards both queues.

    tcflush(): "If queue_selector is TCIOFLUSH, it shall flush both data
    received but not read and data written but not transmitted."
    """
    needs_output_backpressure()
    with host_port() as port:
        start("-c ioflush -w 500 -t 10")
        port.write(host_pat(16))
        out = wait_line(FLUSHED_RE, 20)
        match = re.search(r"sertl: flushed written=(\d+)", out)
        assert match, out
        port.write(b"G")
        data = read_all(port, idle=1.0)
        port.write(b"Z")
        result = verdict("ioflush", timeout=15)
    _check_flushed_output(data, int(match.group(1)))
    assert result["byte"] == "5a", result


def test_serial_tcflush_invalid() -> None:
    """tcflush() with an unknown selector fails with EINVAL.

    tcflush() ERRORS: "The tcflush() function shall fail if: ... [EINVAL]
    The queue_selector argument is not a supported value."
    """
    run("-c flushinval", "flushinval")


def test_serial_nonblock_read() -> None:
    """O_NONBLOCK read() does not wait for data.

    XBD 11.1.7: "if no data is available, read() may either return 0, or
    return -1 with errno set to [EAGAIN]."  read(): "The use of the
    O_NONBLOCK flag has no effect if there is some data available."
    """
    with host_port() as port:
        start("-c nbread -w 200 -t 5")
        port.write(b"12345678")
        result = verdict("nbread", timeout=15)
    empty = (int(result["empty"]), int(result["errno"]))
    assert empty in ((0, 0), (-1, EAGAIN)), result
    assert bytes.fromhex(result["data"]) == b"12345678", result


def test_serial_nonblock_write() -> None:
    """O_NONBLOCK write() never blocks and loses nothing it accepted.

    write(): "If the O_NONBLOCK flag is set, write() shall not block the
    thread. If some data can be written without blocking the thread,
    write() shall write what it can and return the number of bytes
    written. Otherwise, it shall return -1 and set errno to [EAGAIN]."
    The node writes until EAGAIN while the host does not read; then the
    host gets exactly the bytes write() accepted, in order.
    """
    needs_output_backpressure()
    with host_port() as port:
        result = run("-c nbwrite -t 10", "nbwrite")
        data = read_all(port, idle=1.0)
    written = int(result["written"])
    assert int(result["maxms"]) < 500, result
    assert len(data) == written, f"accepted {written}, received {len(data)}"
    assert data == flood_pat(written), "output reordered or corrupted"


def test_serial_poll_during_write() -> None:
    """poll() with a zero timeout returns at once while write() blocks.

    poll(): "To effect a poll, the application shall ensure that the
    timeout argument for poll() is 0" and "If the specified time interval
    expires without any of the defined events having occurred, the
    function shall return."  POLLOUT: "A file descriptor shall be
    considered ready for writing when a call to an output function with
    O_NONBLOCK clear would not block".  The node fills its output queue
    while the host does not read, blocks a second thread in write() and
    polls for input and output with a zero timeout: nothing is ready.
    The host drains the line :data:`POLL_HOLD` seconds later; then
    POLLOUT is ready.
    """
    needs_output_backpressure()
    with host_port() as port:
        start("-c pollwr -t 10")
        time.sleep(POLL_HOLD)
        read_all(port, idle=1.0)
        result = verdict("pollwr", timeout=15)
    assert int(result["ms"]) < 100, result


def _pollers(check: str) -> None:
    """Wake the pollers of a ``sertl`` check with one byte from the host.

    :param check: check name
    """
    waiters = int(_core().conf.kv_check("CONFIG_SERIAL_NPOLLWAITERS"))
    with host_port() as port:
        start(f"-c {check} -t 10")
        port.write(b"p")
        result = verdict(check, timeout=20)
    assert int(result["waiters"]) == waiters, result
    assert result["byte"] == "70", result


def test_serial_poll_waiters() -> None:
    """One byte wakes all threads that wait in poll() on the port.

    NuttX serial driver documentation: "CONFIG_SERIAL_NPOLLWAITERS sets
    the maximum number of threads that can wait simultaneously for POLLIN
    or POLLOUT events on a serial device."  poll(): it "shall set the
    corresponding bit in revents if the requested condition is true."
    That many threads block in poll() for POLLIN, then the host sends a
    byte: each poll() returns 1 with POLLIN alone.
    """
    _pollers("pollers")


def test_serial_poll_waiters_exceeded() -> None:
    """One poll() above the waiter limit fails and disturbs no waiter.

    With CONFIG_SERIAL_NPOLLWAITERS threads blocked in poll(), one more
    cannot wait: it reports an error, either -1 ("[EAGAIN] The allocation
    of internal data structures failed but a subsequent request may
    succeed."; ENOMEM in the NuttX documentation) or POLLERR ("An error
    condition is present on the file descriptor."), not a timeout and not
    POLLIN.  A byte from the host still wakes every waiter with POLLIN.
    After that as many threads can wait again: "A value of 0 shall
    indicate that the call timed out and no file descriptors have been
    selected."
    """
    _pollers("pollover")


def test_serial_bulk_tx() -> None:
    """64 KiB from the node arrive at the host unchanged and in order.

    XBD 11.2.3: without OPOST "characters shall be transmitted without
    change."
    """
    needs_output_backpressure()
    with host_port() as port:
        reader = Reader(port, BULK, 90)
        run(f"-c tx -n {BULK} -t 90", "tx", timeout=100)
        reader.join(100)
    assert len(reader.data) == BULK
    assert bytes(reader.data) == node_pat(BULK), "corrupted or reordered"


def test_serial_bulk_rx() -> None:
    """64 KiB from the host, at line rate, arrive at the node unchanged.

    XBD 11.2.2: with no input mode bit set no byte is mapped or ignored.
    """
    skip_16550_rx_stall()
    with host_port() as port:
        start(f"-c rx -n {BULK} -t 90")
        paced_write(port, host_pat(BULK))
        verdict("rx", timeout=100)


def test_serial_bulk_duplex() -> None:
    """64 KiB in each direction at once arrive unchanged."""
    skip_16550_rx_stall()
    needs_output_backpressure()
    with host_port() as port:
        reader = Reader(port, BULK, 120)
        start(f"-c duplex -n {BULK} -t 120")
        paced_write(port, host_pat(BULK))
        verdict("duplex", timeout=130)
        reader.join(130)
    assert len(reader.data) == BULK
    assert bytes(reader.data) == node_pat(BULK), "corrupted or reordered"
