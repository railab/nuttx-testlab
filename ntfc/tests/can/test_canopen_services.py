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

"""CANopen services of ``conode`` (Lely CANopen) against the host.

EMCY, node/life guarding, PDO re-mapping and the NMT master's
'boot slave' identity check.  ``conode`` runs on node 0, as a slave with
node-ID 2 or as the master with node-ID 1; the host is the peer
(python-canopen for SDO, raw frames for everything else).

Object dictionary of ``conode`` used here: ``0x2300`` raises an error
(``er << 16 | eec``) and ``0x2301`` clears one (``eec``, 0 clears all);
``0x2101`` (UNSIGNED16) and ``0x2102`` (UNSIGNED8) can be mapped into a
PDO, ``0x2001`` cannot; ``0x2212``/``0x2213`` count the life guarding
events occurred/resolved; ``0x2208[id]`` of the master is the 'boot
slave' error status of node ``id`` (``'0'`` on success).

Quotes are from CiA 301 version 4.2.0 and CiA DSP 302 version 3.1.1.
"""

import re
import struct
import time
from typing import Iterator, List, NamedTuple, Optional, Tuple

import canopen
import pytest
from _canopen_common import (
    COB_HB,
    COB_NMT,
    COB_SYNC,
    COB_TPDO1,
    MASTER_ID,
    NMT_RESET_COMM,
    NMT_START,
    SLAVE_ID,
    STATE_BOOTUP,
    STATE_OPERATIONAL,
    STATE_PREOP,
    HostBus,
    app_pid,
    core,
)
from _canopen_net import HostNode, wait_until
from canopen.objectdictionary import UNSIGNED32, ODRecord, ODVariable

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_CONODE"),
    pytest.mark.cmd_check("conode_main"),
]

COB_EMCY = 0x080
COB_RPDO_PEER = 0x185

OBJ_SCRATCH = 0x2001
OBJ_COUNTER = 0x2100
OBJ_MAP16 = 0x2101
OBJ_MAP8 = 0x2102
OBJ_RXCNT = 0x2201
OBJ_BOOTES = 0x2208
OBJ_LGOCC = 0x2212
OBJ_LGRES = 0x2213
OBJ_ERRSET = 0x2300
OBJ_ERRCLR = 0x2301

U8 = 1
U16 = 2
U32 = 4

TOGGLE = 0x80

EEC_RESET = 0x0000
EEC_GENERIC = 0x1000
EEC_TEMPERATURE = 0x4200
EEC_LIFE_GUARD = 0x8130

ER_GENERIC = 0x01
ER_TEMPERATURE = 0x08
ER_COMMUNICATION = 0x10

ABORT_NO_OBJECT = 0x06020000
ABORT_NO_PDO = 0x06040041
ABORT_PDO_LEN = 0x06040042
ABORT_PARAM_VAL = 0x06090030

PDO_INVALID = 0x80000000


GUARD_MS = 100
LIFE_FACTOR = 3
LIFE_TIME_S = GUARD_MS * LIFE_FACTOR / 1000

HOST_DEVICE_TYPE = 0x00020192
HOST_VENDOR = 0x00001234
CONODE_VENDOR = 0x00000360

LELY_LG_TIMER_BUG = (
    "apps canutils/lely-canopen (Lely core) src/co/nmt.c:3739 "
    "co_nmt_ec_update(): can_timer_start(nmt->ec_timer, nmt->net, NULL, "
    "&interval) starts the life guarding timer as soon as the guard time "
    "and the life time factor are non-zero, and as a periodic timer: "
    "before the first guarding RTR is received the node raises a life "
    "guarding event (and EMCY 0x8130) every life time"
)

LELY_PREOP_PDO_BUG = (
    "apps canutils/lely-canopen (Lely core) src/co/nmt.c:743 "
    "CO_NMT_PREOP_SRV has no CO_NMT_SRV_PDO: the PDO services, whose "
    "co_tpdo_start() (src/co/tpdo.c:375) and co_rpdo_start() install the "
    "download checks of the mapping objects, exist only in OPERATIONAL, "
    "so in PRE-OPERATIONAL any value written to 0x1600/0x1A00 is accepted"
)

IN_STATE = pytest.mark.parametrize(
    "state",
    [
        pytest.param(
            STATE_PREOP,
            id="preop",
            marks=pytest.mark.xfail(strict=True, reason=LELY_PREOP_PDO_BUG),
        ),
        pytest.param(STATE_OPERATIONAL, id="operational"),
    ],
)


class Emcy(NamedTuple):
    """One EMCY message seen by the host."""

    t: float
    ts: float
    eec: int
    er: int
    length: int


