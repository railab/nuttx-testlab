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


"""Real-time scheduling, checked by ``schedtl`` on the node.

Each test runs ``schedtl <case>``.  The threads of a case are SCHED_FIFO
threads that write one tag per event to a shared log; the case passes
when the log is the order that POSIX requires.  The cases and the POSIX
text they check are in ``apps/schedtl/schedtl_main.c``.  Sources:
https://pubs.opengroup.org/onlinepubs/9799919799/functions/V2_chap02.html
(2.8.4 Process Scheduling, Scheduling Policies), .../sem_post.html,
.../mq_receive.html, .../mq_send.html, .../pthread_mutex_lock.html,
.../pthread_cond_broadcast.html, .../pthread_mutexattr_getprotocol.html,
.../pthread_getschedparam.html and, for CPU affinity, the NuttX
``Documentation/os/scheduling/index.rst``.
"""

import re

import pytest

pytestmark = pytest.mark.cmd_check("schedtl_main")

SMP_PREEMPTED_TAIL_BUG = (
    "sched/sched/sched_addreadytorun.c:199: with CONFIG_SMP "
    "nxsched_switch_running() puts the preempted thread back with "
    "nxsched_add_prioritized(), behind the ready threads of its priority"
)
SETSCHEDPARAM_RUNNING_BUG = (
    "sched/sched/sched_setscheduler.c:162: nxsched_set_scheduler() holds "
    "sched_lock() over nxsched_set_priority(), so for the running thread "
    "nxsched_running_setpriority() (sched/sched/sched_setpriority.c:122, "
    "SMP: nxsched_switch_running(), sched_addreadytorun.c:161) does not "
    "switch and the thread stays ahead of the ready thread of its new "
    "priority"
)
SETSCHEDPRIO_TAIL_BUG = (
    "sched/pthread/pthread_setschedprio.c:92: pthread_setschedprio() is "
    "nxsched_set_param(), and nxsched_readytorun_setpriority() "
    "(sched/sched/sched_setpriority.c:197, SMP :195) puts a ready thread "
    "behind the ready threads of its new priority also when the priority "
    "is lowered or unchanged"
)
INHERIT_CHAIN_BUG = (
    "sched/semaphore/sem_holder.c:339: nxsem_boostholderprio() raises "
    "only the holder of the semaphore; a holder that is already blocked "
    "on another PTHREAD_PRIO_INHERIT mutex does not pass the priority on "
    "to the owner of that mutex"
)
GETSCHEDPARAM_BOOST_BUG = (
    "sched/sched/sched_getparam.c:168: nxsched_get_param() returns "
    "tcb->sched_priority, the priority raised by priority inheritance "
    "(sched/semaphore/sem_holder.c:339) or by the ceiling "
    "(sched/semaphore/sem_protect.c:79)"
)
SMP_AFFINITY_RUNNING_BUG = (
    "sched/sched/sched_setpriority.c:115: for a thread that runs on "
    "another CPU, nxsched_set_affinity() (sched_setaffinity.c:147) only "
    "asks that CPU to switch, and nxsched_switch_running() "
    "(sched_addreadytorun.c:176) does nothing when no ready thread can "
    "take the CPU: the thread goes on running on a CPU outside its mask"
)


def _smp() -> bool:
    """Return whether the node is built with CONFIG_SMP.

    :return: True on an SMP build
    """
    return bool(pytest.product.core(0).conf.kv_check("CONFIG_SMP"))


def _schedtl(case: str, timeout: int = 30) -> None:
    """Run ``schedtl <case>`` and assert its PASS verdict.

    :param case: schedtl case name
    :param timeout: seconds to wait for the verdict line
    """
    pattern = rf"schedtl: (PASS|FAIL) {case}\b[^\r\n]*(?=[\r\n])"
    out = (
        pytest.product.core(0)
        .sendCommandReadUntilPattern(
            f"schedtl {case}", pattern=pattern, timeout=timeout
        )
        .output
    )
    found = re.search(pattern, out)
    assert found, out
    assert found.group(1) == "PASS", found.group(0)


