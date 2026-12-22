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

"""Asynchronous name lookup, ``getaddrinfo_a()``, against the host.

Node 0 runs ``gaitl`` (``apps/gaitl``) and resolves names through
:class:`_host_services.DnsServer`.  The server holds back the answer of
the "slow" names, so a lookup stays in progress for a known time.

``getaddrinfo_a()`` is a GNU interface; the expectations are the Linux
manual page getaddrinfo_a(3), and where it says nothing the behaviour of
glibc:

- "The getaddrinfo_a() function performs the same task as
  getaddrinfo(3), but allows multiple name look-ups to be performed
  asynchronously, with optional notification on completion of look-up
  operations."
- "GAI_NOWAIT Perform the look-ups asynchronously.  The call returns
  immediately, and the requests are resolved in the background."
- "No explicit indication of which request was completed is given; you
  must determine which request(s) have completed by iterating with
  gai_error() over the list of requests."
"""

from typing import Any, Dict, Optional

import pytest
from _host_services import DnsServer
from _net_common import HOST_IP

pytestmark = [
    pytest.mark.dep_config("CONFIG_NETDB_GETADDRINFO_A"),
    pytest.mark.cmd_check("gaitl_main"),
]

NODE = 0
VERDICT_RE = r"gaitl: (PASS|FAIL) [^\r\n]*[\r\n]"
FAST1 = "fast1.gai.testlab"
FAST2 = "fast2.gai.testlab"
SLOW1 = "slow1.gai.testlab"
SLOW2 = "slow2.gai.testlab"
MISSING = "missing.gai.testlab"
RECORDS = {
    FAST1: "10.42.0.81",
    FAST2: "10.42.0.82",
    SLOW1: "10.42.0.83",
    SLOW2: "10.42.0.84",
}


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[NODE].core(0)


def _gaitl(args: str, delays: Optional[Dict[str, float]] = None) -> None:
    """Run one gaitl case with the DNS server up and check its verdict.

    :param args: gaitl arguments
    :param delays: seconds the server holds back the answer of a name
    """
    with DnsServer(HOST_IP, RECORDS, delays=delays):
        ret = _core().sendCommandReadUntilPattern(
            f"gaitl {args}", pattern=VERDICT_RE, timeout=90
        )
    assert "gaitl: PASS" in ret.output, ret.output


def _pair(name: str) -> str:
    """Return a name and its address as gaitl arguments.

    :param name: host name in :data:`RECORDS`
    :return: ``name address``
    """
    return f"{name} {RECORDS[name]}"


def test_gai_wait() -> None:
    """GAI_WAIT returns when every request of the list is resolved.

    getaddrinfo_a(3): "GAI_WAIT Perform the look-ups synchronously.  The
    call blocks until the look-ups have completed."  "NULL elements in
    list are ignored."  "The elements of this structure correspond to
    the arguments of getaddrinfo(3)."  gai_error(): "0 if it was handled
    successfully, or an error code if the request could not be
    resolved."  The list has a name the server knows (with a service
    port and hints), a NULL element and an unknown name.  PASS: the call
    returns 0, the first request is 0 with the address, family, socket
    type and port asked for, the unknown name is EAI_NONAME.
    """
    _gaitl(f"wait {_pair(FAST1)} {MISSING}")


def test_gai_invalid_mode() -> None:
    """An unknown mode is refused with EAI_SYSTEM.

    getaddrinfo_a(3): "EAI_SYSTEM mode is invalid."
    """
    _gaitl(f"mode {FAST1}")


def test_gai_nowait_returns_at_once() -> None:
    """GAI_NOWAIT returns before the answer; gai_suspend() waits for it.

    getaddrinfo_a(3): "The call returns immediately, and the requests are
    resolved in the background."  "The gai_error() function returns the
    status of the request req: either EAI_INPROGRESS if the request was
    not completed yet, 0 if it was handled successfully".  gai_suspend():
    "If timeout is NULL, then the call blocks indefinitely (until one of
    the events above occurs)", "returns 0 if at least one of the listed
    requests has been completed."  The server answers after 3 s.  PASS:
    the call returns within 1 s with the request EAI_INPROGRESS,
    gai_suspend() returns 0 and the request is 0 with the address.
    """
    _gaitl(f"nowait {_pair(SLOW1)}", {SLOW1: 3})