class Conode:
    """``conode`` on node 0 and the host's SDO clients for it."""

    def __init__(self, bus: HostBus) -> None:
        """Create the handle; nothing runs yet.

        :param bus: host bus
        """
        self.bus = bus
        self.pid: Optional[int] = None
        self.ids: List[int] = []

    def client(self, node_id: int) -> canopen.RemoteNode:
        """Attach an SDO client for a node-ID.

        :param node_id: node-ID
        :return: python-canopen remote node
        """
        node = canopen.RemoteNode(node_id, canopen.ObjectDictionary())
        node.sdo.RESPONSE_TIMEOUT = 1.0
        self.bus.net.add_node(node)
        self.ids.append(node_id)
        return node

    def start(self, args: str, node_id: int) -> canopen.RemoteNode:
        """Start ``conode`` in the background and wait for its boot-up.

        :param args: command-line arguments
        :param node_id: node-ID given in ``args``
        :return: SDO client for the node

        On SMP targets NSH can print its prompt into the first line of
        ``conode``, so only the end of that line is waited for.
        """
        mark = self.bus.log.mark()
        ret = core(0).sendCommandReadUntilPattern(
            f"conode {args} &",
            pattern=r"(?:slave|master) running",
            timeout=15,
        )
        out = re.sub(r"nsh> (?:\x1b\[K)?", "", str(ret.output))
        self.pid = app_pid(out, "conode")
        assert self.pid is not None, out
        assert f"conode: node {node_id} " in out and "running" in out, out
        boot = self.bus.log.wait_for(
            mark, COB_HB + node_id, lambda f: f.data == bytes([STATE_BOOTUP])
        )
        assert boot is not None, "no boot-up message"
        return self.client(node_id)

    def stop(self) -> None:
        """Stop ``conode`` with SIGTERM and detach the SDO clients."""
        for node_id in self.ids:
            del self.bus.net[node_id]
        self.ids = []
        if self.pid is None:
            return
        pid, self.pid = self.pid, None
        ret = core(0).sendCommandReadUntilPattern(
            f"kill {pid}", pattern=r"conode: exit", timeout=10
        )
        if "conode: exit" not in str(ret.output):
            core(0).sendCommand(f"kill -9 {pid}", timeout=5)
        core(0).sendCommand("echo stopped", "stopped", timeout=10)
        assert "conode: exit" in str(ret.output), ret.output


@pytest.fixture(scope="module")
def bus() -> Iterator[HostBus]:
    """Join ``can0`` with python-canopen for the module."""
    host = HostBus()
    yield host
    host.close()


@pytest.fixture
def conode(bus: HostBus) -> Iterator[Conode]:
    """Give a ``conode`` handle and stop the application afterwards.

    :param bus: host bus
    :return: handle to start ``conode`` on node 0
    """
    handle = Conode(bus)
    try:
        yield handle
    finally:
        handle.stop()


def rd(node: canopen.RemoteNode, index: int, sub: int = 0) -> int:
    """Read an object over SDO.

    :param node: SDO client
    :param index: object index
    :param sub: sub-index
    :return: value
    """
    return int.from_bytes(node.sdo.upload(index, sub), "little")


def wr(
    node: canopen.RemoteNode, index: int, sub: int, value: int, size: int
) -> None:
    """Write an object over SDO.

    :param node: SDO client
    :param index: object index
    :param sub: sub-index
    :param value: value
    :param size: size of the object in bytes
    """
    node.sdo.download(index, sub, value.to_bytes(size, "little"))


def wr_abort(
    node: canopen.RemoteNode, index: int, sub: int, value: int, size: int
) -> int:
    """Write an object over SDO and expect an abort.

    :param node: SDO client
    :param index: object index
    :param sub: sub-index
    :param value: value
    :param size: size of the object in bytes
    :return: SDO abort code
    """
    with pytest.raises(canopen.SdoAbortedError) as err:
        wr(node, index, sub, value, size)
    return int(err.value.code)


def emcys(bus: HostBus, mark: int, node_id: int = SLAVE_ID) -> List[Emcy]:
    """Return the EMCY messages of a node after a mark.

    :param bus: host bus
    :param mark: position returned by ``FrameLog.mark()``
    :param node_id: node-ID
    :return: messages in reception order
    """
    out = []
    for frame in bus.log.since(mark, COB_EMCY + node_id):
        eec, er = struct.unpack_from("<HB", frame.data.ljust(3, b"\0"))
        out.append(Emcy(frame.t, frame.ts, eec, er, len(frame.data)))
    return out


