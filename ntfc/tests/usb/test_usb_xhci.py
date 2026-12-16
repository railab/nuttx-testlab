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

"""USB host stack on the QEMU xHCI controller (``qemu-xhci``).

The node boots with a keyboard, a mouse, an FTDI serial adapter and a
4-port hub on root ports 1-4 (see the session's config.yaml).  Disks,
further hubs and keyboards are plugged in and out over QMP
(``device_add`` / ``device_del``), each disk backed by a raw image under
``build/usb`` that the host fills and checks.

Expectations:

- USB 2.0 9.1.1 / xHCI 1.2 4.3: a device attached to a root or hub port
  is enumerated and bound to its class driver; on detach its class
  driver goes away.  NuttX names: ``/dev/sd<x>`` (mass storage),
  ``/dev/kbd<x>`` (keyboard), ``/dev/mouse<n>`` (mouse),
  ``/dev/ttyUSB<n>`` (FT232R).
- USB MSC BOT 1.0 + SBC-3: READ CAPACITY(10) returns the last LBA and
  the block length, so the block device has the image's size; READ(10)
  and WRITE(10) move the image's bytes unchanged.
- USB 2.0 11.23.2.1: a hub reports any number of downstream ports in
  ``bNbrPorts``.
- HID 1.11 B.1/B.2 and HID Usage Tables 10: boot keyboard usage 0x04 is
  "a and A", 0x05 "b and B"; boot mouse byte 0 bit 0 is button 1, bytes
  1 and 2 the X and Y displacement.  NuttX ``keyboard.h``: a normal key
  is reported as ``KEYBOARD_PRESS`` / ``KEYBOARD_RELEASE`` with its
  character; ``HIDMOUSE_XSCALE`` help: positions are accumulated from
  the displacements (scale 1.0).
- POSIX ``write()`` / ``read()`` on the FT232R tty: bytes written by the
  host chardev arrive unchanged and the echo returns unchanged.
"""

import re
import socket
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Set, Tuple

import pytest
from _fs_common import fields, pattern
from _qmp import Qmp

pytestmark = [
    pytest.mark.dep_config("CONFIG_USBHOST_XHCI"),
    pytest.mark.cmd_check("usbtl_main"),
]

QMP_SOCK = "/tmp/tl-usb-qmp.sock"
SER_SOCK = "/tmp/tl-usbser0.sock"
IMG_DIR = Path(__file__).resolve().parents[3] / "build" / "usb"
PROMPT_RE = r"nsh> "
USBTL_RE = r"usbtl: (?:PASS|FAIL) [^\r\n]*(?=[\r\n])"
SERTL_RE = r"sertl: (?:PASS|FAIL) [^\r\n]*(?=[\r\n])"
FSTL_RE = r"fstl: (?:PASS|FAIL) [^\r\n]*(?=[\r\n])"

#: Free root ports and the cold-plugged hub (QEMU port names)
ROOT_PORTS = ["5", "6", "7", "8"]
HUB_PORTS = ["4.1", "4.2", "4.3", "4.4"]

#: NuttX keyboard.h event types
KEYBOARD_PRESS = 0
KEYBOARD_RELEASE = 1

#: Seconds for a node to appear or go away after an attach or detach
PLUG_TIMEOUT = 20.0

HUB_UNPLUG_BUG = (
    "drivers/usbhost/usbhost_xhci.c: xhci_connect(false) for a device "
    "behind a hub disables its slot without completing the transfer the "
    "class driver is waiting on, then usbhost_hub.c "
    "usbhost_hport_deactivate() frees ep0 and xhci_epfree() asserts "
    "iocwait == 0: the node crashes"
)

ROOT_UNPLUG_BUG = (
    "drivers/usbhost/usbhost_xhci.c: xhci_portsc_work() handles a root "
    "port disconnect with CLASS_DISCONNECTED() only and never completes "
    "the transfers pending on the device, so the HID mouse poll thread "
    "stays in DRVR_TRANSFER() on its interrupt IN endpoint "
    "(xhci_ioc_wait() waits uninterruptibly) and never unregisters the "
    "node"
)

FT232R_BUG = (
    "drivers/usbhost/usbhost_ft232r.c: usbhost_rxdata_work() waits on LPWORK "
    "in DRVR_TRANSFER() on the bulk IN endpoint until the device sends "
    "data, and usbhost_rxint() queues it again while it runs, so both LP "
    "work threads block on bulk IN and usbhost_txdata_work() never runs"
)