def test_gai_suspend_timeout() -> None:
    """gai_suspend() gives up after its timeout with EAI_AGAIN.

    getaddrinfo_a(3): "The time interval specified in timeout elapses.
    This argument specifies a timeout in seconds plus nanoseconds",
    "EAI_AGAIN The given timeout expired before any of the requests could
    be completed."  The server answers after 3 s, the timeout is 300 ms.
    PASS: EAI_AGAIN after 300 ms, the request is still EAI_INPROGRESS
    and completes later.
    """
    _gaitl(f"timeout {_pair(SLOW1)}", {SLOW1: 3})


def test_gai_suspend_alldone() -> None:
    """gai_suspend() without a request in progress is EAI_ALLDONE.

    getaddrinfo_a(3): "EAI_ALLDONE There were no actual requests given to
    the function."  It is checked with a list of NULL elements and, as
    glibc does, with a list of completed requests only.
    """
    _gaitl(f"alldone {_pair(FAST1)}")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo_a.c:gai_suspend() waits with "
        "pthread_cond_timedwait(), which never returns EINTR"
    ),
)
def test_gai_suspend_interrupted() -> None:
    """A caught signal interrupts gai_suspend() with EAI_INTR.

    getaddrinfo_a(3): "The call blocks until one of the following
    occurs: ... The call is interrupted by a signal that is caught",
    "EAI_INTR A signal has interrupted the function."  A thread sends
    SIGUSR1 to the waiting thread after 500 ms, the server answers after
    4 s.  PASS: gai_suspend() returns EAI_INTR.
    """
    _gaitl(f"intr {_pair(SLOW1)}", {SLOW1: 4})


def test_gai_signal_notification() -> None:
    """SIGEV_SIGNAL sends one signal when the look-ups are done.

    getaddrinfo_a(3): "SIGEV_SIGNAL When a look-up completes, generate
    the signal sigev_signo for the process."  As glibc does, one signal
    for the whole list, after its last request.  PASS: one signal with
    sigev_value, both requests 0 with their addresses.
    """
    _gaitl(f"signal {_pair(SLOW1)} {_pair(FAST1)}", {SLOW1: 2})


@pytest.mark.xfail(
    strict=True,
    reason=(
        "include/signal.h has no SI_ASYNCNL; "
        "lib_getaddrinfo_a.c:gai_notify() uses sigqueue(), si_code "
        "SI_QUEUE"
    ),
)
def test_gai_signal_si_code() -> None:
    """The notification signal has si_code SI_ASYNCNL.

    getaddrinfo_a(3): "The si_code field of the siginfo_t structure will
    be set to SI_ASYNCNL."
    """
    _gaitl(f"sicode {FAST1}")


def test_gai_thread_notification() -> None:
    """SIGEV_THREAD calls the function when the look-ups are done.

    getaddrinfo_a(3): "SIGEV_THREAD When a look-up completes, invoke
    sigev_notify_function as if it were the start function of a new
    thread."  As glibc does, one call for the whole list.  PASS: one
    call, not on the submitting thread, with sigev_value, and no request
    in progress.
    """
    _gaitl(f"thread {_pair(SLOW1)} {_pair(FAST1)}", {SLOW1: 2})


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo_a.c:gai_worker() resolves the list one "
        "request after the other in one thread"
    ),
)
def test_gai_parallel() -> None:
    """A slow look-up does not hold back the next one.

    getaddrinfo_a(3): "The requested look-up operations are started in
    parallel."  The server answers the first name after 4 s and the
    second at once.  PASS: the second request completes within 2 s while
    the first is still EAI_INPROGRESS.
    """
    _gaitl(f"parallel {_pair(SLOW1)} {_pair(FAST1)}", {SLOW1: 4})


def test_gai_cancel_completed() -> None:
    """gai_cancel() of a completed request is EAI_ALLDONE.

    getaddrinfo_a(3): "EAI_ALLDONE The request has already completed."
    PASS: EAI_ALLDONE, the request stays 0 and keeps its address.
    """
    _gaitl(f"cancel-done {_pair(FAST1)}")