def wait_emcy(
    bus: HostBus, mark: int, eec: int, timeout: float = 1.0
) -> Optional[Emcy]:
    """Wait for an EMCY message with an error code.

    :param bus: host bus
    :param mark: position returned by ``FrameLog.mark()``
    :param eec: emergency error code
    :param timeout: how long to wait in seconds
    :return: first matching message, or None on timeout
    """
    found: List[Emcy] = []

    def check() -> bool:
        found[:] = [m for m in emcys(bus, mark) if m.eec == eec]
        return bool(found)

    wait_until(check, timeout)
    return found[0] if found else None


def raise_error(node: canopen.RemoteNode, eec: int, er: int) -> None:
    """Make ``conode`` detect an application error.

    :param node: SDO client
    :param eec: emergency error code
    :param er: error register bits of the error
    """
    wr(node, OBJ_ERRSET, 0, (er << 16) | eec, U32)


def guard(bus: HostBus, node_id: int = SLAVE_ID) -> Optional[int]:
    """Send a node guarding RTR and return the response byte.

    :param bus: host bus
    :param node_id: node-ID
    :return: toggle bit and NMT state, or None without a 1-byte response
    """
    mark = bus.log.mark()
    bus.rtr(COB_HB + node_id)
    frame = bus.log.wait_for(mark, COB_HB + node_id, timeout=0.5)
    if frame is None or len(frame.data) != 1:
        return None
    return int(frame.data[0])


def guard_many(bus: HostBus, count: int, period: float) -> List[int]:
    """Guard the slave periodically.

    :param bus: host bus
    :param count: number of RTRs
    :param period: time between them in seconds
    :return: response bytes, -1 for a missing response
    """
    out = []
    for _ in range(count):
        res = guard(bus)
        out.append(-1 if res is None else res)
        time.sleep(period)
    return out


def test_canopen_emcy_error(bus: HostBus, conode: Conode) -> None:
    """An error is sent once as EMCY and shows in 0x1001 and 0x1003.

    CiA 301, 7.2.7.1: "The CANopen device detects an internal error
    indicated in the first three bytes of the emergency message (error
    code and error register). The CANopen device enters the error state.
    An emergency object with the appropriate error code and error
    register is transmitted. The error code is filled in at the location
    of object 1003h (pre-defined error field)." and "An emergency object
    is transmitted only once per 'error event'. No further emergency
    objects shall be transmitted as long as no new errors occur on a
    CANopen device."

    CiA 301, 7.5.2.2: "If a specific error occurs the corresponding bit
    shall be set to 1b. [...] The generic error shall be signaled at any
    error situation."

    CiA 301, 7.5.2.4: "The error code shall be contained in the lower 2
    bytes (LSB)".

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    assert rd(node, 0x1001) == 0
    assert rd(node, 0x1003) == 0

    mark = bus.log.mark()
    raise_error(node, EEC_TEMPERATURE, ER_TEMPERATURE)
    time.sleep(0.5)
    got = emcys(bus, mark)
    assert [(m.eec, m.length) for m in got] == [(EEC_TEMPERATURE, 8)], got
    assert got[0].er == ER_GENERIC | ER_TEMPERATURE, got
    assert rd(node, 0x1001) == ER_GENERIC | ER_TEMPERATURE
    assert rd(node, 0x1003) == 1
    assert rd(node, 0x1003, 1) & 0xFFFF == EEC_TEMPERATURE


def test_canopen_emcy_reset(bus: HostBus, conode: Conode) -> None:
    """When the errors are gone an error-reset EMCY clears 0x1001.

    CiA 301, 7.2.7.1: "One, but not all error reasons are gone. An
    emergency message containing error code 0000h (Error reset) may be
    transmitted together with the remaining errors in the error register
    and in the manufacturer-specific error field." and "All errors are
    repaired. The CANopen device enters the error free state and
    transmits an emergency object with the error code 'reset error / no
    error'."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    raise_error(node, EEC_GENERIC, 0)
    raise_error(node, EEC_TEMPERATURE, ER_TEMPERATURE)
    assert rd(node, 0x1001) == ER_GENERIC | ER_TEMPERATURE

    mark = bus.log.mark()
    wr(node, OBJ_ERRCLR, 0, EEC_TEMPERATURE, U32)
    time.sleep(0.3)
    got = emcys(bus, mark)
    assert all((m.eec, m.er) == (EEC_RESET, ER_GENERIC) for m in got), got
    assert rd(node, 0x1001) == ER_GENERIC

    mark = bus.log.mark()
    wr(node, OBJ_ERRCLR, 0, EEC_GENERIC, U32)
    time.sleep(0.5)
    got = emcys(bus, mark)
    assert [(m.eec, m.er, m.length) for m in got] == [(EEC_RESET, 0, 8)], got
    assert rd(node, 0x1001) == 0


