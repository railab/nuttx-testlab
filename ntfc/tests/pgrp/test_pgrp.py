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

"""Process groups and sessions, checked by ``pgrptl`` on the node.

Each test runs one ``pgrptl <case>`` (``apps/pgrptl``).  The quotes are
from POSIX.1-2024:
https://pubs.opengroup.org/onlinepubs/9799919799/basedefs/V1_chap03.html,
.../basedefs/V1_chap11.html, .../functions/V2_chap02.html and the pages of
kill(), setpgid(), setsid(), getpgid(), wait(), exec, posix_spawn(),
tcsetpgrp(), tcgetsid() and tcsetwinsize().
"""

import re

import pytest

pytestmark = pytest.mark.cmd_check("pgrptl_main")

ZOMBIE_GROUP_BUG = (
    "sched/group/group_pgrp.c:group_in_pgrp() leaves out exited processes, "
    "so a process group with only a zombie does not exist"
)
ZOMBIE_IDS_BUG = (
    "sched/group/group_pgrp.c:getpgid()/getsid() find no group for a "
    "zombie (task_getgroup()) and give ESRCH"
)
SPAWN_LEAK_BUG = (
    "sched/task/task_init.c:nxtask_uninit() skips group_leave(): the "
    "descriptors of the child that posix_spawn() gave up stay open"
)
TIOCGSID_BUG = (
    "drivers/serial/pty.c:pty_ioctl() answers TIOCGSID with the foreground "
    "process group"
)
TIOCSPGRP_BUG = (
    "drivers/serial/pty.c:pty_ioctl() TIOCSPGRP takes any positive ID"
)


def pgrptl(case: str) -> None:
    """Run ``pgrptl <case>`` on core 0 and assert its PASS verdict.

    :param case: pgrptl case name
    """
    pattern = rf"pgrptl: (PASS|FAIL|SKIP) {case}\b[^\r\n]*(?=[\r\n])"
    out = (
        pytest.product.core(0)
        .sendCommandReadUntilPattern(
            f"pgrptl {case}", pattern=pattern, timeout=40
        )
        .output
    )
    found = re.search(pattern, out)
    assert found, out
    if found.group(1) == "SKIP":
        pytest.skip(found.group(0))
    assert found.group(1) == "PASS", found.group(0)


@pytest.mark.xfail(strict=True, reason=ZOMBIE_GROUP_BUG)
def test_pgrp_zombie_kill() -> None:
    """A process group of which only a zombie is left exists.

    "Process Group Lifetime: The period of time that begins when a process
    group is created and ends when the last remaining process in the group
    leaves the group, due either to the end of the lifetime of the last
    process or to the last remaining process calling the setsid() or
    setpgid() functions."  "Process Lifetime: The period of time that
    begins when a process is created and ends when its process ID is
    returned to the system."  So kill(-pgrp, 0), killpg(pgrp, 0) and a
    signal to the group succeed until the parent has waited, then fail
    with ESRCH.
    """
    pgrptl("zombie_kill")


@pytest.mark.xfail(strict=True, reason=ZOMBIE_IDS_BUG)
def test_pgrp_zombie_getpgid() -> None:
    """getpgid() and getsid() of a zombie child give its IDs.

    getpgid(): "[ESRCH] There is no process with a process ID equal to
    pid."  "Process: A live process ... or a zombie process".
    """
    pgrptl("zombie_getpgid")


@pytest.mark.xfail(strict=True, reason=ZOMBIE_GROUP_BUG)
def test_pgrp_zombie_join() -> None:
    """setpgid() joins a process group that only a zombie is in.

    "[EPERM] The value of the pgid argument is valid but does not match
    the process ID of the process indicated by the pid argument and there
    is no process with a process group ID that matches the value of the
    pgid argument in the same session as the calling process."  The zombie
    is such a process (Process Group Lifetime, Process Lifetime).
    """
    pgrptl("zombie_join")


@pytest.mark.xfail(strict=True, reason=ZOMBIE_GROUP_BUG)
def test_pgrp_zombie_spawn_join() -> None:
    """POSIX_SPAWN_SETPGROUP joins a group that only a zombie is in.

    "the child's process group shall be as specified in the spawn-pgroup
    attribute"; the errors are those of setpgid().  The zombie keeps the
    group (Process Group Lifetime, Process Lifetime).
    """
    pgrptl("zombie_spawn_join")


@pytest.mark.xfail(strict=True, reason=ZOMBIE_GROUP_BUG)
def test_pgrp_zombie_setsid() -> None:
    """setsid() fails while a zombie keeps the group with the caller's ID.

    "[EPERM] The calling process is already a process group leader, or the
    process group ID of a process other than the calling process matches
    the process ID of the calling process."
    """
    pgrptl("zombie_setsid")


def test_pgrp_leader_gone() -> None:
    """A process group lives without its leader.

    "ends when the last remaining process in the group leaves the group".
    After the leader is waited for, getpgid(), kill(), a join with
    posix_spawn(), killpg() and waitpid(-pgrp) still use the group ID;
    then kill() gives ESRCH.
    """
    pgrptl("leader_gone")


def test_pgrp_wait_moved() -> None:
    """waitpid() selects by the process group that a child has now.

    "If pid is 0, status is requested for any child process whose process
    group ID is equal to that of the calling process.  If pid is less
    than (pid_t)-1, status is requested for any child process whose
    process group ID is equal to the absolute value of pid."  The children
    move with setpgid() and setsid() after their start.
    """
    pgrptl("wait_moved")