HUB_PORTS_BUG = (
    "include/nuttx/usb/hub.h: USBHUB_MAX_PORTS is 7 and usbhost_hub.c "
    "usbhost_hubdesc() rejects a hub with more downstream ports "
    '("too many downstream ports"), so nothing behind QEMU\'s default '
    "8-port hub enumerates"
)


def _core() -> Any:
    """Return the NTFC core handler of the node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def _run(cmd: str, timeout: int = 30) -> str:
    """Run an NSH command and return its output up to the next prompt.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: output
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=PROMPT_RE, timeout=timeout
    )
    return str(ret.output)


def _verdict(cmd: str, regex: str, timeout: int = 60) -> str:
    """Run a test tool and return its verdict line.

    :param cmd: command line
    :param regex: verdict line pattern
    :param timeout: seconds to wait for the verdict
    :return: verdict line, empty if there is none
    """
    ret = _core().sendCommandReadUntilPattern(
        cmd, pattern=regex, timeout=timeout
    )
    found = re.search(regex, str(ret.output))
    return found.group(0).strip() if found else ""


def _usbtl_pass(args: str, timeout: int = 120) -> None:
    """Run ``usbtl`` and require a PASS verdict.

    :param args: check and arguments
    :param timeout: seconds to wait for the verdict
    """
    verdict = _verdict(f"usbtl {args}", USBTL_RE, timeout)
    assert verdict.startswith("usbtl: PASS"), f"usbtl {args}: {verdict!r}"


def _fstl_pass(args: str, timeout: int = 120) -> Dict[str, str]:
    """Run ``fstl``, require a PASS verdict and return its fields.

    :param args: check and arguments
    :param timeout: seconds to wait for the verdict
    :return: ``key=value`` fields of the verdict
    """
    verdict = _verdict(f"fstl {args}", FSTL_RE, timeout)
    assert verdict.startswith("fstl: PASS"), f"fstl {args}: {verdict!r}"
    return fields(verdict)


def _devs() -> Set[str]:
    """Return the names in ``/dev``.

    :return: node names
    """
    out = _run("ls /dev").replace("\r", "")
    return set(re.findall(r"^ (\w[\w.-]*)$", out, re.MULTILINE))


def _wait_nodes(before: Set[str], prefix: str, count: int) -> List[str]:
    """Wait until ``count`` new ``/dev`` nodes with a prefix appear.

    :param before: names before the attach
    :param prefix: node name prefix, e.g. ``sd``
    :param count: new nodes expected
    :return: new node names, sorted
    """
    end = time.monotonic() + PLUG_TIMEOUT
    new: List[str] = []
    while time.monotonic() < end:
        new = sorted(d for d in _devs() - before if d.startswith(prefix))
        if len(new) >= count:
            break
        time.sleep(1)
    return new


def _wait_gone(name: str) -> bool:
    """Wait until a ``/dev`` node goes away.

    :param name: node name
    :return: True if it is gone
    """
    end = time.monotonic() + PLUG_TIMEOUT
    while time.monotonic() < end:
        if name not in _devs():
            return True
        time.sleep(1)
    return False


