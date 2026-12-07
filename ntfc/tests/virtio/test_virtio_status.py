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

"""virtio device status and negotiated features, read from QEMU.

After boot the test lists the node's virtio devices with the QMP
``x-query-virtio`` command and reads each one's device status and guest
(driver) features with ``x-query-virtio-status``.  The transport is the
device's ``parent_bus`` owner: a ``virtio-mmio`` device (modern unless
its ``force-legacy`` property is set) or a ``virtio-*-pci`` proxy
(modern interface unless its ``disable-modern`` property is set; NuttX
drives the modern interface whenever the device has one).  Only the
modern interface offers ``VIRTIO_F_VERSION_1``.

Expectations come from VIRTIO 1.2 (OASIS csd01):

- 2.1.1: "The driver MUST update device status, setting bits to
  indicate the completed steps of the driver initialization sequence
  specified in 3.1.  The driver MUST NOT clear a device status bit."
- 3.1.1: "Set the ACKNOWLEDGE status bit", "Set the DRIVER status
  bit", "Set the FEATURES_OK status bit", "Set the DRIVER_OK status
  bit.  At this point the device is “live”."
- 3.1.2: "when using the legacy interface: The transitional driver
  MUST execute the initialization sequence as described in 3.1 but
  omitting the steps 5 and 6." (step 5 sets FEATURES_OK).
- 6.1: "A driver MUST accept VIRTIO_F_VERSION_1 if it is offered."
"""

from typing import Any, Dict, List, NamedTuple

import pytest
from _qmp_common import Qmp

ACK = "VIRTIO_CONFIG_S_ACKNOWLEDGE"
DRIVER = "VIRTIO_CONFIG_S_DRIVER"
FEATURES_OK = "VIRTIO_CONFIG_S_FEATURES_OK"
DRIVER_OK = "VIRTIO_CONFIG_S_DRIVER_OK"
VERSION_1 = "VIRTIO_F_VERSION_1"

#: Status of a live device driven through the modern interface (3.1.1)
MODERN_STATUS = {ACK, DRIVER, FEATURES_OK, DRIVER_OK}

#: Status of a live device driven through the legacy interface (3.1.2)
LEGACY_STATUS = {ACK, DRIVER, DRIVER_OK}

PCI_MODERN_STATUS_BUG = (
    "drivers/virtio/virtio-pci-modern.c:493: "
    "virtio_pci_modern_set_status() writes the bare status bit to "
    "device_status, so each virtio_set_status() step (e.g. DRIVER_OK) "
    "clears the bits set before; virtio-mmio.c:566 ORs them"
)

PCI_LEGACY_STATUS_BUG = (
    "drivers/virtio/virtio-pci-legacy.c:272: "
    "virtio_pci_legacy_set_status() writes the bare status bit to "
    "VIRTIO_PCI_STATUS, so DRIVER_OK clears ACKNOWLEDGE and DRIVER; the "
    "drivers also set FEATURES_OK on a legacy device "
    "(e.g. drivers/virtio/virtio-input.c:480, virtio-rng.c:243)"
)

PCI_VERSION_1_BUG = (
    "drivers/virtio/virtio-pci.c:534: virtio_pci_negotiate_features() "
    "writes only the driver's features masked by the device's, and "
    "virtio-pci-modern.c:658 virtio_pci_modern_set_features() never adds "
    "VIRTIO_F_VERSION_1 (virtio-mmio.c:723 does)"
)


class Device(NamedTuple):
    """One virtio device as QEMU reports it."""

    path: str
    name: str
    transport: str
    modern: bool
    status: List[str]
    guest_features: List[str]


def _names(entries: List[str]) -> List[str]:
    """Strip QEMU's descriptions from status or feature strings.

    :param entries: strings like ``"VIRTIO_F_VERSION_1: Device ..."``
    :return: the names before the colon
    """
    return [entry.split(":", 1)[0].strip() for entry in entries]


def _device(qmp: Qmp, path: str, name: str) -> Device:
    """Read one device's transport, status and guest features.

    :param qmp: QMP connection
    :param path: QOM path of the virtio device
    :param name: virtio device name
    :return: device description
    """
    bus = str(qmp.execute("qom-get", path=path, property="parent_bus"))
    proxy = bus.rsplit("/", 1)[0]
    ptype = str(qmp.execute("qom-get", path=proxy, property="type"))
    if ptype == "virtio-mmio":
        transport = "mmio"
        legacy = qmp.execute("qom-get", path=proxy, property="force-legacy")
        modern = not legacy
    else:
        assert ptype.endswith("-pci"), f"{path}: transport {ptype}"
        transport = "pci"
        legacy = qmp.execute("qom-get", path=proxy, property="disable-modern")
        modern = not legacy

    st: Dict[str, Any] = qmp.execute("x-query-virtio-status", path=path)
    status = _names(st["status"].get("statuses", []))
    status += [
        f"unknown:{x}" for x in st["status"].get("unknown-statuses", [])
    ]
    feats = _names(st["guest-features"].get("transports", []))
    return Device(path, name, transport, modern, status, feats)