def test_canopen_emcy_history(conode: Conode) -> None:
    """0x1003 lists the errors newest first; writing 0 deletes them.

    CiA 301, 7.5.2.4: "The object entry at sub-index 00h shall contain
    the number of actual errors that are recorded in the array starting
    at sub-index 01h.", "Every new error shall be stored at sub-index
    01h; older errors shall be moved to the next higher sub-index." and
    "Writing 00h to sub-index 00h shall delete the entire error history
    (empties the array). Other values than 00h are not allowed and shall
    lead to an abort message (error code: 0609 0030h)."

    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    codes = [EEC_GENERIC, EEC_TEMPERATURE, 0x5000]
    for eec in codes:
        raise_error(node, eec, 0)
    assert rd(node, 0x1003) == 3
    history = [rd(node, 0x1003, sub) & 0xFFFF for sub in (1, 2, 3)]
    assert history == codes[::-1]

    assert wr_abort(node, 0x1003, 0, 1, U8) == ABORT_PARAM_VAL
    assert rd(node, 0x1003) == 3
    wr(node, 0x1003, 0, 0, U8)
    assert rd(node, 0x1003) == 0


def test_canopen_emcy_inhibit_time(bus: HostBus, conode: Conode) -> None:
    """Two EMCY messages are at least the inhibit time 0x1015 apart.

    CiA 301, 4.4.1: "The inhibit-time of a communication object defines
    the minimum time that elapses between two consecutive invocations of
    a transmission service for that communication object."

    CiA 301, 7.5.2.18: "This object shall indicate the configured
    inhibit time for the EMCY message. [...] The value shall be given in
    multiples of 100 µs. The value 0 shall disable the inhibit time."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    inhibit_s = 0.5
    wr(node, 0x1015, 0, int(inhibit_s * 10000), U16)

    mark = bus.log.mark()
    raise_error(node, EEC_GENERIC, 0)
    raise_error(node, EEC_TEMPERATURE, ER_TEMPERATURE)
    assert wait_emcy(bus, mark, EEC_TEMPERATURE, 2 * inhibit_s) is not None
    got = emcys(bus, mark)
    assert [m.eec for m in got] == [EEC_GENERIC, EEC_TEMPERATURE], got
    assert got[1].ts - got[0].ts >= 0.98 * inhibit_s, got

    wr(node, 0x1015, 0, 0, U16)
    time.sleep(inhibit_s)
    mark = bus.log.mark()
    raise_error(node, 0x5000, 0)
    raise_error(node, 0x6000, 0)
    assert wait_emcy(bus, mark, 0x6000) is not None
    got = emcys(bus, mark)
    assert [m.eec for m in got] == [0x5000, 0x6000], got
    assert got[1].ts - got[0].ts < inhibit_s / 2, got


def test_canopen_emcy_rtr(bus: HostBus, conode: Conode) -> None:
    """A remote frame on the EMCY COB-ID is not answered.

    CiA 301, 7.2.7.3.1: "A RTR is not allowed to inquire for an
    emergency transmission. A received RTR shall not be answered."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    raise_error(node, EEC_GENERIC, 0)
    time.sleep(0.2)

    mark = bus.log.mark()
    for _ in range(3):
        bus.rtr(COB_EMCY + SLAVE_ID)
        time.sleep(0.1)
    time.sleep(0.3)
    assert not bus.log.since(mark, COB_EMCY + SLAVE_ID)
    assert rd(node, 0x1001) == ER_GENERIC


def test_canopen_guard_response(bus: HostBus, conode: Conode) -> None:
    """The guarding response has the NMT state and an alternating bit.

    CiA 301, 7.2.8.3.2.1: "Each NMT slave serves one RTR for the node
    guarding protocol.", "The response of the NMT slave contains the NMT
    state of that NMT slave." and "t: toggle bit. The value of this bit
    shall alternate between two consecutive responses from the NMT
    slave. The value of the toggle-bit of the first response after the
    guarding protocol becomes active shall be 0. The toggle bit in the
    guarding protocol shall be reset to 0 when the NMT sub-state reset
    communication is passed (no other change of NMT state resets the
    toggle bit)."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    conode.start(f"-i {SLAVE_ID} -b 0 -g 1000 -l 3", SLAVE_ID)
    got = guard_many(bus, 5, 0.05)
    assert got == [
        STATE_PREOP,
        STATE_PREOP | TOGGLE,
        STATE_PREOP,
        STATE_PREOP | TOGGLE,
        STATE_PREOP,
    ]

    bus.nmt(NMT_START, SLAVE_ID)
    time.sleep(0.1)
    got = guard_many(bus, 2, 0.05)
    assert got == [STATE_OPERATIONAL | TOGGLE, STATE_OPERATIONAL]

    mark = bus.log.mark()
    bus.nmt(NMT_RESET_COMM, SLAVE_ID)
    boot = bus.log.wait_for(mark, COB_HB + SLAVE_ID)
    assert boot is not None and boot.data == bytes([STATE_BOOTUP])
    time.sleep(0.1)
    got = guard_many(bus, 3, 0.05)
    assert got == [STATE_PREOP, STATE_PREOP | TOGGLE, STATE_PREOP]