class Usb:
    """Devices plugged in over QMP by one test, unplugged at its end.

    :param qmp: QMP connection
    """

    def __init__(self, qmp: Qmp) -> None:
        """Start with nothing plugged in."""
        self.qmp = qmp
        self._devices: List[str] = []
        self._nodes: List[str] = []

    def plug(self, driver: str, dev_id: str, port: str, **props: Any) -> None:
        """Plug a USB device into a port of the xHCI bus.

        :param driver: QEMU device type, e.g. ``usb-kbd``
        :param dev_id: device id
        :param port: QEMU port name, e.g. ``5`` or ``4.1``
        :param props: further device properties
        """
        self.qmp.cmd(
            "device_add",
            driver=driver,
            id=dev_id,
            bus="xhci.0",
            port=port,
            **props,
        )
        self._devices.append(dev_id)

    def plug_disk(
        self, dev_id: str, port: str, image: Path, **props: Any
    ) -> None:
        """Plug a ``usb-storage`` disk backed by a raw image.

        :param dev_id: device id, also the block node name
        :param port: QEMU port name
        :param image: raw image file
        :param props: further ``usb-storage`` properties
        """
        self.qmp.cmd(
            "blockdev-add",
            driver="raw",
            **{"node-name": dev_id},
            file={"driver": "file", "filename": str(image)},
        )
        self._nodes.append(dev_id)
        self.plug("usb-storage", dev_id, port, drive=dev_id, **props)

    def unplug(self, dev_id: str) -> None:
        """Unplug a device and drop its block node.

        :param dev_id: device id
        """
        self.qmp.cmd("device_del", id=dev_id)
        ev = self.qmp.wait_event("DEVICE_DELETED", 10, device=dev_id)
        assert ev is not None, f"{dev_id}: no DEVICE_DELETED"
        self._devices.remove(dev_id)
        if dev_id in self._nodes:
            self.qmp.cmd("blockdev-del", **{"node-name": dev_id})
            self._nodes.remove(dev_id)

    def cleanup(self) -> None:
        """Unplug whatever the test left plugged in."""
        for dev_id in reversed(list(self._devices)):
            try:
                self.unplug(dev_id)
            except Exception:  # noqa: B902 - best effort
                pass


@pytest.fixture(scope="module")
def qmp() -> Iterator[Qmp]:
    """Connect to the node's QMP server.

    :return: QMP connection
    """
    conn = Qmp(QMP_SOCK)
    yield conn
    conn.close()


@pytest.fixture
def usb(qmp: Qmp) -> Iterator[Usb]:
    """Plug devices for one test and unplug them after it.

    :param qmp: QMP connection
    :return: plug helper
    """
    helper = Usb(qmp)
    yield helper
    helper.cleanup()


def _image(name: str, size: int, seed: int = -1) -> Path:
    """Create a raw disk image, filled with the pattern or zeros.

    :param name: file name without extension
    :param size: bytes
    :param seed: pattern seed, -1 for zeros
    :return: image path
    """
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    path = IMG_DIR / f"{name}.img"
    data = pattern(0, size, seed) if seed >= 0 else bytes(size)
    path.write_bytes(data)
    return path


def _attach_disk(
    usb: Usb, dev_id: str, port: str, image: Path, **props: Any
) -> str:
    """Plug a disk and return its new ``/dev`` node.

    :param usb: plug helper
    :param dev_id: device id
    :param port: QEMU port name
    :param image: raw image
    :param props: further ``usb-storage`` properties
    :return: node path, e.g. ``/dev/sda``
    """
    before = _devs()
    usb.plug_disk(dev_id, port, image, **props)
    new = _wait_nodes(before, "sd", 1)
    assert len(new) == 1, f"{dev_id} on port {port}: new nodes {new}"
    return f"/dev/{new[0]}"


def test_usb_cold_plug_nodes() -> None:
    """Devices plugged in at boot are bound to their class drivers.

    PASS: within ``PLUG_TIMEOUT`` the keyboard, mouse and FT232R adapter
    on root ports 1-3 give ``/dev/kbda``, ``/dev/mouse0`` and
    ``/dev/ttyUSB0``.
    """
    want = {"kbda", "mouse0", "ttyUSB0"}
    end = time.monotonic() + PLUG_TIMEOUT
    devs = _devs()
    while not want <= devs and time.monotonic() < end:
        time.sleep(1)
        devs = _devs()
    assert want <= devs, sorted(devs)


@pytest.mark.parametrize("block", [512, 4096])
def test_usb_msc_capacity(usb: Usb, block: int) -> None:
    """The disk's size is READ CAPACITY's block count times block length.

    A 6 MiB image is exposed with the given logical block size.  PASS:
    ``stat()`` and ``fstat()`` of the new ``/dev/sd<x>`` report the
    image size, and the node goes away when the disk is unplugged.
    """
    size = 6 * 1024 * 1024
    node = _attach_disk(
        usb,
        "cap",
        ROOT_PORTS[0],
        _image("cap", size),
        logical_block_size=block,
        physical_block_size=block,
    )
    verdict = _verdict(f"usbtl size {node}", USBTL_RE)
    assert verdict.startswith("usbtl: PASS"), verdict
    got = fields(verdict)
    assert (int(got["stat"]), int(got["fstat"])) == (size, size), verdict
    usb.unplug("cap")
    assert _wait_gone(node[5:]), f"{node} still present after unplug"


