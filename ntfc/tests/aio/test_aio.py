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

"""POSIX asynchronous I/O, ``<aio.h>``.

Node 0 runs one case of ``aiotl`` (``apps/aiotl``) per test; the TCP cases
have their peer on the host.  A read of an empty pipe is the request that
stays in progress for as long as the case needs it.

The expectations are POSIX.1-2024 (The Open Group Base Specifications
Issue 8), XSH 2.4 (signals), XSH 2.8.2 (asynchronous I/O) and the pages of
the functions; each test quotes its text.
"""

import re
import socket
import struct
import threading
from random import Random
from types import TracebackType
from typing import Any, Callable, List, Optional, Type

import pytest
from _fs_common import kv, run
from _net_common import HOST_IP

pytestmark = [
    pytest.mark.dep_config("CONFIG_FS_AIO"),
    pytest.mark.cmd_check("aiotl_main"),
    pytest.mark.usefixtures("reboot_after_failure", "tmpfs"),
]

VERDICT_RE = r"aiotl: (PASS|FAIL) [^\r\n]*[\r\n]"
TCP_PORT = 5055


OFFSET_BUG = (
    "fs/vfs/fs_pread.c: file_pread() and fs_pwrite.c: file_pwrite() seek, "
    "transfer and seek back on the shared file offset without a lock, so "
    "requests in parallel workers use the offset of each other"
)
FSYNC_ORDER_BUG = (
    "fs/aio/aio_fsync.c: aio_fsync_worker() does not wait for the requests "
    "queued before it, which run in other workers"
)
ERROR_EINVAL_BUG = (
    "libs/libc/aio/aio_error.c: aio_error() returns -1 with errno EINVAL "
    "for a request that failed with EINVAL instead of returning EINVAL"
)
QUEUE_FULL_BUG = (
    "fs/aio/aio_initialize.c: aioc_alloc() waits for a free container, so "
    "aio_read() blocks instead of failing with EAGAIN"
)
SIGPOLL_BUG = (
    "fs/aio/aio_signal.c: aio_signal() queues SIGPOLL for every request, "
    "also with SIGEV_NONE"
)
THREAD_BUG = (
    "sched/signal/sig_notification.c: nxsig_notification() runs SIGEV_THREAD "
    "functions one after the other on a work queue, not in new threads"
)
REUSE_BUG = (
    "fs/aio/aio_signal.c: aio_signal() queues the aio_sigwork of the aiocb "
    "after it has published the result; a new request clears the queued "
    "work and the worker crashes"
)
NOP_BUG = (
    "fs/aio/lio_listio.c: lio_listio() takes the event from the "
    "lio_sigevent of the last list element, which is not set for LIO_NOP"
)
LIST_DELETE_BUG = (
    "fs/aio/lio_listio.c: lio_listio() deletes a request with the result "
    "-EBADF from the batch, which aio_signal() has already done: crash"
)
SUSPEND_THREADS_BUG = (
    "libs/libc/aio/aio_suspend.c: aio_suspend() waits for a SIGPOLL sent to "
    "the process, which another thread in aio_suspend() can take"
)
SUSPEND_RACE_BUG = (
    "libs/libc/aio/aio_suspend.c: aio_suspend() does not block SIGPOLL "
    "between the check of the results and sigtimedwait(), so it misses a "
    "request that completes there"
)
LIO_EIO_BUG = (
    "fs/aio/lio_listio.c: lio_listio() fails with the error of the request "
    "instead of EIO"
)
CANCEL_TASK_BUG = (
    "fs/aio/aio_cancel.c: aio_cancel() compares only the descriptor number, "
    "not the task that has queued the request"
)


