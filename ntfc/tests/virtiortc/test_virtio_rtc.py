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

"""VIRTIO RTC driver tests.

QEMU's generic ``vhost-user-device`` (VIRTIO device ID 17) is served by
``_vhost_user.py``.  Each test saves a plan for the device (offered
features, clocks with their type, capabilities and start reading, and
the status of the answers) and reboots the node, so that the driver
discovers the clocks anew.  The test then checks the requests the device
logged and the system time (``date +%s``), which the driver sets from
the UTC-like clock it reads.  No board code registers the driver as an
RTC device, so the RTC character driver and alarms are out of reach.

Expectations come from the VIRTIO 1.4 RTC device section (5.23) and
feature bit rules (2.2).
"""

import calendar
import re
import time
from typing import Any, Dict, List

import pytest
from _vhost_user import VhostCtl

TIMEOUT = 10
#: Seconds between the device reading and the system time the test
#: reads after it
TOLERANCE = 5

F_ALARM = 1 << 0
FLAG_ALARM_CAP = 1 << 0

S_OK = 0
S_EOPNOTSUPP = 2
S_ENODEV = 3
S_EINVAL = 4
S_EIO = 5

READ = 0x0001
CFG = 0x1000
CLOCK_CAP = 0x1001
RESP_SIZE = {
    READ: 16,
    0x0002: 24,  # VIRTIO_RTC_REQ_READ_CROSS
    CFG: 16,
    CLOCK_CAP: 16,
    0x1002: 16,  # VIRTIO_RTC_REQ_CROSS_CAP
    0x1003: 24,  # VIRTIO_RTC_REQ_READ_ALARM
    0x1004: 8,  # VIRTIO_RTC_REQ_SET_ALARM
    0x1005: 8,  # VIRTIO_RTC_REQ_SET_ALARM_ENABLED
}
#: sizeof(struct virtio_rtc_notif_alarm)
NOTIF_SIZE = 16

CLOCK_UTC = 0
CLOCK_TAI = 1
CLOCK_MONOTONIC = 2
CLOCK_UTC_SMEARED = 3
CLOCK_UTC_MAYBE_SMEARED = 4
CLOCK_VENDOR = 0xF0
SMEAR_NOON_LINEAR = 1


def _ns(year: int) -> int:
    """Return January 1 of a year, 00:00 UTC, as nanoseconds.

    :param year: year
    :return: nanoseconds since the epoch
    """
    return calendar.timegm((year, 1, 1, 0, 0, 0)) * 10**9


#: Start readings, years apart so that each one identifies its clock
UTC_AT = _ns(2031)
TAI_AT = _ns(2032)
MONOTONIC_AT = _ns(2033)
OTHER_AT = _ns(2035)

READING_SIGN_BUG = (
    "drivers/virtio/virtio-rtc.c: virtio_rtc_read() takes the le64 "
    "clock_reading as int64_t (struct virtio_rtc_resp_read_s in "
    "include/nuttx/virtio/virtio-rtc.h), so a reading past 2**63 "
    "nanoseconds (April 2262) becomes a time before 1970"
)

STATUSES = {
    "eopnotsupp": S_EOPNOTSUPP,
    "enodev": S_ENODEV,
    "einval": S_EINVAL,
    "eio": S_EIO,
}


def _clock(kind: int, at: int, **kw: Any) -> Dict[str, Any]:
    """Return a clock of a plan.

    :param kind: VIRTIO_RTC_CLOCK_*
    :param at: reading when the device starts, in nanoseconds
    :param kw: ``smear``, ``flags``, ``cap_status``, ``read_status``
    :return: clock
    """
    return {"type": kind, "at": at, **kw}


def _boot(**plan: Any) -> VhostCtl:
    """Reboot the node with a new device plan and wait for discovery.

    :param plan: ``features``, ``clocks``, ``cfg_status``, ``fill``
    :return: control client of the restarted device
    """
    ctl = VhostCtl()
    ctl("plan", **plan)
    ctl.close()
    assert pytest.product.reboot(), "reboot failed"
    ctl = VhostCtl()
    deadline = time.monotonic() + TIMEOUT
    seen = -1
    while True:
        count = len(_requests(ctl))
        if count and count == seen:
            return ctl
        assert time.monotonic() < deadline, "the driver sent no request"
        seen = count
        time.sleep(1)