#: (offset, length, buffer size): sector aligned and not, single
#: sector, across 64 KiB, larger than one transfer buffer
READ_CASES = [
    (0, 512, 512),
    (1000, 3000, 4096),
    (65536 - 700, 1400, 65536),
    (12345, 300000, 65536),
    (0, 1 << 20, 131072),
]


@pytest.mark.parametrize("port", [ROOT_PORTS[1], HUB_PORTS[0]])
def test_usb_msc_read(usb: Usb, port: str) -> None:
    """READ(10) returns the image's bytes at any offset and length.

    The host fills an 8 MiB image with the pattern (seed 7) and plugs
    it into a root port (SuperSpeed) or behind the hub (full speed).
    PASS: ``usbtl blk r`` matches the pattern for every case of
    ``READ_CASES``.
    """
    node = _attach_disk(usb, "rd", port, _image("rd", 8 * 1024 * 1024, seed=7))
    for off, length, bufsize in READ_CASES:
        _usbtl_pass(f"blk {node} r {off} {length} -s 7 -b {bufsize}")


@pytest.mark.parametrize("port", [ROOT_PORTS[2], HUB_PORTS[1]])
def test_usb_msc_write(usb: Usb, port: str) -> None:
    """WRITE(10) stores the written bytes, and only those, in the image.

    The image holds the pattern with seed 7; the node writes seed 9
    over ``[off, off + length)``, not sector aligned, and the disk is
    unplugged.  PASS: the image holds seed 9 in that range and seed 7
    everywhere else.
    """
    size = 8 * 1024 * 1024
    image = _image("wr", size, seed=7)
    node = _attach_disk(usb, "wr", port, image)
    off, length = (1 << 20) + 300, 300000
    _usbtl_pass(f"blk {node} w {off} {length} -s 9 -b 65536")
    usb.unplug("wr")
    data = image.read_bytes()
    assert data[off : off + length] == pattern(off, length, 9)
    assert data[:off] == pattern(0, off, 7)
    assert data[off + length :] == pattern(
        off + length, size - off - length, 7
    )


def _mount(node: str) -> None:
    """Mount a FAT disk on ``/mnt/usb``.

    :param node: block device path
    """
    _run(f"mount -t vfat {node} /mnt/usb", timeout=60)
    assert "/mnt/usb type vfat" in _run("mount"), f"{node} not mounted"


def _umount() -> None:
    """Unmount ``/mnt/usb``."""
    _run("umount /mnt/usb", timeout=60)
    assert "/mnt/usb" not in _run("mount"), "/mnt/usb still mounted"


def test_usb_msc_fat_persist(usb: Usb) -> None:
    """A FAT file written to a disk is on the medium after a replug.

    ``mkfatfs`` formats a blank 16 MiB disk, a 300000-byte pattern file
    is written and the disk unmounted and unplugged.  The host checks
    the boot sector signature (FAT: 0x55 0xAA at offset 510), the disk
    is plugged in again on another port and mounted.  PASS: the file
    reads back unchanged.
    """
    image = _image("fat", 16 * 1024 * 1024)
    node = _attach_disk(usb, "fat", ROOT_PORTS[3], image)
    assert "error" not in _run(f"mkfatfs {node}", timeout=60).lower()
    _mount(node)
    try:
        _fstl_pass("write /mnt/usb/f.bin 300000 -s 11")
    finally:
        _umount()
    usb.unplug("fat")
    assert image.read_bytes()[510:512] == b"\x55\xaa"

    node = _attach_disk(usb, "fat2", HUB_PORTS[2], image)
    _mount(node)
    try:
        _fstl_pass("verify /mnt/usb/f.bin 300000 -s 11")
    finally:
        _umount()


def test_usb_msc_hotplug_cycles(usb: Usb) -> None:
    """A disk plugged in and out repeatedly enumerates every time.

    Five cycles on one root port.  PASS: each attach gives one new
    ``/dev/sd<x>`` that reads the image's pattern, each detach removes
    it.
    """
    image = _image("hp", 2 * 1024 * 1024, seed=3)
    for cycle in range(5):
        node = _attach_disk(usb, "hp", ROOT_PORTS[0], image)
        _usbtl_pass(f"blk {node} r 0 65536 -s 3")
        usb.unplug("hp")
        assert _wait_gone(node[5:]), f"cycle {cycle}: {node} still present"