def test_gai_cancel_signal() -> None:
    """A canceled request is EAI_CANCELED and notifies the caller.

    getaddrinfo_a(3): "The gai_cancel() function cancels the request req.
    If the request has been canceled successfully, the error status of
    the request will be set to EAI_CANCELED and normal asynchronous
    notification will be performed.  The request cannot be canceled if
    it is currently being processed; in that case, it will be handled as
    if gai_cancel() has never been called."  The server answers after
    4 s.  PASS: EAI_CANCELED and that status (or EAI_NOTCANCELED and the
    request completes), the signal arrives, a second gai_cancel() is
    EAI_ALLDONE.
    """
    _gaitl(f"cancel {SLOW1} signal", {SLOW1: 4})


def test_gai_cancel_thread() -> None:
    """Canceling a request calls the SIGEV_THREAD function.

    getaddrinfo_a(3): "If the request has been canceled successfully, the
    error status of the request will be set to EAI_CANCELED and normal
    asynchronous notification will be performed."  As
    :func:`test_gai_cancel_signal`, with SIGEV_THREAD.
    """
    _gaitl(f"cancel {SLOW1} thread", {SLOW1: 4})


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo_a.c:gai_cancel() cancels the worker thread "
        "of the whole list, so every request of it becomes "
        "EAI_CANCELED"
    ),
)
def test_gai_cancel_one_of_list() -> None:
    """gai_cancel() of one request leaves the other requests alone.

    getaddrinfo_a(3): "The gai_cancel() function cancels the request
    req."  gai_error(): "the error code EAI_CANCELED if the request has
    been canceled explicitly before it could be finished."  Two requests
    are submitted and the second is canceled.  PASS: the second is
    EAI_CANCELED (or gai_cancel() refuses and it completes); the first
    completes with 0 and its address.
    """
    _gaitl(
        f"cancel-queued {_pair(SLOW1)} {_pair(SLOW2)}", {SLOW1: 3, SLOW2: 3}
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lib_getaddrinfo_a.c:gai_cancel() returns EAI_SYSTEM for a " "NULL req"
    ),
)
def test_gai_cancel_null() -> None:
    """gai_cancel(NULL) is accepted.

    getaddrinfo_a(3): "If req is NULL, an attempt is made to cancel all
    outstanding requests that the process has made."  "The gai_cancel()
    function can return one of these values: EAI_CANCELED ...
    EAI_NOTCANCELED ... EAI_ALLDONE".  PASS: one of the three.
    """
    _gaitl(f"cancel-null {SLOW1} {SLOW2}", {SLOW1: 3, SLOW2: 3})


@pytest.mark.xfail(
    strict=True,
    reason=("include/netdb.h has no EAI_NOTCANCELED"),
)
def test_gai_not_canceled_code() -> None:
    """The EAI_NOTCANCELED return code exists.

    getaddrinfo_a(3): "The gai_cancel() function can return one of these
    values: ... EAI_NOTCANCELED The request has not been canceled."  A
    portable program compares the return value with it.
    """
    _gaitl("notcanceled")


def test_gai_error_strings() -> None:
    """gai_strerror() has a text for each new error code.

    getaddrinfo_a(3): "The gai_strerror(3) function translates these
    error codes to a human readable string, suitable for error
    reporting."  PASS: EAI_INPROGRESS, EAI_CANCELED, EAI_ALLDONE and
    EAI_INTR have four different texts, none the one of an unknown code.
    """
    _gaitl("strerror")


def test_gai_cancel_no_leak() -> None:
    """Canceling a look-up in progress loses no memory or descriptor.

    Linux behaviour: a canceled request leaves nothing behind.  After two
    warm-up rounds the node cancels a look-up in progress and then
    resolves a name, six times.  PASS: every canceled request is done,
    every following look-up is 0, the lowest free descriptor is the same
    and the heap did not grow by half a worker stack.
    """
    _gaitl(f"leak {SLOW1} {FAST1}", {SLOW1: 1})