def _requests(ctl: VhostCtl) -> List[Dict[str, Any]]:
    """Return the logged requestq requests.

    :param ctl: control client
    :return: log entries
    """
    return [e for e in ctl("log") if e["q"] == "req"]


def _date() -> int:
    """Return the system time of the node.

    :return: seconds since the epoch
    """
    ret = pytest.product.core(0).sendCommandReadUntilPattern(
        "date +%s", pattern=r"nsh> ", timeout=TIMEOUT
    )
    out = str(ret.output)
    found = re.search(r"^(-?\d+)\s*$", out, re.MULTILINE)
    assert found, out
    return int(found.group(1))


def _from(ctl: VhostCtl, clock: int) -> bool:
    """Tell whether the system time comes from a clock of the device.

    :param ctl: control client
    :param clock: clock id
    :return: the system time is within TOLERANCE of the clock reading
    """
    date = _date()
    reading = ctl("now")[clock] // 10**9
    return abs(date - reading) <= TOLERANCE


def _check_ids(ctl: VhostCtl, nclocks: int) -> List[int]:
    """Check the clock ids and return those the driver read.

    VIRTIO 1.4 5.23.6.4: "Valid clock ids are those smaller than
    num_clocks."

    :param ctl: control client
    :param nclocks: clocks of the plan
    :return: ``clock_id`` of every VIRTIO_RTC_REQ_READ
    """
    reqs = _requests(ctl)
    ids = [e["clock_id"] for e in reqs if "clock_id" in e]
    assert all(cid < nclocks for cid in ids), reqs
    return [e["clock_id"] for e in reqs if e["msg_type"] == READ]


@pytest.mark.parametrize("features", [F_ALARM, 0], ids=["alarm", "no-alarm"])
def test_virtio_rtc_alarmq(features: int) -> None:
    """The alarmq exists with VIRTIO_RTC_F_ALARM only, with room to notify.

    VIRTIO 1.4 2.2.1: "The driver MUST NOT accept a feature which the
    device did not offer".  5.23.2: "The alarmq exists only if
    VIRTIO_RTC_F_ALARM has been negotiated."  5.23.6.6.3: "All alarmq
    fields are device-writable."  5.23.6.6.3.1: "If VIRTIO_RTC_F_ALARM
    has been negotiated, the driver SHOULD populate the alarmq with
    buffers.  The driver MUST allocate enough space for any alarmq
    notification in the device-writable part of an alarmq buffer."  The
    node supports RTC alarms, so it accepts VIRTIO_RTC_F_ALARM when
    offered.
    """
    ctl = _boot(
        features=features,
        clocks=[_clock(CLOCK_UTC, UTC_AT, flags=FLAG_ALARM_CAP)],
    )
    state = ctl("state")
    assert state["acked"] & F_ALARM == features, state
    if not features:
        assert 1 not in state["rings"] and not state["alarmbufs"], state
        return
    assert 1 in state["rings"] and state["alarmbufs"], state
    assert state["alarmmin"] >= NOTIF_SIZE, state
    assert state["alarmreadable"] == 0, state


def test_virtio_rtc_requests() -> None:
    """Requests have zero reserved fields and room for the response.

    VIRTIO 1.4 5.23.6.1: "The driver MUST set reserved fields in a
    device-readable buffer to zero."  "The driver MUST allocate enough
    space for the response in a device-writable requestq buffer."
    5.23.6: "If a driver only makes requests according to the device
    capabilities detected by the driver, an error-free device will always
    set status VIRTIO_RTC_S_OK."
    """
    ctl = _boot(
        features=F_ALARM,
        clocks=[
            _clock(CLOCK_TAI, TAI_AT),
            _clock(CLOCK_UTC, UTC_AT, flags=FLAG_ALARM_CAP),
        ],
    )
    reqs = _requests(ctl)
    assert any(e["msg_type"] == READ for e in reqs), reqs
    for req in reqs:
        assert req["msg_type"] in RESP_SIZE, req
        assert req["status"] == S_OK and req.get("reserved_zero"), req
        assert req["wlen"] >= RESP_SIZE[req["msg_type"]], req


