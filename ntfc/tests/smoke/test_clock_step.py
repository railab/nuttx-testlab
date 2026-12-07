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
"""Absolute timed waits while CLOCK_REALTIME is set, via ``posixtl``.

Each test runs one ``posixtl <case>`` (``apps/posixtl/posixtl_clock.c``):
a thread blocks in the service, the main thread sets CLOCK_REALTIME with
``clock_settime()`` and sets it back to the undisturbed time at the end.
Sources: https://pubs.opengroup.org/onlinepubs/9799919799/functions/
clock_settime.html, sem_clockwait.html, pthread_cond_clockwait.html,
mq_timedreceive.html and pthread_mutex_timedlock.html.

clock_settime(): "If the value of the CLOCK_REALTIME clock is set via
clock_settime(), the new value of the clock shall be used to determine
the time of expiration for absolute time services based upon the
CLOCK_REALTIME clock. ... If the absolute time requested at the
invocation of such a time service is before the new value of the clock,
the time service shall expire immediately as if the clock had reached
the requested time normally."
"""

import pytest
from _posixtl_common import posixtl_pass

pytestmark = pytest.mark.cmd_check("posixtl_main")

CLOCK_STEP_BUG = (
    "include/nuttx/wdog.h:293: wd_start_realtime() converts the "
    "CLOCK_REALTIME timeout to an absolute tick count once, when the wait "
    "starts (sched/semaphore/sem_clockwait.c:125, "
    "sched/mqueue/mq_rcvinternal.c:162), and clock_settime() "
    "(sched/clock/clock_settime.c:89) only changes g_basetime: the "
    "watchdogs of blocked threads keep the old expiration"
)

# Services with a CLOCK_REALTIME absolute timeout: case suffix
REALTIME_SERVICES = ["sem", "cond", "mq", "mutex"]


@pytest.mark.xfail(strict=True, reason=CLOCK_STEP_BUG)
@pytest.mark.parametrize("svc", REALTIME_SERVICES)
def test_realtime_step_forward(svc: str) -> None:
    """A forward step past the timeout expires the wait at once.

    Timeout 10 s ahead on CLOCK_REALTIME (``sem_timedwait()``,
    ``pthread_cond_timedwait()`` with a CLOCK_REALTIME condition
    variable, ``mq_timedreceive()``, ``pthread_mutex_timedlock()``);
    the clock is set 20 s forward.  "If the absolute time requested ...
    is before the new value of the clock, the time service shall expire
    immediately": ETIMEDOUT within 2 s.

    :param svc: posixtl service suffix
    """
    posixtl_pass(f"rt_fwd_{svc}")


@pytest.mark.xfail(strict=True, reason=CLOCK_STEP_BUG)
@pytest.mark.parametrize("svc", REALTIME_SERVICES)
def test_realtime_step_backward(svc: str) -> None:
    """A backward step moves the timeout away.

    Timeout 2 s ahead on CLOCK_REALTIME, the clock is set 10 s back:
    "the new value of the clock shall be used to determine the time of
    expiration", so the wait still blocks 3 s after the start and then
    returns 0 for the post/signal/message/unlock it waits for.

    :param svc: posixtl service suffix
    """
    posixtl_pass(f"rt_back_{svc}")


@pytest.mark.parametrize("svc", ["sem", "cond"])
def test_monotonic_clockwait_step(svc: str) -> None:
    """A CLOCK_MONOTONIC timeout ignores steps of CLOCK_REALTIME.

    ``sem_clockwait()`` / ``pthread_cond_clockwait()`` with
    CLOCK_MONOTONIC (POSIX.1-2024): "the timeout shall be based on the
    clock specified by the clock_id argument"; clock_settime(): "The
    value of the CLOCK_MONOTONIC clock cannot be set via
    clock_settime()".  Timeout 3 s ahead; CLOCK_REALTIME is set 20 s
    forward, then 40 s back: ETIMEDOUT, not before the 3 s and within
    2 s after them.

    :param svc: posixtl service suffix
    """
    posixtl_pass(f"mono_{svc}")