def test_canopen_guard_heartbeat(bus: HostBus, conode: Conode) -> None:
    """A heartbeat producer does not use the guarding protocol.

    CiA 301, 7.2.8.3.2.2: "It is not allowed to use both error control
    mechanisms guarding protocol and heartbeat protocol on one NMT slave
    at the same time. If the heartbeat producer time is unequal 0 the
    heartbeat protocol is used."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID} -b 100 -g 100 -l 3", SLAVE_ID)
    mark = bus.log.mark()
    for _ in range(10):
        bus.rtr(COB_HB + SLAVE_ID)
        time.sleep(0.02)
    time.sleep(3 * LIFE_TIME_S)
    beats = [f.data for f in bus.log.since(mark, COB_HB + SLAVE_ID)]
    assert beats and set(beats) == {bytes([STATE_PREOP])}, beats
    assert len(beats) <= 14, beats
    assert rd(node, OBJ_LGOCC) == 0
    assert not emcys(bus, mark)


def _guarded(bus: HostBus, conode: Conode) -> canopen.RemoteNode:
    """Start an OPERATIONAL slave and guard it for one second.

    The guard time is written last and the first RTR follows at once:
    the node is guarded from the moment life guarding is configured.

    :param bus: host bus
    :param conode: ``conode`` handle
    :return: SDO client of the slave
    """
    node = conode.start(f"-i {SLAVE_ID} -b 0", SLAVE_ID)
    bus.nmt(NMT_START, SLAVE_ID)
    time.sleep(0.1)
    wr(node, 0x100D, 0, LIFE_FACTOR, U8)
    wr(node, 0x100C, 0, GUARD_MS, U16)
    got = guard_many(bus, 10, GUARD_MS / 1000)
    assert {r & ~TOGGLE for r in got} == {STATE_OPERATIONAL}, got
    return node


def test_canopen_life_guarding_event(bus: HostBus, conode: Conode) -> None:
    """A slave that is no longer guarded reports it and leaves OPERATIONAL.

    CiA 301, 7.2.8.3.2.1: "The node lifetime is given by the guard time
    multiplied by the lifetime factor. [...] If the NMT slave has not
    been polled during its lifetime, a remote node error is indicated
    through the NMT service life guarding event."

    CiA 301, 7.2.8.2.2.2: "The event resolved is indicated when after
    the event occurred a subsequent remote request is received."

    CiA 301, 7.5.2.32: "If a serious CANopen device failure is detected
    in NMT state Operational, the CANopen device shall enter by default
    autonomously the NMT state Pre-operational. [...] CANopen device
    failures shall include the following communication errors: [...]
    Life guarding event with the state 'occurred' and the reason 'time
    out'".

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = _guarded(bus, conode)
    assert guard(bus) is not None
    assert (rd(node, OBJ_LGOCC), rd(node, OBJ_LGRES)) == (0, 0)
    assert guard(bus) is not None

    time.sleep(4 * LIFE_TIME_S)
    res = guard(bus)
    assert res is not None and res & ~TOGGLE == STATE_PREOP, res
    assert (rd(node, OBJ_LGOCC), rd(node, OBJ_LGRES)) == (1, 1)


def test_canopen_life_guarding_emcy(bus: HostBus, conode: Conode) -> None:
    """The life guarding error is sent as EMCY 0x8130 after the life time.

    CiA 301, 7.2.7.1, Table 26: "8130h Life guard error or heartbeat
    error"; 7.5.2.2, Table 54: bit 4 "Communication error (overrun,
    error state)".

    CiA 301, 7.2.8.3.2.1: "If the NMT slave has not been polled during
    its lifetime, a remote node error is indicated through the NMT
    service life guarding event."

    CiA 301, 7.2.7.1: "All errors are repaired. The CANopen device
    enters the error free state and transmits an emergency object with
    the error code 'reset error / no error'."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = _guarded(bus, conode)
    mark = bus.log.mark()
    last = time.monotonic()
    assert guard(bus) is not None

    msg = wait_emcy(bus, mark, EEC_LIFE_GUARD, 4 * LIFE_TIME_S)
    assert msg is not None, emcys(bus, mark)
    assert msg.er == ER_GENERIC | ER_COMMUNICATION, msg
    assert 0.95 * LIFE_TIME_S <= msg.t - last <= LIFE_TIME_S + 0.2, msg
    time.sleep(2 * LIFE_TIME_S)
    assert [m.eec for m in emcys(bus, mark)] == [EEC_LIFE_GUARD]

    mark = bus.log.mark()
    assert guard(bus) is not None
    msg = wait_emcy(bus, mark, EEC_RESET)
    assert msg is not None and msg.er == 0, emcys(bus, mark)
    assert guard(bus) is not None
    assert rd(node, 0x1001) == 0


@pytest.mark.xfail(strict=True, reason=LELY_LG_TIMER_BUG)
def test_canopen_life_guarding_first_rtr(bus: HostBus, conode: Conode) -> None:
    """Life guarding does not start before the first guarding RTR.

    CiA 301, 7.2.8.2.2: "Guarding starts for the NMT slave when the
    first RTR for its guarding CAN-ID is received. This may be during
    the boot-up phase or later."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    mark = bus.log.mark()
    node = conode.start(
        f"-i {SLAVE_ID} -b 0 -g {GUARD_MS} -l {LIFE_FACTOR}", SLAVE_ID
    )
    time.sleep(5 * LIFE_TIME_S)
    assert rd(node, OBJ_LGOCC) == 0
    assert not emcys(bus, mark)