@pytest.mark.parametrize(
    "kind",
    [CLOCK_UTC, CLOCK_UTC_SMEARED, CLOCK_UTC_MAYBE_SMEARED],
    ids=["utc", "utc-smeared", "utc-maybe-smeared"],
)
def test_virtio_rtc_time(kind: int) -> None:
    """The system time is the reading of the UTC-like clock.

    VIRTIO 1.4 5.23.6.3.1: "In the following, UTC-like clock designates
    any clock of type VIRTIO_RTC_CLOCK_UTC, VIRTIO_RTC_CLOCK_UTC_SMEARED,
    or VIRTIO_RTC_CLOCK_UTC_MAYBE_SMEARED."  5.23.6.4.2: "For any
    UTC-like clock, the device MUST use the time epoch of January 1,
    1970, 00:00 UTC."  5.23.6.5: "The unit of all clock_reading fields is
    1 nanosecond."
    """
    smear = SMEAR_NOON_LINEAR if kind == CLOCK_UTC_SMEARED else 0
    ctl = _boot(clocks=[_clock(kind, UTC_AT, smear=smear)])
    assert _check_ids(ctl, 1), _requests(ctl)
    assert _from(ctl, 0), (_date(), ctl("now"))


@pytest.mark.parametrize(
    "clocks, utc",
    [
        (
            [
                _clock(CLOCK_TAI, TAI_AT),
                _clock(CLOCK_MONOTONIC, MONOTONIC_AT),
                _clock(CLOCK_UTC, UTC_AT),
            ],
            2,
        ),
        ([_clock(CLOCK_UTC, UTC_AT), _clock(CLOCK_TAI, TAI_AT)], 0),
        ([_clock(CLOCK_VENDOR, OTHER_AT), _clock(CLOCK_UTC, UTC_AT)], 1),
    ],
    ids=["tai-monotonic-utc", "utc-tai", "vendor-utc"],
)
def test_virtio_rtc_clock_choice(
    clocks: List[Dict[str, Any]], utc: int
) -> None:
    """Of several clocks, the system time comes from the UTC one.

    VIRTIO 1.4 5.23.6.3.1: "VIRTIO_RTC_CLOCK_TAI uses the TAI
    (International Atomic Time) time standard."
    "VIRTIO_RTC_CLOCK_MONOTONIC uses monotonic physical time (SI seconds
    subdivisions) since some unspecified epoch."  "Implementation-specific
    definitions use ids between 0xF0 and 0xFF."  5.23.6.4: "Valid clock
    ids are those smaller than num_clocks."
    """
    ctl = _boot(clocks=clocks)
    reads = _check_ids(ctl, len(clocks))
    assert reads and set(reads) == {utc}, _requests(ctl)
    assert _from(ctl, utc), (_date(), ctl("now"))


@pytest.mark.parametrize(
    "clocks",
    [
        [],
        [_clock(CLOCK_TAI, TAI_AT)],
        [_clock(CLOCK_MONOTONIC, MONOTONIC_AT)],
        [_clock(CLOCK_VENDOR, OTHER_AT)],
    ],
    ids=["none", "tai", "monotonic", "vendor"],
)
def test_virtio_rtc_no_utc_clock(clocks: List[Dict[str, Any]]) -> None:
    """Without a UTC-like clock, the system time is not a device reading.

    VIRTIO 1.4 5.23.5: "The device provides zero or more clocks."
    5.23.6.4: "Valid clock ids are those smaller than num_clocks."
    5.23.6.3.1: "VIRTIO_RTC_CLOCK_TAI uses the TAI (International Atomic
    Time) time standard."  "VIRTIO_RTC_CLOCK_MONOTONIC uses monotonic
    physical time (SI seconds subdivisions) since some unspecified
    epoch."
    """
    ctl = _boot(clocks=clocks)
    _check_ids(ctl, len(clocks))
    for cid in range(len(clocks)):
        assert not _from(ctl, cid), (_date(), ctl("now"))