def _key(qmp: Qmp, keys: List[Tuple[str, bool]]) -> None:
    """Send key events to the most recently plugged USB keyboard.

    QEMU routes ``input-send-event`` without ``device`` to the input
    handler activated last; a USB keyboard activates its handler when
    it is plugged in, the PS/2 keyboard never does.

    :param qmp: QMP connection
    :param keys: (qcode, down) events, sent together
    """
    events = [
        {
            "type": "key",
            "data": {"down": down, "key": {"type": "qcode", "data": code}},
        }
        for code, down in keys
    ]
    qmp.cmd("input-send-event", events=events)


def _kbd_events(qmp: Qmp, node: str) -> List[Tuple[int, int]]:
    """Type ``a`` and ``B`` on a keyboard and return what the node read.

    :param qmp: QMP connection
    :param node: keyboard node, e.g. ``/dev/kbda``
    :return: (type, code) of the events ``usbtl kbd`` read
    """
    ret = _core().sendCommand(
        f"usbtl kbd {node} 4 -t 20 &",
        f"usbtl: ready kbd dev={node}",
        timeout=10,
    )
    assert ret == 0, f"usbtl kbd {node} did not start"
    for keys in (
        [("a", True)],
        [("a", False)],
        [("shift", True), ("b", True)],
        [("b", False), ("shift", False)],
    ):
        _key(qmp, keys)
        time.sleep(0.3)
    out = str(_core().readUntilPattern(USBTL_RE, timeout=30).output)
    verdict = re.search(USBTL_RE, out)
    assert verdict and verdict.group(0).startswith("usbtl: PASS"), out
    return [
        (int(t), int(c))
        for t, c in re.findall(r"usbtl: kbd type=(\d+) code=(\d+)", out)
    ]


def test_usb_kbd_events(qmp: Qmp) -> None:
    """Key presses and releases arrive as keyboard events.

    QMP ``input-send-event`` types ``a``, then ``b`` with Left Shift
    held, on the root port keyboard.  PASS: ``/dev/kbda`` delivers
    press and release of ``'a'``, then press and release of ``'B'``.
    """
    events = _kbd_events(qmp, "/dev/kbda")
    assert events == [
        (KEYBOARD_PRESS, ord("a")),
        (KEYBOARD_RELEASE, ord("a")),
        (KEYBOARD_PRESS, ord("B")),
        (KEYBOARD_RELEASE, ord("B")),
    ], events


def test_usb_mouse_reports(qmp: Qmp) -> None:
    """Button and movement reports arrive as mouse reports.

    QMP ``input-send-event`` presses and releases the left button, then
    moves by (+40, +30).  PASS: ``/dev/mouse0`` reports button 1 down,
    then up at the same position, then the position moved by (40, 30)
    with no button.
    """
    ret = _core().sendCommand(
        "usbtl mouse /dev/mouse0 3 -t 20 &",
        "usbtl: ready mouse dev=/dev/mouse0",
        timeout=10,
    )
    assert ret == 0, "usbtl mouse did not start"
    for events in (
        [{"type": "btn", "data": {"down": True, "button": "left"}}],
        [{"type": "btn", "data": {"down": False, "button": "left"}}],
        [
            {"type": "rel", "data": {"axis": "x", "value": 40}},
            {"type": "rel", "data": {"axis": "y", "value": 30}},
        ],
    ):
        qmp.cmd("input-send-event", events=events)
        time.sleep(0.5)
    out = str(_core().readUntilPattern(USBTL_RE, timeout=30).output)
    verdict = re.search(USBTL_RE, out)
    assert verdict and verdict.group(0).startswith("usbtl: PASS"), out
    rpts = [
        tuple(int(v) for v in m)
        for m in re.findall(
            r"usbtl: mouse buttons=(\d+) x=(-?\d+) y=(-?\d+)", out
        )
    ]
    assert len(rpts) == 3, out
    (b0, x0, y0), (b1, x1, y1), (b2, x2, y2) = rpts
    assert (b0, b1, b2) == (1, 0, 0), rpts
    assert (x1, y1) == (x0, y0), rpts
    assert (x2 - x1, y2 - y1) == (40, 30), rpts