def test_pgrp_thread_signal() -> None:
    """A signal to a process group is one signal for each process.

    "Signals generated for the process shall be delivered to exactly one
    of those threads within the process".  A member with four threads runs
    its handler once for killpg() and once for kill(-pgrp); all threads
    see the same getpgrp() and getsid().
    """
    pgrptl("thread_signal")


def test_pgrp_thread_setpgid() -> None:
    """setpgid(0, 0) in a second thread moves the process.

    "the process group ID of the process with a process ID that matches
    pid shall be set to pgid ... if pid is 0, the process ID of the calling
    process shall be used."
    """
    pgrptl("thread_setpgid")


def test_pgrp_thread_spawn() -> None:
    """A child of a second thread is a child of the process.

    posix_spawn(): with spawn-pgroup zero "the child shall be in a new
    process group with a process group ID equal to its process ID"; the
    initial thread sees getppid() of the child, and waitpid(-pgrp) reports
    it.
    """
    pgrptl("thread_spawn")


def test_pgrp_thread_fork() -> None:
    """The process moves a child that a second thread made with fork().

    setpgid(): "[ESRCH] The value of the pid argument does not match the
    process ID of the calling process or of a child process of the calling
    process."  The child of a thread is a child of the calling process.
    """
    pgrptl("thread_fork")


def test_pgrp_exec_group() -> None:
    """An exec keeps the process group of a group leader.

    "The new process image shall also inherit at least the following
    attributes from the calling process image: ... Process ID, Parent
    process ID, Process group ID, Session membership".  setsid() of the
    leader fails with EPERM after the exec, and waitpid(-pgrp) reports it.
    """
    pgrptl("exec_pgrp")


def test_pgrp_exec_session() -> None:
    """An exec keeps the session of a session leader.

    "The new process image shall also inherit ... Process ID, Parent
    process ID, Process group ID, Session membership".
    """
    pgrptl("exec_session")


@pytest.mark.xfail(strict=True, reason=SPAWN_LEAK_BUG)
def test_pgrp_spawn_fail_nochild() -> None:
    """A posix_spawn() that fails on the group makes no child.

    "Otherwise, no child process shall be created": after EPERM for a
    group that does not exist, no process holds the pipe of the child,
    nothing was written to it and waitpid() gives ECHILD.
    """
    pgrptl("spawn_nochild")


def test_pgrp_orphan_ttin() -> None:
    """SIGTTIN and SIGTTOU do not stop an orphaned process group.

    "A process that is a member of an orphaned process group shall not be
    allowed to stop in response to the SIGTSTP, SIGTTIN, or SIGTTOU
    signals."  A process of a group that is not orphaned stops.
    """
    pgrptl("orphan_ttin")


def test_pgrp_orphan_parent_exit() -> None:
    """The exit of the parent orphans the group of its child.

    "Orphaned Process Group: A process group in which the parent of every
    member is either itself a member of the group or is not a member of
    the group's session."  After the parent exits, SIGTSTP does not stop
    the child.
    """
    pgrptl("orphan_exit")


def test_pgrp_tty_intr_background() -> None:
    """The INTR character signals the foreground group only.

    "Generates a SIGINT signal which is sent to all processes in the
    foreground process group for which the terminal is the controlling
    terminal."
    """
    pgrptl("term_intr")


def test_pgrp_tty_susp() -> None:
    """The SUSP character stops the whole foreground group.

    "receipt of the SUSP character shall cause a SIGTSTP signal to be sent
    to all processes in the foreground process group".  waitpid() reports
    both stops, and after SIGCONT both continues; a background process
    does not stop.
    """
    pgrptl("term_susp")


def test_pgrp_tty_winsize() -> None:
    """tcsetwinsize() sends SIGWINCH to the foreground group.

    "If the terminal size was changed successfully, a SIGWINCH shall be
    delivered to the foreground process group associated with the
    terminal.  No signal shall be delivered if the terminal size was
    changed to the same value it had before the tcsetwinsize() call."
    """
    pgrptl("term_winch")


@pytest.mark.xfail(strict=True, reason=TIOCGSID_BUG)
def test_pgrp_tcgetsid() -> None:
    """tcgetsid() gives the session, not the foreground process group.

    "The tcgetsid() function shall obtain the process group ID of the
    session for which the terminal specified by fildes is the controlling
    terminal."  Before and after tcsetpgrp() to another group.
    """
    pgrptl("term_getsid")


@pytest.mark.xfail(strict=True, reason=TIOCSPGRP_BUG)
def test_pgrp_tcsetpgrp_no_group() -> None:
    """tcsetpgrp() to a process group that does not exist gives EPERM.

    "[EPERM] The value of pgid_id is a value supported by the
    implementation, but does not match the process group ID of a process
    in the same session as the calling process."
    """
    pgrptl("term_eperm_nogroup")


@pytest.mark.xfail(strict=True, reason=TIOCSPGRP_BUG)
def test_pgrp_tcsetpgrp_session() -> None:
    """tcsetpgrp() to a group of another session gives EPERM.

    "[EPERM] The value of pgid_id is a value supported by the
    implementation, but does not match the process group ID of a process
    in the same session as the calling process."
    """
    pgrptl("term_eperm_session")