@pytest.mark.parametrize(
    "case", ["preempt_sem", "preempt_mq", "preempt_timer"]
)
def test_sched_wakeup_preempts(case: str) -> None:
    """A woken thread of a higher priority runs at once.

    "A conforming implementation shall select the thread that is defined
    as being at the head of the highest priority non-empty thread list
    to become a running thread".  The thread waits in sem_wait(),
    mq_receive() or clock_nanosleep(); it must run before sem_post() or
    mq_send() of a lower priority thread returns, or while that thread
    runs without blocking past the wake-up time.

    :param case: schedtl case name
    """
    _schedtl(case)


def test_sched_fifo_preempted_head(request: pytest.FixtureRequest) -> None:
    """A preempted thread goes on before its equal priority peers.

    "When a running thread becomes a preempted thread, it becomes the
    head of the thread list for its priority."

    :param request: pytest request, to mark the expected failure
    """
    if _smp():
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=SMP_PREEMPTED_TAIL_BUG)
        )
    _schedtl("preempted_head")


def test_sched_fifo_unblocked_tail() -> None:
    """An unblocked thread runs after its runnable equal priority peers.

    "When a blocked thread becomes a runnable thread, it becomes the
    tail of the thread list for its priority."
    """
    _schedtl("unblocked_tail")


def test_sched_yield_order() -> None:
    """sched_yield() moves the caller behind its equal priority peers.

    "When a running thread issues the sched_yield() or thrd_yield()
    function, the thread becomes the tail of the thread list for its
    priority."  Three threads that yield run in turn; a thread that
    yields with only a lower priority thread runnable goes on.
    """
    _schedtl("yield")


@pytest.mark.xfail(strict=True, reason=SETSCHEDPARAM_RUNNING_BUG)
def test_sched_setschedparam_tail() -> None:
    """pthread_setschedparam() puts the thread at the tail.

    "If a thread whose policy or priority has been modified other than
    by pthread_setschedprio() is a running thread or is runnable, it
    then becomes the tail of the thread list for its new priority."
    Checked for a running thread that lowers itself and for a runnable
    thread that is raised or lowered.
    """
    _schedtl("setparam_tail")


@pytest.mark.parametrize(
    "case",
    [
        "prio_raise",
        pytest.param(
            "prio_lower_other",
            marks=pytest.mark.xfail(strict=True, reason=SETSCHEDPRIO_TAIL_BUG),
        ),
        "prio_lower_self",
        pytest.param(
            "prio_same_other",
            marks=pytest.mark.xfail(strict=True, reason=SETSCHEDPRIO_TAIL_BUG),
        ),
        "prio_same_self",
    ],
)
def test_sched_setschedprio_position(case: str) -> None:
    """pthread_setschedprio() places the thread by direction.

    "If the priority is raised, the thread becomes the tail of the
    thread list.  If the priority is unchanged, the thread does not
    change position in the thread list.  If the priority is lowered,
    the thread becomes the head of the thread list."  Checked for a
    runnable thread (``other``) and for the running thread (``self``).

    :param case: schedtl case name
    """
    _schedtl(case)


def test_sched_fifo_not_time_sliced() -> None:
    """A SCHED_FIFO thread keeps the processor past the RR interval.

    Only SCHED_RR has "the additional condition that when the
    implementation detects that a running thread has been executing as
    a running thread for a time period of the length returned by the
    sched_rr_get_interval() function or longer, the thread shall become
    the tail of its thread list".  A SCHED_FIFO thread runs for three
    intervals while a SCHED_RR thread of the same priority is runnable.
    """
    interval = pytest.product.core(0).conf.kv_check("CONFIG_RR_INTERVAL")
    if not interval or int(interval) == 0:
        pytest.skip("no SCHED_RR: CONFIG_RR_INTERVAL is 0")
    _schedtl("fifo_noslice")


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            "inherit_chain",
            marks=pytest.mark.xfail(strict=True, reason=INHERIT_CHAIN_BUG),
        ),
        "inherit_chain_late",
    ],
)
def test_mutex_inherit_chain(case: str) -> None:
    """Priority inheritance goes through a chain of two mutexes.

    PTHREAD_PRIO_INHERIT: "if this owner thread itself becomes blocked
    on another mutex with the protocol attribute having the value
    PTHREAD_PRIO_INHERIT, the same priority inheritance effect shall be
    propagated to this other owner thread, in a recursive manner."  The
    middle thread blocks on the second mutex before (``inherit_chain``)
    or after (``inherit_chain_late``) it inherits.

    :param case: schedtl case name
    """
    _schedtl(case)


