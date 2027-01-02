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
- USB 2.0 9.4.6, 9.6.1 / Table 9-8, 9.6.3 / Table 9-10 and 11.24.2.2:
  ``/proc/usb`` (NuttX ``usbhost.rst``) and ``lsusb`` (NuttX ``lsusb``
  documentation) show each device's address, port path, speed and
  descriptors.  The reference is QEMU: ``info usb`` for address, port
  and speed, the descriptor tables of its device models for the rest.
"""

import re
import socket
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Set, Tuple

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

    def forget(self, dev_id: str) -> None:
        """Drop a device that QEMU removed with the hub it was on.

        :param dev_id: device id
        """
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


class Model(NamedTuple):
    """Descriptors of a QEMU USB device model.

    What the model answers to GET_DESCRIPTOR (QEMU 8.2 ``hw/usb``
    ``USBDesc`` tables): device descriptor fields, the one
    configuration and the class of its one interface.
    """

    vid: int
    pid: int
    bcd_device: int
    dev_class: int
    if_class: int
    product: str
    cfg_attr: int
    max_power: int
    #: speed in Mbit/s -> (bcdUSB, bMaxPacketSize0) at that speed
    speeds: Dict[str, Tuple[int, int]]


#: iManufacturer string of every QEMU model
MANUFACTURER = "QEMU"

_HID_SPEEDS = {"12": (0x0100, 8), "480": (0x0200, 64)}

MODELS = {
    "usb-kbd": Model(
        vid=0x0627,
        pid=0x0001,
        bcd_device=0x0000,
        dev_class=0,
        if_class=3,
        product="QEMU USB Keyboard",
        cfg_attr=0xA0,
        max_power=50,
        speeds=_HID_SPEEDS,
    ),
    "usb-mouse": Model(
        vid=0x0627,
        pid=0x0001,
        bcd_device=0x0000,
        dev_class=0,
        if_class=3,
        product="QEMU USB Mouse",
        cfg_attr=0xA0,
        max_power=50,
        speeds=_HID_SPEEDS,
    ),
    "usb-serial": Model(
        vid=0x0403,
        pid=0x6001,
        bcd_device=0x0400,
        dev_class=0,
        if_class=0xFF,
        product="QEMU USB SERIAL",
        cfg_attr=0xA0,
        max_power=50,
        speeds={"12": (0x0200, 8)},
    ),
    "usb-hub": Model(
        vid=0x0409,
        pid=0x55AA,
        bcd_device=0x0101,
        dev_class=9,
        if_class=9,
        product="QEMU USB Hub",
        cfg_attr=0xE0,
        max_power=0,
        speeds={"12": (0x0110, 8)},
    ),
    "usb-storage": Model(
        vid=0x46F4,
        pid=0x0001,
        bcd_device=0x0000,
        dev_class=0,
        if_class=8,
        product="QEMU USB HARDDRIVE",
        cfg_attr=0xC0,
        max_power=0,
        speeds={"12": (0x0200, 8), "480": (0x0200, 64), "5000": (0x0300, 9)},
    ),
}

#: The devices of config.yaml: QEMU id -> model
COLD_DEVICES = {
    "kbd0": "usb-kbd",
    "mouse0": "usb-mouse",
    "ser0": "usb-serial",
    "hub0": "usb-hub",
}

#: Marks of the /proc/usb and lsusb tests
PROC_USB = pytest.mark.dep_config("CONFIG_USBHOST_PROCFS")
LSUSB = pytest.mark.cmd_check("lsusb_main")

#: The one xHCI controller is bus 1, its controller number plus one
BUS = 1

#: ``qemu-xhci`` numbers its USB 3 ports first (``p3=8``: ports 1-8)
#: and its USB 2 ports after them (9-16), so a device on QEMU root
#: port N is on controller port N at SuperSpeed and 8 + N otherwise
XHCI_USB3_PORTS = 8
SUPER_SPEED = "5000"

#: The attribute files of ``/proc/usb/<bus>-<devpath>``
PROC_ATTRS = [
    "busnum",
    "devnum",
    "devpath",
    "speed",
    "version",
    "idVendor",
    "idProduct",
    "bcdDevice",
    "bDeviceClass",
    "bMaxPacketSize0",
    "bNumConfigurations",
    "bConfigurationValue",
    "bNumInterfaces",
    "bmAttributes",
    "bMaxPower",
    "manufacturer",
    "product",
    "serial",
]

#: Interface class names of ``lsusb -t`` (USB-IF class codes)
CLASS_NAMES = {
    3: "Human Interface Device",
    8: "Mass Storage",
    9: "Hub",
    0xFF: "Vendor Specific Class",
}

INFO_USB_RE = re.compile(
    r"Device (\d+)\.(\d+), Port ([\d.]+), Speed ([\d.]+) Mb/s, "
    r"Product [^,\r\n]*, ID: (\S+)"
)
LSUSB_RE = re.compile(
    r"^Bus (\d{3}) Device (\d{3}): ID ([0-9a-f]{4}):([0-9a-f]{4})( .*)?$",
    re.MULTILINE,
)
HEXDUMP_RE = re.compile(r"^[0-9a-f]{4}: ((?:[0-9a-f]{2} )+)", re.MULTILINE)


class QemuDev(NamedTuple):
    """A device as QEMU's ``info usb`` shows it, and its model.

    ``addr`` is the address the device took in SET_ADDRESS, ``port``
    QEMU's port path (hub ports after the dots), ``speed`` in Mbit/s.
    """

    addr: int
    port: str
    speed: str
    model: Model


def _info_usb(qmp: Qmp, models: Dict[str, str]) -> Dict[str, QemuDev]:
    """Return QEMU's view of the devices with the given ids.

    :param qmp: QMP connection
    :param models: QEMU device id -> model name
    :return: device id -> QEMU's view of it
    """
    out = qmp.cmd("human-monitor-command", **{"command-line": "info usb"})
    found = {
        m.group(5): QemuDev(
            int(m.group(2)), m.group(3), m.group(4), MODELS[models[m.group(5)]]
        )
        for m in INFO_USB_RE.finditer(str(out))
        if m.group(5) in models
    }
    assert set(found) == set(models), out
    return found


def _devpath(dev: QemuDev) -> str:
    """Return the port path of a device as the controller numbers it.

    :param dev: QEMU's view of the device
    :return: dot-separated port numbers from the root hub
    """
    root, dot, rest = dev.port.partition(".")
    if dev.speed != SUPER_SPEED:
        root = str(int(root) + XHCI_USB3_PORTS)
    return root + dot + rest


def _out_lines(cmd: str, timeout: int = 30) -> List[str]:
    """Run an NSH command and return its output lines.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: the lines after the echoed command, without the prompt
    """
    out = _run(cmd, timeout).replace("\r", "").split("\n")[1:]
    return [ln for ln in out if ln and not ln.startswith("nsh>")]


def _status(cmd: str, timeout: int = 30) -> Tuple[int, str]:
    """Run an NSH command and return its exit status and output.

    :param cmd: command line
    :param timeout: seconds to wait for the prompt
    :return: ``$?`` after the command, and its output
    """
    out = _run(cmd, timeout)
    found = re.search(r"tl-rc=(\d+)", _run("echo tl-rc=$?"))
    assert found, f"{cmd}: no exit status"
    return int(found.group(1)), out


def _proc_dirs() -> Set[str]:
    """Return the device directories of ``/proc/usb``.

    :return: ``<bus>-<devpath>`` names, empty without ``/proc/usb``
    """
    return {
        ln.strip().rstrip("/")
        for ln in _out_lines("ls /proc/usb")
        if ln.startswith(" ") and ln.endswith("/")
    }


def _proc_attrs(name: str) -> Dict[str, str]:
    """Read the attribute files of a ``/proc/usb`` directory.

    :param name: ``<bus>-<devpath>``
    :return: attribute -> value without the trailing newline
    """
    attrs = {}
    for attr in PROC_ATTRS:
        lines = _out_lines(f"cat /proc/usb/{name}/{attr}")
        assert len(lines) == 1, f"{name}/{attr}: {lines}"
        attrs[attr] = lines[0]
    return attrs


def _descriptors(path: str) -> bytes:
    """Read a binary file of the node with ``hexdump``.

    :param path: file path on the node
    :return: file contents
    """
    out = _run(f"hexdump {path}").replace("\r", "")
    return bytes.fromhex("".join(HEXDUMP_RE.findall(out)))


def _le16(data: bytes, off: int) -> int:
    """Return a little-endian 16-bit field.

    :param data: descriptor bytes
    :param off: field offset
    :return: value
    """
    return data[off] | data[off + 1] << 8


def _lsusb_line(dev: QemuDev) -> str:
    """Return the ``lsusb`` line of a device.

    :param dev: QEMU's view of the device
    :return: ``Bus BBB Device DDD: ID vvvv:pppp <strings>``
    """
    return (
        f"Bus {BUS:03d} Device {dev.addr:03d}: ID "
        f"{dev.model.vid:04x}:{dev.model.pid:04x} "
        f"{MANUFACTURER} {dev.model.product}"
    )


def _lsusb(args: str = "") -> Tuple[int, List[str]]:
    """Run ``lsusb`` and return its exit status and device lines.

    :param args: options
    :return: exit status and the ``Bus ... Device ...`` lines
    """
    rc, out = _status(f"lsusb {args}".strip())
    return rc, [m.group(0) for m in LSUSB_RE.finditer(out.replace("\r", ""))]


def _by_addr(devs: Dict[str, QemuDev]) -> List[QemuDev]:
    """Return devices in device number order.

    :param devs: QEMU's view of the devices
    :return: devices sorted by address
    """
    return sorted(devs.values(), key=lambda d: d.addr)


def _settle(qmp: Qmp, models: Dict[str, str]) -> Dict[str, QemuDev]:
    """Wait until ``/proc/usb`` has exactly the devices QEMU has.

    QEMU shows a device's address only once the node has addressed it,
    so its view is read again when the directories are there.

    :param qmp: QMP connection
    :param models: QEMU device id -> model name of every device
    :return: device id -> QEMU's view of it
    """
    want = {f"{BUS}-{_devpath(d)}" for d in _info_usb(qmp, models).values()}
    end = time.monotonic() + PLUG_TIMEOUT
    dirs = _proc_dirs()
    while dirs != want and time.monotonic() < end:
        time.sleep(1)
        dirs = _proc_dirs()
    assert dirs == want, f"/proc/usb {sorted(dirs)}, QEMU {sorted(want)}"
    return _info_usb(qmp, models)


@pytest.fixture
def cold(qmp: Qmp) -> Dict[str, QemuDev]:
    """Return QEMU's view of the devices plugged in at boot.

    :param qmp: QMP connection
    :return: device id -> QEMU's view of it
    """
    return _settle(qmp, COLD_DEVICES)


def _check_attrs(dev: QemuDev, serial: str = "") -> None:
    """Check ``/proc/usb/<bus>-<devpath>`` against the device.

    :param dev: QEMU's view of the device
    :param serial: serial number QEMU was given, empty for its own
    """
    path = _devpath(dev)
    got = _proc_attrs(f"{BUS}-{path}")
    bcd_usb, mps0 = dev.model.speeds[dev.speed]
    want = {
        "busnum": str(BUS),
        "devnum": str(dev.addr),
        "devpath": path,
        "speed": dev.speed,
        "version": f"{bcd_usb >> 8:x}.{bcd_usb & 0xFF:02x}",
        "idVendor": f"{dev.model.vid:04x}",
        "idProduct": f"{dev.model.pid:04x}",
        "bcdDevice": f"{dev.model.bcd_device:04x}",
        "bDeviceClass": f"{dev.model.dev_class:02x}",
        "bMaxPacketSize0": str(mps0),
        "bNumConfigurations": "1",
        "bConfigurationValue": "1",
        "bNumInterfaces": "1",
        "bmAttributes": f"{dev.model.cfg_attr:x}",
        "bMaxPower": f"{dev.model.max_power * 2}mA",
        "manufacturer": MANUFACTURER,
        "product": dev.model.product,
    }
    if serial:
        want["serial"] = serial
    else:
        got.pop("serial")
    stripped = {k: v.strip() for k, v in got.items()}
    assert stripped == want, f"{BUS}-{path}"


@PROC_USB
@pytest.mark.parametrize("dev_id", list(COLD_DEVICES))
def test_usb_proc_usb_attributes(
    cold: Dict[str, QemuDev], dev_id: str
) -> None:
    """``/proc/usb`` shows what the device reports in its descriptors.

    USB 2.0 Table 9-8: ``idVendor`` "Vendor ID (assigned by the
    USB-IF)", ``idProduct`` "Product ID (assigned by the
    manufacturer)", ``bcdDevice`` "Device release number in
    binary-coded decimal", ``iManufacturer`` / ``iProduct`` "Index of
    string descriptor describing manufacturer" / "product"; Table 9-10:
    ``bMaxPower`` "Expressed in 2 mA units (i.e., 50 = 100 mA)"; 9.4.6
    SET_ADDRESS: "The wValue field specifies the device address to use
    for all subsequent accesses."  NuttX ``usbhost.rst``: each device
    has a directory ``<bus>-<devpath>``, devpath "the dot-separated
    path of port numbers from the root hub, as the host controller and
    the hubs number them".

    PASS: the directory of the QEMU device holds its address
    (``devnum``) and speed as QEMU's ``info usb`` shows them, and the
    device and configuration descriptor values of its QEMU model.
    """
    _check_attrs(cold[dev_id])


@PROC_USB
def test_usb_proc_usb_descriptors(cold: Dict[str, QemuDev]) -> None:
    """``descriptors`` holds the device and configuration descriptors.

    USB 2.0 Table 9-8: ``bLength`` 18 "Size of this descriptor in
    bytes", ``bDescriptorType`` "DEVICE Descriptor Type" (1, Table
    9-5); Table 9-10: ``bDescriptorType`` "CONFIGURATION Descriptor
    Type" (2), ``wTotalLength`` "Total length of data returned for this
    configuration. Includes the combined length of all descriptors
    (configuration, interface, endpoint, and class- or vendor-specific)
    returned for this configuration."  NuttX ``usbhost.rst``:
    ``descriptors`` is "the device descriptor followed by the complete
    configuration descriptor of the active configuration".

    PASS: for every boot device, the file is 18 bytes of device
    descriptor with the model's IDs, then ``wTotalLength`` bytes of
    descriptors whose lengths add up to it, with one interface
    descriptor (type 4) of the model's class.
    """
    for dev in cold.values():
        data = _descriptors(f"/proc/usb/{BUS}-{_devpath(dev)}/descriptors")
        assert data[:2] == bytes([18, 1]), data.hex()
        assert (_le16(data, 8), _le16(data, 10), _le16(data, 12)) == (
            dev.model.vid,
            dev.model.pid,
            dev.model.bcd_device,
        ), data.hex()
        cfg = data[18:]
        assert cfg[1] == 2 and len(cfg) == _le16(cfg, 2), data.hex()
        off, ifaces = 0, []
        while off < len(cfg):
            assert cfg[off] >= 2, f"descriptor length 0 at {off}"
            if cfg[off + 1] == 4:
                ifaces.append(cfg[off + 5])
            off += cfg[off]
        assert off == len(cfg), data.hex()
        assert ifaces == [dev.model.if_class], data.hex()


@PROC_USB
def test_usb_proc_usb_read_only(cold: Dict[str, QemuDev]) -> None:
    """The attribute files cannot be written.

    The attributes are read-only files (``-r--r--r--``) that show what
    the device reported.

    PASS: ``echo 0 > .../idVendor`` fails and the value is unchanged.
    """
    dev = cold["kbd0"]
    path = f"/proc/usb/{BUS}-{_devpath(dev)}/idVendor"
    rc, out = _status(f"echo 0 > {path}")
    assert rc != 0, out
    assert _out_lines(f"cat {path}") == [f"{dev.model.vid:04x}"]


@LSUSB
def test_usb_lsusb_list(cold: Dict[str, QemuDev]) -> None:
    """``lsusb`` lists every device once, in bus and device order.

    NuttX ``lsusb`` documentation: "lists the devices attached to the
    USB host stack", one ``Bus BBB Device DDD: ID vvvv:pppp`` line per
    device followed by its manufacturer and product strings.

    PASS: exit status 0 and exactly one line per boot device, with the
    address QEMU shows, the model's IDs and strings, sorted by device
    number.
    """
    rc, lines = _lsusb()
    assert rc == 0, lines
    assert lines == [_lsusb_line(d) for d in _by_addr(cold)]


#: A device and the keyboard's address -> whether the options select it
Pick = Callable[[QemuDev, int], bool]


def _filter_cases() -> List[Any]:
    """Return the ``lsusb -s`` / ``-d`` cases.

    Each case is the options, ``{bus}`` and ``{addr}`` standing for the
    bus and the keyboard's address, and which devices they select.

    :return: ``pytest.param`` list
    """
    kbd = MODELS["usb-kbd"]
    ser = MODELS["usb-serial"]
    cases: List[Tuple[str, Pick, str]] = [
        (
            f"-d {kbd.vid:04x}:{kbd.pid:04x}",
            lambda d, a: (d.model.vid, d.model.pid) == (kbd.vid, kbd.pid),
            "vendor-product",
        ),
        (f"-d {ser.vid:04x}:", lambda d, a: d.model.vid == ser.vid, "vendor"),
        (f"-d :{kbd.pid:04x}", lambda d, a: d.model.pid == kbd.pid, "product"),
        ("-d ffff:ffff", lambda d, a: False, "id-none"),
        ("-s {bus}:", lambda d, a: True, "bus"),
        ("-s 2:", lambda d, a: False, "bus-none"),
        ("-s {bus}:{addr}", lambda d, a: d.addr == a, "bus-device"),
        ("-s :{addr}", lambda d, a: d.addr == a, "device"),
        ("-s {addr}", lambda d, a: d.addr == a, "device-no-colon"),
        ("-s 127", lambda d, a: False, "device-none"),
        (f"-s :{{addr}} -d {ser.vid:04x}:", lambda d, a: False, "both-none"),
    ]
    return [pytest.param(args, pick, id=name) for args, pick, name in cases]


@LSUSB
@pytest.mark.parametrize("args,pick", _filter_cases())
def test_usb_lsusb_filter(
    cold: Dict[str, QemuDev], args: str, pick: Pick
) -> None:
    """``-s`` and ``-d`` select devices by number and by ID.

    NuttX ``lsusb`` documentation: "``-s [[bus]:][devnum]`` Show only
    the devices with this bus and/or device number, in decimal. A
    number without a colon is a device number."; "``-d
    vendor:[product]`` Show only the devices with this vendor and/or
    product ID, in hexadecimal."; "The exit status is 1 when ``-s`` or
    ``-d`` match no device".

    PASS: the lines are those of ``test_usb_lsusb_list`` for the
    selected devices, the exit status is 0 if any is selected, else 1.
    """
    addr = cold["kbd0"].addr
    rc, lines = _lsusb(args.format(bus=BUS, addr=addr))
    want = [_lsusb_line(d) for d in _by_addr(cold) if pick(d, addr)]
    assert (rc, lines) == (0 if want else 1, want)


@LSUSB
@pytest.mark.parametrize("args", ["-d 0627", "-d xyz:1", "-s x:1", "-s 1:x"])
def test_usb_lsusb_bad_argument(cold: Dict[str, QemuDev], args: str) -> None:
    """A malformed ``-s`` or ``-d`` argument is an error.

    NuttX ``lsusb`` documentation: "The exit status is 1 ... when an
    argument is malformed".

    PASS: exit status 1 and no device line.
    """
    assert _lsusb(args) == (1, [])


def _verbose_fields(dev: QemuDev, strings: bool) -> List[str]:
    """Return ``lsusb -v`` field patterns for a device.

    :param dev: QEMU's view of the device
    :param strings: whether the string descriptors are known
    :return: regular expressions, one per decoded field line
    """
    bcd_usb, mps0 = dev.model.speeds[dev.speed]
    bcd_dev = dev.model.bcd_device
    mfr = f" {MANUFACTURER}" if strings else ""
    product = f" {re.escape(dev.model.product)}" if strings else ""
    return [
        r"Device Descriptor:",
        r"bLength +18",
        rf"bcdUSB +{bcd_usb >> 8:x}\.{bcd_usb & 0xFF:02x}",
        rf"bDeviceClass +{dev.model.dev_class}\b",
        rf"bMaxPacketSize0 +{mps0}",
        rf"idVendor +0x{dev.model.vid:04x}",
        rf"idProduct +0x{dev.model.pid:04x}",
        rf"bcdDevice +{bcd_dev >> 8:x}\.{bcd_dev & 0xFF:02x}",
        rf"iManufacturer +\d+{mfr}",
        rf"iProduct +\d+{product}",
        r"bNumConfigurations +1",
        r"Configuration Descriptor:",
        r"bNumInterfaces +1",
        r"bConfigurationValue +1",
        rf"bmAttributes +0x{dev.model.cfg_attr:02x}",
        rf"MaxPower +{dev.model.max_power * 2}mA",
        r"Interface Descriptor:",
        rf"bInterfaceClass +{dev.model.if_class}\b",
        r"Endpoint Descriptor:",
    ]


def _check_verbose(out: str, dev: QemuDev, strings: bool = True) -> None:
    """Check that decoded descriptor fields are in ``lsusb`` output.

    :param out: output of ``lsusb -v`` or ``-D``
    :param dev: QEMU's view of the device
    :param strings: whether the strings must be shown with their indexes
    """
    text = out.replace("\r", "")
    for field in _verbose_fields(dev, strings):
        assert re.search(rf"^ *{field}(?:\s.*)?$", text, re.MULTILINE), field


@LSUSB
@pytest.mark.parametrize("dev_id", list(COLD_DEVICES))
def test_usb_lsusb_verbose(cold: Dict[str, QemuDev], dev_id: str) -> None:
    """``lsusb -v`` decodes the descriptors of the device.

    NuttX ``lsusb`` documentation: "``-v`` Decode the device,
    configuration, interface association, interface and endpoint
    descriptors"; field names of USB 2.0 Tables 9-8, 9-10, 9-12 and
    9-13; 9.6.1: "The value of the bcdUSB field is 0xJJMN for version
    JJ.M.N"; Table 9-10 ``bMaxPower``: "Expressed in 2 mA units (i.e.,
    50 = 100 mA)".

    PASS: ``lsusb -v -s :<addr>`` prints the device's line, then its
    device, configuration, interface and endpoint descriptors with the
    model's values.
    """
    dev = cold[dev_id]
    rc, out = _status(f"lsusb -v -s :{dev.addr}", timeout=60)
    assert rc == 0, out
    assert _lsusb_line(dev) in out, out
    _check_verbose(out, dev)


@LSUSB
def test_usb_lsusb_descriptor_file(cold: Dict[str, QemuDev]) -> None:
    """``lsusb -D`` decodes a descriptors file or a copy of one.

    NuttX ``lsusb`` documentation: "``-D file`` Decode a descriptors
    file, either ``/proc/usb/<bus>-<devpath>/descriptors`` or a copy of
    one. Implies ``-v``."; "The exit status is 1 ... when a descriptors
    file cannot be decoded."

    PASS: the keyboard's file decodes to its descriptors and strings,
    its copy on ``/tmp`` to its descriptors (a copy has no strings);
    the first 20 bytes alone, and a missing file, give exit status 1.
    """
    dev = cold["kbd0"]
    src = f"/proc/usb/{BUS}-{_devpath(dev)}/descriptors"
    rc, out = _status(f"cp {src} /tmp/tl-desc.bin")
    assert rc == 0, out
    rc, out = _status(
        "dd if=/tmp/tl-desc.bin of=/tmp/tl-short.bin bs=20 count=1"
    )
    assert rc == 0, out
    try:
        ident = f"Device: ID {dev.model.vid:04x}:{dev.model.pid:04x}"
        for path, strings in ((src, True), ("/tmp/tl-desc.bin", False)):
            rc, out = _status(f"lsusb -D {path}", timeout=60)
            assert rc == 0, out
            assert ident in out, out
            _check_verbose(out, dev, strings)
        for path in ("/tmp/tl-short.bin", "/tmp/tl-none.bin"):
            rc, out = _status(f"lsusb -D {path}")
            assert rc == 1, out
    finally:
        _run("rm /tmp/tl-desc.bin")
        _run("rm /tmp/tl-short.bin")


@LSUSB
@pytest.mark.parametrize("args,status", [("-h", 0), ("-V", 0), ("-q", 1)])
def test_usb_lsusb_usage(args: str, status: int) -> None:
    """``-h`` and ``-V`` succeed, an unknown option fails.

    NuttX ``lsusb`` documentation: "``-V``, ``-h`` Show the version or
    the usage."

    PASS: exit status 0 for ``-h`` and ``-V``, 1 for ``-q``; no device
    line.
    """
    assert _lsusb(args) == (status, [])


def _tree_line(dev: QemuDev, depth: int) -> str:
    """Return the ``lsusb -t`` line of a device with one interface.

    :param dev: QEMU's view of the device
    :param depth: hubs between the device and the root hub
    :return: ``|__ Port P: Dev D, If 0, Class=<name>, <speed>M``
    """
    port = _devpath(dev).rsplit(".", 1)[-1]
    return (
        f"{' ' * (4 + 4 * depth)}|__ Port {port}: Dev {dev.addr}, If 0, "
        f"Class={CLASS_NAMES[dev.model.if_class]}, {dev.speed}M"
    )


def _tree(devs: Dict[str, QemuDev], parent: str = "") -> List[str]:
    """Return the ``lsusb -t`` lines of devices under a port path.

    :param devs: QEMU's view of the devices
    :param parent: controller port path of the hub, empty for the root
    :return: lines in device number order, each hub's devices after it
    """
    depth = parent.count(".") + 1 if parent else 0
    lines = []
    for dev in _by_addr(devs):
        path = _devpath(dev)
        head, _, _ = path.rpartition(".")
        if head == parent:
            lines.append(_tree_line(dev, depth))
            lines += _tree(devs, path)
    return lines


def _check_tree(qmp: Qmp, models: Dict[str, str]) -> Dict[str, QemuDev]:
    """Check ``lsusb -t`` against QEMU's view of the devices.

    :param qmp: QMP connection
    :param models: QEMU device id -> model name of every device
    :return: device id -> QEMU's view of it
    """
    devs = _settle(qmp, models)
    rc, out = _status("lsusb -t")
    assert rc == 0, out
    lines = [
        ln.rstrip()
        for ln in out.replace("\r", "").split("\n")
        if "|__ " in ln or ln.startswith("/:")
    ]
    assert lines == [f"/:  Bus {BUS:03d}"] + _tree(devs), out
    return devs


@LSUSB
def test_usb_lsusb_tree_hub(qmp: Qmp, usb: Usb) -> None:
    """A disk behind the hub is listed under the hub's port.

    USB 2.0 11.24.2.2: "The port number must be a valid port number for
    that hub, greater than zero."  NuttX ``usbhost.rst``: devpath is
    "the dot-separated path of port numbers from the root hub"; NuttX
    ``lsusb`` documentation: "``-t`` Show the device tree: bus, then
    the hubs and the devices on their ports, one line per interface."

    A disk with serial number ``tl-hub-disk`` is plugged into hub port
    3.  PASS: ``/proc/usb`` has ``<bus>-<hub path>.3`` with the disk's
    descriptor values and serial number, ``lsusb -t`` shows the disk
    indented under the hub, and both go away on unplug.
    """
    usb.plug_disk(
        "tdisk", HUB_PORTS[2], _image("tdisk", 1 << 20), serial="tl-hub-disk"
    )
    devs = _check_tree(qmp, dict(COLD_DEVICES, tdisk="usb-storage"))
    _check_attrs(devs["tdisk"], "tl-hub-disk")
    usb.unplug("tdisk")
    _check_tree(qmp, COLD_DEVICES)


@LSUSB
@pytest.mark.parametrize(
    "driver,port",
    [("usb-kbd", ROOT_PORTS[1]), ("usb-storage", ROOT_PORTS[2])],
    ids=["kbd", "disk"],
)
def test_usb_proc_usb_hotplug(
    qmp: Qmp, usb: Usb, driver: str, port: str
) -> None:
    """A device is listed while attached, and its successor after it.

    NuttX ``usbhost.rst``: "A directory appears once the device is
    configured and is removed when its address is released"; USB 2.0
    Table 9-8: ``iSerialNumber`` "Index of string descriptor describing
    the device's serial number".

    The device is plugged into a free root port (USB 2 for the
    keyboard, SuperSpeed for the disk) twice, with a different serial
    number each time.  PASS: each time ``/proc/usb`` and ``lsusb`` show
    it with QEMU's address, port and speed and the serial number it was
    given, and after each unplug neither shows it and reading its
    attribute fails.
    """
    for cycle, serial in enumerate(("tl-Serial-0001", "tl-Serial-0002")):
        dev_id = f"hp{cycle}"
        if driver == "usb-storage":
            usb.plug_disk(dev_id, port, _image(dev_id, 1 << 20), serial=serial)
        else:
            usb.plug(driver, dev_id, port, serial=serial)
        devs = _settle(qmp, dict(COLD_DEVICES, **{dev_id: driver}))
        _check_attrs(devs[dev_id], serial)
        assert _lsusb() == (0, [_lsusb_line(d) for d in _by_addr(devs)])
        usb.unplug(dev_id)
        boot = _settle(qmp, COLD_DEVICES)
        name = f"{BUS}-{_devpath(devs[dev_id])}"
        rc, out = _status(f"cat /proc/usb/{name}/idVendor")
        assert rc != 0, out
        assert _lsusb() == (0, [_lsusb_line(d) for d in _by_addr(boot)])


@LSUSB
def test_usb_proc_usb_hub_unplug(qmp: Qmp, usb: Usb) -> None:
    """Unplugging a hub removes it and the devices behind it.

    NuttX ``usbhost.rst``: "A directory appears once the device is
    configured and is removed when its address is released".

    A second 4-port hub goes on a free root port with a disk on its
    port 1, then the hub is unplugged.  PASS: both are listed while
    attached (``lsusb -t`` nests the disk under the hub); afterwards
    ``/proc/usb`` and ``lsusb -t`` show only the boot devices.
    """
    usb.plug("usb-hub", "thub", ROOT_PORTS[3], ports=4)
    _settle(qmp, dict(COLD_DEVICES, thub="usb-hub"))
    usb.plug_disk("thdisk", f"{ROOT_PORTS[3]}.1", _image("thdisk", 1 << 20))
    _check_tree(qmp, dict(COLD_DEVICES, thub="usb-hub", thdisk="usb-storage"))
    usb.unplug("thub")
    usb.forget("thdisk")
    _check_tree(qmp, COLD_DEVICES)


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