class KnownBugError(Exception):
    """The check failed with the signature of a known upstream bug."""


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for core 0
    """
    return pytest.products[0].core(0)


@pytest.fixture
def tmpfs() -> None:
    """Mount a tmpfs for the files of the test, if there is none."""
    if "/tl type tmpfs" not in run("mount"):
        run("mount -t tmpfs /tl")


def _known_bug(reason: str) -> pytest.MarkDecorator:
    """Mark a test that fails with ``KnownBugError``.

    :param reason: file, function and fault
    :return: strict xfail mark
    """
    return pytest.mark.xfail(strict=True, raises=KnownBugError, reason=reason)


def _known_smp_bug(request: pytest.FixtureRequest, reason: str) -> None:
    """Mark the running test if its node has several CPUs.

    :param request: pytest request of the test
    :param reason: file, function and fault
    """
    if kv("CONFIG_SMP"):
        request.applymarker(_known_bug(reason))


def _aiotl(args: str, known: str = "", crash: bool = False) -> None:
    """Run one aiotl case and check its verdict.

    :param args: case name and arguments
    :param known: ``KnownBugError`` is raised if the FAIL reason matches
    :param crash: ``KnownBugError`` is raised if the node crashes
    """
    ret = _core().sendCommandReadUntilPattern(
        f"aiotl {args}", pattern=VERDICT_RE, timeout=90
    )
    product = pytest.products[0]
    if crash and (product.crash or product.notalive):
        assert product.reboot(), "reboot failed"
        raise KnownBugError(f"aiotl {args} crashes the node")
    found = re.search(VERDICT_RE, ret.output)
    assert found, ret.output
    verdict = found.group(0).strip()
    if known and re.fullmatch(f"aiotl: FAIL {known}", verdict):
        raise KnownBugError(verdict)
    assert verdict == f"aiotl: PASS {args.split()[0]}", verdict


class _Peer:
    """TCP server on the host that handles one connection of the node."""

    def __init__(self, handler: Callable[[socket.socket], None]) -> None:
        """Listen on ``TCP_PORT``.

        :param handler: called with the accepted connection
        """
        self.error: Optional[BaseException] = None
        self._handler = handler
        self._sock = socket.create_server((HOST_IP, TCP_PORT))
        self._sock.settimeout(60)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        """Accept one connection and run the handler."""
        try:
            conn, _ = self._sock.accept()
            with conn:
                conn.settimeout(30)
                self._handler(conn)
        except (OSError, AssertionError) as err:
            self.error = err

    def __enter__(self) -> "_Peer":
        """Return the server.

        :return: this server
        """
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Wait for the handler; raise its error if the test has none.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        self._thread.join(timeout=35)
        self._sock.close()
        if exc is not None:
            print(f"host peer: {self.error!r}")
        elif self.error is not None:
            raise self.error
        else:
            assert not self._thread.is_alive(), "the host peer hangs"


# Data


def test_aio_offsets(request: pytest.FixtureRequest) -> None:
    """Parallel requests of 4 threads stay at their offsets of one file.

    aio_read(): "The requested operation takes place at the absolute
    position in the file as given by aio_offset, as if lseek() were called
    immediately prior to the operation with an offset equal to aio_offset
    and a whence equal to SEEK_SET."  4 threads with 4 requests in flight
    each write, then read, 128 interleaved blocks of 1 KiB, 8 rounds.
    PASS: read() finds every block at its place, every aio_read() returns
    the block of its offset.
    """
    _known_smp_bug(request, OFFSET_BUG)
    _aiotl("offsets", known=r"round \d+ misplaced \w+ blocks: \d+")


def test_aio_append() -> None:
    """Parallel O_APPEND records are all in the file, each in one piece.

    write(): "If the O_APPEND flag of the file status flags is set, the
    file offset shall be set to the end of the file prior to each write
    and no intervening file modification operation shall occur between
    changing the file offset and the write operation."  4 threads with 4
    requests in flight write 128 records of 200 bytes, 8 rounds.  Their
    order is not checked: "under implementation-defined circumstances
    [...] the ordering restriction may be relaxed" (XSH 2.8.2).
    """
    _aiotl("append")


def test_aio_read_eof() -> None:
    """Reads across, at and after the end of a file.

    aio_return(): "The return status for an asynchronous I/O operation is
    the value that would be returned by the corresponding read(), write(),
    or fsync() function call."  PASS: 5, 0 and 0 bytes, error status 0.
    """
    _aiotl("eof")


def test_aio_pipe() -> None:
    """A read of an empty pipe is in progress until aio_write() feeds it.

    aio_read(): "The function call shall return when the read request has
    been initiated or queued to the file or device (even when the data
    cannot be delivered immediately)."  aio_write(): "if aio_fildes is
    associated with a device that is incapable of seeking, write
    operations append to the file".  Both requests have an aio_offset.
    """
    _aiotl("pipe")


def test_aio_pty() -> None:
    """Both directions of a raw pseudo terminal.

    Same text as ``test_aio_pipe``: a read of each side is in progress
    until an aio_write() on the other side.
    """
    _aiotl("pty")


def test_aio_write_epipe() -> None:
    """A write to a pipe without a reader ends with EPIPE.

    aio_error(): "The error status for an asynchronous I/O operation is
    the errno value that would be set by the corresponding read(),
    write(), fdatasync(), or fsync() operation."  PASS: aio_error()
    returns EPIPE, aio_return() -1.
    """
    _aiotl("epipe")


def test_aio_tcp_copy() -> None:
    """128 KiB from the host to a file and back, all with AIO.

    The read of the silent connection is in progress while an aio_write()
    on the same socket asks the host for the data.  The node reads the
    socket to its end, writes a file with up to 4 requests in flight and
    sends the file back.  PASS: the host gets the bytes it has sent.
    """
    data = Random(1).randbytes(128 * 1024)
    back: List[bytes] = []

    def serve(conn: socket.socket) -> None:
        assert conn.recv(2, socket.MSG_WAITALL) == b"GO"
        conn.sendall(data)
        conn.shutdown(socket.SHUT_WR)
        while chunk := conn.recv(65536):
            back.append(chunk)

    with _Peer(serve):
        _aiotl(f"tcp_copy {HOST_IP} {TCP_PORT}")
    assert b"".join(back) == data


def test_aio_tcp_reset() -> None:
    """A reset connection ends the read in progress with ECONNRESET.

    aio_error() returns the errno of the corresponding read(); read():
    "[ECONNRESET] A read was attempted on a socket and the connection was
    forcibly closed by its peer."
    """

    def serve(conn: socket.socket) -> None:
        assert conn.recv(2, socket.MSG_WAITALL) == b"GO"
        conn.setsockopt(
            socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
        )

    with _Peer(serve):
        _aiotl(f"tcp_reset {HOST_IP} {TCP_PORT}")


def test_aio_fsync_order(request: pytest.FixtureRequest) -> None:
    """aio_fsync() is done after all the writes queued before it.

    aio_fsync(): "If aio_fsync() succeeds, then it is only the I/O that
    was queued at the time of the call to aio_fsync() that is guaranteed
    to be forced to the relevant completion state."  7 writes of 16 KiB
    and aio_fsync(O_SYNC), 100 rounds.  PASS: no write is in progress when
    aio_fsync() is done.
    """
    _known_smp_bug(request, FSYNC_ORDER_BUG)
    _aiotl("fsync", known=r"write in progress after aio_fsync")


@_known_bug(ERROR_EINVAL_BUG)
def test_aio_fsync_pipe() -> None:
    """aio_fsync() of a pipe is EINVAL.

    aio_fsync(): "[EINVAL] The aio_fildes member of the aiocb structure
    refers to a file on which an fsync() operation is not possible."
    aio_error(): "If the asynchronous operation has completed
    unsuccessfully, then the error status, as described for read(),
    write(), fdatasync(), and fsync(), shall be returned."  PASS: the
    call fails with EINVAL, or aio_error() returns EINVAL.
    """
    _aiotl("fsync_pipe", known=r"aio_error -1")


@_known_bug(QUEUE_FULL_BUG)
def test_aio_queue_full() -> None:
    """aio_read() does not wait for other requests to complete.

    aio_read(): "The function call shall return when the read request has
    been initiated or queued to the file or device (even when the data
    cannot be delivered immediately)."  "[EAGAIN] The requested
    asynchronous I/O operation was not queued due to system resource
    limitations."  CONFIG_FS_NAIOC + 4 reads of an empty pipe.  PASS: each
    call returns 0 or fails with EAGAIN before the pipe has data.
    """
    _aiotl("full", known=r"aio_read waits for another request")


# Notification


def test_aio_signal() -> None:
    """SIGEV_SIGNAL queues one signal per request, with its value.

    XSH 2.4.1: "If the SA_SIGINFO flag is set for that signal number, then
    the signal shall be queued to the process and the value specified in
    sigev_value shall be the si_value component of the generated signal."
    XSH 2.4.3: "SI_ASYNCIO The signal was generated by the completion of
    an asynchronous I/O request."  PASS: 6 writes give 6 signals with
    si_code SI_ASYNCIO and each value once, no request in progress at its
    signal.
    """
    _aiotl("signal")


@_known_bug(SIGPOLL_BUG)
def test_aio_signal_none() -> None:
    """SIGEV_NONE sends no signal of any kind.

    XSH 2.8.2: "If aio_sigevent.sigev_notify is SIGEV_NONE, then no signal
    shall be posted upon I/O completion".  6 writes with a handler for
    every signal but SIGKILL, SIGSTOP and SIGCHLD.  PASS: no handler runs.
    """
    _aiotl("none", known=r"signals with SIGEV_NONE: \d+")


def test_aio_thread() -> None:
    """SIGEV_THREAD calls the function once per request, with its value.

    XSH 2.4.2: "the function sigev_notify_function is called with
    parameter sigev_value."
    """
    _aiotl("thread")


@_known_bug(THREAD_BUG)
def test_aio_thread_own() -> None:
    """The notification functions of several requests run in parallel.

    XSH 2.4.2: "The function shall be executed in a newly created thread
    as if it were the start_routine for a call to pthread_create()".
    CONFIG_SCHED_LPNTHREADS + 1 functions return when all of them run.
    """
    _aiotl("thread_own", known=r"a function waits for another one to return")


def test_aio_thread_reuse(request: pytest.FixtureRequest) -> None:
    """No notification is lost when the aiocb is used again at once.

    XSH 2.8.2: "The aiocb structure and the data buffers associated with
    the asynchronous I/O operation are being used by the system for
    asynchronous I/O while, and only while, the error status of the
    asynchronous operation is equal to [EINPROGRESS]."  2000 writes with
    SIGEV_THREAD on one control block, each submitted as soon as the last
    one is done.  PASS: 2000 calls.
    """
    _known_smp_bug(request, REUSE_BUG)
    _aiotl("thread_reuse", crash=True)


def test_lio_signal() -> None:
    """lio_listio(LIO_NOWAIT) sends one signal when all requests are done.

    lio_listio(): "If sig is not NULL, asynchronous notification occurs as
    specified in 2.4.1 Signal Generation and Delivery when all the
    requests in list have completed."  Lists of 6 writes, submitted at the
    priority of the shell and at a lower one than the workers.  PASS: one
    signal per list, SI_ASYNCIO, its value, no request in progress.
    """
    _aiotl("lio_signal")


@_known_bug(NOP_BUG)
def test_lio_signal_nop_last() -> None:
    """The list signal with LIO_NOP as the last element of the list.

    lio_listio(): "The LIO_NOP operation causes the list entry to be
    ignored."  PASS: as ``test_lio_signal``.
    """
    _aiotl("lio_nop", known=r"no list signal")


@_known_bug(LIST_DELETE_BUG)
def test_lio_signal_failed_request() -> None:
    """The list signal with a request that fails.

    lio_listio(): "Failure of an individual request does not prevent
    completion of any other individual request."  One of 6 requests reads
    a file open for writing only.  PASS: that one has EBADF, the others
    are done, one list signal.
    """
    _aiotl("lio_badfd", crash=True)


def test_lio_thread() -> None:
    """SIGEV_THREAD for a list: one call, after its last request.

    Same text as ``test_lio_signal``.  One request of the list waits for a
    pipe.  PASS: no call before the pipe has data, one after it.
    """
    _aiotl("lio_thread")


# Waiting


def test_aio_suspend_completed() -> None:
    """aio_suspend() returns at once if one of its requests is done.

    aio_suspend(): "If any of the aiocb structures in the list correspond
    to completed asynchronous I/O operations [...] at the time of the
    call, the function shall return without suspending the calling
    thread."  The other request of the list stays in progress.
    """
    _aiotl("suspend_done")


def test_aio_suspend_other_request() -> None:
    """A request that is not in the list does not end aio_suspend().

    aio_suspend(): "[EAGAIN] No asynchronous I/O indicated in the list
    referenced by list completed in the time interval indicated by
    timeout."  4 other writes complete during the 500 ms.  PASS: EAGAIN
    after 500 ms, not before.
    """
    _aiotl("suspend_other")


def test_aio_suspend_signal() -> None:
    """A signal interrupts aio_suspend(), the request goes on.

    aio_suspend(): "[EINTR] A signal interrupted the aio_suspend()
    function."  PASS: EINTR, the request is in progress and completes when
    the pipe has data.
    """
    _aiotl("suspend_intr")


@_known_bug(SUSPEND_THREADS_BUG)
def test_aio_suspend_two_threads() -> None:
    """Each of two threads in aio_suspend() wakes up for its request.

    aio_suspend(): "The aio_suspend() function shall suspend the calling
    thread until at least one of the asynchronous I/O operations
    referenced by the list argument has completed".  4 rounds, the
    requests complete in both orders.  PASS: the thread returns 0 within
    2 s of the completion of its request.
    """
    _aiotl(
        "suspend_threads",
        known=r"thread \d: request done, aio_suspend -1 errno 11",
    )


@_known_bug(SUSPEND_RACE_BUG)
def test_aio_suspend_loop() -> None:
    """aio_suspend() never misses a request that completes during the call.

    aio_suspend(): "If the aio_suspend() function returns after one or
    more asynchronous I/O operations have completed, the function shall
    return zero."  "This array may contain null pointers, which are
    ignored."  1500 reads of a pipe complete before, during and after the
    start of the call; the list has the read and null pointers.  PASS: 0
    every time, not EAGAIN after the timeout of 3 s.
    """
    _aiotl(
        "suspend_loop",
        known=r"loop \d+: request status 0, aio_suspend errno 11",
    )


@_known_bug(LIO_EIO_BUG)
def test_lio_wait_failed_request() -> None:
    """LIO_WAIT with a request that fails is EIO.

    lio_listio(): "[EIO] One or more of the individual I/O operations
    failed.  The application may check the error status for each aiocb
    structure to determine the individual request(s) that failed."  One of
    3 requests reads a file open for writing only.  PASS: EIO, that
    request has EBADF, the others 0.
    """
    _aiotl("lio_eio", known=r"lio_listio -1 errno 9")


def test_lio_wait_signal() -> None:
    """A signal interrupts LIO_WAIT, the requests go on.

    lio_listio(): "[EINTR] A signal was delivered while waiting for all
    I/O requests to complete during an LIO_WAIT operation. [...]
    Outstanding I/O requests are not canceled".
    """
    _aiotl("lio_intr")


def test_lio_too_many() -> None:
    """A list of more than AIO_LISTIO_MAX elements starts nothing.

    lio_listio(): "[EINVAL] The mode argument is not a proper value, or
    the value of nent was greater than {AIO_LISTIO_MAX}."  "If the
    lio_listio() function fails with an error code other than [EAGAIN],
    [EINTR], or [EIO], no operations from the list shall have been
    initiated."  PASS: EINVAL and an empty file; AIO_LISTIO_MAX elements
    are accepted.
    """
    _aiotl("lio_nent")


# Cancellation


def test_aio_cancel_blocked() -> None:
    """Cancel requests that wait for the data of a pipe.

    aio_cancel(): "Normal asynchronous notification shall occur for
    asynchronous I/O operations that are successfully canceled.  If there
    are requests that cannot be canceled, then the normal asynchronous
    completion process shall take place for those requests when they are
    completed."  "For requested operations that are successfully canceled,
    the associated error status shall be set to [ECANCELED] and the return
    status shall be -1."  One of 7 reads is canceled, then all of the
    descriptor.  PASS: the return values fit the states, the reads that
    were not canceled get the data written later, one signal per request,
    a read of another pipe is not touched, AIO_ALLDONE at the end.
    """
    _aiotl("cancel")


def test_aio_cancel_list() -> None:
    """The list signal of a list with canceled requests.

    lio_listio(): notification occurs "when all the requests in list have
    completed."  PASS: no signal while a request is in progress, one when
    the last one is done.
    """
    _aiotl("cancel_lio")


@_known_bug(CANCEL_TASK_BUG)
def test_aio_cancel_other_task() -> None:
    """aio_cancel() does not touch the requests of another process.

    aio_cancel(): "The aio_cancel() function shall attempt to cancel one
    or more asynchronous I/O requests currently outstanding against file
    descriptor fildes."  A second task opens another file as the same
    descriptor number and cancels everything on it.  PASS: AIO_ALLDONE,
    and no request of the first task is canceled.
    """
    _aiotl("cancel_task", known=r"requests canceled by another task: \d+")


# close() and exit


def test_aio_close_file() -> None:
    """close() with writes in progress.

    close(): "An I/O operation that is not canceled completes as if the
    close() operation had not yet occurred."  8 O_APPEND writes; the number
    of the descriptor is used for another file at once, 20 rounds.  PASS:
    every write is ECANCELED or complete with its data in the first file,
    the second file is empty.
    """
    _aiotl("close")


def test_aio_close_pipe() -> None:
    """close() of a pipe with a read in progress.

    close(): "The close() operation itself need not block awaiting such
    I/O completion."  PASS: the read is ECANCELED, or gets the data
    written after the close().
    """
    _aiotl("close_pipe")


def test_aio_exit() -> None:
    """A task ends with writes in progress.

    _Exit(): "Those asynchronous I/O operations that are not canceled
    shall complete as if the _Exit() or _exit() operation had not yet
    occurred".  20 tasks end right after 8 O_APPEND writes.  PASS: the file
    has complete blocks only, none twice, and 8 new requests can be
    queued.
    """
    _aiotl("exit")


def test_aio_exit_blocked() -> None:
    """A task ends with reads of an empty pipe in progress.

    _Exit(): "The _Exit() or _exit() operation may block awaiting such I/O
    completion."  The pipe gets data after the end of main().  PASS: the
    task is gone within 10 s and 8 new requests can be queued.
    """
    _aiotl("exit_blocked")