def test_mutex_inherit_two_mutexes() -> None:
    """Unlocking one of two mutexes drops to the other waiter's priority.

    PTHREAD_PRIO_INHERIT: the owner "shall execute at the higher of its
    priority or the priority of the highest priority thread waiting on
    any of the non-robust mutexes owned by this thread".
    """
    _schedtl("inherit_two")


@pytest.mark.xfail(strict=True, reason=GETSCHEDPARAM_BOOST_BUG)
def test_mutex_getschedparam_base_priority() -> None:
    """pthread_getschedparam() does not return a boosted priority.

    "It shall not reflect any temporary adjustments to its priority as
    a result of any priority inheritance or ceiling functions."
    """
    _schedtl("getparam")


@pytest.mark.parametrize(
    "case", ["protect", "protect_restore", "protect_einval"]
)
def test_mutex_protect_ceiling(case: str) -> None:
    """The owner of a PTHREAD_PRIO_PROTECT mutex runs at the ceiling.

    "it shall execute at the higher of its priority or the highest of
    the priority ceilings of all the non-robust mutexes owned by this
    thread".  ``protect_restore``: after the unlock it has its own
    priority again, and a thread one priority above it that becomes
    runnable while it is preempted runs first.  ``protect_einval``:
    pthread_mutex_lock() "[EINVAL] ... the
    calling thread's priority is higher than the mutex's current
    priority ceiling."

    :param case: schedtl case name
    """
    _schedtl(case)


@pytest.mark.parametrize("case", ["wake_cond", "wake_mqrecv", "wake_mqsend"])
def test_wakeup_priority_order(case: str) -> None:
    """Waiters are unblocked in the order of their priorities.

    pthread_cond_signal(): "the scheduling policy shall determine the
    order in which threads are unblocked."  mq_receive(): "the thread of
    highest priority that has been waiting the longest shall be selected
    to receive the message."
    mq_send(): "the thread of the highest priority that has been waiting
    the longest shall be unblocked to send its message."

    :param case: schedtl case name
    """
    _schedtl(case)


@pytest.mark.parametrize("case", ["reprio_sem", "reprio_mq", "reprio_mutex"])
def test_blocked_thread_reprioritized(case: str) -> None:
    """A priority change of a blocked thread changes the wake-up order.

    sem_post(): "the highest priority waiting thread shall be
    unblocked".  The priorities of threads blocked on a semaphore, a
    message queue or a mutex are changed with pthread_setschedprio()
    and pthread_setschedparam(); the wake-up order is the order of the
    new priorities.

    :param case: schedtl case name
    """
    _schedtl(case)


@pytest.mark.dep_config("CONFIG_SMP")
@pytest.mark.xfail(strict=True, reason=SMP_AFFINITY_RUNNING_BUG)
def test_smp_affinity_migrates_running_thread() -> None:
    """A running thread moves to the CPU of its new affinity mask.

    NuttX sched_setaffinity(): "If the thread specified by pid is not
    currently running on one of the CPUs specified in mask, then that
    thread is migrated to one of the CPUs specified in mask."  A thread
    that never blocks reports sched_getcpu() while
    pthread_setaffinity_np() pins it to each CPU in turn.
    """
    _schedtl("migrate", timeout=60)
