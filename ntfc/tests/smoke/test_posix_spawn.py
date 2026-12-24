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
"""posix_spawn() file actions and attributes, via ``posixtl``.

Each test runs one ``posixtl <case>`` (``apps/posixtl/posixtl_spawn.c``).
The child is ``posixtl child <check>``, started with ``posix_spawnp()``;
it checks what it got and exits 0.  Files are on a tmpfs that the case
mounts at ``/posixtl``.  Sources:
https://pubs.opengroup.org/onlinepubs/9799919799/functions/posix_spawn.html,
posix_spawn_file_actions_addclose.html (addopen),
posix_spawn_file_actions_adddup2.html, posix_spawnattr_setsigmask.html,
posix_spawnattr_setsigdefault.html, posix_spawnattr_setschedpolicy.html.
"""

import pytest
from _posixtl_common import posixtl_pass

pytestmark = pytest.mark.cmd_check("posixtl_main")

SPAWN_SIGIGN_BUG = (
    "sched/task/task_start.c:83: nxtask_start() calls "
    "nxsig_default_initialize() (sched/signal/sig_default.c:615), which "
    "sets every signal of a new task to its default action; only fork() "
    "copies the ignored signals (nxsig_dupactions(), task_fork.c:479)"
)
SETSIGDEF_BUG = (
    "include/spawn.h:260: posix_spawnattr_setsigdefault() is a macro that "
    "returns ENOSYS and posix_spawn() (sched/task/task_spawnparms.c:145 "
    "spawn_execattrs()) does not handle POSIX_SPAWN_SETSIGDEF"
)
SETSCHEDULER_BUG = (
    "include/spawn.h:63: POSIX_SPAWN_SETSCHEDULER is not defined with "
    "RR_INTERVAL=0 and no SCHED_SPORADIC"
)


def test_spawn_addopen() -> None:
    """The child has the file of an open action at the given fd.

    "shall cause the file named by path to be opened (as if open(path,
    oflag, mode) had been called, and the returned file descriptor, if
    not fildes, had been changed to fildes)".  fd 7 is O_WRONLY |
    O_APPEND in the child and its write lands in the file.
    """
    posixtl_pass("spawn_open")


def test_spawn_adddup2_stdout() -> None:
    """A dup2 action makes a file the stdout of the child.

    "shall cause the file descriptor fildes to be duplicated as
    newfildes (as if dup2(fildes, newfildes) had been called)".  What the
    child prints is the content of the file.
    """
    posixtl_pass("spawn_dup2")


def test_spawn_addclose() -> None:
    """A close action closes an inherited fd in the child.

    Without file actions "file descriptors open in the calling process
    shall remain open in the child process"; the close action
    "shall cause the file descriptor fildes to be closed (as if
    close(fildes) had been called)": EBADF in the child.
    """
    posixtl_pass("spawn_close")


def test_spawn_setsigmask() -> None:
    """POSIX_SPAWN_SETSIGMASK gives the child the attribute mask.

    "the child process shall initially have the signal mask specified in
    the spawn-sigmask attribute".  Parent blocks SIGUSR2, attribute
    holds SIGUSR1 and SIGRTMIN: exactly those two are blocked.
    """
    posixtl_pass("spawn_sigmask")


def test_spawn_caught_signal_default() -> None:
    """A signal the parent catches has the default action in the child.

    "Signals set to be caught by the calling process shall be set to the
    default action in the child process."  Parent catches SIGUSR1, no
    spawn attributes: SIG_DFL in the child.
    """
    posixtl_pass("spawn_sigcaught")


@pytest.mark.xfail(strict=True, reason=SPAWN_SIGIGN_BUG)
def test_spawn_ignored_signal_inherited() -> None:
    """A signal the parent ignores is ignored in the child.

    "Except for SIGCHLD, signals set to be ignored by the calling process
    image shall be set to be ignored by the child process, unless
    otherwise specified by the POSIX_SPAWN_SETSIGDEF flag".  Parent
    ignores SIGUSR2, no spawn attributes: SIG_IGN in the child.
    """
    posixtl_pass("spawn_sigign")


@pytest.mark.xfail(strict=True, reason=SETSIGDEF_BUG)
def test_spawn_setsigdef() -> None:
    """POSIX_SPAWN_SETSIGDEF resets an ignored signal to SIG_DFL.

    "the signals specified in the spawn-sigdefault attribute of the same
    object shall be set to their default actions in the child process";
    other "signals set to be ignored by the calling process image shall
    be set to be ignored by the child process".  Parent ignores SIGUSR1
    and SIGUSR2, spawn-sigdefault holds SIGUSR1: SIG_DFL and SIG_IGN.
    """
    posixtl_pass("spawn_sigdef")


def test_spawn_sched(request: pytest.FixtureRequest) -> None:
    """POSIX_SPAWN_SETSCHEDPARAM / SETSCHEDULER set priority and policy.

    SETSCHEDPARAM alone: "the scheduling policy of the calling process
    with the scheduling parameters specified in the spawn-schedparam
    attribute" (priority - 10).  SETSCHEDULER: "the scheduling policy
    specified in the spawn-schedpolicy attribute ... and the scheduling
    parameters specified in the spawn-schedparam attribute" (the other
    of SCHED_FIFO/SCHED_RR, priority - 20).

    :param request: pytest request
    """
    conf = pytest.products[0].core(0).conf
    if not int(conf.kv_check("CONFIG_RR_INTERVAL") or 0):
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=SETSCHEDULER_BUG)
        )
    posixtl_pass("spawn_sched")


def test_spawn_addopen_fails() -> None:
    """A failing open action fails the spawn.

    "if posix_spawn() or posix_spawnp() fails for any of the reasons
    that would cause ... open() to fail, ... an error value shall be
    returned as described by ... open() ...; or, if the error occurs
    after the calling process successfully returns, the child process
    shall exit with exit status 127".  Missing directory: ENOENT or 127.
    """
    posixtl_pass("spawn_open_fail")
