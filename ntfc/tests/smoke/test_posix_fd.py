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

"""Descriptor waits and posix_close(), checked by ``posixtl`` on the node.

Each test runs one ``posixtl <case>``; the case and the POSIX text it
checks are in ``apps/posixtl/posixtl_main.c``.  Sources (POSIX.1-2024):
https://pubs.opengroup.org/onlinepubs/9799919799/functions/pselect.html and
.../posix_close.html and .../poll.html.
"""

import pytest
from _posixtl_common import posixtl_pass as posixtl

pytestmark = pytest.mark.cmd_check("posixtl_main")

POSIX_CLOSE_FLAG_BUG = (
    "libs/libc/unistd/lib_posix_close.c:58: posix_close() returns EINVAL "
    "for an invalid flag before close(), so the descriptor stays open"
)


def test_smp_wait_liveness() -> None:
    """pselect(), epoll_pwait(), sync() and procfs stay live on SMP.

    For 10 s one thread loops pselect() with a signal mask on a pipe,
    one epoll_pwait() on another pipe, one sync() and a read of
    /proc/self/group/fd, while writers pinned to other CPUs write to the
    pipes and SIGUSR1 is sent to the pselect() thread every 20 ms.  The
    waits "shall block until at least one of the requested operations
    becomes ready, until the timeout occurs, or until interrupted by a
    signal": the run ends and every thread makes progress; a pselect()
    that returns -1 has errno EINTR.
    """
    posixtl("smp_live", timeout=60)


def test_posix_close() -> None:
    """posix_close(fd, 0) closes fd; a bad descriptor gives EBADF.

    "Upon successful completion, 0 shall be returned"; "[EBADF] The
    fildes argument is not a open file descriptor."  After the call
    fcntl(F_GETFD) fails with EBADF.
    """
    posixtl("posix_close")


@pytest.mark.xfail(strict=True, reason=POSIX_CLOSE_FLAG_BUG)
def test_posix_close_invalid_flag() -> None:
    """posix_close() with an invalid flag still closes the descriptor.

    "If flag is invalid, posix_close() may fail with errno set to
    [EINVAL], but shall otherwise behave as if flag had been 0 and close
    fildes."  With flag 0x40: 0 or -1 EINVAL, then fcntl(F_GETFD) fails
    with EBADF.
    """
    posixtl("posix_close_flag")


def test_poll_nval() -> None:
    """poll() reports a descriptor that is not open and the entries after it.

    "POLLNVAL The specified fd value is not an open file descriptor."
    "In each pollfd structure, poll() or ppoll() shall clear the revents
    member, except that where the application requested a report on a
    condition by setting one of the bits of events listed above, poll() or
    ppoll() shall set the corresponding bit in revents if the requested
    condition is true."  "A positive value shall indicate the total number
    of pollfd structures that have selected events".  {closed fd, pipe with
    data}, both with POLLIN: 2, revents POLLNVAL and POLLIN.
    """
    posixtl("poll_nval")