@pytest.mark.parametrize(
    "driver,prefix",
    [
        ("usb-kbd", "kbd"),
        pytest.param(
            "usb-mouse",
            "mouse",
            marks=pytest.mark.xfail(strict=True, reason=ROOT_UNPLUG_BUG),
        ),
    ],
)
def test_usb_hid_root_unplug(usb: Usb, driver: str, prefix: str) -> None:
    """A HID device unplugged from a root port goes away.

    PASS: plugging the device into a free root port gives one new
    ``/dev/<prefix>*`` node, unplugging it removes the node, and NSH
    still answers.
    """
    before = _devs()
    usb.plug(driver, "rhid", ROOT_PORTS[1])
    new = _wait_nodes(before, prefix, 1)
    assert len(new) == 1, new
    time.sleep(1)
    usb.unplug("rhid")
    assert _wait_gone(new[0]), f"/dev/{new[0]} still present"


@pytest.mark.skip(reason=HUB_UNPLUG_BUG)
def test_usb_hub_kbd_hotplug(usb: Usb) -> None:
    """A keyboard plugged in behind the hub works and goes away.

    PASS: a new ``/dev/kbd<x>`` appears, delivers the same events as
    ``test_usb_kbd_events``, and is removed on unplug.
    """
    before = _devs()
    usb.plug("usb-kbd", "hkbd", HUB_PORTS[3])
    new = _wait_nodes(before, "kbd", 1)
    assert len(new) == 1, new
    events = _kbd_events(usb.qmp, f"/dev/{new[0]}")
    assert events == [
        (KEYBOARD_PRESS, ord("a")),
        (KEYBOARD_RELEASE, ord("a")),
        (KEYBOARD_PRESS, ord("B")),
        (KEYBOARD_RELEASE, ord("B")),
    ], events
    usb.unplug("hkbd")
    assert _wait_gone(new[0]), f"/dev/{new[0]} still present"


@pytest.mark.xfail(strict=True, reason=HUB_PORTS_BUG)
def test_usb_hub_8_ports(usb: Usb) -> None:
    """A disk behind an 8-port hub enumerates.

    QEMU's ``usb-hub`` defaults to 8 downstream ports.  PASS: a disk on
    its port 1 gives a new ``/dev/sd<x>``.
    """
    usb.plug("usb-hub", "hub8", ROOT_PORTS[3])
    time.sleep(3)
    node = _attach_disk(
        usb, "h8d", f"{ROOT_PORTS[3]}.1", _image("h8d", 1 << 20, seed=5)
    )
    _usbtl_pass(f"blk {node} r 0 4096 -s 5")


def _receive(sock: socket.socket, nbytes: int, seconds: float) -> bytes:
    """Read ``nbytes`` from a chardev socket or until the time limit.

    :param sock: connected socket
    :param nbytes: bytes expected
    :param seconds: time limit
    :return: bytes received
    """
    data = b""
    end = time.monotonic() + seconds
    while len(data) < nbytes and time.monotonic() < end:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        data += chunk
    return data


@pytest.mark.cmd_check("sertl_main")
@pytest.mark.xfail(strict=True, reason=FT232R_BUG)
def test_usb_ft232r_echo() -> None:
    """Bytes round-trip through the FT232R adapter unchanged.

    ``sertl`` echoes 512 bytes on ``/dev/ttyUSB0``; the host sends a
    pattern over QEMU's ``usb-serial`` chardev 32 bytes at a time, each
    after the echo of the previous chunk.  PASS: the echo equals the
    pattern and ``sertl`` passes.
    """
    count, chunk = 512, 32
    data = bytes(65 + i % 26 for i in range(count))
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(SER_SOCK)
    sock.settimeout(0.2)
    try:
        ret = _core().sendCommand(
            f"sertl -n {count} -t 30 /dev/ttyUSB0 &",
            "sertl: ready dev=/dev/ttyUSB0",
            timeout=10,
        )
        assert ret == 0, "sertl did not start"
        got = b""
        for off in range(0, count, chunk):
            sock.sendall(data[off : off + chunk])
            echo = _receive(sock, chunk, 3.0)
            got += echo
            if len(echo) < chunk:
                break
    finally:
        sock.close()
    out = str(_core().readUntilPattern(SERTL_RE, timeout=40).output)
    assert got == data, got[:64]
    assert f"sertl: PASS dev=/dev/ttyUSB0 rx={count}" in out, out