@pytest.mark.parametrize("status", STATUSES.values(), ids=STATUSES.keys())
@pytest.mark.parametrize("where", ["cfg", "cap", "read"])
def test_virtio_rtc_error_status(where: str, status: int) -> None:
    """The driver ignores the fields of an answer that is not OK.

    VIRTIO 1.4 5.23.6: "If status is not VIRTIO_RTC_S_OK, the value of
    other response fields is undefined."  5.23.6.1: "The driver MUST
    interpret response fields other than the struct virtio_rtc_resp_head
    field status only when status is VIRTIO_RTC_S_OK."  The device fills
    the other fields as for VIRTIO_RTC_S_OK: ``cfg`` fails
    VIRTIO_RTC_REQ_CFG of one UTC clock, ``cap`` fails
    VIRTIO_RTC_REQ_CLOCK_CAP of UTC clock 0 ahead of UTC clock 1,
    ``read`` fails VIRTIO_RTC_REQ_READ of the only clock.
    """
    if where == "cfg":
        ctl = _boot(cfg_status=status, clocks=[_clock(CLOCK_UTC, UTC_AT)])
        reqs = _requests(ctl)
        assert all(e["msg_type"] == CFG for e in reqs), reqs
        assert not _from(ctl, 0), (_date(), ctl("now"))
    elif where == "cap":
        clocks = [
            _clock(CLOCK_UTC, OTHER_AT, cap_status=status),
            _clock(CLOCK_UTC, UTC_AT),
        ]
        ctl = _boot(clocks=clocks)
        reads = _check_ids(ctl, 2)
        assert reads and set(reads) == {1}, _requests(ctl)
        assert _from(ctl, 1), (_date(), ctl("now"))
    else:
        ctl = _boot(clocks=[_clock(CLOCK_UTC, UTC_AT, read_status=status)])
        assert _check_ids(ctl, 1), _requests(ctl)
        assert not _from(ctl, 0), (_date(), ctl("now"))


def test_virtio_rtc_reserved_ignored() -> None:
    """Reserved fields and undefined flags of answers change nothing.

    VIRTIO 1.4 5.23.6.1: "The driver MUST NOT interpret reserved fields
    in a device-writable buffer.  The driver MUST only interpret these
    bits in flags fields in a device-writable buffer which are allowed
    according to the negotiated features."  The device sets every
    reserved byte to 0xff and every ``flags`` bit of
    VIRTIO_RTC_REQ_CLOCK_CAP, without offering VIRTIO_RTC_F_ALARM.
    """
    ctl = _boot(fill=0xFF, clocks=[_clock(CLOCK_UTC, UTC_AT, flags=0xFF)])
    assert _check_ids(ctl, 1), _requests(ctl)
    assert _from(ctl, 0), (_date(), ctl("now"))


@pytest.mark.xfail(strict=True, reason=READING_SIGN_BUG)
def test_virtio_rtc_time_range() -> None:
    """A reading after 2262 is still the time since the epoch.

    VIRTIO 1.4 5.23.6.5: "struct virtio_rtc_resp_read { struct
    virtio_rtc_resp_head head; le64 clock_reading; };"  "The unit of all
    clock_reading fields is 1 nanosecond."  Footnote 18: "For time
    epochs in year 1970 or later, this means that time until at least
    year 2553 can be represented in the le64 clock_reading fields."  The
    clock reads January 1, 2300, past 2**63 nanoseconds.
    """
    ctl = _boot(clocks=[_clock(CLOCK_UTC, _ns(2300))])
    assert _check_ids(ctl, 1), _requests(ctl)
    assert _from(ctl, 0), (_date(), ctl("now"))