@pytest.fixture(scope="module")
def devices() -> List[Device]:
    """Return the node's virtio devices, read once after boot.

    :return: devices reported by ``x-query-virtio``
    """
    if "-qmp" not in str(pytest.product.core(0).conf.exec_args):
        pytest.skip("QEMU runs without -qmp")
    qmp = Qmp()
    try:
        found = qmp.execute("x-query-virtio")
        assert found, "x-query-virtio returned no device"
        return [_device(qmp, d["path"], d["name"]) for d in found]
    finally:
        qmp.close()


def _select(devices: List[Device], transport: str, modern: bool) -> List:
    """Return the devices of one transport and interface, or skip.

    :param devices: all devices
    :param transport: ``mmio`` or ``pci``
    :param modern: modern instead of legacy interface
    :return: matching devices
    """
    sel = [
        d for d in devices if d.transport == transport and d.modern == modern
    ]
    if not sel:
        kind = "modern" if modern else "legacy"
        pytest.skip(f"no {kind} virtio-{transport} device")
    return sel


def _status_errors(devices: List[Device], want: set) -> List[str]:
    """Compare every device's status bits with the expected set.

    :param devices: devices to check
    :param want: expected status bit names
    :return: one line per device with another status
    """
    return [
        f"{d.path} ({d.name}): status {sorted(d.status)}"
        for d in devices
        if set(d.status) != want
    ]


def _version_1_errors(devices: List[Device]) -> List[str]:
    """List devices whose driver did not accept VIRTIO_F_VERSION_1.

    :param devices: modern devices (VIRTIO_F_VERSION_1 offered)
    :return: one line per device without it in the guest features
    """
    return [
        f"{d.path} ({d.name}): guest features {d.guest_features}"
        for d in devices
        if VERSION_1 not in d.guest_features
    ]


def test_virtio_mmio_status(devices: List[Device]) -> None:
    """Every modern virtio-mmio device is live with all status bits set.

    VIRTIO 1.2, 2.1.1: "The driver MUST NOT clear a device status bit."
    3.1.1 sets ACKNOWLEDGE, DRIVER, FEATURES_OK and DRIVER_OK in turn,
    so after boot the status is exactly those four bits.
    """
    errors = _status_errors(_select(devices, "mmio", True), MODERN_STATUS)
    assert errors == []


def test_virtio_mmio_version_1(devices: List[Device]) -> None:
    """Every modern virtio-mmio device has VIRTIO_F_VERSION_1 accepted.

    VIRTIO 1.2, 6.1: "A driver MUST accept VIRTIO_F_VERSION_1 if it is
    offered."
    """
    errors = _version_1_errors(_select(devices, "mmio", True))
    assert errors == []


@pytest.mark.xfail(strict=True, reason=PCI_MODERN_STATUS_BUG)
def test_virtio_pci_modern_status(devices: List[Device]) -> None:
    """Every modern virtio PCI device is live with all status bits set.

    VIRTIO 1.2, 2.1.1: "The driver MUST NOT clear a device status bit."
    3.1.1 sets ACKNOWLEDGE, DRIVER, FEATURES_OK and DRIVER_OK in turn,
    so after boot the status is exactly those four bits.
    """
    errors = _status_errors(_select(devices, "pci", True), MODERN_STATUS)
    assert errors == []


@pytest.mark.xfail(strict=True, reason=PCI_VERSION_1_BUG)
def test_virtio_pci_modern_version_1(devices: List[Device]) -> None:
    """Every modern virtio PCI device has VIRTIO_F_VERSION_1 accepted.

    VIRTIO 1.2, 6.1: "A driver MUST accept VIRTIO_F_VERSION_1 if it is
    offered."
    """
    errors = _version_1_errors(_select(devices, "pci", True))
    assert errors == []


@pytest.mark.xfail(strict=True, reason=PCI_LEGACY_STATUS_BUG)
def test_virtio_pci_legacy_status(devices: List[Device]) -> None:
    """Every legacy virtio PCI device is live: ACKNOWLEDGE|DRIVER|DRIVER_OK.

    VIRTIO 1.2, 2.1.1: "The driver MUST NOT clear a device status bit."
    3.1.2: "when using the legacy interface: The transitional driver
    MUST execute the initialization sequence as described in 3.1 but
    omitting the steps 5 and 6.", so FEATURES_OK (step 5) stays clear.
    """
    errors = _status_errors(_select(devices, "pci", False), LEGACY_STATUS)
    assert errors == []