def _remap(
    node: canopen.RemoteNode, comm: int, cob_id: int, maps: List[int]
) -> None:
    """Re-map a PDO with the CiA 301 procedure.

    :param node: SDO client
    :param comm: index of the PDO communication parameter
    :param cob_id: COB-ID of the PDO
    :param maps: new mapping entries
    """
    mapping = comm + 0x200
    wr(node, comm, 1, PDO_INVALID | cob_id, U32)
    wr(node, mapping, 0, 0, U8)
    for sub, value in enumerate(maps, start=1):
        wr(node, mapping, sub, value, U32)
    wr(node, mapping, 0, len(maps), U8)
    wr(node, comm, 1, cob_id, U32)


def _enter(bus: HostBus, state: int) -> None:
    """Bring the slave from PRE-OPERATIONAL to an NMT state.

    :param bus: host bus
    :param state: ``STATE_PREOP`` or ``STATE_OPERATIONAL``
    """
    if state == STATE_OPERATIONAL:
        bus.nmt(NMT_START, SLAVE_ID)
    assert bus.last_state(SLAVE_ID) == state


def test_canopen_tpdo_remap(bus: HostBus, conode: Conode) -> None:
    """A TPDO re-mapped in PRE-OPERATIONAL carries the new objects.

    CiA 301, 7.5.2.38: "The following procedure shall be used for
    re-mapping, which may take place during the NMT state
    Pre-operational and during the NMT state Operational, if supported:
    1. Destroy TPDO by setting bit valid to 1b of sub-index 01h of the
    according TPDO communication parameter. 2. Disable mapping by
    setting sub-index 00h to 00h. 3. Modify mapping by changing the
    values of the corresponding sub-indices. 4. Enable mapping by
    setting sub-index 00h to the number mapped objects. 5. Create TPDO
    by setting bit valid to 0b of sub-index 01h of the according TPDO
    communication parameter."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID}", SLAVE_ID)
    maps = [
        (OBJ_MAP16 << 16) | 16,
        (OBJ_COUNTER << 16) | 32,
        (OBJ_MAP8 << 16) | 8,
    ]
    _remap(node, 0x1800, COB_TPDO1 + SLAVE_ID, maps)
    assert rd(node, 0x1A00) == 3
    assert [rd(node, 0x1A00, sub) for sub in (1, 2, 3)] == maps
    wr(node, OBJ_MAP16, 0, 0xBEEF, U16)
    wr(node, OBJ_MAP8, 0, 0x5A, U8)

    bus.nmt(NMT_START, SLAVE_ID)
    assert bus.last_state(SLAVE_ID) == STATE_OPERATIONAL
    mark = bus.log.mark()
    bus.sync(3)
    time.sleep(0.1)
    pdos = bus.log.since(mark, COB_TPDO1 + SLAVE_ID)
    assert [len(f.data) for f in pdos] == [7, 7, 7], pdos
    values = [struct.unpack("<HIB", f.data) for f in pdos]
    assert {(v[0], v[2]) for v in values} == {(0xBEEF, 0x5A)}, values
    counters = [v[1] for v in values]
    assert counters == [counters[0] + i for i in range(3)], values


def test_canopen_rpdo_remap(bus: HostBus, conode: Conode) -> None:
    """An RPDO re-mapped in PRE-OPERATIONAL writes the new objects.

    CiA 301, 7.5.2.36: "The following procedure shall be used for
    re-mapping, which may take place during the NMT state
    Pre-operational and during the NMT state Operational, if supported:
    1. Destroy RPDO by setting bit valid to 1b of sub-index 01h of the
    according RPDO communication parameter. 2. Disable mapping by
    setting sub-index 00h to 00h. 3. Modify mapping by changing the
    values of the corresponding sub-indices. 4. Enable mapping by
    setting sub-index 00h to the number of mapped objects. 5. Create
    RPDO by setting bit valid to 0b of sub-index 01h of the according
    RPDO communication parameter."

    :param bus: host bus
    :param conode: ``conode`` handle
    """
    node = conode.start(f"-i {SLAVE_ID} -r 5", SLAVE_ID)
    maps = [(OBJ_MAP16 << 16) | 16, (OBJ_MAP8 << 16) | 8]
    _remap(node, 0x1400, COB_RPDO_PEER, maps)
    assert rd(node, 0x1600) == 2

    bus.nmt(NMT_START, SLAVE_ID)
    assert bus.last_state(SLAVE_ID) == STATE_OPERATIONAL
    bus.send(COB_RPDO_PEER, struct.pack("<HB", 0x1234, 0x77))
    time.sleep(0.3)
    assert rd(node, OBJ_MAP16) == 0x1234
    assert rd(node, OBJ_MAP8) == 0x77
    assert rd(node, OBJ_RXCNT, 5) == 0


@pytest.mark.parametrize(
    "comm, cob_id, entry",
    [
        pytest.param(
            0x1800,
            COB_TPDO1 + SLAVE_ID,
            (OBJ_SCRATCH << 16) | 32,
            id="tpdo-not-mappable",
        ),
        pytest.param(
            0x1400,
            COB_RPDO_PEER,
            (OBJ_SCRATCH << 16) | 32,
            id="rpdo-not-mappable",
        ),
        pytest.param(
            0x1800,
            COB_TPDO1 + SLAVE_ID,
            (0x3000 << 16) | 32,
            id="tpdo-no-object",
        ),
        pytest.param(
            0x1400,
            COB_RPDO_PEER,
            (0x3000 << 16) | 32,
            id="rpdo-no-object",
        ),
    ],
)
@IN_STATE
def test_canopen_pdo_map_object_abort(
    bus: HostBus,
    conode: Conode,
    comm: int,
    cob_id: int,
    entry: int,
    state: int,
) -> None:
    """Mapping a missing or non-mappable object is aborted.

    CiA 301, 7.5.2.36 and 7.5.2.38: "If during step 3 the CANopen device
    detects that index and sub-index of the mapped object does not exist
    or the object cannot be mapped the CANopen device shall respond with
    the SDO abort transfer service (abort code: 0602 0000h or 0604
    0041h)." The procedure "may take place during the NMT state
    Pre-operational and during the NMT state Operational, if supported".

    CiA 301, 7.2.4.3.17, Table 22: "0602 0000h Object does not exist in
    the object dictionary." and "0604 0041h Object cannot be mapped to
    the PDO."

    :param bus: host bus
    :param conode: ``conode`` handle
    :param comm: index of the PDO communication parameter
    :param cob_id: COB-ID of the PDO
    :param entry: mapping entry to write
    :param state: NMT state of the slave
    """
    node = conode.start(f"-i {SLAVE_ID} -r 5", SLAVE_ID)
    _enter(bus, state)
    mapping = comm + 0x200
    before = rd(node, mapping, 1)
    wr(node, comm, 1, PDO_INVALID | cob_id, U32)
    wr(node, mapping, 0, 0, U8)
    code = wr_abort(node, mapping, 1, entry, U32)
    assert code in (ABORT_NO_OBJECT, ABORT_NO_PDO)
    assert rd(node, mapping, 1) == before


@pytest.mark.parametrize(
    "comm, cob_id",
    [
        pytest.param(0x1800, COB_TPDO1 + SLAVE_ID, id="tpdo"),
        pytest.param(0x1400, COB_RPDO_PEER, id="rpdo"),
    ],
)
@IN_STATE
def test_canopen_pdo_map_length_abort(
    bus: HostBus, conode: Conode, comm: int, cob_id: int, state: int
) -> None:
    """Enabling a mapping longer than 64 bits is aborted.

    CiA 301, 7.5.2.36 and 7.5.2.38: "If during step 4 the CANopen device
    detects that the RPDO mapping is not valid or not possible the
    CANopen device shall respond with the SDO abort transfer service
    (abort code: 0602 0000h or 0604 0042h)."

    CiA 301, 7.2.4.3.17, Table 22: "0604 0042h The number and length of
    the objects to be mapped would exceed PDO length."

    :param bus: host bus
    :param conode: ``conode`` handle
    :param comm: index of the PDO communication parameter
    :param cob_id: COB-ID of the PDO
    :param state: NMT state of the slave
    """
    node = conode.start(f"-i {SLAVE_ID} -r 5", SLAVE_ID)
    _enter(bus, state)
    mapping = comm + 0x200
    maps = [
        (OBJ_COUNTER << 16) | 32,
        (OBJ_COUNTER << 16) | 32,
        (OBJ_MAP16 << 16) | 16,
    ]
    wr(node, comm, 1, PDO_INVALID | cob_id, U32)
    wr(node, mapping, 0, 0, U8)
    for sub, value in enumerate(maps, start=1):
        wr(node, mapping, sub, value, U32)
    code = wr_abort(node, mapping, 0, len(maps), U8)
    assert code in (ABORT_NO_OBJECT, ABORT_PDO_LEN)
    assert rd(node, mapping) == 0
    wr(node, mapping, 0, 2, U8)
    assert rd(node, mapping) == 2


def _host_slave(bus: HostBus) -> HostNode:
    """Create a host NMT slave (node-ID 2) with an identity object.

    :param bus: host bus
    :return: host node, silent until the master resets it
    """
    host = HostNode(bus, SLAVE_ID)
    host.local.sdo[0x1000].raw = HOST_DEVICE_TYPE
    identity = ODRecord("Identity object", 0x1018)
    for sub, value in ((0, 1), (1, HOST_VENDOR)):
        var = ODVariable(f"0x1018:{sub}", 0x1018, sub)
        var.data_type = UNSIGNED32
        var.access_type = "ro"
        var.default = value
        identity.add_member(var)
    host.local.object_dictionary.add_object(identity)
    return host


def _nmt_starts(bus: HostBus, mark: int) -> List[Tuple[int, int]]:
    """Return the NMT start commands sent after a mark.

    :param bus: host bus
    :param mark: position returned by ``FrameLog.mark()``
    :return: (command specifier, node-ID) of each NMT start
    """
    return [
        (f.data[0], f.data[1])
        for f in bus.log.since(mark, COB_NMT)
        if len(f.data) == 2 and f.data[0] == NMT_START
    ]


@pytest.mark.parametrize(
    "device_type, vendor, status",
    [
        pytest.param(HOST_DEVICE_TYPE, HOST_VENDOR, "0", id="match"),
        pytest.param(0, 0, "0", id="not-checked"),
        pytest.param(HOST_DEVICE_TYPE + 1, HOST_VENDOR, "C", id="type"),
        pytest.param(HOST_DEVICE_TYPE, HOST_VENDOR + 1, "D", id="vendor"),
    ],
)
def test_canopen_master_boot_identity(
    bus: HostBus, conode: Conode, device_type: int, vendor: int, status: str
) -> None:
    """The master starts a slave only if its identity is the expected one.

    CiA DSP 302, object 1F84h: "On Boot-Up the Master reads object 1000H
    of each assigned slave. If the value in DeviceTypeIdentification is
    0, this read access only gives information about the principle
    existence of a device with this Node-ID. If the value is not 0, it
    is compared against the value read from the device and the boot-up
    for that device is only continued on exact equality."

    CiA DSP 302, object 1F85h: "If a value in this array is not 0, on
    boot-up procedure the Master will read object 1018H, Sub-Index 1 of
    the device and compare it to the actual value. The Boot-Up for that
    device is only continued on exact equality."

    CiA DSP 302, error status of the boot slave process: "C Actual
    Device Type (object 1000h) of the slave node did not match with the
    expected DeviceTypeIdentification in object 1F84h" and "D Actual
    Vendor ID (object 1018h) of the slave node did not match with the
    expected Vendor ID in object 1F85h".

    :param bus: host bus
    :param conode: ``conode`` handle
    :param device_type: device type the master expects, 0 for any
    :param vendor: vendor-ID the master expects, 0 for any
    :param status: expected error status, ``"0"`` for success
    """
    host = _host_slave(bus)
    mark = bus.log.mark()
    try:
        master = conode.start(
            f"-i {MASTER_ID} -m -L -t 0x{device_type:x} -v 0x{vendor:x} "
            f"{SLAVE_ID}",
            MASTER_ID,
        )
        assert wait_until(lambda: rd(master, OBJ_BOOTES, SLAVE_ID) != 0, 5)
        assert chr(rd(master, OBJ_BOOTES, SLAVE_ID)) == status
        time.sleep(1.5)
        assert chr(rd(master, OBJ_BOOTES, SLAVE_ID)) == status
        if status == "0":
            assert host.state == STATE_OPERATIONAL
            assert (NMT_START, SLAVE_ID) in _nmt_starts(bus, mark)
        else:
            assert host.state == STATE_PREOP
            assert not _nmt_starts(bus, mark)
        assert bus.log.since(mark, COB_SYNC)
    finally:
        host.close()
