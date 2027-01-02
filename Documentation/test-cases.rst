.. SPDX-License-Identifier: Apache-2.0

Test cases
==========

This page lists every NTFC test module and test function that exists
under ``ntfc/tests/`` today, what each one does and its exact PASS
criteria. Shared helpers live in ``ntfc/tests/_*.py``;
``ntfc/tests/conftest.py`` only adjusts ``sys.path`` so test modules
can import them.

``smoke`` module
-----------------

Source: ``ntfc/tests/smoke/test_smoke.py``.

Topology: a single node (``pytest.product``, core 0); no second node
and no host network setup are involved. ``test_nettl_loopback_tcp``
and ``test_nettl_loopback_udp`` run the ``nettl`` client and server on
that same node, talking over ``127.0.0.1``.

Targets, build and manifest sessions:

.. list-table::
   :header-rows: 1

   * - Target
     - NTFC config
     - Manifest session
     - Manifest
   * - sim
     - ``ntfc/configs/sim/smoke/config.yaml``
     - ``sim-smoke``
     - ``ntfc/manifest-ci-sim.yaml``
   * - qemu-armv8a
     - ``ntfc/configs/qemu-armv8a/smoke/config.yaml``
     - ``qemu-armv8a-smoke``
     - ``ntfc/manifest-ci-qemu-armv8a.yaml``
   * - qemu-armv8a (SMP)
     - ``ntfc/configs/qemu-armv8a/smoke-smp/config.yaml``
     - ``qemu-armv8a-smoke-smp``
     - ``ntfc/manifest-ci-qemu-armv8a.yaml``
   * - rv-virt
     - ``ntfc/configs/rv-virt/smoke/config.yaml``
     - ``rv-virt-smoke``
     - ``ntfc/manifest-ci-rv-virt.yaml``
   * - rv-virt (SMP)
     - ``ntfc/configs/rv-virt/smoke-smp/config.yaml``
     - ``rv-virt-smoke-smp``
     - ``ntfc/manifest-ci-rv-virt.yaml``
   * - rv-virt64
     - ``ntfc/configs/rv-virt64/smoke/config.yaml``
     - ``rv-virt64-smoke``
     - ``ntfc/manifest-ci-rv-virt64.yaml``
   * - qemu-intel64
     - ``ntfc/configs/qemu-intel64/smoke/config.yaml``
     - ``qemu-intel64-smoke``
     - ``ntfc/manifest-ci-qemu-intel64.yaml``
   * - qemu-intel64 (SMP)
     - ``ntfc/configs/qemu-intel64/smoke-smp/config.yaml``
     - ``qemu-intel64-smoke-smp``
     - ``ntfc/manifest-ci-qemu-intel64.yaml``
   * - nuc (SMP, :doc:`hardware`)
     - ``ntfc/configs/hw/nuc/hw-nuc-smoke/config.yaml.in``
     - ``nuc-hw-smoke``
     - ``ntfc/manifest-hw-nuc.yaml``

All sessions run ``testpath: ntfc/tests/smoke``. The ``smoke-smp``
sessions use the ``smoke`` defconfig with ``CONFIG_SMP=y`` (4 CPUs;
qemu-intel64 also needs ``CONFIG_ARCH_INTERRUPTSTACK``) and QEMU
``-smp 4``.

Test functions
~~~~~~~~~~~~~~

``test_uname``
  Sends ``uname -a`` to the node's NSH prompt
  (``pytest.product.sendCommand``, 10 s timeout) and asserts that the
  command returns ``0`` after the shell's output matched the pattern
  ``NuttX``. PASS: the ``sendCommand`` call returns ``0`` (i.e. NSH
  responded and the string ``NuttX`` appeared in its output within the
  timeout).

``test_nettl_loopback_tcp``
  Marked ``@pytest.mark.cmd_check("nettl_main")`` (skipped if the
  built ELF has no ``nettl_main`` symbol). Starts
  ``nettl -s -p 5100 -t 30 &`` as a background NSH command on node 0
  via ``nettl_server()``, waits for its ``listening`` output, then
  runs ``nettl -c 127.0.0.1 -p 5100 -n 8192`` via ``nettl_client()``
  and captures its verdict line (120 s timeout). PASS: the captured
  verdict line is exactly ``nettl: PASS tx=8192 rx=8192 err=0``.

``test_nettl_loopback_udp``
  Marked ``@pytest.mark.cmd_check("nettl_main")``. Same pattern as
  ``test_nettl_loopback_tcp`` but with ``-u``: starts
  ``nettl -s -u -p 5101 -t 30 &``, then runs
  ``nettl -c 127.0.0.1 -u -p 5101 -n 50``. PASS: the captured verdict
  line is exactly ``nettl: PASS tx=50 rx=50 lost=0 err=0``.

``test_nsh_max_args``
  ``hello`` with as many argv entries as NSH accepts
  (``CONFIG_NSH_MAXARGUMENTS``, raised to 11 by ``nshlib/nsh.h`` with
  networking and ``ifconfig``). PASS: ``Hello, World`` printed, no
  ``too many arguments`` error.

``test_nsh_too_many_args``
  ``hello`` with one argv entry more. PASS: NSH prints
  ``nsh: hello: too many arguments`` and ``hello`` does not run.
  Skipped if the command line does not fit in ``CONFIG_LINE_MAX``.

``test_exit_ends_all_threads``
  Runs ``exittl`` (``apps/exittl``): a child task whose second thread
  catches ``SIGTERM`` and waits in ``pause()`` calls ``exit()`` from
  its main thread. PASS: ``exittl: PASS`` (the child is gone within
  5 s and the ``SIGTERM`` handler did not run).

``test_wait_child_status_not_kept``
  Runs ``exittl wait``: with ``SA_NOCLDWAIT``, and with ``SIGCHLD`` set
  to ``SIG_IGN``, ``waitpid(-1)`` blocks until both children (200 and
  600 ms) ended and fails with ``ECHILD``; after each, with ``SIG_DFL``,
  ``waitpid()`` returns a child's exit status 7. PASS: ``exittl: PASS
  wait ignore=run``; ``ignore=notbuilt`` where the ``SIG_IGN`` case is
  not built (no ``CONFIG_SIG_DEFAULT``).

``unix`` socket tests
---------------------

Source: ``ntfc/tests/smoke/test_unix_sockets.py``. AF_UNIX sockets on
one node, in the smoke and smoke-smp sessions (``CONFIG_NET_LOCAL``,
``CONFIG_NET_LOCAL_SCM``). Each case runs ``unixtl <case>``
(``apps/unixtl``); expectations come from POSIX.1-2024, quoted in the
app. PASS: ``unixtl: PASS <case>``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - Cases
   * - ``test_unix_dgram_trunc``
     - ``recvmsg()`` of a long datagram sets ``MSG_TRUNC``.
   * - ``test_unix_eof``
     - Stream ``socketpair()``: data, then ``recv()`` returns 0.
   * - ``test_unix_epipe``
     - ``epipe_pair``, ``epipe_path``: ``EPIPE``; ``SIGPIPE`` unless
       ``MSG_NOSIGNAL``.
   * - ``test_unix_connect_errors``
     - ``ECONNREFUSED`` (bound, not listening), ``ENOENT`` (stream, no
       file), ``EPROTOTYPE`` (other socket type).
   * - ``test_unix_bind_errors``
     - ``EADDRINUSE`` for a pathname of another socket type or an
       existing file.
   * - ``test_unix_poll``
     - ``POLLIN``/``POLLOUT`` of a stream pair.
   * - ``test_unix_iov``
     - ``iov_dgram_recv``: datagram received into 8 iovecs;
       ``iov_stream``: stream sent from 8 iovecs.
   * - ``test_unix_scm_ctrunc``
     - ``MSG_CTRUNC`` for a short ``SCM_RIGHTS`` control buffer.

``posix timers`` module
-----------------------

Source: ``ntfc/tests/smoke/test_posix_timers.py``. Same node and
sessions as the ``smoke`` module. Each test runs ``posixtl <case>``
(``apps/posixtl``); PASS: ``posixtl: PASS <case>``. The criteria come
from the POSIX text quoted in ``apps/posixtl/posixtl_main.c``. Timer
signals use ``SIGRTMIN`` with an ``SA_SIGINFO`` handler.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test (case)
     - PASS criterion
   * - ``test_timer_overrun_latched`` (``overrun_latched``)
     - 50 ms periodic timer, signal blocked for 10 periods and accepted:
       ``timer_getoverrun()`` unchanged 175 ms later, while the next
       signal is pending.
   * - ``test_timer_reload_on_disarm`` (``reload``)
     - Disarming with it_interval 0 sets the reload value to 0.
   * - ``test_timer_thread_exit`` (``thread_exit``)
     - Timer created and armed by a thread that exits: its signal comes
       to the process.
   * - ``test_signal_sender_pid`` (``sender_pid``)
     - ``sigqueue()`` and ``kill()`` from a second thread:
       ``si_pid == getpid()``.
   * - ``test_itimer_einval`` (``itimer_einval``)
     - ``setitimer()`` with tv_usec 1000000 or -1: -1 ``EINVAL``.
   * - ``test_sleep_signal`` (``sleep_signal``)
     - ``sleep(5)`` with a caught ``SIGALRM`` after 1 s returns the unslept
       seconds.

``clock step`` module
---------------------

Source: ``ntfc/tests/smoke/test_clock_step.py``. Same node and sessions
as the ``smoke`` module. A thread blocks in a timed wait with an
absolute timeout, the main thread sets ``CLOCK_REALTIME`` with
``clock_settime()`` and restores it at the end (``posixtl <case>``,
``apps/posixtl/posixtl_clock.c``). Parameters ``sem``, ``cond``, ``mq``,
``mutex``: ``sem_timedwait()``, ``pthread_cond_timedwait()`` (condition
variable with ``CLOCK_REALTIME``), ``mq_timedreceive()``,
``pthread_mutex_timedlock()``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test (case)
     - PASS criterion
   * - ``test_realtime_step_forward`` (``rt_fwd_<svc>``)
     - Timeout 10 s ahead, clock set 20 s forward: ``ETIMEDOUT`` within
       2 s.
   * - ``test_realtime_step_backward`` (``rt_back_<svc>``)
     - Timeout 2 s ahead, clock set 10 s back: still blocked after 3 s,
       then returns 0 when woken.
   * - ``test_monotonic_clockwait_step`` (``mono_sem``, ``mono_cond``)
     - ``sem_clockwait()`` / ``pthread_cond_clockwait()`` with
       ``CLOCK_MONOTONIC``, timeout 3 s ahead; ``CLOCK_REALTIME`` set
       20 s forward, then 40 s back: ``ETIMEDOUT`` at the timeout (not
       before, within 2 s after).

``posix spawn`` module
----------------------

Source: ``ntfc/tests/smoke/test_posix_spawn.py``. Same node and sessions
as the ``smoke`` module (``CONFIG_LIBC_EXECFUNCS``, ``CONFIG_FS_TMPFS``).
``posixtl <case>`` (``apps/posixtl/posixtl_spawn.c``) starts
``posixtl child <check>`` with ``posix_spawnp()``; the child exits 0 if
its check holds. Files are on a tmpfs mounted at ``/posixtl``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test (case)
     - PASS criterion
   * - ``test_spawn_addopen`` (``spawn_open``)
     - Open action on fd 7: ``O_WRONLY | O_APPEND`` in the child, its
       write lands in the file.
   * - ``test_spawn_adddup2_stdout`` (``spawn_dup2``)
     - dup2 action of a file to stdout: the file holds what the child
       printed.
   * - ``test_spawn_addclose`` (``spawn_close``)
     - An fd is open in a child without file actions and gives ``EBADF``
       in a child with a close action.
   * - ``test_spawn_setsigmask`` (``spawn_sigmask``)
     - ``POSIX_SPAWN_SETSIGMASK`` {``SIGUSR1``, ``SIGRTMIN``}, parent
       blocks ``SIGUSR2``: exactly the attribute signals are blocked.
   * - ``test_spawn_caught_signal_default`` (``spawn_sigcaught``)
     - Parent catches ``SIGUSR1``, no spawn attributes: ``SIG_DFL`` in
       the child.
   * - ``test_spawn_ignored_signal_inherited`` (``spawn_sigign``)
     - Parent ignores ``SIGUSR2``, no spawn attributes: ``SIG_IGN`` in
       the child.
   * - ``test_spawn_setsigdef`` (``spawn_sigdef``)
     - Parent ignores ``SIGUSR1`` and ``SIGUSR2``;
       ``POSIX_SPAWN_SETSIGDEF`` {``SIGUSR1``}: ``SIG_DFL`` and
       ``SIG_IGN`` in the child.
   * - ``test_spawn_sched`` (``spawn_sched``)
     - ``POSIX_SPAWN_SETSCHEDPARAM``: parent policy, priority - 10;
       ``POSIX_SPAWN_SETSCHEDULER``: the other of ``SCHED_FIFO`` /
       ``SCHED_RR``, priority - 20.
   * - ``test_spawn_addopen_fails`` (``spawn_open_fail``)
     - Open action of a path in a missing directory: ``posix_spawnp()``
       returns ``ENOENT`` or the child exits with status 127.

``posix fd`` module
-------------------

Source: ``ntfc/tests/smoke/test_posix_fd.py``. Same node, sessions and
``posixtl <case>`` verdict as the ``posix timers`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test (case)
     - PASS criterion
   * - ``test_smp_wait_liveness`` (``smp_live``)
     - 10 s of ``pselect()`` with a sigmask on one pipe, ``epoll_pwait()``
       on another, ``sync()`` plus reads of ``/proc/self/group/fd``,
       writers pinned to other CPUs and ``SIGUSR1`` to the ``pselect()``
       thread every 20 ms: the run ends within 60 s, every thread makes
       progress and each ``pselect()`` -1 is ``EINTR``.
   * - ``test_posix_close`` (``posix_close``)
     - ``posix_close(fd, 0)`` returns 0 and closes fd (``fcntl()``
       ``EBADF``); ``posix_close(-1, 0)``: -1 ``EBADF``.
   * - ``test_posix_close_invalid_flag`` (``posix_close_flag``)
     - ``posix_close(fd, 0x40)``: 0 or -1 ``EINVAL``, and fd is closed.
   * - ``test_poll_nval`` (``poll_nval``)
     - ``poll()`` on {closed fd, pipe with data}: 2, ``POLLNVAL`` and
       ``POLLIN``.

``sched rt`` module
-------------------

Source: ``ntfc/tests/smoke/test_sched_rt.py``. Same node and sessions as
the ``smoke`` module. Each test runs ``schedtl <case>``
(``apps/schedtl``); PASS: ``schedtl: PASS <case>``. The threads of a
case are SCHED_FIFO threads, on SMP all on CPU 0, that write one tag per
event to a log; the criterion is the order of the log that the POSIX
text quoted in ``apps/schedtl/schedtl_main.c`` requires. Priorities
below: 0 < 1 < 2 < 3 < main thread < high.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test (cases)
     - PASS criterion
   * - ``test_sched_wakeup_preempts`` (``preempt_sem``, ``preempt_mq``,
       ``preempt_timer``)
     - A high thread in ``sem_wait()``, ``mq_receive()`` or
       ``clock_nanosleep()`` runs before ``sem_post()``/``mq_send()`` of
       the main thread returns, or while the main thread runs without
       blocking past the wake-up time.
   * - ``test_sched_fifo_preempted_head`` (``preempted_head``)
     - A thread preempted by a high thread goes on before a runnable
       thread of its own priority.
   * - ``test_sched_fifo_unblocked_tail`` (``unblocked_tail``)
     - A thread unblocked by ``sem_post()`` runs after two runnable
       threads of its own priority.
   * - ``test_sched_yield_order`` (``yield``)
     - Three threads of one priority that log and ``sched_yield()``
       three times run in turn; a thread that yields while only a lower
       thread is runnable goes on first.
   * - ``test_sched_setschedparam_tail`` (``setparam_tail``)
     - ``pthread_setschedparam()``: a running thread that lowers itself,
       a runnable thread that is raised and one that is lowered run
       after the runnable thread already at the new priority.
   * - ``test_sched_setschedprio_position`` (``prio_raise``,
       ``prio_lower_other``, ``prio_lower_self``, ``prio_same_other``,
       ``prio_same_self``)
     - ``pthread_setschedprio()``: a raised runnable thread runs after
       the thread at the new priority; a lowered runnable or running
       thread runs before it; with the priority unchanged the order
       stays.
   * - ``test_sched_fifo_not_time_sliced`` (``fifo_noslice``)
     - A SCHED_FIFO thread runs for three ``sched_rr_get_interval()``
       periods before a runnable SCHED_RR thread of its priority.
       Skipped without ``CONFIG_RR_INTERVAL``.
   * - ``test_mutex_inherit_chain`` (``inherit_chain``,
       ``inherit_chain_late``)
     - ``PTHREAD_PRIO_INHERIT``: l (0) owns mutex b, m (1) owns a and
       waits on b, h (3) waits on a. l, then m, then h run before a
       runnable thread of priority 2. ``_late``: m blocks on b after h
       blocks on a.
   * - ``test_mutex_inherit_two_mutexes`` (``inherit_two``)
     - l (0) owns mutexes a and b with waiters of priority 3 and 1.5.
       After it unlocks a, a thread of priority 2 runs before l goes on
       and a thread of priority 1 does not.
   * - ``test_mutex_getschedparam_base_priority`` (``getparam``)
     - ``pthread_getschedparam()`` of the owner of a
       ``PTHREAD_PRIO_INHERIT`` mutex with a waiter of priority 3, and of
       a ``PTHREAD_PRIO_PROTECT`` mutex with ceiling 3: priority 0, as
       created.
   * - ``test_mutex_protect_ceiling`` (``protect``, ``protect_restore``,
       ``protect_einval``)
     - The owner (0) of a mutex with ceiling 3 posts the semaphore of a
       thread of priority 2 and goes on; that thread runs at the unlock.
       ``protect_restore``: that thread then wakes a thread one priority
       above the former owner, which runs before the former owner.
       ``pthread_mutex_lock()`` and ``pthread_mutex_trylock()`` of the
       main thread, above the ceiling: ``EINVAL``.
   * - ``test_wakeup_priority_order`` (``wake_cond``, ``wake_mqrecv``,
       ``wake_mqsend``)
     - Threads blocked in the order 0, 2, 1 on a condition variable
       (one ``pthread_cond_signal()`` at a time) go on in the order
       2, 1, 0. Threads of priority 0, 2, 1, 2 in ``mq_receive()``
       on an empty queue or in ``mq_send()`` on a full one: the first of
       priority 2, the second of priority 2, then 1, then 0.
   * - ``test_blocked_thread_reprioritized`` (``reprio_sem``,
       ``reprio_mq``, ``reprio_mutex``)
     - Three threads (0, 1, 2) blocked in ``sem_wait()``,
       ``mq_receive()`` or ``pthread_mutex_lock()`` are set to 3
       (``pthread_setschedprio()``), 1 and 0.5
       (``pthread_setschedparam()``): they go on in the order of the new
       priorities.
   * - ``test_smp_affinity_migrates_running_thread`` (``migrate``)
     - SMP only. A thread that never blocks reports ``sched_getcpu()``;
       ``pthread_setaffinity_np()`` to each CPU in turn, twice: the
       thread goes on running, on that CPU only.

``ip`` module
-------------

Source: ``ntfc/tests/ip/test_ip_pair.py``. Two nodes and the host on
bridge ``tl-br0`` (see :doc:`architecture`). Sessions:
``sim-ip-pair``, ``qemu-armv8a-ip-pair``, ``rv-virt-ip-pair``,
``rv-virt64-ip-pair``, ``rv-virt64-ip-pair-knsh`` (kernel build),
``qemu-intel64-ip-pair``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ping_host``
     - Each node: ``ping -c 3 10.42.0.1``, 0% loss.
   * - ``test_ping_node_to_node``
     - node0: ``ping -c 3 10.42.0.11``, 0% loss.
   * - ``test_nettl_node_to_node``
     - node0 client to node1 server: ``nettl: PASS`` (TCP 262144 bytes,
       UDP 200 datagrams).
   * - ``test_host_tcp_to_node``
     - Host client to ``nettl -s`` on each node: 131072 bytes echoed
       intact.
   * - ``test_host_udp_to_node``
     - Host client to ``nettl -s -u`` on each node: 100 datagrams echoed
       intact.

``tcplocal`` module
-------------------

Source: ``ntfc/tests/tcplocal/test_tcp_local.py``. TCP between two
tasks of node0. Session: ``sim-ip-pair-local`` (the ``sim-ip-pair``
configuration).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tcp_own_address_stream``
     - ``nettl -s`` and ``nettl -c <node address> -d`` on the same node:
       128 KiB sent and echoed back intact over the node's own address.

``ip`` regression tests
------------------------

Source: ``ntfc/tests/ip/test_ip_regress.py``. Same topology and
sessions as the ``ip`` module above (``sim-ip-pair``,
``qemu-armv8a-ip-pair``, ``rv-virt-ip-pair``, ``rv-virt64-ip-pair``,
``rv-virt64-ip-pair-knsh``, ``qemu-intel64-ip-pair``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tcp_rst_after_handshake``
     - A peer RST right after the TCP handshake, before ``accept()``:
       ``accept()`` fails with ``ECONNABORTED`` and the server prints
       ``nettl: FAIL rx=0 err=1`` within 15 s.
   * - ``test_udp_reuseaddr_broadcast``
     - Two ``SO_REUSEADDR`` UDP listeners on one port both receive all
       20 broadcast datagrams intact: ``nettl: PASS rx=40 err=0``.
   * - ``test_arp_expiry_traffic``
     - 300 paced UDP echoes (~30 s, over 2x the default
       ``CONFIG_NET_ARP_MAXAGE``) across an ARP entry's expiry: every
       datagram, sent once, is echoed intact.
   * - ``test_tcp_long_transfer``
     - 4 MiB host-to-node TCP echo, 10 s per-operation stall
       watchdog: all bytes echoed intact.
   * - ``test_udp_kill_poll_close``
     - A UDP server blocked in poll() and killed (``kill -9``, and
       ``kill -15``) leaves ``/proc/net/udp`` within 5 s; a restarted
       server on the same port receives all 3 host datagrams. Needs
       ``CONFIG_SIG_DEFAULT``.
   * - ``test_kill_blocked_call_close``
     - A ``nettl`` server killed (``kill -9``) while blocked in an OS
       call releases its socket. ``recvfrom`` (``nettl -s -u``) and
       ``epoll_wait`` (``nettl -s -u -L 1 -E``): the port leaves
       ``/proc/net/udp`` within 5 s, the node survives 3 host
       datagrams sent to it, a restarted server echoes 3 datagrams.
       ``accept`` (``nettl -s``): a host connect is refused within
       5 s, a restarted server echoes 4 KiB. ``recv`` (``nettl -s``
       with a host connection): the host sees the connection closed
       within 5 s, a server on another port echoes 4 KiB. Needs
       ``CONFIG_SIG_DEFAULT``.
   * - ``test_tcp_kill_listener_leak``
     - After killing (``kill -9``) ``CONFIG_NET_TCP_PREALLOC_CONNS +
       1`` TCP listeners each blocked in accept(), a probe client
       still allocates a socket and is refused by the host
       (``connect failed 111``). Needs ``CONFIG_SIG_DEFAULT``.
   * - ``test_tcp_socket_churn``
     - ``nettl -Z``: sockets closed during connect() to an address the
       host drops; with every other connection in an open socket, one
       socket() at the time the stack frees each closed connection, in
       rounds for 60 s: socket() fails only with ``ENOMEM`` or
       ``ENOBUFS`` (``nettl: PASS churn``).

``ip`` IPv6
-----------

Source: ``ntfc/tests/ip/test_ip_v6.py``. The ``ip`` module tests over
IPv6 (host ``fc00::1``, nodes ``fc00::10``/``fc00::11``). Same sessions
as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ping6_host``
     - Each node: ``ping6 -c 3 fc00::1``, 0% loss.
   * - ``test_ping6_node_to_node``
     - node0: ``ping6 -c 3 fc00::11``, 0% loss.
   * - ``test_nettl6_node_to_node``
     - node0 client to node1 server over IPv6: ``nettl: PASS`` (TCP
       262144 bytes, UDP 200 datagrams).
   * - ``test_host_tcp6_to_node``
     - Host TCP client to ``nettl -s -6`` on each node: 131072 bytes
       echoed intact.
   * - ``test_host_udp6_to_node``
     - Host UDP client to ``nettl -s -6 -u`` on each node: 100 datagrams
       echoed intact.

``ip`` fragmentation
--------------------

Source: ``ntfc/tests/ip/test_ip_frag.py``. Datagrams larger than the
1500-byte MTU, IPv4 and IPv6 variants. Same sessions as the ``ip``
module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ping_fragmented_host``
     - node0: ``ping``/``ping6 -s 4000 -c 3`` to the host, 0% loss.
   * - ``test_udp_fragmented_node_to_node``
     - node0 client to node1 server, 50 datagrams of 6000 bytes:
       ``nettl: PASS``.
   * - ``test_host_udp_fragmented_to_node``
     - Host sends 50 datagrams of 6000 bytes to node0: all echoed intact.
   * - ``test_frag_reorder_and_stale``
     - Host injects raw IPv4 fragments to node0: a datagram with reversed
       fragments, then one after 32 incomplete datagrams, then one after
       the reassembly timeout; each is echoed intact.

``ip`` UDP bind
---------------

Source: ``ntfc/tests/ip/test_ip_udp_bind.py``. node0 ``nettl -b
<case>`` runs two bind() calls on one UDP port, IPv4 and IPv6 variants.
Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_udp_bind_inuse``
     - Wildcard then node address, node address then wildcard: second
       bind() fails ``EADDRINUSE``.
   * - ``test_udp_bind_two_specific``
     - Node address and loopback on one port: both bind() succeed
       (``CONFIG_NET_LOOPBACK`` only).
   * - ``test_udp_bind_reuseaddr``
     - Wildcard and node address, both orders, ``SO_REUSEADDR`` on both:
       both bind() succeed.

``ip`` DHCP
-----------

Source: ``ntfc/tests/ip/test_ip_dhcp.py``. node1 runs ``renew eth0``
against a DHCP server and gets its static address back after each
test. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_dhcpc_from_host``
     - A host DHCP server leases ``10.42.0.150``: the server acknowledges
       the request, node1 has the address and pings the host.
   * - ``test_dhcpd_node_to_node``
     - ``dhcpd_start eth0`` on node0 leases ``10.42.0.100``: node1 has the
       address, node0 pings it and node1 pings node0.

``ip`` multicast
----------------

Source: ``ntfc/tests/ip/test_ip_mcast.py``. IPv4 (IGMP, group
``239.42.0.1``) and IPv6 (MLD, group ``ff12::42``) variants; the
membership lifetime test uses ``239.42.0.2`` and ``ff12::43``. The host
bridge is the querier (General Query every 5 s, membership timeout
15 s); its group table (``bridge mdb``) shows the node reports. Same
sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_mcast_host_to_node``
     - node0 ``nettl -s -u -g`` joins the group (bridge shows the
       membership); 50 host datagrams to the group echoed intact.
   * - ``test_mcast_node_to_node``
     - node1 joins the group; node0 client to the group:
       ``nettl: PASS``.
   * - ``test_mcast_membership_lifetime``
     - node0's membership is still in the bridge table 20 s after the
       join, and is gone within 10 s after its socket closes.
   * - ``test_mcast_solicited_node_report``
     - The solicited-node group of the address of node0 (node1) is in the
       bridge table within 10 s.
   * - ``test_mcast_igmp_query_not_member``
     - Three host IGMPv2 Group-Specific Queries (to 224.0.0.1) for a
       group node0 never joined: no report, the group is not in the
       bridge table 3 s later.
   * - ``test_mcast_all_nodes_join_leave``
     - Two cycles of node0 joining ff02::1, echoing 20 host datagrams
       sent to ff02::1 and leaving on close; both server verdicts
       ``nettl: PASS``.

``ip`` multicast groups
-----------------------

Source: ``ntfc/tests/ip/test_ip_mcast_groups.py``. Node0 runs
``nettl -G eth0`` (``apps/nettl/nettl_mcast.c``): one UDP socket that
joins and leaves groups, sets the multicast loop option and sends to a
group as the host tells it over UDP. The host reads the node's IGMP/MLD
messages from ``tl-tap0``; the bridge does no IGMP/MLD snooping while
the tests run. IPv4 (``239.42.1.x``) and IPv6 (``ff12::42xx``) variants.
Needs ``CONFIG_NET_MCAST_MAX_GROUPS=2``. Sessions:
``qemu-armv8a-ip-pair``, ``rv-virt-ip-pair``, ``qemu-intel64-ip-pair``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_mcast_groups_join_reports``
     - The socket joins two groups: the node announces both (IGMP
       Membership Report, MLD report of a listener).
   * - ``test_mcast_groups_receive``
     - The socket joins two groups: host datagrams to each group are
       echoed three times.
   * - ``test_mcast_groups_not_joined``
     - The socket has two groups: a host datagram to a third group is
       not echoed.
   * - ``test_mcast_groups_leave_one_report``
     - The socket leaves the first of two groups: the node announces
       the leave of that group and of no other group.
   * - ``test_mcast_groups_leave_one_receive``
     - After leaving the first of two groups, datagrams to it are no
       longer echoed and datagrams to the second group still are.
   * - ``test_mcast_groups_limit``
     - A third join fails with ``ENOBUFS`` and the two groups still
       arrive; after a leave the third group can be joined and arrives.
   * - ``test_mcast_leave_not_member``
     - Leaving a group that was never joined fails with
       ``EADDRNOTAVAIL``; the joined group still arrives.
   * - ``test_mcast_loop_default``
     - The socket sends one datagram to its group: the datagram is on
       the link and the socket receives it.
   * - ``test_mcast_loop_disabled``
     - With the loop option 0 the datagram is on the link and the
       socket does not receive it; with the option back at 1 it does.

``ip`` VLAN
-----------

Source: ``ntfc/tests/ip/test_ip_vlan.py``. Node0 creates ``eth0.42``
(``vconfig add eth0 42``, ``10.43.0.10``); the host has VLAN 42 on
``tl-br0`` (``10.43.0.1``). The frames of the node are read from
``tl-tap0``. Needs ``CONFIG_NET_VLAN``. Sessions:
``qemu-armv8a-ip-pair``, ``rv-virt-ip-pair``, ``qemu-intel64-ip-pair``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_vlan_ping_host_to_node``
     - Host ``ping -s 1472 -M do`` to the node's VLAN address: 0% loss;
       the echo replies carry VID 42, PCP 0 and fill the MTU.
   * - ``test_vlan_ping_node_to_host``
     - node0 ``ping -s 1472`` to the host's VLAN address: 0% loss; the
       echo requests carry VID 42, PCP 0 and fill the MTU.
   * - ``test_vlan_udp_host_to_node``
     - 50 host datagrams of 1472 octets to ``nettl -s -u`` on the VLAN
       address echoed intact; the echoes carry VID 42 and fill the MTU.
   * - ``test_vlan_udp_node_to_host``
     - node0 client, 50 datagrams of 1472 octets to a host echo server
       on the VLAN: ``nettl: PASS``; the datagrams carry VID 42.
   * - ``test_vlan_pcp``
     - ``vconfig add eth0 43 5``: node0 pings the host over VLAN 43,
       0% loss; every frame of the node with VID 43 has PCP 5.
   * - ``test_vlan_isolation``
     - Ten ARP requests for the address of ``eth0.44`` sent untagged,
       with VID 45 and with VID 42: the received frame count of
       ``eth0.44`` does not change and nothing is sent with VID 44. Ten
       requests with VID 44: the count rises by ten, ten replies with
       VID 44. Needs ``CONFIG_NETDEV_STATISTICS``.

``ip`` IPv6 autoconfiguration
-----------------------------

Source: ``ntfc/tests/ip/test_ip_autoconf.py``. One node with
``CONFIG_NET_ICMPv6_AUTOCONF`` autoconfigures ``eth0`` at boot. Each
scenario reboots the node while the host records its frames on
``tl-tap0`` and plays, with raw frames, no one, a router (Router
Advertisement with prefix ``fd00:42:0:1::/64`` and an RDNSS option) or
the owner of the node's tentative address. Sessions:
``qemu-armv8a-ip-autoconf``, ``rv-virt-ip-autoconf``,
``qemu-intel64-ip-autoconf``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_autoconf_dad_single_probe``
     - No router: exactly one Neighbor Solicitation from ``::``, for a
       link-local address.
   * - ``test_autoconf_dad_probe_format``
     - That solicitation goes to the solicited-node address of its
       target, with Hop Limit 255.
   * - ``test_autoconf_dad_probe_no_slla``
     - That solicitation has no Source Link-Layer Address option.
   * - ``test_autoconf_rs_stops_after_ra``
     - Router: no Router Solicitation in the 10 s after the first
       Router Advertisement.
   * - ``test_autoconf_prefix_address``
     - Router: ``ifconfig`` shows the advertised prefix combined with
       the interface identifier of the link-local address, and the node
       answers a Neighbor Solicitation for that address.
   * - ``test_autoconf_link_local_kept``
     - Router: the node still answers a Neighbor Solicitation for the
       link-local address it probed at boot.
   * - ``test_autoconf_default_router``
     - Router: the echo request of ``ping6 fd00:99::1`` is sent to the
       router's MAC address.
   * - ``test_autoconf_dad_conflict``
     - The host answers the probe with a Neighbor Advertisement:
       ``ifconfig`` does not show the address, the node sends nothing
       from it and does not answer a Neighbor Solicitation for it.

``ip`` netpoll
--------------

Source: ``ntfc/tests/ip/test_ip_netpoll.py``. One node with
``CONFIG_SYSLOG_NETDEV`` and ``CONFIG_DRIVERS_NOTENET`` on virtio-net;
the host records its frames on ``tl-tap0``. ``netpolltl`` writes a
known pattern to ``/dev/log``. Sessions: ``qemu-armv8a-netpoll``,
``rv-virt-netpoll``, ``rv-virt64-netpoll``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_netpoll_syslog_datagram``
     - The pattern arrives as UDP to the broadcast address, port 6666 to
       6666, from the node's address; valid IPv4 header checksum and
       lengths, UDP checksum zero or valid.
   * - ``test_netpoll_syslog_work_delay``
     - A short write is sent within the 100 ms work delay (plus 0.4 s
       margin) without a further write.
   * - ``test_netpoll_syslog_long_write``
     - One 4000-byte write arrives whole and in order, in datagrams that
       fit a 1514-byte frame.
   * - ``test_netpoll_syslog_ifdown``
     - A write while ``eth0`` is down returns; output written after
       ``ifup`` is sent.
   * - ``test_netpoll_note_records``
     - Note datagrams on port 50000 consist of whole note records, and
       starting ``netpolltl`` gives its ``NOTE_START`` record.

``ip`` TCP
----------

Source: ``ntfc/tests/ip/test_ip_tcp.py``. TCP connection handling on
node0 against the host. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tcp_concurrent_host_to_node``
     - ``nettl -s -C 8``: 8 host connections, opened at the same
       time, 32 KiB each, echoed interleaved and intact.
   * - ``test_tcp_half_close``
     - 64 KiB sent, then ``shutdown(SHUT_WR)``: all data echoed, then
       EOF from the node.
   * - ``test_tcp_churn_node_client``
     - 3x ``CONFIG_NET_TCP_PREALLOC_CONNS`` sequential node client
       connections to a host echo server that closes first (no
       TIME-WAIT on the node): all pass.
   * - ``test_tcp_churn_node_server``
     - 3x ``CONFIG_NET_TCP_PREALLOC_CONNS`` sequential host connections
       to node servers (host closes first): all pass.
   * - ``test_tcp_backlog_overflow``
     - 8 host connection attempts, closed without data, while the
       server (backlog 1) waits 5 s before ``accept()``: the server
       accepts the first one and prints ``nettl: PASS rx=0 err=0``;
       afterwards the server churn above still passes.
   * - ``test_tcp_rst_mid_transfer``
     - A host RST during a transfer ends the node server with
       ``nettl: FAIL rx=<n> err=1`` (a failed ``recv()`` reports
       ``ECONNRESET``); a new server then echoes 16 KiB intact.
   * - ``test_tcp_send_after_peer_close``
     - ``nettl -X``: after the host closed, the first failing send gives
       ``EPIPE`` or ``ECONNRESET``, the next one ``EPIPE``, and one
       without ``MSG_NOSIGNAL`` ``EPIPE`` and one ``SIGPIPE``.
   * - ``test_tcp_keepalive_live_peer``
     - A node client with keep-alive (1 s idle, 1 s interval, 3 probes)
       idles 6 s against a host server, then echoes 1 KiB.
   * - ``test_tcp_keepalive_dead_peer``
     - Same client while the host stops answering (blackhole route to
       the node): ``recv()`` fails with ``ETIMEDOUT`` within 10 s.
   * - ``test_tcp_keepalive_dead_peer_poll``
     - Same, client waiting in ``poll(POLLIN)`` (``nettl -P``):
       ``POLLERR`` within 10 s, then ``getsockopt(SO_ERROR)`` returns
       ``ETIMEDOUT``.

``ip`` link changes
-------------------

Source: ``ntfc/tests/ip/test_ip_link.py``. Interface and link changes on
node1; its link, bridge port and static address are restored after
each test. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_link_ifdown_ifup``
     - After ``ifdown eth0`` the host gets no ping replies; after
       ``ifup eth0`` node1 pings the host, answers the host and echoes
       16 KiB over TCP.
   * - ``test_link_host_port_flap``
     - node1's host bridge port is set down (no ping replies) and up
       again: node1 pings the host, answers the host and echoes 16 KiB
       over TCP.
   * - ``test_link_readdress``
     - ``ifconfig eth0 10.42.0.21``: node1 pings the host and answers
       on the new address, not on the old one, and echoes 16 KiB over
       TCP on the new address.
   * - ``test_link_broadcast_address``
     - ``SIOCGIFBRDADDR`` of node1's eth0 is ``10.42.0.255`` and, after
       ``netmask 255.255.0.0``, ``10.42.255.255``.
   * - ``test_link_virtio_mac``
     - virtio-net nodes: ``ifconfig eth0`` and the host's ARP entry of
       each node show the ``mac=`` of its QEMU device.

``ip`` ARP
----------

Source: ``ntfc/tests/ip/test_ip_arp.py``. Address resolution on node1,
checked against RFC 1122 2.3.2.1, RFC 4861 7.2.2 and POSIX
``connect()``/``sendto()`` errors. The host captures node1's ARP
requests and Neighbor Solicitations on ``tl-br0``. 10.42.0.250-253 and
fc00::252-253 have no host. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_arp_no_flood``
     - The host sends node1 100 echo requests per second for 6 s from
       10.42.0.250: node1 sends at most one ARP request for it per
       second.
   * - ``test_arp_unreachable``
     - A ping to 10.42.0.251 sends ARP requests and fails with
       ``EHOSTUNREACH``.
   * - ``test_arp_unreachable_connect``
     - A TCP connect to 10.42.0.252 fails with ``ETIMEDOUT`` or
       ``EHOSTUNREACH``.
   * - ``test_arp_unreachable_connect_nonblock``
     - A nonblocking TCP connect to 10.42.0.253 fails with
       ``EINPROGRESS``; ``SO_ERROR`` is then ``ETIMEDOUT`` or
       ``EHOSTUNREACH``.
   * - ``test_arp_connect_nonblock``
     - ``cached`` and ``unresolved`` (host's ARP entry deleted first): a
       nonblocking TCP connect to the host is established.
   * - ``test_nd_unreachable``
     - A ping6 to fc00::252 fails with ``EHOSTUNREACH``.
   * - ``test_nd_solicit_rate``
     - node1's Neighbor Solicitations for fc00::253 are at least 1 s
       (RETRANS_TIMER) apart.
   * - ``test_nd_linklocal_on_link``
     - node1 with fc00::254 (no such host) as its only router: 3 host
       datagrams from the bridge's link-local address to ff02::1 are
       echoed by a node1 UDP server.

``ip`` Modbus TCP
-----------------

Source: ``ntfc/tests/ip/test_ip_modbus.py``. nxmodbus on the nodes:
``nxmbserver`` as slave (port 502), ``nxmbclient`` as master; the host
peer is pymodbus (master, or slave on port 1502). Same sessions as the
``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_modbus_slave_read``
     - A host master reads holding and input registers, coils and
       discrete inputs of node0 with the values of the nxmbserver
       register map.
   * - ``test_modbus_slave_write``
     - Single and multiple register and coil writes read back the
       written values.
   * - ``test_modbus_slave_exception``
     - Raw requests get the exception response: illegal data address
       (read at or across the end of the map), illegal data value
       (quantity 0 or 126, FC05 value not ``0x0000``/``0xFF00``).
   * - ``test_modbus_slave_clients``
     - ``CONFIG_NXMODBUS_TCP_MAX_CLIENTS`` clients stay connected; in 5
       rounds each one writes and reads back its own registers and
       gets its own transaction identifiers.
   * - ``test_modbus_slave_client_limit``
     - With the maximum number of clients connected, one more client
       gets no response; the connected clients keep being served, and
       a new client is served after one of them closes.
   * - ``test_modbus_slave_mbap_header``
     - The response copies the transaction identifier (7 values, two
       requests in one segment, an exception response), has protocol
       identifier 0, the unit identifier of the request and a length
       field of the PDU size plus 1.
   * - ``test_modbus_slave_mbap_protocol``
     - A request with protocol identifier 1, ``0x100`` or ``0xFFFF``
       gets no response; the slave answers on a new connection.
   * - ``test_modbus_master_read``
     - node0 reads all four tables of a host slave and prints the
       slave's values.
   * - ``test_modbus_master_write``
     - ``write-holding``, ``write-holdings`` and ``write-coil`` of node0
       reach the host slave with the same function code, address and
       values, and read back.
   * - ``test_modbus_master_write_coils``
     - ``write-coils`` with 6 values sets each listed coil on the host
       slave (one FC15 request with the same values).
   * - ``test_modbus_master_exception``
     - A host slave exception response fails the read; without a slave
       the client reports the refused connection.
   * - ``test_modbus_master_to_node_slave``
     - node0 writes registers and coils on a node1 slave and reads them
       back; untouched registers keep the register map values.

``ip`` syslog
-------------

Source: ``ntfc/tests/ip/test_ip_syslog.py``. node0 writes messages
with ``logtl``; the host reads the RAMLOG with ``dmesg`` and parses the
RFC 5424 format (``CONFIG_SYSLOG_RFC5424``); the file test uses a SYSLOG
file channel on a tmpfs. Sessions: ``rv-virt-ip-pair``,
``qemu-armv8a-ip-pair``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_syslog_message``
     - A ``local4.notice`` message is one line with the RFC 5424
       syntax: PRI ``<165>``, VERSION 1, a valid TIMESTAMP,
       HOSTNAME ``CONFIG_LIBC_HOSTNAME``, APP-NAME ``logtl`` and the
       message text.
   * - ``test_syslog_priority``
     - 20 messages of the facilities ``user`` and ``local0`` to
       ``local7`` and all 8 severities are logged with PRI = facility * 8
       + severity.
   * - ``test_syslog_default_facility``
     - Messages written without a facility have the facility
       ``user`` (1).
   * - ``test_syslog_setlogmask``
     - ``setlogmask()`` returns the previous mask and keeps the mask
       with argument 0; of 8 messages, one per severity, exactly those
       in the mask are logged (up to warning; err and debug; emerg).
   * - ``test_syslog_file_rotation``
     - Two short runs append to one log file; each run that finds the
       file over ``CONFIG_SYSLOG_FILE_SIZE_LIMIT`` starts a new file
       and moves the old ones to ``log.0``, ``log.1``; never more
       than ``CONFIG_SYSLOG_FILE_ROTATIONS`` old files.

``ip`` iperf
------------

Source: ``ntfc/tests/ip/test_ip_iperf.py``. ``iperf`` (``netutils/iperf``)
on the nodes, iperf2 on the host. Each run lasts 5 s and is measured by
the receiving node's server, or by the node client when the host
receives. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_iperf_tcp_node_to_host``
     - node0 client to a host server: throughput at or above the floor.
   * - ``test_iperf_tcp_host_to_node``
     - Host client to a node0 server: throughput at or above the floor.
   * - ``test_iperf_udp_host_to_node``
     - Host client sends 1024-byte datagrams at 10 Mbit/s for 3 s to a
       node0 server: the node receives at least 95% of the bytes sent.
   * - ``test_iperf_tcp_node_to_node``
     - node0 client to a node1 server: throughput at or above the floor.

TCP floors in Mbit/s (``FLOORS`` in the test module):

.. list-table::
   :header-rows: 1

   * - Target
     - node to host
     - host to node
     - node to node
   * - sim
     - 80
     - 100
     - 2
   * - qemu-armv8a
     - 60
     - 80
     - 60
   * - rv-virt, rv-virt64
     - 50
     - 70
     - 50
   * - qemu-intel64
     - 70
     - 60
     - 60

``ip`` MQTT
-----------

Source: ``ntfc/tests/ip/test_ip_mqtt.py``. MQTT clients on the nodes
against a mosquitto broker on the host bridge (port 1883, anonymous, no
persistence); the host peers are ``mosquitto_sub``/``mosquitto_pub``.
Paho MQTT C: ``mqtt_pub``, ``mqtt_sub``; MQTT-C: ``mqttc_pub``,
``mqttc_sub``. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_mqtt_pub``
     - node0 ``mqtt_pub`` at QoS 0, 1 and 2: a host subscriber receives
       exactly the payload at that QoS, not retained.
   * - ``test_mqtt_pub_retained``
     - ``mqtt_pub -r``: the broker gets a retained PUBLISH and a host
       subscriber started afterwards receives it as retained.
   * - ``test_mqtt_pub_not_retained``
     - ``mqtt_pub`` without ``-r``, run after a ``-r`` run, publishes
       with the retain flag clear.
   * - ``test_mqtt_sub``
     - node0 ``mqtt_sub`` prints a retained message on subscribe, then
       host messages at QoS 0, 1 and 2; on SIGINT it sends DISCONNECT.
   * - ``test_mqtt_node_to_node``
     - node0 ``mqtt_pub`` messages at QoS 0, 1 and 2 are printed by
       node1 ``mqtt_sub``.
   * - ``test_mqtt_v5_pub``
     - ``mqtt_pub -V 5`` at QoS 0, 1 and 2: the broker accepts an MQTT 5
       client and a host subscriber receives the payload.
   * - ``test_mqtt_v5_user_property``
     - A ``--user-property`` pair reaches an MQTT 5 subscriber unaltered.
   * - ``test_mqtt_v5_message_expiry``
     - A retained message with ``--message-expiry 5`` is delivered before
       the interval ends and not after it.
   * - ``test_mqtt_pub_clear_retained``
     - ``mqtt_pub -r -n`` removes the retained message of a topic.
   * - ``test_mqtt_pub_will_discarded``
     - The ``--will-*`` options put a will in CONNECT; after DISCONNECT
       it is not published.
   * - ``test_mqtt_pub_password``
     - ``mqtt_pub -u -P`` publishes with the right password and is
       refused with a wrong one.
   * - ``test_mqttc_pub``
     - ``mqttc_pub -n 2`` at QoS 0 and 1: a host subscriber receives
       both messages at that QoS.
   * - ``test_mqttc_sub_reconnect``
     - node0 ``mqttc_sub`` prints a host message, resubscribes after a
       broker restart and prints the next one, and exits on ``q``.
   * - ``test_mqtt_no_broker``
     - With the broker stopped, ``mqtt_pub`` reports ``Connect failed``
       and then exits on SIGINT.

``ip`` PTP
----------

Source: ``ntfc/tests/ip/test_ip_ptp.py``. ``netutils/ptpd`` on the
nodes, run through ``ptptl`` (``apps/ptptl``); host peer ``ptp4l``
(linuxptp) on a veth port of the bridge (``tl-ptp0``, the bridge device
has no software TX timestamps) with ``free_running``
(the host clock is never adjusted), ``pmc`` for its data sets, and a
sniffer that decodes every PTP message on the bridge. A node's clock
offset is the host receive time minus the originTimestamp of the
messages the node sends (Sync as master, Delay_Req as client). The
targets have no ``adjtime()``, so a client synchronizes by stepping;
the bound after synchronization is 50 ms. Expectations cite IEEE
1588-2008 clauses. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ptp_client_sync_from_host``
     - node0 client of a ptp4l grandmaster: the source is valid with the
       host's clockIdentity (EUI-64 of its veth MAC), stepsRemoved 0,
       and the last Delay_Req originTimestamps are within 50 ms of the
       host clock.
   * - ``test_ptp_client_steps_large_offset``
     - node0's clock set 2 h ahead ends within 50 ms of the host clock.
   * - ``test_ptp_client_loses_master``
     - After ptp4l stops, the node reports no valid source within 3
       announce intervals (announceReceiptTimeout) plus 2 s.
   * - ``test_ptp_master_wire_format``
     - node0 master: Announce, Sync and Follow_Up on UDP 319/320,
       versionPTP 2, domain 0, twoStepFlag only in Sync, Follow_Up with
       the sequenceId of its Sync, sequenceId +1 per type,
       logMessageInterval matching the measured rate, sourcePortIdentity
       from the node MAC with portNumber 1, Announce priority1 128,
       clockClass 248 and stepsRemoved 0.
   * - ``test_ptp_master_to_host``
     - ptp4l as slave of node0: ``pmc`` shows the slave branch
       (UNCALIBRATED, free running), the node as grandmaster with
       priority1 128 and clockClass 248, stepsRemoved 1 and a positive
       meanPathDelay; every host Delay_Req but the last gets a
       Delay_Resp with its sequenceId and requestingPortIdentity.
   * - ``test_ptp_bmca``
     - ``host``: ptp4l priority1 127 wins, node0 follows it and sends no
       more Sync. ``node``: ptp4l priority1 200 loses, takes the slave
       branch with node0 as grandmaster, and node0 never selects it.
   * - ``test_ptp_delay_p2p``
     - Peer delay: every node Pdelay_Req but the last gets Pdelay_Resp
       and Pdelay_Resp_Follow_Up with its sequenceId; the source is valid
       and the path delay is not negative.
   * - ``test_ptp_transport_raw``
     - IEEE 802.3 transport (EtherType 0x88F7): the client synchronizes
       as over UDP.
   * - ``test_ptp_node_to_node``
     - node1 client of node0: node0's identity as grandmaster, and the
       two nodes' originTimestamps agree within 50 ms.
   * - ``test_ptp_stop_restart``
     - Three daemon runs on node0: ``ptpd_stop()`` returns 0, the daemon
       task exits 0, heap and IOB counters are back at their baseline.

``ip`` CoAP
-----------

Source: ``ntfc/tests/ip/test_ip_coap.py``. libcoap example programs on
the nodes (``coap_client``, ``coap_server``) against libcoap's
``coap-client-notls`` and ``coap-server-notls`` on the host, UDP port
5683. The host server runs with ``-d 10`` (PUT or POST creates a
resource); node1 runs ``coap_server -d 10 -v 7`` for the whole module,
node0 runs the clients. Response codes and types are checked in the
PDUs logged by the client (``-v 6``) and by the server. DTLS is not
covered: the nodes build libcoap without a TLS library. Same sessions
as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_coap_client_get``
     - node0 GET of host ``/time``, confirmable (CON, ACK 2.05) and
       non-confirmable (NON, NON 2.05); the payload is a time string.
   * - ``test_coap_client_methods``
     - node0 PUT creates (2.01), POST creates (2.01), PUT changes (2.04),
       GET returns the last payload, DELETE removes (2.02), then GET
       prints ``4.04 Not Found``.
   * - ``test_coap_client_blockwise``
     - node0 PUT of 48 bytes with ``-b 16``: the host gets Block1 0, 1, 2
       and answers 2.01; GET with ``-b 16`` returns Block2 0, 1, 2 and
       the same 48 bytes.
   * - ``test_coap_client_observe``
     - node0 observes host ``/time`` for 4 s: at least 3 notifications
       with different times, then a deregistration (``Observe:1``).
   * - ``test_coap_client_no_server``
     - node0 GET of a host port with no server and ``-B 3``: the client
       logs ``timeout``, gets no response and returns to the prompt in
       3 to 15 s.
   * - ``test_coap_client_ipv6``
     - node0 PUT (2.01) and GET of a host resource at ``fc00::1``.
   * - ``test_coap_server_discovery``
     - Host GET of node1 ``/.well-known/core`` lists ``/time``
       (observable) and ``/example_data``.
   * - ``test_coap_server_get``
     - Host GET of node1 ``/time``, CON (ACK 2.05) and NON (NON 2.05);
       node1 logs the request with the same type.
   * - ``test_coap_server_put_get``
     - Host PUT of a new node1 resource (2.01, logged by node1), GET
       returns it, DELETE (2.02), then GET gets ``4.04 Not Found``.
   * - ``test_coap_server_not_found``
     - Host GET of an unknown node1 resource gets 4.04; node1 logs it.
   * - ``test_coap_server_blockwise``
     - Host PUT of 300 bytes to node1 ``/example_data`` with ``-b 64``:
       node1 receives Block1 0 to 4; GET with ``-b 64`` returns Block2 0
       to 4 and the same 300 bytes.
   * - ``test_coap_server_observe``
     - Host observes node1 ``/time`` for 4 s: at least 3 notifications
       with different times; node1 receives the deregistration
       (``Observe:1``) and answers without ``Observe``.
   * - ``test_coap_server_ipv6``
     - Host GET of node1 ``/time`` at ``fc00::11`` gets 2.05 and a time
       string.
   * - ``test_coap_node_to_node``
     - node0 PUT (2.01, logged by node1), GET and DELETE (2.02) of a node1
       resource.

``ip`` services
---------------

Source: ``ntfc/tests/ip/test_ip_services.py``. Node 0 against servers
and clients on the host (``ntfc/tests/_host_services.py``, standard
ports, needs root). Same sessions as the ``ip`` module. Files go to a
tmpfs at ``/tl`` and are checked with ``md5``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_wget_from_host``
     - ``wget`` of a 65659-byte file from a host HTTP server; node
       ``md5`` matches.
   * - ``test_tftp_get_put``
     - TFTP ``get`` of a 20000-byte file from the host (node ``md5``
       matches), then ``put`` back; the host receives identical data.
   * - ``test_ntpc_from_host``
     - ``ntpcstart`` against a host SNTP server reporting 2030-01-01:
       ``date`` shows 2030 within 60 s.
   * - ``test_ntpc_stop_no_server``
     - With no NTP server on the host, ``ntpcstop`` of a running
       ``ntpcstart`` returns to the prompt (30 s hang bound).
   * - ``test_nslookup_from_host``
     - ``nslookup peer.testlab`` through a host DNS server prints
       ``Addr: 10.42.0.99``.
   * - ``test_host_telnet_to_node``
     - Host telnet session to the node's ``telnetd`` runs ``echo``; the
       output line comes back ending with CR LF.
   * - ``test_host_ftp_to_node``
     - Host ``ftplib`` STOR then RETR of a 40000-byte file on the node's
       ``ftpd_start`` server: identical data, node ``md5`` matches.

``ip`` DNS resolver
-------------------

Source: ``ntfc/tests/ip/test_ip_dns.py``. node0 ``nettl -q <name>``
(``getaddrinfo()``, ``AF_UNSPEC``) against the host DNS server of
``ntfc/tests/_host_services.py`` (UDP and TCP, A and AAAA records,
needs root). Expectations cite RFC 1035, RFC 1123, RFC 3596, RFC 7766
and the NuttX Kconfig help. Same sessions as the ``ip`` module; the
name server, lifetime and hosts file tests need
``CONFIG_NETDB_DNSSERVER_NAMESERVERS=2``,
``CONFIG_NETDB_DNSCLIENT_LIFESEC`` of at most 30 and
``CONFIG_NETDB_HOSTFILE`` with ``CONFIG_NETDB_HOSTCONF_PATH="/tl/hosts"``
(``qemu-armv8a-ip-pair``, ``rv-virt-ip-pair``, ``qemu-intel64-ip-pair``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_dns_truncated_retry_tcp``
     - The server answers UDP queries with the TC bit and no answer:
       the node sends the A query over UDP, then over TCP, and resolves
       the name to the address of the TCP answer.
   * - ``test_dns_aaaa_and_a``
     - A name with an A and an AAAA record: the node sends both queries
       and returns the IPv4 and the IPv6 address.
   * - ``test_dns_second_nameserver``
     - The configured name server gets the query and never answers; the
       node resolves the name through the second server (host IPv6
       address).
   * - ``test_dns_cache_ttl``
     - Answer with a TTL of 3 s: a second lookup sends no query, a
       lookup 5 s later sends a query again.
   * - ``test_dns_cache_lifetime``
     - Answer with a TTL of one hour: a second lookup sends no query, a
       lookup 2 s after ``CONFIG_NETDB_DNSCLIENT_LIFESEC`` sends a query
       again.
   * - ``test_dns_hosts_file_first``
     - A name in ``/tl/hosts`` and, with another address, on the DNS
       server: the node returns the hosts file address, the server gets
       no query, ``nettl -Q`` (``getnameinfo()``) of the address returns
       the name.

``ip`` ICMP errors
------------------

Source: ``ntfc/tests/ip/test_ip_icmp.py``. The host sends hand-built
packets to node0 on the bridge (``ntfc/tests/_net_raw.py``) and
captures the ICMP and ICMPv6 error messages of the node. Expectations
cite RFC 792, RFC 1122, RFC 4443 and RFC 8200. Same sessions as the
``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_udp_closed_port_unreachable``
     - UDP datagram to a closed port: one ICMP type 3 code 3 message
       with a correct checksum, quoting the IP and UDP headers.
   * - ``test_udp6_closed_port_unreachable``
     - UDP datagram to a closed port over IPv6: one ICMPv6 type 1 code 4
       message with a correct checksum, quoting the whole datagram.
   * - ``test_icmpv6_error_rate_limit``
     - 200 datagrams, 5 ms apart, to a closed port: between 1 and 100
       ICMPv6 error messages.
   * - ``test_ipv6_unknown_next_header``
     - IPv6 packet with Next Header 253: one ICMPv6 type 4 code 1
       message, Pointer 6, quoting the packet.
   * - ``test_udp_connected_refused``
     - ``nettl -c <host> -u -x`` to a closed host port (IPv4 and IPv6):
       the host sends a Port Unreachable message and the following
       recv() or send() fails with ``ECONNREFUSED``.

``ip`` packet sockets
---------------------

Source: ``ntfc/tests/ip/test_ip_pkt.py``. node0 ``nettl -K <case> -i
eth0`` on a raw ``AF_PACKET`` socket with frames of ethertype
``0x88b5``; the host sends and captures them on the bridge.
Expectations cite Linux packet(7) and POSIX. Same sessions as the
``ip`` module (``CONFIG_NET_PKT`` only).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_pkt_sendto_unbound``
     - sendto() with a ``sockaddr_ll`` (``sll_ifindex`` of ``eth0``) on
       an unbound socket returns 114; the host captures exactly that
       frame, byte for byte.
   * - ``test_pkt_sendto_bad_ifindex``
     - sendto() to an unused interface index fails with ``ENODEV``; no
       frame on the wire.
   * - ``test_pkt_recv_timeout``
     - recv() on an idle bound socket with a 500 ms ``SO_RCVTIMEO``
       fails with ``EAGAIN`` after 490 to 1000 ms.
   * - ``test_pkt_poll_before_bind``
     - poll(``POLLIN``) started before bind(): a host frame sent after
       the bind wakes it and recvfrom() returns the frame.
   * - ``test_pkt_recvfrom_source_address``
     - recvfrom() of a host frame returns ``sll_halen`` 6 and the host
       MAC address in ``sll_addr``.
   * - ``test_pkt_recvfrom_frame_length``
     - recvfrom() of a 114-byte host frame returns 114.
   * - ``test_pkt_recvfrom_protocol``
     - recvfrom() of a host frame returns the ethertype, in network
       byte order, in ``sll_protocol``.

``ip`` driver
-------------

Source: ``ntfc/tests/ip/test_ip_driver.py``. Network driver behavior:
frame sizes, duplex, overload, backpressure. Same sessions as the
``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_drv_frame_sizes``
     - UDP echo from the host and from node 1 to node 0 at Ethernet
       frame sizes minimum, minimum + 1, 70, maximum - 1 and maximum,
       IPv4 and IPv6: 200 datagrams each echoed byte-exact, no IOB
       leaked.
   * - ``test_drv_rx_overload_recovery``
     - The host (10 s) and node 1 (20000 datagrams) flood the node 0 UDP
       server at full rate; node 0 then still answers NSH and echoes 1 MiB
       of TCP intact, no IOB leaked.
   * - ``test_drv_rx_exhaustion_recovery``
     - A node 0 UDP sink (``-S``, ``SO_RCVBUF`` 8 datagrams) does not
       read for 15 s while the host (20000 datagrams) or node 1 (5000)
       floods it: its queue stays within ``SO_RCVBUF`` (+ one datagram),
       node 0 answers ping; the sink then reads intact data, node 0
       echoes 1 MiB of TCP intact, no IOB leaked.
   * - ``test_drv_tx_backpressure``
     - Node 0 sends 4 MiB to a host reader that pauses 200 ms per 64 KiB:
       every byte arrives intact and in order, no IOB leaked.
   * - ``test_drv_tcp_write_under_udp_rx``
     - A node 0 TCP writer sends twice its IOB pool to a host peer that
       does not read yet, while a node 0 UDP socket in ``poll()``
       (``-L 1``) or blocking ``recv()`` (``-S``) receives 50 datagrams
       sent 20 ms apart: the UDP receiver reports PASS, the host then
       reads the whole TCP stream intact, no IOB leaked.

``ip`` robustness
-----------------

Source: ``ntfc/tests/ip/test_ip_robust.py``. The host builds malformed
packets byte by byte and sends them to node0 on the bridge with an
``AF_PACKET`` socket; afterwards node0 must still answer ``ping6`` from
the host and reach the host itself. Expectations cite RFC 8200, RFC
4443, RFC 3810, RFC 2131/2132, RFC 9293, RFC 1122, RFC 4987 and
POSIX. Same sessions as the ``ip`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ipv6_exthdr_bounds``
     - 50 echo requests each behind a Hop-by-Hop or Destination Options
       header that claims more octets than the packet holds, a Payload
       Length ending inside the header, an empty header or a chain whose
       second header overruns: no Echo Reply; an echo request behind a
       well-formed PadN Hop-by-Hop option is answered; node0 still pings.
   * - ``test_mld_report_bounds``
     - 50 MLDv2 Reports each to ff02::16 with a record count beyond the
       message, 65535 sources, 255 words of aux data, a truncated record
       or a truncated report: node0 still pings.
   * - ``test_dhcpd_option_bounds``
     - node0 ``dhcpd``: 20 DISCOVERs each with an option length beyond
       the message, a missing length octet, no end option, an overload
       option without options in sname/file, or padding only get no
       OFFER; a well-formed DISCOVER then gets an OFFER; node0 still
       pings.
   * - ``test_sendmsg_iov_overflow``
     - node0 ``nettl -c <host> -u -I``: ``sendmsg()`` with iov_len values
       summing past ``SSIZE_MAX`` fails with ``EINVAL``.
   * - ``test_tcp_empty_segment_in_window``
     - A scripted TCP peer on the bridge connects to node0 ``nettl -s``
       and sends an empty ACK with SEG.SEQ = RCV.NXT + 1000 (acceptable,
       RFC 9293 3.10.7.4): node0 sends nothing within 1 s; node0 still
       pings.
   * - ``test_tcp_empty_segment_beyond_window``
     - The same peer sends an empty ACK with SEG.SEQ = RCV.NXT + RCV.WND
       + 1000 (not acceptable): node0 answers with an ACK of RCV.NXT
       within 1 s; node0 still pings.
   * - ``test_tcp_empty_segment_acks_data``
     - The peer sends 100 bytes, node0 echoes them, then the peer sends
       an empty segment with SEG.SEQ = RCV.NXT + 1000 that acknowledges
       the echo: node0 sends nothing, also no retransmission, for twice
       ``CONFIG_NET_TCP_RTO``; node0 still pings.
   * - ``test_tcp_syn_flood``
     - Two node0 ``nettl -s -C 8`` servers get more SYNs than both
       backlogs and the TCP connection pool hold, from 4 addresses the
       host does not own, never completed (RFC 4987 3.4): a host
       connection to each server and a node0 connection to the host
       still echo; no RST to the spoofed sources until the SYN-ACK
       retries end (RFC 9293 3.10.8); both servers then pass.
   * - ``test_tcp_data_after_close_fin_wait_1``
     - node0 ``nettl -s -w -n 1`` closes; the peer sends data without
       acknowledging the FIN: node0 sends a RST (RFC 1122 4.2.2.13), no
       FIN in the next 10 s, the connection leaves ``/proc/net/tcp`` and
       ``nettl -s -U`` binds the port; node0 still pings.
   * - ``test_tcp_data_after_close_fin_wait_2``
     - The same, with the FIN acknowledged before the data.
   * - ``test_tcp_time_wait_dup_fin``
     - node0 closes first and acknowledges the peer FIN (TIME-WAIT); the
       peer sends the FIN again at 0.7 and 1.4 times
       ``CONFIG_NET_TCP_WAIT_TIMEOUT``: each gets an ACK and no RST
       (RFC 9293 3.10.7.4).
   * - ``test_tcp_last_ack_needs_fin_ack``
     - The peer closes first, node0 sends its FIN (LAST-ACK); an ACK
       below the FIN and then the ACK of the FIN get no RST, one more ACK
       gets a RST (RFC 9293 3.10.7.4, 3.5.2).

``tcp`` module
---------------

Source: ``ntfc/tests/tcp/test_tcp_streams.py``. One node on bridge
``tl-br0`` with unbuffered TCP and a pool of 100 IOBs of 196 bytes
(``IOB_THROTTLE=8``). Session: ``sim-tcp-pool``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tcp_concurrent_streams``
     - 4 host connections to ``nettl -s -C 4`` each send 256 KiB in
       random writes of 1-4096 bytes while reading the echo: all bytes
       echoed intact within 20 s idle per socket; ``nettl: PASS``.

``gai`` module
--------------

Source: ``ntfc/tests/gai/test_gai.py``. One node on bridge ``tl-br0``
runs ``gaitl`` (``apps/gaitl``) against the host DNS server, which can
hold back the answer of a name. Expectations cite the Linux manual page
getaddrinfo_a(3) and, where it says nothing, glibc. Sessions:
``sim-gai``, ``qemu-armv8a-gai``, ``qemu-intel64-gai``, ``rv-virt-gai``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_gai_wait``
     - ``GAI_WAIT`` with a name, a NULL element and an unknown name: 0,
       the name resolves with its service port and hints, the unknown one
       is ``EAI_NONAME``.
   * - ``test_gai_invalid_mode``
     - Unknown mode: ``EAI_SYSTEM``.
   * - ``test_gai_nowait_returns_at_once``
     - ``GAI_NOWAIT`` returns within 1 s with ``EAI_INPROGRESS``;
       ``gai_suspend()`` returns 0 when the answer arrives.
   * - ``test_gai_suspend_timeout``
     - 300 ms timeout before the answer: ``EAI_AGAIN``, the request
       completes later.
   * - ``test_gai_suspend_alldone``
     - Only NULL elements or only completed requests: ``EAI_ALLDONE``.
   * - ``test_gai_suspend_interrupted``
     - A caught signal during ``gai_suspend()``: ``EAI_INTR``.
   * - ``test_gai_signal_notification``
     - ``SIGEV_SIGNAL``: one signal with ``sigev_value`` after both
       requests are done.
   * - ``test_gai_signal_si_code``
     - The signal has ``si_code`` ``SI_ASYNCNL``.
   * - ``test_gai_thread_notification``
     - ``SIGEV_THREAD``: one call, on another thread, with
       ``sigev_value``, after both requests are done.
   * - ``test_gai_parallel``
     - A fast name completes while the slow name before it is in
       progress.
   * - ``test_gai_cancel_completed``
     - ``gai_cancel()`` of a completed request: ``EAI_ALLDONE``, the
       result stays.
   * - ``test_gai_cancel_signal``
     - Cancel of a request in progress: ``EAI_CANCELED`` (or
       ``EAI_NOTCANCELED``), the signal arrives, a second cancel is
       ``EAI_ALLDONE``.
   * - ``test_gai_cancel_thread``
     - As above with ``SIGEV_THREAD``.
   * - ``test_gai_cancel_one_of_list``
     - Cancel of the second of two requests leaves the first to complete.
   * - ``test_gai_cancel_null``
     - ``gai_cancel(NULL)`` returns ``EAI_CANCELED``, ``EAI_NOTCANCELED``
       or ``EAI_ALLDONE``.
   * - ``test_gai_not_canceled_code``
     - ``EAI_NOTCANCELED`` is defined.
   * - ``test_gai_error_strings``
     - ``gai_strerror()`` has a text for each of the new codes.
   * - ``test_gai_cancel_no_leak``
     - Six canceled look-ups, each followed by a good one: no heap growth
       of half a worker stack, no lost descriptor.

``gai`` address order
---------------------

Source: ``ntfc/tests/gai/test_gai_sort.py``. ``nettl -q`` prints the
``getaddrinfo()`` result of a name with IPv4 and IPv6 records; each test
sets the IPv6 addresses of the node with ``ifconfig``. Expectations cite
RFC 6724. Sessions: as the ``gai`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_sort_matching_label``
     - ULA source: IPv4 before a global IPv6 address (rule 5).
   * - ``test_sort_precedence_ula``
     - IPv4 before a ULA (rule 6).
   * - ``test_sort_precedence_global_ipv6``
     - Global IPv6 source: global IPv6 before IPv4 (rule 6).
   * - ``test_sort_matching_scope``
     - Link-local IPv6 source only: IPv4 first (rule 2).
   * - ``test_sort_unusable``
     - No IPv6 address: IPv4 first (rule 1).
   * - ``test_sort_smaller_scope``
     - Link-local, then global IPv6, then IPv4 (rules 8 and 6).
   * - ``test_sort_smaller_scope_ipv6_only``
     - IPv6 addresses only: link-local first (rule 8).
   * - ``test_sort_longest_prefix``
     - The IPv6 address with the longer common prefix first (rule 9).
   * - ``test_sort_prefix_up_to_source_prefix``
     - Common prefix counted up to the source prefix: the lookup order
       stays (RFC 6724 2.2, rule 10).
   * - ``test_sort_keeps_order``
     - Equal IPv4 addresses keep the lookup order, the ULA is last (rule
       10).

``can`` module
---------------

Source: ``ntfc/tests/can/test_can_bus.py``. Two nodes and the host
share one SocketCAN bus, vcan ``can0`` (see :doc:`architecture`).
Sessions: ``sim-can-bus``, ``qemu-intel64-can-bus``,
``qemu-armv8a-can-bus`` (SocketCAN,
``can0``), ``sim-can-bus-buffered`` (SocketCAN with write buffers,
``NET_CAN_WRITE_BUFFERS`` and a 1024 byte ``NET_SEND_BUFSIZE``),
``sim-can-char`` and ``qemu-intel64-can-char`` (CAN character driver,
``/dev/can0``). Nodes and the host send 1 ms apart
unless stated otherwise.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_node_to_node``
     - Classic and CAN FD variants: node 0 ``cantl -s`` to node 1's
       filtered ``cantl -r``. PASS: node 0 reports
       ``cantl: PASS tx=30`` and node 1 reports
       ``cantl: PASS rx=30 lost=0 err=0``.
   * - ``test_can_host_to_nodes``
     - The host sends 20 frames; both nodes' receivers report
       ``cantl: PASS rx=20 lost=0 err=0``.
   * - ``test_can_node_to_host``
     - Node 0 sends 20 frames to a host socket bound before the send
       starts; the host decodes all 20 intact (0 lost, 0 corrupt).
   * - ``test_can_filter``
     - A node 1 receiver filtered on CAN ID ``0x123`` still reports
       ``cantl: PASS rx=20 lost=0 err=0`` while the host sends
       unrelated ``0x456`` frames before, during and after node 0's
       ``0x123`` transmission.
   * - ``test_can_node_burst_to_host``
     - Node 0 sends 200 frames back to back; the host decodes all 200
       intact (0 lost, 0 corrupt).

``can`` socket options
----------------------

Source: ``ntfc/tests/can/test_can_sockopt.py``. Node 0 runs one
``canopt`` check (``apps/canopt``) on ``can0``; the host plays the bus
side. The frame tables (classic: SFF, EFF, RTR, DLC 0..8; CAN FD: all
lengths 0..64 with BRS/ESI) are in ``ntfc/tests/_canopt_common.py``.
Sessions: ``sim-can-bus``, ``sim-can-bus-buffered``,
``qemu-intel64-can-bus``, ``qemu-armv8a-can-bus``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_socket_unsupported_protocol``
     - ``canopt proto``: ``socket(PF_CAN, SOCK_RAW, CAN_BCM)`` and
       ``CAN_NPROTO`` fail with ``EPROTONOSUPPORT``; ``CAN_RAW`` opens.
   * - ``test_can_sockopt_roundtrip``
     - ``CAN_RAW_FILTER`` (default catch-all, up to
       ``NET_CAN_RAW_FILTER_MAX``, empty list), ``CAN_RAW_ERR_FILTER``,
       ``CAN_RAW_LOOPBACK``, ``CAN_RAW_RECV_OWN_MSGS``,
       ``CAN_RAW_FD_FRAMES`` and ``SO_TIMESTAMP`` read back what was set;
       too many filters and bad lengths give ``EINVAL``, unknown options
       ``ENOPROTOOPT``.
   * - ``test_can_sockopt_no_alias``
     - Setting ``SO_TIMESTAMPNS`` leaves ``CAN_RAW_FD_FRAMES`` at 0 and
       vice versa.
   * - ``test_can_so_rcvbuf``
     - ``SO_RCVBUF`` at level ``SOL_SOCKET`` is accepted and a positive
       size is read back.
   * - ``test_can_so_rcvtimeo``
     - A read on an idle socket with a 300 ms ``SO_RCVTIMEO`` fails with
       ``EAGAIN`` after 200..3000 ms.
   * - ``test_can_raw_filter``
     - Variants ``default``, ``empty``, ``sff-any-format``,
       ``sff-exact``, ``multi``, ``inverted`` (``CAN_INV_FILTER``),
       ``eff-exact``, ``rtr``, ``max``: the node receives exactly the
       classic-table frames the filter list matches under SocketCAN
       rules, in order and intact.
   * - ``test_can_loopback``
     - Variants ``off``, ``on``, ``recv-own``: a frame sent on socket A
       reaches socket B on the same node only with
       ``CAN_RAW_LOOPBACK``, A itself only with
       ``CAN_RAW_RECV_OWN_MSGS`` too; A's copy carries ``MSG_CONFIRM``,
       B's does not; the host always receives it.
   * - ``test_can_nonblock_poll``
     - ``EAGAIN`` on an empty socket (``O_NONBLOCK``, ``MSG_DONTWAIT``),
       ``poll()`` idle timeout and ``POLLOUT``, a nonblocking write the
       host receives, ``select()`` and ``poll()`` wake-ups for two host
       frames.
   * - ``test_can_poll_hup``
     - ``poll()`` returns ``POLLERR`` on ``ifdown can0``.
   * - ``test_can_stats``
     - ``/proc/net/stat`` CAN ``Sent`` grows by the frames ``canopt tx``
       sent, ``Received`` by the 5 host frames plus the sent frames,
       which ``CAN_RAW_LOOPBACK`` (on by default) loops back locally.
       Expected failure with ``NET_CAN_WRITE_BUFFERS``: the buffered
       send path does not count sent frames.
   * - ``test_can_getsockname``
     - ``getsockname()`` returns ``AF_CAN`` with interface index 0 on an
       unbound socket and the index of ``can0`` on a bound one.
   * - ``test_can_conn_pool``
     - With ``NET_CAN_ALLOC_CONNS`` 0, exactly
       ``NET_CAN_PREALLOC_CONNS`` CAN sockets can be open at the same
       time (skipped with dynamic connection allocation).
   * - ``test_can_sndbuf_block``
     - ``NET_CAN_WRITE_BUFFERS`` only: 200 blocking writes through a
       two-frame ``SO_SNDBUF`` with a 5 s ``SO_SNDTIMEO`` all complete,
       and the host receives the 200 frames in order.

``can`` frame types
-------------------

Source: ``ntfc/tests/can/test_can_frames.py``. Same setup as `can socket
options`_.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_tx_frame_types``
     - The host receives both tables from the node intact (ID, flags,
       length, BRS/ESI, payload); a ``CANFD_MTU`` write on a classic
       socket fails with ``EINVAL``.
   * - ``test_can_fd_rx``
     - A ``CAN_RAW_FD_FRAMES`` socket receives both tables: CAN FD
       frames as ``CANFD_MTU`` with length and BRS/ESI intact, classic
       frames as ``CAN_MTU``.
   * - ``test_can_fd_to_classic_socket``
     - Variants ``blocking`` (reader waits in ``read()``) and ``queued``
       (frames queue before the first read, the host sends 6 of the
       classic frames): a classic socket on a bus carrying both tables
       reads only the classic frames, each ``CAN_MTU`` bytes; a
       ``read()`` that times out fails.

``can`` timestamps
------------------

Source: ``ntfc/tests/can/test_can_timestamp.py``. The host sends 10
frames 20 ms apart to ``canopt ts``, which lets the first ones queue
before it reads. Sessions: ``sim-can-bus``, ``qemu-intel64-can-bus``,
``qemu-armv8a-can-bus``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_rx_timestamp``
     - Variants ``us`` (``SO_TIMESTAMP``) and ``ns``
       (``SO_TIMESTAMPNS``): one control message per frame,
       ``CLOCK_REALTIME`` between check start and read, monotonic,
       spread over at least half the host's 180 ms send span.
   * - ``test_can_rx_no_timestamp``
     - Variants ``classic`` and ``fd`` socket: without a timestamp
       option ``recvmsg()`` returns no control message.

``can`` character driver
------------------------

Source: ``ntfc/tests/can/test_can_char.py``. ``canopt`` on
``/dev/can0`` of node 0; skipped on SocketCAN nodes. Sessions:
``sim-can-char``, ``qemu-intel64-can-char``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_char_rx_frame_types``
     - ``read()`` returns both tables intact: ID, ``ch_extid``,
       ``ch_rtr``, DLC (CAN FD DLC 9..15 = 12..64 bytes),
       ``ch_edl``/``ch_brs``/``ch_esi``, payload.
   * - ``test_can_char_tx_frame_types``
     - ``write()`` of both tables; the host receives every frame intact.
   * - ``test_can_char_ioctl``
     - ``CANIOC_GET/SET_MSGALIGN`` and ``FIONWRITE`` round trip;
       ``CANIOC_GET_BITTIMING`` and ``CANIOC_ADD/DEL_STDFILTER`` work on
       a driver that implements them and return ``ENOTTY`` on one that
       does not (expected set per driver).
   * - ``test_can_char_msgalign``
     - 6 queued messages: alignment 1 returns 3 packed messages into a
       3-message buffer, 0 exactly one, 16 two messages padded to 16
       bytes each.
   * - ``test_can_char_nonblock_poll``
     - ``O_NONBLOCK``: ``EAGAIN`` when empty, ``poll()`` idle timeout and
       ``POLLOUT``, a nonblocking write the host receives, ``POLLIN`` for
       a host frame, then ``EAGAIN``.
   * - ``test_can_char_rx_overflow``
     - ``CONFIG_CAN_RXFIFOSIZE + 16`` unread host frames, then the end
       marker (seen on a second descriptor): at least one
       ``CAN_ERROR5_RXOVERFLOW`` error message, no other error, at most
       ``CONFIG_CAN_RXFIFOSIZE`` frames.
   * - ``test_can_char_fionread``
     - ``FIONREAD`` returns 5 (``int``) with 5 messages queued; one
       ``read()`` then returns 5 messages.
   * - ``test_can_char_iflush``
     - With 3 messages queued ``CANIOC_IFLUSH`` returns 0; the next
       nonblocking read returns ``EAGAIN``.
   * - ``test_can_char_rtr_request``
     - ``CANIOC_RTR`` returns the 8-byte reply a host responder sends to
       the remote request.

FIFO filter: ``ntfc/tests/can/test_can_char_filter.py``, same node.
``/dev/can0`` is opened twice; descriptor A gets the filter, B none.
Sessions: as above and ``qemu-intel64-can-char-kvaser`` (one node with
``kvaser_pci``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_can_char_fifo_filter``
     - ``CANIOC_SET_FIFO_FILTER`` id 0x120, id_mask 0x7F0;
       ``CANIOC_GET_FIFO_FILTER`` returns it. Of host frames 0x100,
       0x125, 0x12F, 0x130, A reads 0x125 and 0x12F, B all four.
   * - ``test_can_char_fifo_filter_extid``
     - As above with id 0x125, id_mask 0x1FFFFFFF, extid 1, extid_mask
       1: of 0x125 standard, 0x125 extended and 0x10000125 extended, A
       reads only 0x125 extended, B all three.


``cangw`` CAN gateway
---------------------

Source: ``ntfc/tests/cangw/test_cangw.py``. One node forwards between
``can0`` and ``can1``, two separate host vcan buses; ``cangwtl`` sets the
rules and the host sends and compares the frames. Expected behaviour is
that of the Linux CAN gateway. Sessions: ``qemu-armv8a-can-gw``,
``qemu-armv8a-can-gw-periodic`` (10 ms periodic drain of async rules),
``qemu-intel64-can-gw``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_cangw_no_rule``
     - Without a rule nothing crosses from ``can0`` to ``can1``.
   * - ``test_cangw_forward``
     - Variants ``sync`` and ``async`` rule: SFF, EFF and remote frames, DLC
       0..8, arrive on ``can1`` once and unchanged.
   * - ``test_cangw_burst_order``
     - ``sync``/``async``: 300 frames arrive complete and in order.
   * - ``test_cangw_reverse_direction``
     - A ``can0`` to ``can1`` rule forwards nothing from ``can1``.
   * - ``test_cangw_both_directions_no_loop``
     - ``sync``/``async``: with a rule in each direction every frame crosses
       exactly once.
   * - ``test_cangw_filter``
     - Exact SFF and EFF, masked, inverted and ``CAN_EFF_FLAG``-only filters
       forward what the SocketCAN filter formula passes.
   * - ``test_cangw_filter_id_mask_only``
     - A mask of ID bits only also passes remote (and extended) frames with
       those bits.
   * - ``test_cangw_two_rules_two_copies``
     - Two matching rules send two copies.
   * - ``test_cangw_local_delivery``
     - ``sync``/``async``: a socket on ``can0`` receives the frames that are
       forwarded.
   * - ``test_cangw_no_recv``
     - ``NO_RECV``: forwarded, not received on ``can0``; unmatched frames are
       received.
   * - ``test_cangw_no_echo``
     - Without ``ECHO`` a target socket on ``can1`` does not see forwarded
       frames.
   * - ``test_cangw_echo``
     - With ``ECHO`` it does.
   * - ``test_cangw_same_interface``
     - ``IIF_TX_OK`` with source = destination sends the frame back on
       ``can0``.
   * - ``test_cangw_disable_enable``
     - A ``DISABLED`` rule forwards nothing; ``NLM_F_REPLACE`` enables and
       disables it.
   * - ``test_cangw_delete``
     - Deleting one rule keeps the other.
   * - ``test_cangw_delete_first_match_only``
     - A delete removes one of two identical rules.
   * - ``test_cangw_delete_unfiltered_keeps_filtered``
     - A delete without a filter leaves a filtered rule.
   * - ``test_cangw_delete_missing_rule``
     - Deleting a missing rule fails with ``EINVAL``.
   * - ``test_cangw_flush``
     - ``cangw -F`` request (both indices 0) removes all rules.
   * - ``test_cangw_add_bad_interface``
     - Unknown source or destination interface: ``ENODEV``.
   * - ``test_cangw_receive_only_rule``
     - A rule without a destination is accepted and forwards nothing.
   * - ``test_cangw_add_not_can``
     - Loopback as source or destination: ``ENODEV``.
   * - ``test_cangw_add_same_interface_refused``
     - Source = destination without ``IIF_TX_OK``: ``EINVAL``.
   * - ``test_cangw_add_bad_type``
     - Unknown gateway type: ``EINVAL``.
   * - ``test_cangw_destination_down``
     - With ``can1`` down frames are dropped; after ``ifup`` no stale frame
       appears and new ones are forwarded.
   * - ``test_cangw_list``
     - ``RTM_GETROUTE`` lists the rule with its filter and ``CGW_HANDLED``
       count.
   * - ``test_cangw_modify_data``
     - ``CGW_MOD_SET`` replaces the data of the forwarded frame.
   * - ``test_cangw_fd_rule``
     - ``sync``/``async``: a ``CAN_FD`` rule forwards CAN FD frames with
       length and BRS unchanged.
   * - ``test_cangw_frame_type_strict``
     - Without ``CAN_FD`` only classic frames are forwarded, with it only CAN
       FD frames.
   * - ``test_cangw_tx_fd``
     - ``TX_FD`` (variant ``brs``: with ``TX_BRS``): a classic frame leaves
       as a CAN FD frame.

``can`` ISO-TP
--------------

Source: ``ntfc/tests/can/test_isotp_sockets.py``. Node 0 runs one
``isotptl`` phase (``apps/isotptl``) on ``can0``; the host is the peer,
with kernel ISO-TP or raw SocketCAN sockets. Classic peers use 8-byte
frames, CAN FD peers 64-byte frames. Every test passes on
``isotptl: PASS mode=<phase>``. Sessions: ``sim-isotp``,
``qemu-intel64-isotp-ctucanfd`` (CTU CAN FD) and
``qemu-intel64-isotp-kvaser`` (Kvaser PCI, classic CAN only: CAN FD
cases are skipped).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_isotp_exchange``
     - Classic (255 bytes) and CAN FD (384 bytes), with and without
       ``CAN_ISOTP_WAIT_TX_DONE``: 3 request/reply PDUs arrive intact
       both ways.
   * - ``test_isotp_wait_dontwait``
     - A ``CAN_ISOTP_WAIT_TX_DONE`` send with ``MSG_DONTWAIT`` is
       rejected; the received PDU is intact.
   * - ``test_isotp_back_to_back``
     - Two sends issued while a transfer is active arrive in order and
       intact.
   * - ``test_isotp_concurrent_sessions``
     - Three address pairs exchange 3 PDUs each; every reply matches its
       own session.
   * - ``test_isotp_completion_order``
     - With flow control delayed by the host: without
       ``CAN_ISOTP_WAIT_TX_DONE`` the node's marker frame follows the
       first frame; with it, the marker follows the last consecutive
       frame. Sequence numbers and payload are correct.
   * - ``test_isotp_error_recovery``
     - Empty and partial receive, wrong sequence number and missing flow
       control each fail the transfer; the same socket then exchanges a
       single-frame PDU.
   * - ``test_isotp_large_pdu``
     - A 4095-byte PDU (8192 bytes with
       ``LIBC_CAN_ISOTP_LONG_PDU``) arrives intact both ways.
   * - ``test_isotp_socket_api``
     - Invalid options and binds are rejected; ``getsockname()`` returns
       the bound address.
   * - ``test_isotp_codec_bounds``
     - Truncated frames, lengths above the output capacity and invalid
       encoder state are rejected without writing past the buffer.

``can`` CANopen
----------------

Source: ``ntfc/tests/can/test_canopen.py`` (helpers in
``ntfc/tests/_canopen_common.py``). The nuttx-apps Lely CANopen
examples against python-canopen on the host: ``coslave`` (node-ID 2,
heartbeat 50 ms, TPDO1 ``0x182`` on every SYNC with a counter
incremented every 100 ms) and ``comaster`` (node-ID 1, heartbeat
50 ms, SYNC every 100 ms; reads ``0x1000`` of node 2, starts it and
prints each RPDO1 counter). Both exit on NMT reset node. Same sessions
as the ``can`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_canopen_slave_boot``
     - The first frame is the boot-up message; then PRE-OPERATIONAL
       heartbeats, mean period 40-62.5 ms, no gap of 100 ms.
   * - ``test_canopen_slave_nmt``
     - Start, stop, pre-operational (to node 2 and to all nodes) give
       heartbeat states ``0x05``, ``0x04``, ``0x7F``; a command for
       node 3 is ignored; reset communication sends boot-up, then
       ``0x7F``.
   * - ``test_canopen_slave_frame_burst``
     - Back-to-back NMT start and stop leave the slave STOPPED (3
       times).
   * - ``test_canopen_slave_sdo_read``
     - Expedited uploads of ``0x1000``, ``0x1005``, ``0x1017``,
       ``0x1018``, ``0x1800``, ``0x1A00`` and ``0x1F80`` return the
       example's object dictionary values.
   * - ``test_canopen_slave_sdo_write``
     - Expedited, segmented and block downloads to ``0x2000`` read back
       (block upload included).
   * - ``test_canopen_slave_sdo_abort``
     - Abort codes: write to read-only ``0x2001`` ``0x06010002``,
       object ``0x3000`` ``0x06020000``, sub-index ``0x1018:9``
       ``0x06090011``, 2 bytes to a ``UNSIGNED32`` ``0x06070010`` or
       ``0x06070013``.
   * - ``test_canopen_slave_stopped``
     - A STOPPED slave answers neither SDO nor SYNC; after
       pre-operational it answers SDO again.
   * - ``test_canopen_slave_heartbeat_time``
     - Writing ``0x1017`` = 200 gives a 180-220 ms mean heartbeat
       period; 0 stops the heartbeat; 50 restarts it.
   * - ``test_canopen_slave_tpdo``
     - No TPDO on SYNC in PRE-OPERATIONAL; in OPERATIONAL 10 SYNCs give
       10 4-byte TPDOs; the counter never decreases and grows.
   * - ``test_canopen_slave_tpdo_config``
     - TPDO1 disabled, transmission type 2 and COB-ID ``0x190`` over SDO:
       10 SYNCs give 5 TPDOs on ``0x190``, none on ``0x182``.
   * - ``test_canopen_slave_time``
     - A TIME message for 2030-01-01 12:00 sets the node clock: ``date``
       shows ``Jan 01 12:00:xx 2030``.
   * - ``test_canopen_slave_reset_node``
     - NMT reset node stops the heartbeat and ends ``coslave``.
   * - ``test_canopen_master_boot``
     - With a host slave, ``comaster`` sends an SDO upload of
       ``0x1000``, prints the host value, starts the host slave (state
       OPERATIONAL), sends boot-up then ``0x05`` heartbeats and SYNC
       with a 90-110 ms mean period.
   * - ``test_canopen_master_rpdo``
     - PDOs ``0x182`` from the host with 7, 1000 and ``0xDEADBEEF`` are
       printed by ``comaster`` in order.
   * - ``test_canopen_master_sdo_abort``
     - A host slave without ``0x1000``: ``comaster`` prints abort code
       ``0x06020000`` and still starts the network.
   * - ``test_canopen_node_to_node``
     - ``comaster`` on node 0, ``coslave`` on node 1: device type
       ``0x00000000`` read, node 1 OPERATIONAL, at least 5 increasing
       counter values printed from its TPDOs.
   * - ``test_canopen_classic_frames``
     - Every frame ``coslave`` sends during NMT start, 5 SYNCs and an
       SDO upload is a classic CAN frame.

``can`` CANopen services
------------------------

Source: ``ntfc/tests/can/test_canopen_services.py``. ``conode`` on
node 0 (slave node-ID 2, or master node-ID 1) against the host:
EMCY, node and life guarding, PDO re-mapping and the master's
'boot slave' identity check. Errors are raised and cleared over SDO
(``0x2300``, ``0x2301``). Sessions: ``sim-can-bus``,
``qemu-intel64-can-bus``, ``qemu-armv8a-can-bus``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_canopen_emcy_error``
     - One 8-byte EMCY on ``0x082`` with the error code and error
       register; ``0x1001`` has the generic and the error's bit,
       ``0x1003`` records the code.
   * - ``test_canopen_emcy_reset``
     - Clearing one of two errors leaves its bit out of ``0x1001``;
       clearing the last one sends EMCY ``0x0000`` and ``0x1001`` is 0.
   * - ``test_canopen_emcy_history``
     - ``0x1003`` lists three errors newest first; writing 1 to
       sub-index 0 aborts with ``0x06090030``, writing 0 empties it.
   * - ``test_canopen_emcy_inhibit_time``
     - With ``0x1015`` = 500 ms two EMCY are at least 500 ms apart;
       with 0 they follow each other at once.
   * - ``test_canopen_emcy_rtr``
     - Remote frames on ``0x082`` are not answered.
   * - ``test_canopen_guard_response``
     - Each guarding RTR on ``0x702`` is answered with the NMT state;
       the toggle bit starts at 0, alternates across an NMT start and
       is 0 again after NMT reset communication.
   * - ``test_canopen_guard_heartbeat``
     - With a heartbeat time the node sends only heartbeats: no
       guarding response, no life guarding event.
   * - ``test_canopen_life_guarding_event``
     - An OPERATIONAL slave guarded every 100 ms (life time 300 ms)
       reports no event; once guarding stops it reports one event,
       enters PRE-OPERATIONAL, and the next RTR resolves the event.
   * - ``test_canopen_life_guarding_emcy``
     - EMCY ``0x8130`` with the communication error bit follows the
       last RTR by the life time, once; EMCY ``0x0000`` when guarding
       resumes.
   * - ``test_canopen_life_guarding_first_rtr``
     - A slave with a guard time that was never guarded reports no
       life guarding event and sends no EMCY.
   * - ``test_canopen_tpdo_remap``
     - TPDO1 re-mapped in PRE-OPERATIONAL to a 16-bit, the counter and
       an 8-bit object is sent as 7 bytes with those values.
   * - ``test_canopen_rpdo_remap``
     - RPDO1 re-mapped to a 16-bit and an 8-bit object writes both
       from a 3-byte PDO.
   * - ``test_canopen_pdo_map_object_abort``
     - Mapping a non-mappable object aborts with ``0x06040041``, a
       missing one with ``0x06020000`` (TPDO and RPDO, in
       PRE-OPERATIONAL and OPERATIONAL).
   * - ``test_canopen_pdo_map_length_abort``
     - Enabling a mapping of 80 bits aborts with ``0x06040042``; 64
       bits are accepted (TPDO and RPDO, in PRE-OPERATIONAL and
       OPERATIONAL).
   * - ``test_canopen_master_boot_identity``
     - The master (``-L``) starts the host slave when ``0x1F84`` and
       ``0x1F85`` are 0 or match its ``0x1000`` and ``0x1018:1``; on a
       mismatch the boot ends with status C or D and no NMT start.

``canopen`` network
-------------------

Source: ``ntfc/tests/canopen/test_canopen_net.py`` (helpers in
``ntfc/tests/_canopen_net.py``). ``conode`` master node-ID 1 (node 0),
slaves 2-4 (nodes 1-3), python-canopen node 5 on the host; every node
receives TPDO1 of all others. SYNC 100 ms, heartbeat 100 ms, master
heartbeat consumer 500 ms. Every PDO check also requires no transmit
error on any node. Session: ``sim-canopen-net``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_canopen_net_boot``
     - The master sees nodes 2-5 OPERATIONAL, each booted at least once,
       no heartbeat timeout; all heartbeats report ``0x05``.
   * - ``test_canopen_net_master_sdo``
     - ``0x2000`` of nodes 2-5 holds the value the master wrote at their
       last boot.
   * - ``test_canopen_net_heartbeat``
     - Nodes 1-4 send ``0x05`` heartbeats, mean period 80-125 ms, no gap
       of 200 ms.
   * - ``test_canopen_net_pdo``
     - Over 20 SYNCs every node receives TPDO1 of every other node, no
       counter skipped or repeated; one TPDO per SYNC per node.
   * - ``test_canopen_net_host_sdo_concurrent``
     - Parallel host SDO to nodes 1-4, 30 rounds each: expedited and
       segmented write of ``0x2001`` read back, ``0x1018:1`` read.
   * - ``test_canopen_net_nmt_broadcast``
     - NMT stop and pre-operational to all: nodes 2-5 report ``0x04`` and
       ``0x7F`` (heartbeat and master view), send no TPDO; the master
       stays OPERATIONAL with SYNC and TPDO. Start to all: PDOs resume
       without gaps.
   * - ``test_canopen_net_hb_timeout``
     - ``conode`` on node 4 stopped: the master counts one heartbeat
       timeout within 1.2 s. Restarted: one recovery, one boot-up,
       ``0x2000`` rewritten, OPERATIONAL, PDOs without gaps.
   * - ``test_canopen_net_duplicate_bootup``
     - A host boot-up for running node 3: the master boots it again
       (``0x2000`` rewritten, NMT start); node 3 stays OPERATIONAL and
       its PDOs continue without gaps.
   * - ``test_canopen_net_duplicate_bootup_state``
     - After a duplicate boot-up the master's state of node 3 returns to
       OPERATIONAL.
   * - ``test_canopen_net_bus_load``
     - SYNC 2 ms for 5 s (``0x1006`` over SDO): the SYNC count matches
       the period over the window (one period at each end), every
       receiver got the PDOs of each node without gaps, no heartbeat
       timeout.
   * - ``test_canopen_net_master_restart``
     - The stopped master prints ``conode: PASS``; restarted, it resets
       all nodes, sees one boot-up of each and boots all to
       OPERATIONAL.
   * - ``test_canopen_net_kill_restart``
     - ``conode`` on node 4 killed with SIGKILL and restarted is booted
       to OPERATIONAL and answers SDO.

``modbus`` module
-----------------

Source: ``ntfc/tests/modbus/test_modbus_rtu.py``. Modbus RTU between
one node and pymodbus on the host over a serial line (see
:doc:`architecture`), host end ``/dev/ttyTL1``. nxmodbus:
``nxmbserver`` slave (unit 1) and ``nxmbclient`` master at 19200 baud,
register maps as in `ip Modbus TCP`_. Sessions: ``sim-modbus-rtu``,
``qemu-armv8a-modbus-rtu``, ``rv-virt-modbus-rtu``,
``rv-virt64-modbus-rtu``, ``qemu-intel64-modbus-rtu``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_modbus_rtu_master_read``
     - The node reads all four tables of a host slave and prints the
       slave's values.
   * - ``test_modbus_rtu_master_write``
     - ``write-holding``, ``write-holdings`` and ``write-coil`` reach
       the host slave with the same function code, address and values,
       and read back.
   * - ``test_modbus_rtu_master_write_coils``
     - ``write-coils`` with 6 values sets each listed coil on the host
       slave (one FC15 request with the same values).
   * - ``test_modbus_rtu_master_exception``
     - A host slave exception response fails the read; with no slave
       on the line the read times out (``-110``).
   * - ``test_modbus_rtu_slave_read``
     - A host master reads holding and input registers, coils and
       discrete inputs with the values of the nxmbserver register map.
   * - ``test_modbus_rtu_slave_write``
     - FC05, FC06, FC15, FC16 and FC23 writes read back the written
       values.
   * - ``test_modbus_rtu_slave_diag``
     - Diagnostics Return Query Data (FC08/0) echoes the request.
   * - ``test_modbus_rtu_slave_id``
     - Report Server ID (FC17) returns byte count 2, unit 1, run
       indicator ``0xFF``.
   * - ``test_modbus_rtu_slave_exception``
     - Raw requests get the exception response, as
       ``test_modbus_slave_exception``.
   * - ``test_modbus_rtu_slave_file_records``
     - Two groups written with Write File Record (FC21) are echoed and
       read back by Read File Record (FC20) as one sub-response per
       sub-request, with the byte counts of the specification.
   * - ``test_modbus_rtu_slave_file_exception``
     - FC20/FC21 with file number 0, record number 10000, a group
       across the last record or reference type 7 get illegal data
       address; FC20 with byte count 6 gets illegal data value.
   * - ``test_modbus_rtu_slave_framing``
     - No reply to a frame with a bad CRC or for unit 2; a broadcast
       (unit 0) write gets no reply but is applied.
   * - ``test_modbus_rtu_slave_restart``
     - ``nxmbserver`` started a second time in the same boot serves
       requests.

``modbus`` ASCII
----------------

Source: ``ntfc/tests/modbus/test_modbus_ascii.py``. Modbus ASCII
(MODBUS over Serial Line V1.02, 2.5.2) on the serial line of the
``modbus`` module: ``nxmbserver -t ascii`` and ``nxmbclient -t ascii``
against the pymodbus ASCII framer and raw frames. Same sessions as the
``modbus`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_modbus_ascii_master``
     - The node reads registers and coils of a host ASCII slave and
       its ``write-holdings`` reaches the slave and reads back.
   * - ``test_modbus_ascii_slave_read``
     - A host ASCII master reads all four tables with the values of
       the nxmbserver register map.
   * - ``test_modbus_ascii_slave_write``
     - FC05, FC06, FC15 and FC16 writes of a host ASCII master read
       back the written values.
   * - ``test_modbus_ascii_slave_frame``
     - The reply to ``:0104000C0002ED`` CRLF is one frame: colon,
       upper case hexadecimal pairs with a correct LRC, CRLF.
   * - ``test_modbus_ascii_slave_bad_lrc``
     - No reply to a write with a wrong LRC (3 values) or for unit 2,
       and the register keeps its value.
   * - ``test_modbus_ascii_slave_colon``
     - A colon inside a message starts a new message: one reply, to
       the frame after the colon; the cut write is not applied.

``serial`` module
-----------------

Source: ``ntfc/tests/serial/test_pci_serial.py``. QEMU PCI serial cards
(``docs/specs/pci-serial.rst``) with the NuttX PCI 16550 driver on
qemu-intel64; ``/dev/ttyS0`` stays the ISA console. Each card port is a
QEMU socket chardev the host connects to.

.. list-table::
   :header-rows: 1

   * - Manifest session
     - Card
     - Configured card ports
   * - ``qemu-intel64-pci-serial``
     - ``pci-serial``
     - 0 as ``/dev/ttyS1``
   * - ``qemu-intel64-pci-serial-2x``
     - ``pci-serial-2x``
     - 0 and 1 as ``/dev/ttyS1``, ``/dev/ttyS2``
   * - ``qemu-intel64-pci-serial-2x-late``
     - ``pci-serial-2x``
     - only 1, as ``/dev/ttyS1``
   * - ``qemu-intel64-pci-serial-4x-late``
     - ``pci-serial-4x``
     - 1, 2 and 3 as ``/dev/ttyS1`` to ``/dev/ttyS3``

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_pci_serial_registration``
     - ``/dev`` has ``ttyS0`` and the ``ttySn`` of every enabled
       ``16550_PCI_UARTn``, no other ``ttyS`` node.
   * - ``test_pci_serial_echo``
     - ``sertl`` echoes 512 bytes on every configured port while the
       host sends a different pattern on every card port at the same
       time, 64 bytes per echo: each configured card port gets its own
       pattern back, an unconfigured one nothing.

``serial`` terminal interface
-----------------------------

Source: ``ntfc/tests/serial/test_serial_tty.py``. One ``sertl -c
<check>`` (``apps/sertl``) on the node end of a serial line, the host on
``/dev/ttyTL1`` (``testenv/modbus-rtu.sh``). Node ends: sim UART
(``sim-serial``), virtio-serial (``qemu-armv8a-serial``,
``rv-virt-serial``), 16550 COM2 (``qemu-intel64-serial``). Raw mode
unless stated otherwise. The output flush, ``O_NONBLOCK`` write and bulk
tx/duplex tests skip on virtio-serial: QEMU's ``virtconsole`` drops
output it cannot pass on at once.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_serial_vmin_vtime``
     - XBD 11.1.7 cases A-D, one ``read()`` each: MIN bytes return at
       once; the inter-byte timer returns what arrived; MIN=4, TIME=0
       waits for all 4; MIN=0 returns 0 on timeout and at once with
       TIME=0; byte count, data and duration match.
   * - ``test_serial_input_map``
     - ``a CR b NL c`` from the host reads as mapped by none,
       ``ICRNL``, ``INLCR``, ``IGNCR``, ``IGNCR`` + ``ICRNL``.
   * - ``test_serial_output_map``
     - ``a NL b NL`` reaches the host as ``CR NL`` pairs only with
       ``OPOST`` + ``ONLCR``; unchanged with ``ONLCR`` alone or none.
   * - ``test_serial_tcflush_input``
     - After ``TCIFLUSH`` the next byte read is the one the host sends
       after the flush.
   * - ``test_serial_tcflush_output``
     - Output queue filled to ``EAGAIN``, ``TCOFLUSH``, marker: the host
       gets an in-order prefix shorter than what was written, then the
       marker.
   * - ``test_serial_tcflush_both``
     - ``TCIOFLUSH``: both of the above.
   * - ``test_serial_tcflush_invalid``
     - An unknown selector fails with ``EINVAL``.
   * - ``test_serial_nonblock_read``
     - ``O_NONBLOCK`` ``read()`` of an empty queue returns 0 or
       ``EAGAIN``; with 8 bytes queued it returns them.
   * - ``test_serial_nonblock_write``
     - ``O_NONBLOCK`` writes until ``EAGAIN`` while the host does not
       read: no call takes 500 ms, the host then gets exactly the
       accepted bytes in order.
   * - ``test_serial_poll_during_write``
     - With the output queue full and a second thread blocked in
       ``write()``, ``poll()`` with a zero timeout returns at once with
       neither ``POLLIN`` nor ``POLLOUT``; after the host drains the
       line ``POLLOUT`` is set.
   * - ``test_serial_poll_waiters``
     - ``CONFIG_SERIAL_NPOLLWAITERS`` threads wait in ``poll()``, the
       host sends a byte: each returns 1 with ``POLLIN`` alone.
   * - ``test_serial_poll_waiters_exceeded``
     - One ``poll()`` above that limit: -1 with ``EAGAIN`` or ``ENOMEM``,
       or ``POLLERR``. The waiters still get ``POLLIN``, and as many
       threads can wait again afterwards.
   * - ``test_serial_bulk_tx``
     - 64 KiB from the node arrive intact and in order.
   * - ``test_serial_bulk_rx``
     - 64 KiB from the host at 11520 B/s (115200 baud) arrive intact.
   * - ``test_serial_bulk_duplex``
     - 64 KiB each way at once, both sides at 11520 B/s, arrive intact.

``serial`` GSM 07.10 multiplexer
--------------------------------

Source: ``ntfc/tests/serial/test_serial_gsmmux.py``. ``CONFIG_UART_GSMMUX``
on the node end of the serial line; the host is the 3GPP TS 27.010 basic
option initiator (``ntfc/tests/_gsmmux_peer.py``), ``gsmtl``
(``apps/gsmtl``) holds ``/dev/ttyGSM1`` and ``/dev/ttyGSM2`` (DLCI 1,
2). N1 is 31. Sessions: ``sim-gsmmux``, ``qemu-armv8a-gsmmux``,
``rv-virt-gsmmux``, ``qemu-intel64-gsmmux``, on the serial lines of the
``*-serial`` sessions.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_gsmmux_sabm_ua``
     - SABM with P=1 on DLCI 0, 1, 2 gets UA with F=1 and C/R=1.
   * - ``test_gsmmux_sabm_unknown_dlc``
     - SABM on a DLCI the node does not have gets DM with F=1.
   * - ``test_gsmmux_sabm_without_poll``
     - SABM with P=0 gets no response.
   * - ``test_gsmmux_disc``
     - DISC on an established DLC (0 or 1) gets UA with F=1.
   * - ``test_gsmmux_disc_disconnected``
     - DISC on a DLC never established gets DM with F=1.
   * - ``test_gsmmux_host_to_node``
     - All 256 octet values, ``0xF9`` included, reach the port of each
       DLC and only that one.
   * - ``test_gsmmux_node_to_host``
     - 512 bytes written to a port arrive on its DLC in UIH frames of at
       most 31 octets, FCS over the header only.
   * - ``test_gsmmux_data_cr_bit``
     - The node's data frames have C/R=0.
   * - ``test_gsmmux_data_poll_bit``
     - The node's data frames have P=0.
   * - ``test_gsmmux_msc_before_data``
     - The node sends an MSC command before the first data of a new DLC.
   * - ``test_gsmmux_msc_response``
     - MSC, with and without break octet, gets an MSC response (C/R=0 in
       the type) with the same DLCI and signals.
   * - ``test_gsmmux_msc_response_not_answered``
     - An MSC response gets no answer.
   * - ``test_gsmmux_control_response``
     - PSC, CLD, Test (same value octets), FCon and FCoff get their
       response.
   * - ``test_gsmmux_nsc``
     - PN, RPN, RLS, SNC get their response or NSC, an unknown type NSC.
   * - ``test_gsmmux_flow_control``
     - After FCoff, or MSC with FC set, a port write puts no data on the
       line.
   * - ``test_gsmmux_data_before_sabm``
     - Data for a DLC not yet established does not reach the port.
   * - ``test_gsmmux_no_data_without_dlc``
     - A write to a port whose DLC is not established puts no data on the
       line.
   * - ``test_gsmmux_ui_frame``
     - A UI frame with the FCS over all fields is delivered.
   * - ``test_gsmmux_ui_bad_fcs``
     - A UI frame with a header-only FCS is discarded.
   * - ``test_gsmmux_invalid_frame``
     - Frames with a wrong FCS or no closing flag get no answer and are
       not delivered; the next frame is.
   * - ``test_gsmmux_interframe_flags``
     - Frames preceded by extra flags are delivered.
   * - ``test_gsmmux_shared_flag``
     - 20 frames that share their flags are all delivered.
   * - ``test_gsmmux_address_extension``
     - A frame whose address has EA=0 is discarded.
   * - ``test_gsmmux_two_octet_length``
     - A two-octet length indicator (1 and 31 octets) is accepted.
   * - ``test_gsmmux_oversize_frame``
     - A frame of 32 or 100 octets (N1 31) does not reach the port; the
       next frame does.
   * - ``test_gsmmux_bulk_to_node``
     - 4 KiB per DLC, frames interleaved at 11520 B/s, arrive intact.
   * - ``test_gsmmux_bulk_from_node``
     - Both ports write 4 KiB at once; every byte arrives on its own DLC
       in order.
   * - ``test_gsmmux_reopen``
     - After both ports are closed and reopened, data passes in both
       directions.

``serial`` YMODEM
-----------------

Source: ``ntfc/tests/serial/test_serial_ymodem.py``. ``rb`` and ``sb``
(``apps/system/ymodem``) on the node end of the serial line, the host
plays the other side (XMODEM/YMODEM Protocol Reference, Forsberg 1988).
Session: ``qemu-intel64-serial-ymodem`` (image of ``qemu-intel64-serial``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ymodem_receive``
     - ``rb`` receives 3000 bytes in 1 KiB blocks and exits 0; the file
       has the length of block 0 and the content sent.
   * - ``test_ymodem_send``
     - ``sb`` sends a 300-byte file and exits 0; block 0 has its name
       and length, the content arrives intact.
   * - ``test_ymodem_silent_peer``
     - ``rb`` and ``sb`` with interval 5 and retry 3 and a host that never
       answers exit with a failure within 60 s.

``serial`` netdev console
-------------------------

Source: ``ntfc/tests/serial/test_netconsole.py``. NSH runs on the
netdev console (``CONSOLE_NETDEV``), the node's only console; NTFC
talks to it over the transport. Session:
``qemu-intel64-netconsole-udp`` (UDP port 55000 on e1000, host
10.42.0.1).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_netconsole_command``
     - ``hello`` prints its greeting; ``/dev`` has ``console`` and no
       ``ttyS`` node.
   * - ``test_netconsole_long_output``
     - ``hexdump`` of a 4 KiB zero file (about 18 KB of output): one
       intact line per 16 bytes, offsets in order, none missing or
       repeated.
   * - ``test_netconsole_long_input``
     - ``echo`` of 100 to 500 characters (several 128-byte input
       datagrams) prints the argument unchanged.
   * - ``test_netconsole_ctrl_c``
     - Ctrl-C stops a program waiting 60 s; the prompt returns within
       10 s and ``hello`` still runs.

``usb`` module
--------------

Source: ``ntfc/tests/usb/test_usb_xhci.py``. USB host stack on QEMU
``qemu-xhci`` (architecture page, USB host section),
sessions ``qemu-intel64-usb-xhci`` and ``qemu-armv8a-usb-xhci``.
Expectations from USB 2.0 (9.1.1, 11.23.2.1), xHCI 1.2 (4.3), USB MSC
BOT 1.0 with SBC-3 READ CAPACITY(10)/READ(10)/WRITE(10), HID 1.11
boot reports with the HID Usage Tables keyboard page, and NuttX
``keyboard.h`` / ``HIDMOUSE_XSCALE`` for the reported events.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_usb_cold_plug_nodes``
     - Keyboard, mouse and FT232R on root ports at boot give
       ``/dev/kbda``, ``/dev/mouse0`` and ``/dev/ttyUSB0``.
   * - ``test_usb_msc_capacity``
     - A hotplugged 6 MiB disk with 512- or 4096-byte logical blocks:
       ``stat()`` and ``fstat()`` of ``/dev/sd<x>`` give 6 MiB; the
       node goes away on unplug.
   * - ``test_usb_msc_read``
     - On a root port (SuperSpeed) and behind the hub (full speed),
       ``usbtl blk r`` reads the host-written pattern at aligned and
       unaligned offsets, across 64 KiB and up to 1 MiB per run.
   * - ``test_usb_msc_write``
     - On both ports, 300000 bytes written at an unaligned offset are
       in the image after unplug; all other bytes are unchanged.
   * - ``test_usb_msc_fat_persist``
     - ``mkfatfs``, a pattern file written and unmounted; the image has
       the boot sector signature; replugged on the hub, the file reads
       back unchanged.
   * - ``test_usb_msc_hotplug_cycles``
     - Five plug/unplug cycles: each gives one new ``/dev/sd<x>`` that
       reads the pattern, each unplug removes it.
   * - ``test_usb_kbd_events``
     - Typing ``a`` and Shift+``b`` gives press/release of ``'a'``
       then of ``'B'``.
   * - ``test_usb_mouse_reports``
     - Left button press/release gives button 1 down then up at the
       same position; a (+40, +30) move moves the position by (40, 30).
   * - ``test_usb_ft232r_echo``
     - ``sertl`` echoes 512 bytes on ``/dev/ttyUSB0`` sent over QEMU's
       ``usb-serial`` chardev, 32 bytes per echo, unchanged.
   * - ``test_usb_hid_root_unplug``
     - A keyboard or mouse plugged into a root port gets a node that
       goes away on unplug.
   * - ``test_usb_hub_kbd_hotplug``
     - A keyboard plugged in behind the hub gets a new node that
       delivers the events of ``test_usb_kbd_events`` and goes away
       on unplug.
   * - ``test_usb_hub_8_ports``
     - A disk on port 1 of an 8-port hub gets a ``/dev/sd<x>`` node.

``python`` module
-----------------

Source: ``ntfc/tests/python/test_python.py``. CPython
(``apps/interpreters/python``) on one node with QEMU user networking;
the host is ``10.0.2.2`` for the node. Sessions ``rv-virt-python`` and
``qemu-intel64-python``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_python_version``
     - ``python -c`` prints the major version ``3``.
   * - ``test_python_stdlib``
     - ``hashlib``, ``zlib``, ``base64``, ``struct``, ``math``, ``json``
       and ``re`` give the same results as on the host.
   * - ``test_python_exception``
     - ``1/0`` prints a ``ZeroDivisionError`` traceback; NSH answers
       afterwards.
   * - ``test_python_files``
     - A 1000-line file in ``/tmp`` is written, read back, listed and
       removed.
   * - ``test_python_script``
     - A script written with ``echo`` computes ``fib(90)`` and a sum.
   * - ``test_python_threads``
     - 4 threads increment a counter 1000 times each under a lock (4000);
       ``time.sleep(0.5)`` takes 0.45 to 1.5 s.
   * - ``test_python_thread_stack``
     - A thread serializes a 100-level nested list with ``json.dumps``
       (C recursion).
   * - ``test_python_thread_wakeup``
     - The main thread returns from ``time.sleep(0.3)`` while a worker
       thread busy-loops for 1.5 s, and joins it (no fatal error).
   * - ``test_python_socket_host``
     - A Python TCP client echoes 64 KiB with a host server intact.

``vsock`` module
----------------

Source: ``ntfc/tests/vsock/test_vsock.py``. One node with a QEMU
``vhost-vsock`` device (``guest-cid=`` in the QEMU arguments, unique on
the host) and ``nettl -V`` on the node; the host end is an ``AF_VSOCK``
socket in the test process (CID 2). Needs ``/dev/vhost-vsock`` on the
host. Sessions ``qemu-armv8a-vsock``, ``rv-virt-vsock`` and
``qemu-intel64-vsock`` (``vhost-vsock-pci``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_vsock_guest_connect_echo``
     - Node connects to the host, 64 KiB echo intact; the host sees the
       connection from the configured guest CID.
   * - ``test_vsock_host_connect_echo``
     - Host connects to the node server, 32 KiB lock-step echo intact;
       the node server sees end of stream and reports all bytes.
   * - ``test_vsock_host_bulk_flow_control``
     - Host sends 512 KiB without waiting for the echo; the echo is
       intact (credit-based flow control, no data dropped).
   * - ``test_vsock_guest_close_eof``
     - Node server writes 64 KiB and closes; the host reads exactly that
       data, then end of stream.
   * - ``test_vsock_host_connect_refused``
     - Host connect to a node port without listener is rejected at once
       (node sends ``VIRTIO_VSOCK_OP_RST``), no timeout.
   * - ``test_vsock_guest_connect_refused``
     - Node connect to a host port without listener fails with
       ``ECONNREFUSED``.
   * - ``test_vsock_reuseaddr_server``
     - Node server with ``SO_REUSEADDR`` (``nettl -V -s -A``) listens
       and echoes 4 KiB from the host.

``vhost`` module
----------------

Source: ``ntfc/tests/vhost/test_vhost_*.py``. Sessions
``qemu-armv8a-vhost-i2c`` and ``qemu-armv8a-vhost-spi``: node 1 exports
its I2C or SPI bus as a virtio device over shared memory, node 0 drives
it with the virtio driver. The exported bus is the emulated device of
``_vhost_user.py``. ``i2ctl``/``spitl`` run on node 0.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_vhost_i2c_registered``
     - Node 0 has ``/dev/i2c0``.
   * - ``test_vhost_i2c_write``
     - 1, 4 and 63 bytes: one bus request with the address and data;
       the EEPROM holds them.
   * - ``test_vhost_i2c_write_read``
     - Node 0 reads 1, 3 and 64 EEPROM bytes; the bus sees the write,
       then the read.
   * - ``test_vhost_i2c_zero_length``
     - One request of out and in header only.
   * - ``test_vhost_i2c_ten_bit_address``
     - Both requests carry the 10-bit ``addr`` encoding; the data is
       read back.
   * - ``test_vhost_i2c_error``
     - Write, read, write-read and zero-length to an address without a
       device fail on node 0; the next transfer passes.
   * - ``test_vhost_i2c_many_requests``
     - 36 requests through the 8-entry queue; every byte written is
       read back.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_vhost_spi_registered``
     - Node 0 has ``/dev/spi0``.
   * - ``test_vhost_spi_full_duplex``
     - 1, 5 and 64 bytes: sent bytes reach the bus and are read back.
   * - ``test_vhost_spi_half_duplex``
     - A write sends without receiving, a read the reverse.
   * - ``test_vhost_spi_mode``
     - Modes 0-3: chip select 1, 16-bit words, 2 MHz and CPHA/CPOL
       reach the bus.
   * - ``test_vhost_spi_two_transfers``
     - Both transfers reach the bus in order, ``cs_change`` 1 on the
       first.
   * - ``test_vhost_spi_transfer_error``
     - A transfer the bus fails with ``TRANS_ERR`` fails on node 0;
       the next passes.
   * - ``test_vhost_spi_bad_chip_select``
     - Chip select 3 of 2 fails and nothing is sent.
   * - ``test_vhost_spi_bad_word_size``
     - 12-bit words on an 8/16-bit bus fail and nothing is sent.

``rpmsg`` module
----------------

Source: ``ntfc/tests/rpmsg/test_rpmsg_*.py``. Session
``qemu-armv8a-rpmsg``: two QEMU nodes share an ivshmem region (rptun,
node 0 master ``server``, node 1 ``proxy``). Socket tests run
``rpsocktl`` (``apps/rpsocktl``), server on node 0, client on node 1.
Node 1 mounts node 0's ``/tmp/rfs`` at ``/mnt/rfs`` (rpmsgfs); file
tests run ``fstl`` on both sides. Node 1 logs through
``SYSLOG_RPMSG``, node 0 prints the log on its console.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_rpsock_errno``
     - Without a peer: listen() of a datagram socket ``EOPNOTSUPP``,
       of an unbound socket ``EDESTADDRREQ``; listen() with backlog 0
       succeeds; accept() of a socket not listening ``EINVAL``; recv(),
       send(), getpeername(), shutdown() unconnected ``ENOTCONN``.
   * - ``test_rpsock_eof_after_close``
     - Server sends 1000 bytes and closes; the client reads them all,
       then 0, waiting in recv() for them (``blocked``) or reading once
       both arrived (``queued``).
   * - ``test_rpsock_eof_after_shutdown``
     - As above with shutdown(``SHUT_WR``) instead of close().
   * - ``test_rpsock_select_eof``
     - Once recv() has returned 0 after the peer's
       shutdown(``SHUT_WR``), select() reports the socket readable.
   * - ``test_rpsock_select_listen``
     - select() reports the listening socket readable once a client
       connected.
   * - ``test_rpsock_readv``
     - readv() into 40 + 60 byte buffers returns the 100 bytes sent, in
       order.
   * - ``test_rpsock_peer_address``
     - Client getpeername(): ``AF_RPMSG``, server CPU and name; accept()
       and getpeername() on the server: client CPU.
   * - ``test_rpsock_connect_twice``
     - A second connect() fails with ``EISCONN``.
   * - ``test_rpsock_send_after_shutdown``
     - send() after shutdown(``SHUT_WR``) fails with ``EPIPE``.
   * - ``test_rpsock_connect_refused``
     - connect() to a name nobody listens on fails with
       ``ECONNREFUSED``.
   * - ``test_rpsock_dgram_boundaries``
     - Datagrams of 1 to 1000 bytes are each echoed whole, one per
       recv().
   * - ``test_rpsock_dgram_truncate``
     - A 200-byte datagram read into 50 bytes returns 50 with
       ``MSG_TRUNC``; the next datagram arrives whole.
   * - ``test_rpsock_dgram_too_long``
     - A 64 KiB datagram is sent whole or fails with ``EMSGSIZE``; a
       small one still gets through.
   * - ``test_rpsock_nonblock_connect``
     - A non-blocking connect() returns ``EINPROGRESS``, poll() reports
       ``POLLOUT``, ``SO_ERROR`` is 0 and a byte is echoed.
   * - ``test_rpsock_nonblock_connect_refused``
     - A non-blocking connect() to a name nobody listens on: poll()
       returns and ``SO_ERROR`` is ``ECONNREFUSED``.
   * - ``test_rpsock_transfer_integrity``
     - 64 KiB and 1 MiB sent while their echo is received: every byte
       arrives once, in order, both ways.
   * - ``test_rpsock_flow_control``
     - The server does not read for 3 s: non-blocking send() fails with
       ``EAGAIN``, no ``POLLOUT`` until the server reads; the server
       receives every byte sent.
   * - ``test_rpsock_recv_timeout``
     - recv() without data fails with ``EAGAIN`` after a 1 s
       ``SO_RCVTIMEO``.
   * - ``test_rpsock_send_timeout``
     - With a 1 s ``SO_SNDTIMEO`` and a server that does not read,
       send() returns a partial count, the next one fails with
       ``EAGAIN`` after 1 s; the server receives the partial count.
   * - ``test_rpsock_concurrent_connections``
     - Four sockets connected to one listener before it accepts each
       get their own 500 bytes echoed.
   * - ``test_rpmsg_procfs_cpus``
     - ``/proc/rpmsg`` of each node lists its own CPU and the other
       node's.
   * - ``test_rptun_stop_ends_peer_connection``
     - ``rptun stop`` on node 0 ends the recv() of a connected socket on
       node 1 (0 or ``ECONNRESET``); its send() then fails (``EPIPE`` or
       ``ECONNRESET``).
   * - ``test_rpmsgfs_client_to_server``
     - 200003 bytes written on node 1 verify on node 0.
   * - ``test_rpmsgfs_server_to_client``
     - 150001 bytes written on node 0 verify on node 1.
   * - ``test_rpmsgfs_pread_pwrite``
     - ``fstl pio`` passes on node 1.
   * - ``test_rpmsgfs_append``
     - ``fstl append`` passes; node 0 reads the 1500 bytes.
   * - ``test_rpmsgfs_truncate``
     - ``fstl trunc`` passes; node 0 sees size 0.
   * - ``test_rpmsgfs_extend_after_seek``
     - ``fstl extend`` passes (hole reads as zeros).
   * - ``test_rpmsgfs_readv_writev``
     - ``fstl iov`` passes.
   * - ``test_rpmsgfs_fsync``
     - ``fstl sync`` passes; node 0 reads the data.
   * - ``test_rpmsgfs_stat_fields``
     - Size, mode, mtime and atime from node 1 equal node 0's; utime()
       from node 1 is seen on node 0.
   * - ``test_rpmsgfs_statfs``
     - Block size, block and file counts equal node 0's.
   * - ``test_rpmsgfs_readdir``
     - ``fstl ls`` lists the four entries node 0 made.
   * - ``test_rpmsgfs_rename_unlink``
     - rename() and unlink() on node 1 change node 0's directory; the
       data moves with the name.
   * - ``test_rpmsgfs_nested_dirs``
     - A file 12 directories deep, written on node 1, verifies on
       node 0.
   * - ``test_rpmsgfs_concurrent_threads``
     - ``fstl conc`` with four threads passes.
   * - ``test_rpmsgfs_errno``
     - Failing calls (missing file, existing name, non-empty directory,
       file/directory mismatch, rename into itself, wrong access mode)
       return the POSIX errno; node 0's files are unchanged.
   * - ``test_syslog_rpmsg_lines``
     - Five lines written to ``/dev/log`` on node 1 show up once each,
       in order, on node 0.
   * - ``test_syslog_rpmsg_burst``
     - 40 lines (2000 bytes) written to ``/dev/log`` at once show up on
       node 0 in order and intact.

``input`` module
----------------

Source: ``ntfc/tests/input/test_virtio_input.py``. One node with QEMU
virtio input devices; the test injects events with QMP
``input-send-event`` (one command is one device update) on the
``-qmp unix:`` socket of the product, and ``inputtl`` on the node prints
the reports it reads. Sessions ``qemu-armv8a-virtio-input``,
``rv-virt-virtio-input`` and ``qemu-intel64-virtio-input`` (keyboard and
mouse), ``qemu-armv8a-virtio-input-tablet``,
``rv-virt-virtio-input-tablet`` and ``qemu-intel64-virtio-input-tablet``
(keyboard and tablet), all with defconfig ``virtio-input`` (PCI devices
on ``qemu-intel64``); a mouse or tablet test is skipped
without that device.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_input_registered``
     - ``/dev`` has ``kbd0`` and ``mouse0`` or ``input0`` for the
       mouse or tablet.
   * - ``test_virtio_input_key_press_release``
     - ``a`` press and release give ``KEYBOARD_PRESS`` and
       ``KEYBOARD_RELEASE`` with code ``'a'``.
   * - ``test_virtio_input_special_key``
     - Up arrow gives ``KEYBOARD_SPECPRESS``/``KEYBOARD_SPECREL`` with
       ``KEYCODE_UP``.
   * - ``test_virtio_input_bracket_keys``
     - The ``[`` and ``]`` keys give codes ``'['`` and ``']'``.
   * - ``test_virtio_input_keys_one_update``
     - Two keys pressed (then released) in one update give two press
       (then two release) events.
   * - ``test_virtio_input_mouse_motion_button``
     - Motion (10, -5) with left button down gives one report with
       ``MOUSE_BUTTON_1`` and that motion; the release gives buttons 0,
       no motion.
   * - ``test_virtio_input_tablet_touch``
     - Touch, move, release give ``TOUCH_DOWN``, ``TOUCH_MOVE`` (with
       the absolute positions) and ``TOUCH_UP`` (ID valid, no position).

``sound`` module
----------------

Source: ``ntfc/tests/sound/test_virtio_snd.py``. One node with a QEMU
``virtio-sound`` device (one output, one input stream:
``/dev/audio/pcm0p``, ``/dev/audio/pcm0c``); ``sndtl`` on the node uses
the audio ioctls. Sessions ``qemu-armv8a-virtio-snd``,
``rv-virt-virtio-snd`` and ``qemu-intel64-virtio-snd``: ``wav`` audiodev
with the mixing engine off, so QEMU appends the raw played bytes to a
file the test reads; each stream starts with a marker and is followed
by a filler stream. Sessions ``qemu-armv8a-virtio-snd-capture``,
``rv-virt-virtio-snd-capture`` and ``qemu-intel64-virtio-snd-capture``:
``none`` audiodev, the input stream records silence in real time. All
use defconfig ``virtio-snd`` (``virtio-sound-pci`` on ``qemu-intel64``);
tests that need the other audiodev are skipped.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_snd_registered``
     - ``/dev/audio`` has ``pcm0p`` and ``pcm0c``.
   * - ``test_virtio_snd_stream_directions``
     - ``AUDIOIOC_GETCAPS`` reports ``AUDIO_TYPE_OUTPUT`` for ``pcm0p``
       and ``AUDIO_TYPE_INPUT`` for ``pcm0c``.
   * - ``test_virtio_snd_caps_rates``
     - After a 48 kHz stream played, the output rates include
       ``AUDIO_SAMP_RATE_48K``.
   * - ``test_virtio_snd_play_periods``
     - Three full buffers at 8 kHz/1 ch/8 bit, 22.05 kHz/1/16,
       44.1 kHz/2/16 and 48 kHz/2/32 reach the device byte-exact.
   * - ``test_virtio_snd_play_end_of_stream``
     - Two and a half buffers reach the device exactly, without the
       unused end of the last buffer.
   * - ``test_virtio_snd_play_pause_resume``
     - Six buffers with a 300 ms pause after two reach the device
       byte-exact.
   * - ``test_virtio_snd_play_again``
     - Two streams played one after the other both reach the device
       byte-exact.
   * - ``test_virtio_snd_capture_full_buffers``
     - Three captured buffers, pre-filled with 0xff, come back full of
       silence (every byte 0).
   * - ``test_virtio_snd_capture_rate``
     - 16000 bytes at 8 kHz mono 16 bit take 0.75 to 1.6 s.

``virtio`` module
-----------------

Source: ``ntfc/tests/virtio/test_virtio_status.py``. After boot the
test lists the node's virtio devices with QMP ``x-query-virtio`` and
reads each one's device status and guest features with
``x-query-virtio-status``; the transport and interface come from the
device's ``parent_bus`` owner (``virtio-mmio`` ``force-legacy``, virtio
PCI ``disable-modern``). Per VIRTIO 1.2 (2.1.1, 3.1, 6.1). A test
without a device of its kind is skipped. Sessions:

- ``qemu-intel64-virtio-status``: three net devices on PCI
  (transitional, legacy, modern), defconfig ``router``.
- ``rv-virt-virtio-status``, ``rv-virt64-virtio-status``: net, blk and
  rng on modern virtio-mmio, defconfigs ``ip-pair-node0`` and
  ``ip-pair64-node0``.
- ``qemu-armv8a-virtio-status``: net, blk, rng on modern virtio-mmio,
  rng on PCI (transitional and legacy), defconfig ``ip-pair-node0``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_mmio_status``
     - Every modern virtio-mmio device has exactly ACKNOWLEDGE, DRIVER,
       FEATURES_OK and DRIVER_OK set.
   * - ``test_virtio_mmio_version_1``
     - Every modern virtio-mmio device has ``VIRTIO_F_VERSION_1`` in
       its guest features.
   * - ``test_virtio_pci_modern_status``
     - As ``test_virtio_mmio_status`` for virtio PCI devices with the
       modern interface.
   * - ``test_virtio_pci_modern_version_1``
     - As ``test_virtio_mmio_version_1`` for virtio PCI devices with the
       modern interface.
   * - ``test_virtio_pci_legacy_status``
     - Every legacy-only virtio PCI device has exactly ACKNOWLEDGE,
       DRIVER and DRIVER_OK set (no FEATURES_OK on the legacy
       interface).

``gpu`` module
--------------

Source: ``ntfc/tests/gpu/test_virtio_gpu.py``. One node with a 320x240
QEMU ``virtio-gpu`` device (``/dev/fb0``); ``fbtl`` on the node draws
through the framebuffer interface and the test reads the display with
QMP ``screendump``. Sessions ``qemu-armv8a-virtio-gpu`` and
``rv-virt-virtio-gpu``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_gpu_display_info``
     - ``FBIOGET_VIDEOINFO`` gives 320x240; stride and ``fblen`` cover
       the virtual frames.
   * - ``test_virtio_gpu_screen_size``
     - The screendump is 320x240.
   * - ``test_virtio_gpu_fill_mmap``
     - A red rectangle drawn through ``mmap()`` and ``FBIO_UPDATE``
       shows exactly, its surroundings stay black.
   * - ``test_virtio_gpu_fill_write``
     - A green rectangle drawn with ``lseek()``/``write()`` shows
       exactly in the bottom right corner.
   * - ``test_virtio_gpu_pan_display``
     - ``FBIOPAN_DISPLAY`` to the second frame shows its blue fill,
       back to 0 shows the first frame again.

``virtiortc`` module
--------------------

Source: ``ntfc/tests/virtiortc/test_virtio_rtc.py``. One node with a
VIRTIO RTC device served by ``_vhost_user.py`` (see :doc:`architecture`);
each test gives the device a plan (features, clocks, answer status) and
reboots the node. The system time (``date +%s``) comes from a clock when
it is within 5 s of the clock's reading. Clocks start years apart:
UTC-like 2031, TAI 2032, monotonic 2033, others 2035. Sessions:
``qemu-armv8a-virtio-rtc`` and ``qemu-intel64-virtio-rtc`` (PCI device).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_rtc_alarmq``
     - ``alarm``: ``VIRTIO_RTC_F_ALARM`` accepted, the alarmq set up
       with buffers that are all device-writable and at least 16 bytes.
       ``no-alarm``: not accepted, no alarmq.
   * - ``test_virtio_rtc_requests``
     - Every request has zero reserved fields, room for its response and
       the answer OK.
   * - ``test_virtio_rtc_time``
     - ``utc``, ``utc-smeared``, ``utc-maybe-smeared``: the only clock is
       read and gives the system time.
   * - ``test_virtio_rtc_clock_choice``
     - TAI, monotonic and vendor clocks next to one UTC clock: only the
       UTC clock is read and gives the system time; every clock id is
       below the number of clocks.
   * - ``test_virtio_rtc_no_utc_clock``
     - No clock, or only a TAI, monotonic or vendor clock: no clock id
       at or above the number of clocks, the system time comes from no
       clock.
   * - ``test_virtio_rtc_error_status``
     - Each failed status for the configuration (no further request),
       the capabilities of clock 0 of two UTC clocks (only clock 1 read,
       system time from it) or the only reading (system time not from
       it).
   * - ``test_virtio_rtc_reserved_ignored``
     - Reserved bytes 0xff and all ``flags`` bits set: the system time
       still comes from the clock.
   * - ``test_virtio_rtc_time_range``
     - A clock reading January 1, 2300 gives that system time.

``i2c``, ``gpio``, ``spi`` and ``rpmb`` modules
-----------------------------------------------

Sources: ``ntfc/tests/i2c/test_virtio_i2c.py``,
``ntfc/tests/gpio/test_virtio_gpio.py``,
``ntfc/tests/spi/test_virtio_spi.py``,
``ntfc/tests/rpmb/test_virtio_rpmb.py``. One node with a QEMU vhost-user
device served by ``ntfc/tests/_vhost_user.py`` (see
:doc:`architecture`), which logs every request it gets; the tests read
the log and the device state over its control socket. Sessions
``<target>-virtio-i2c``, ``-virtio-gpio``, ``-virtio-spi`` and
``-virtio-rpmb`` for ``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64``
(PCI devices on ``qemu-intel64``): ``qemu-armv8a-virtio-i2c``,
``qemu-armv8a-virtio-gpio``, ``qemu-armv8a-virtio-spi``,
``qemu-armv8a-virtio-rpmb``, ``rv-virt-virtio-i2c``,
``rv-virt-virtio-gpio``, ``rv-virt-virtio-spi``, ``rv-virt-virtio-rpmb``,
``qemu-intel64-virtio-i2c``, ``qemu-intel64-virtio-gpio``,
``qemu-intel64-virtio-spi`` and ``qemu-intel64-virtio-rpmb``.

I2C: EEPROMs (256 bytes, first written byte is the word address) at
0x50 and 10-bit 0x2a5, nothing at 0x51; ``i2ctl`` sends one
``I2CIOC_TRANSFER``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_i2c_registered``
     - ``/dev`` has ``i2c0``.
   * - ``test_virtio_i2c_write``
     - One write request, ``addr`` 0x50 << 1, no flags, header and
       buffer readable; the EEPROM holds the four bytes.
   * - ``test_virtio_i2c_write_read``
     - Write then read: first request ``FAIL_NEXT``, second ``M_RD``
       with a 3-byte writable buffer; the node reads the EEPROM bytes.
   * - ``test_virtio_i2c_zero_length``
     - A zero-length write is sent as out and in header only, and
       succeeds.
   * - ``test_virtio_i2c_ten_bit_address``
     - Both requests carry the 10-bit ``addr`` encoding of 0x2a5; the
       node reads that EEPROM.
   * - ``test_virtio_i2c_absent_device``
     - A write to 0x51 fails with an errno; a following write to 0x50
       succeeds.
   * - ``test_virtio_i2c_after_failed_group``
     - After a failed write-read to 0x51, a write-read to 0x50 succeeds.

GPIO: eight lines with interrupts; the test drives the input levels.
``gpiotl -r 8`` registers them as ``/dev/gpio0..7`` once per session.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_gpio_output``
     - ``GPIOC_WRITE`` 1, then 0 on an output: the device line is an
       output with value 1, then 0.
   * - ``test_virtio_gpio_input``
     - ``GPIOC_READ`` returns the driven level, 1 then 0.
   * - ``test_virtio_gpio_irq_rising``
     - Two rising edges give two signals; trigger type rising.
   * - ``test_virtio_gpio_irq_falling``
     - Two falling edges give two signals; trigger type falling.
   * - ``test_virtio_gpio_irq_both``
     - Four edges give four signals; trigger type both.
   * - ``test_virtio_gpio_irq_level_high``
     - A line held high gives three signals; trigger type level high.
   * - ``test_virtio_gpio_irq_disabled_after_use``
     - After unregistering, the line's trigger type is none and no
       eventq buffer is queued for it.

SPI: two chip selects, 8/16-bit words, modes 0-3, 10 MHz maximum,
MISO wired to MOSI; ``spitl`` sends one ``SPIIOC_TRANSFER``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_spi_registered``
     - ``/dev`` has ``spi0``.
   * - ``test_virtio_spi_full_duplex``
     - The node reads back its five bytes; one request of head, tx, rx
       (same length) and result.
   * - ``test_virtio_spi_half_duplex_write``
     - One request of head, tx and result.
   * - ``test_virtio_spi_half_duplex_read``
     - One request of head, rx and result; the node reads the device
       bytes.
   * - ``test_virtio_spi_transfer_params``
     - The head carries chip select 1, 16-bit words, CPHA and CPOL,
       2 MHz.
   * - ``test_virtio_spi_freq_limit``
     - A 20 MHz request is sent at no more than 10 MHz and succeeds.
   * - ``test_virtio_spi_deselect_between``
     - Two transfers deselected between: the first has ``cs_change`` 1.
   * - ``test_virtio_spi_keep_cs_between``
     - Two transfers kept selected between: the first has ``cs_change``
       0.

RPMB: 256 KiB, 256-byte half sectors; each test starts from a
factory-new device (no key, write counter 0). The test computes the
MACs (HMAC-SHA256, key ``00 01 .. 1f``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_rpmb_registered``
     - ``/dev`` has ``rpmb``.
   * - ``test_virtio_rpmb_counter_without_key``
     - Get write counter answers ``NO_AUTH_KEY``; one 512-byte request
       frame, one 512-byte response.
   * - ``test_virtio_rpmb_program_key``
     - Program key with result read answers OK; the device holds the
       key; two request frames, one response.
   * - ``test_virtio_rpmb_write_counter``
     - Counter 0, the nonce echoed, a valid response MAC.
   * - ``test_virtio_rpmb_authenticated_write``
     - The write answers OK with a valid MAC; the device holds the data,
       write counter 1.
   * - ``test_virtio_rpmb_write_bad_mac``
     - A corrupted MAC answers ``AUTH_FAILURE``; data and counter
       unchanged.
   * - ``test_virtio_rpmb_authenticated_read``
     - A written half sector reads back with its address, the nonce and
       a valid MAC.
   * - ``test_virtio_rpmb_ext_csd``
     - ``MMC_IOC_CMD`` SEND_EXT_CSD: RPMB_SIZE_MULT (byte 168) is the
       device ``capacity``, REL_WR_SEC_C (byte 222) its ``max_wr_cnt``;
       all 512 bytes are set.

``virtio`` module
-----------------

Sources: ``ntfc/tests/virtio/test_virtio_blk.py``,
``ntfc/tests/virtio/test_virtio_rng.py``. One node with four virtio-blk
disks and two virtio-rng devices whose host files the tests read and
write (see :doc:`architecture`); ``fstl`` does the I/O on the raw device
nodes. Sessions: ``qemu-armv8a-virtio-blk-rng``,
``rv-virt-virtio-blk-rng`` and ``qemu-intel64-virtio-blk-rng`` (PCI
devices on ``qemu-intel64``).

Block devices: ``data`` (plain), ``ro`` (read-only), ``err`` (QEMU fails
reads of sector 100, writes of sector 200 and every flush) and ``blk4k``
(4096-byte logical blocks), told apart by a label in their first bytes.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_blk_capacity``
     - ``data``, ``blk4k``: ``BIOC_GEOMETRY`` sectors times sector size
       is the image size; the last 512 bytes read as written on the
       host.
   * - ``test_virtio_blk_read_only_write``
     - A write to ``ro`` fails, the image is unchanged, the device
       still reads.
   * - ``test_virtio_blk_read_only_geometry``
     - ``ro`` is not write-enabled in ``BIOC_GEOMETRY`` (``data`` is)
       and ``open()`` for writing fails with ``EACCES``.
   * - ``test_virtio_blk_read_error``
     - ``pread()`` of the failing sector gives ``EIO``, of its
       neighbours the image content; a read across it gives ``EIO`` or
       only the bytes before it.
   * - ``test_virtio_blk_write_error``
     - ``pwrite()`` of the failing sector gives ``EIO`` and leaves the
       image as it was; the next sector is written.
   * - ``test_virtio_blk_flush``
     - Write and ``fsync()``: OK on ``data`` with the bytes in the
       image; ``EIO`` from ``fsync()`` on ``err``.

Entropy devices: each hands out the bytes of a host file in order; one
is rate limited to 64 bytes per 100 ms. ``fstl rand`` reports every
``read()``: length, checksum, first bytes.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_rng_read_sizes``
     - ``read()`` of 1, 7, 16, 512, 4096 and 65536 bytes returns 1 to
       that many bytes, a run of the host file; the buffer behind them
       is unchanged.
   * - ``test_virtio_rng_partial_buffer``
     - Rate limited device, 1024-byte buffers: every ``read()`` returns
       at most 64 bytes, a later run of the host file each time.
   * - ``test_virtio_rng_two_readers``
     - Two threads, six ``read()`` calls each on the rate limited
       device: every call returns its own run of the host file, later
       runs with later calls of a thread.

``fuse`` module
---------------

Sessions: ``sim-fuse``, ``qemu-armv8a-fuse``, ``qemu-armv8a-fuse-knsh``
(kernel build), ``qemu-intel64-fuse`` and ``rv-virt-fuse``.

Source: ``ntfc/tests/fuse/test_fuse_dev.py``. ``fusetl`` is the FUSE
server over ``/dev/fuse`` (see :doc:`architecture`).

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_fuse_basic``
     - Files, directory, hard and symbolic link made through the server hold what was written; ``readdir`` types; ``statfs`` reports the server numbers and ``FUSE_SUPER_MAGIC``.
   * - ``test_fuse_init``
     - ``FUSE_INIT`` (major 7) comes first; with its reply delayed no other request is queued and a ``stat`` completes after it.
   * - ``test_fuse_header``
     - A request carries the length read, the pid, uid and gid of the caller.
   * - ``test_fuse_errors``
     - The error of a reply is the ``errno`` of open, create, mkdir, unlink, rename, stat, statfs, write, read, fstat and fsync.
   * - ``test_fuse_umask``
     - New files and directories have the umask applied.
   * - ``test_fuse_excl``
     - ``O_CREAT | O_EXCL`` on an existing file: ``EEXIST``.
   * - ``test_fuse_release``
     - A dup'ed descriptor sends one ``FUSE_RELEASE``, after both closes.
   * - ``test_fuse_nonblock``
     - Non-blocking ``/dev/fuse``: ``POLLIN`` while a request is queued, ``EAGAIN`` without one, ``ENODEV`` after ``umount``.
   * - ``test_fuse_bad_reply``
     - A reply with an unknown unique id or shorter than the header is refused.
   * - ``test_fuse_notify``
     - ``FUSE_NOTIFY_INVAL_INODE`` is accepted.
   * - ``test_fuse_server_dies``
     - When the server closes the device the waiting and later requests fail with ``ENOTCONN``/``ECONNABORTED``; ``umount`` works.
   * - ``test_fuse_poll_notify``
     - ``poll`` times out while nothing is ready and returns ``POLLIN`` after ``FUSE_NOTIFY_POLL``.
   * - ``test_fuse_poll_ready``
     - ``poll`` returns at once what the server reports ready.
   * - ``test_fuse_ioctl``
     - A ``_IOWR`` ioctl reaches the server with its data and returns the answer.
   * - ``test_fuse_old_minor``
     - A server replying protocol 7.22 (24 byte INIT reply) works.
   * - ``test_fuse_fsync_enosys``
     - ``fsync`` succeeds when the server answers ``ENOSYS``.
   * - ``test_fuse_flush_on_close``
     - Two closes of a dup'ed descriptor send two ``FUSE_FLUSH``.
   * - ``test_fuse_forget``
     - An unlinked, closed file gets ``FUSE_FORGET`` for all its lookups.
   * - ``test_fuse_create_enosys``
     - Without ``FUSE_CREATE``, ``open(O_CREAT)`` uses ``MKNOD`` and ``OPEN``.
   * - ``test_fuse_o_trunc``
     - ``O_TRUNC`` empties a file of a server without ``FUSE_ATOMIC_O_TRUNC``.
   * - ``test_fuse_eperm_unmounted``
     - ``read`` of ``/dev/fuse`` before a mount: ``EPERM``.
   * - ``test_fuse_reply_length``
     - A reply whose header length differs from the written size: ``EINVAL``.
   * - ``test_fuse_notify_unknown``
     - An unknown notification code: ``EINVAL``.
   * - ``test_fuse_poll_events``
     - After a notification ``poll`` reports only what the server says is ready.
   * - ``test_fuse_poll_enosys``
     - A file of a server without ``FUSE_POLL`` polls readable and writable.
   * - ``test_fuse_ioctl_direction``
     - ``_IOW`` sends no output buffer, ``_IOR`` no input.
   * - ``test_fuse_serve_data``
     - ``fstl`` writes and verifies a file of ``fusetl serve``.
   * - ``test_fuse_serve_threads``
     - Four ``fstl`` threads write and read back their files.
   * - ``test_fuse_serve_shell``
     - NSH ``mkdir``, ``echo``, ``cat``, ``mv``, ``ls``, ``rm``, ``rmdir``.

Source: ``ntfc/tests/fuse/test_virtiofs.py``, QEMU only. ``virtiofsd``
serves two host directories over virtio-fs; the first is mounted at
``/mnt/vfs``.

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_virtiofs_mount_umount``
     - Three times ``umount``/``mount``; a host file reads back.
   * - ``test_virtiofs_two_devices``
     - Two devices mount by tag in either order, each with its own files.
   * - ``test_virtiofs_wrong_tag``
     - Mounting an unknown tag: ``EINVAL``; the other share keeps working.
   * - ``test_virtiofs_statfs``
     - ``statfs`` matches the host and reports ``FUSE_SUPER_MAGIC``.
   * - ``test_virtiofs_shell_text``
     - ``echo``/``cat`` text is the same on both sides.
   * - ``test_virtiofs_node_to_host``
     - 1 byte, 4 KiB and 5 MiB written by the node match on the host.
   * - ``test_virtiofs_host_to_node``
     - Host data, also rewritten, reads back on the node.
   * - ``test_virtiofs_file_ops``
     - ``fstl trunc`` and ``iov``.
   * - ``test_virtiofs_file_position``
     - ``fstl pio`` and ``extend``, which check the file position.
   * - ``test_virtiofs_shell_append``
     - ``>>`` appends on the host.
   * - ``test_virtiofs_concurrent``
     - Eight threads write their own files.
   * - ``test_virtiofs_sync``
     - ``fsync`` succeeds.
   * - ``test_virtiofs_stat``
     - Size, mode, times, links and owner match the host.
   * - ``test_virtiofs_chmod``
     - ``chmod`` changes the host mode.
   * - ``test_virtiofs_utime``
     - ``utimens`` changes the host times.
   * - ``test_virtiofs_host_changes``
     - Host create, rename and removal are seen at once.
   * - ``test_virtiofs_mkdir_rename_remove``
     - ``mkdir``, directory rename, ``rm`` and ``rmdir`` happen on the host.
   * - ``test_virtiofs_errno``
     - ``ENOENT``, ``EEXIST``, ``ENOTDIR``, ``EISDIR``.
   * - ``test_virtiofs_readdir``
     - 300 entries are each listed once.
   * - ``test_virtiofs_readdir_ino``
     - ``d_ino`` equals ``st_ino``.
   * - ``test_virtiofs_readdir_long_name``
     - Host names longer than ``NAME_MAX`` hide no other entry.
   * - ``test_virtiofs_deep_path``
     - A file 14 directories deep.
   * - ``test_virtiofs_path``
     - ``F_GETPATH`` returns the path opened.
   * - ``test_virtiofs_symlink``
     - ``symlink`` makes a host link; ``readlink``, open and ``unlink`` use it.
   * - ``test_virtiofs_host_symlink``
     - Relative host links to a file, a directory and a link are followed.
   * - ``test_virtiofs_symlink_dotdot``
     - A host link to ``../top`` is followed.
   * - ``test_virtiofs_absolute_symlink``
     - A link with an absolute target is followed.
   * - ``test_virtiofs_hardlink``
     - ``ln`` gives a second name of the same inode.
   * - ``test_virtiofs_unlink_open``
     - An unlinked file stays readable through its descriptor.
   * - ``test_virtiofs_seek_cur``
     - ``lseek(SEEK_CUR)`` is relative to the file position.
   * - ``test_virtiofs_poll_regular``
     - A regular file polls readable and writable.
   * - ``test_virtiofs_unlink_frees_space``
     - Removed, closed files are not held open by the host server.

``fs`` module
-------------

Source: ``ntfc/tests/fs/test_fs_v9fs.py``. One node mounts the host
directory ``build/v9fs/<target>-<scenario>`` over virtio 9P (mount tag
``tlshare``) at ``/mnt/v9fs`` (see :doc:`architecture`). Each test gets
an empty directory ``tl/t<hash>`` created on the host and checks file
contents, names and modes on the host directly. Data is the ``fstl``
pattern; ``bin/`` holds the loadable programs ``elftl``, ``elfsym`` and
``elfproc`` of the build and is in the node's ``PATH``. Sessions:
``qemu-armv8a-v9fs``, ``rv-virt-v9fs``, ``rv-virt64-v9fs``,
``qemu-intel64-v9fs`` (flat builds), ``qemu-armv8a-v9fs-knsh``,
``rv-virt64-v9fs-knsh`` and ``qemu-intel64-v9fs-knsh``
(kernel builds, every program a file on 9P).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_v9fs_mount_umount``
     - After ``umount`` the share is not listed by ``mount``; after
       ``mount -t v9fs -o trans=virtio,tag=tlshare`` a host file reads
       back.
   * - ``test_v9fs_mount_options``
     - Mount succeeds with the tag first, in the middle (``msize=16384``
       after it), last, followed by a trailing comma, and with
       ``uname=``/``aname=``; a host file reads back and 200000 bytes
       written by the node match on the host.
   * - ``test_v9fs_mount_bad_options``
     - No tag (``no-tag``) or an unknown ``trans=`` (``unknown-trans``):
       ``EINVAL``; the share stays mounted.
   * - ``test_v9fs_mount_long_uname``
     - The share mounts with a 40-character ``uname=`` (a 9P string has
       a 16-bit length) and a host file reads back.
   * - ``test_v9fs_mount_busy_tag``
     - Mounting the mounted tag again fails with ``EBUSY``; the share
       stays usable (``use``) and unmounts and mounts again
       (``remount``).
   * - ``test_v9fs_mount_wrong_tag``
     - Mounting an unknown tag fails with ``ENOENT``, with the share
       mounted (``mounted``) or unmounted before and mounted after
       (``unmounted``); 100000 bytes written by the node then match on
       the host.
   * - ``test_v9fs_shell_text``
     - ``echo`` from NSH and ``cat`` of a host file give the same text
       on both sides.
   * - ``test_v9fs_write_small``
     - 1000 bytes written by the node match on the host and read back.
   * - ``test_v9fs_large_node_to_host``
     - 5 MiB written by the node (64 KiB writes) match on the host and
       read back.
   * - ``test_v9fs_large_host_to_node``
     - 5 MiB + 4099 bytes written by the host read back on the node
       (20000-byte reads).
   * - ``test_v9fs_append_reopen``
     - 3000 bytes, then 5000 more with ``O_APPEND``: the host file is
       the 8000-byte pattern.
   * - ``test_v9fs_pread_pwrite``
     - ``fstl pio``: ``pread``/``pwrite`` leave the offset alone,
       ``lseek`` ``SEEK_SET``/``CUR``/``END``, a read past the end
       returns 0, a write past the end leaves a zero-filled hole; the
       host file matches.
   * - ``test_v9fs_lseek_negative``
     - ``lseek(fd, -1, SEEK_SET)`` fails with ``EINVAL``.
   * - ``test_v9fs_truncate``
     - ``ftruncate`` shrinks (data kept) and extends (zeros),
       ``truncate()`` sets the size, ``O_TRUNC`` empties the file.
   * - ``test_v9fs_append``
     - With ``O_APPEND``, a write after ``lseek(fd, 0, SEEK_SET)`` lands
       at the end and leaves the offset at the new end.
   * - ``test_v9fs_fsync``
     - ``fsync``/``fdatasync`` succeed on a written and on a read-only
       descriptor; the host sees the 64 KiB.
   * - ``test_v9fs_mkdir_rmdir``
     - Directories made and removed from NSH appear and disappear on
       the host.
   * - ``test_v9fs_nested_dirs``
     - 12 nested directories with a 1000-byte file at the bottom (16
       path elements below the mount point); the host file matches.
   * - ``test_v9fs_deep_path``
     - Same with 14 nested directories (18 path elements).
   * - ``test_v9fs_rename_file``
     - ``mv`` renames a file; data and ``st_ino`` are unchanged.
   * - ``test_v9fs_rename_dir``
     - ``rename()`` moves a directory with contents into another one.
   * - ``test_v9fs_rename_replace``
     - ``rename()`` onto an existing file replaces it.
   * - ``test_v9fs_rename_hardlink``
     - Two host hard links have the same ``st_ino``; ``rename()`` from
       one to the other succeeds and keeps both.
   * - ``test_v9fs_unlink``
     - ``rm`` removes the host file.
   * - ``test_v9fs_readdir_large``
     - ``fstl ls`` of 600 host files: each listed once, ``d_ino`` equals
       ``st_ino``, the end is ``NULL`` with ``errno`` 0 (also when read
       again), ``rewinddir`` lists the same count.
   * - ``test_v9fs_readdir_entries``
     - A file, a directory and a symlink are listed with their types
       (8, 4, 10), the file size and three different non-zero
       ``d_ino``.
   * - ``test_v9fs_inode_numbers``
     - ``st_ino`` is the same for ``stat``, ``stat`` again and
       ``fstat``, differs between files and directories, and is shared
       by hard links.
   * - ``test_v9fs_stat_fields``
     - ``stat`` size, mode, mtime, atime, link count, uid and gid equal
       the host's; the directory is ``S_IFDIR``.
   * - ``test_v9fs_statfs``
     - ``statfs``: type ``0x01021997``, block size a multiple of the
       host's, total size equal to the host's within one block, name
       length equal.
   * - ``test_v9fs_chmod``
     - ``chmod`` 600, 644 and 755: the host file has that mode.
   * - ``test_v9fs_utimens``
     - ``utimens`` to 1000000000: the host mtime is that time.
   * - ``test_v9fs_symlink``
     - ``symlink`` creates a host symlink with the given target;
       ``readlink`` returns it, ``open`` and ``stat`` follow it,
       ``symlink`` onto an existing name fails with ``EEXIST``,
       ``unlink`` removes only the link.
   * - ``test_v9fs_open_nofollow``
     - ``open(O_NOFOLLOW)`` of a symbolic link fails with ``ELOOP`` 20
       times; the target still opens and reads back.
   * - ``test_v9fs_open_nofollow_umount``
     - After 20 ``open(O_NOFOLLOW)`` of a symbolic link that failed with
       ``ELOOP``, ``umount`` succeeds and the share mounts again.
   * - ``test_v9fs_umount_inside``
     - ``umount`` of a directory inside the share fails with ``EINVAL``
       and the share stays mounted and usable.
   * - ``test_v9fs_errno``
     - Each failing call returns the POSIX errno and leaves the host
       directory unchanged: ``ENOENT`` (open, stat, unlink, rename of a
       missing name, create in a missing directory), ``EEXIST`` (mkdir
       of an existing directory or file, ``O_CREAT|O_EXCL`` of an
       existing file), ``ENOTEMPTY`` (rmdir), ``ENOTDIR`` (rmdir of a
       file, rename of a directory onto a file, opendir of a file, a
       file used as a directory), ``EISDIR`` (unlink of a directory, also
       ``EPERM``; rename of a file onto a directory; ``O_WRONLY`` of a
       directory), ``EINVAL`` (rename of a directory into itself).
   * - ``test_v9fs_concurrent_threads``
     - Two threads write and read back 1 MiB each to their own files at
       once; the host files match.
   * - ``test_v9fs_concurrent_tasks``
     - Two background ``fstl write`` tasks, 2 MiB each: both PASS and
       the host files match.
   * - ``test_v9fs_remount_persistence``
     - A directory and a file written before ``umount`` are on the host
       and read back after mounting again.
   * - ``test_v9fs_getpath``
     - ``fcntl(F_GETPATH)`` of an open file returns its full path.
   * - ``test_v9fs_msync_readonly``
     - ``msync(MS_SYNC)`` of a ``PROT_READ``, ``MAP_SHARED`` mapping of
       a file open ``O_RDONLY`` returns 0; the host file is unchanged.
   * - ``test_v9fs_elf_bad_section``
     - A copy of ``elftl`` with a section header ``sh_addralign`` of 3
       (``align``) or an ``sh_size`` beyond the file (``size``) is
       refused by ``posix_spawn()`` with ``ENOEXEC``, and
       the intact program still runs afterwards.
   * - ``test_v9fs_elf_args``
     - ``/mnt/v9fs/bin/elftl args one two three`` prints
       ``elftl: PASS argc=5 args=one,two,three``.
   * - ``test_v9fs_elf_exit_status``
     - ``posix_spawn`` and ``waitpid``: exit status 7 and 0.
   * - ``test_v9fs_elf_path_search``
     - ``elftl`` runs by name from NSH and with ``posix_spawnp``
       (status 3).
   * - ``test_v9fs_elf_twice``
     - ``elftl libc`` (``qsort``, ``snprintf``, ``strtol``, string
       functions, ``malloc``/``realloc``, ``errno``, ``clock_gettime``)
       passes twice in a row.
   * - ``test_v9fs_elf_relocations``
     - ``elftl relocs``: 320 global functions called through a table of
       pointers return ``x + i`` (``sum=371040``).
   * - ``test_v9fs_elf_stack_priority``
     - ``elftl stack``: stack size within 256 bytes below
       ``CONFIG_TESTLAB_ELFTL_STACKSIZE``, priority
       ``CONFIG_TESTLAB_ELFTL_PRIORITY``.
   * - ``test_v9fs_elf_cwd``
     - ``fstl`` changes to the work directory and spawns ``elftl``
       (``posix_spawnp``); ``getcwd()`` gives that directory and a
       relative path opens a file in it.
   * - ``test_v9fs_elf_symbols``
     - ``elfsym`` (calls ``getpid``, ``gettid``, ``putchar``) loads and
       prints ``elfsym: PASS``.
   * - ``test_v9fs_proc_spawn_cloexec``
     - Kernel builds: a child of ``posix_spawn()`` has an inherited pipe
       open and an ``O_CLOEXEC`` one closed (``no-actions``); with a
       dup2 file action of the ``O_CLOEXEC`` descriptor, the new one is
       open without ``FD_CLOEXEC`` and the original is closed
       (``dup2-action``). Each child writes a byte the parent reads.
   * - ``test_v9fs_proc_spawn_signals``
     - Kernel builds: a signal the parent catches is ``SIG_DFL`` in a
       child of ``posix_spawn()``; the parent's blocked signal is
       blocked in the child.
   * - ``test_v9fs_proc_spawn_sig_ignored``
     - Kernel builds: a signal the parent ignores is ``SIG_IGN`` in a
       child of ``posix_spawn()``.
   * - ``test_v9fs_proc_spawn_arg_max``
     - Kernel builds: arguments and environment of exactly
       ``sysconf(_SC_ARG_MAX)`` bytes reach the child byte for byte, the
       environment is exactly the ``envp`` given; one byte more fails
       with ``E2BIG``.

``fs`` VFS, tmpfs and FAT
-------------------------

Source: ``ntfc/tests/fs/test_fs_vfs.py``. Pipes and FIFOs of the pseudo
file system, tmpfs mounted at ``/mnt/tmp`` and a FAT volume made with
``mkrd`` and ``mkfatfs`` on a 1 MiB RAM disk and mounted at
``/mnt/fat``; all checks run through ``fstl`` on the node. Expectations
are quoted from POSIX; umount follows the Linux interface. Same
sessions as the ``fs`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_vfs_pipe_espipe``
     - ``lseek``, ``pread`` and ``pwrite`` on a pipe fail with
       ``ESPIPE``.
   * - ``test_vfs_fifo_espipe``
     - ``lseek`` on a FIFO fails with ``ESPIPE``; the FIFO is removed.
   * - ``test_vfs_pipe_wrong_end``
     - ``write`` to a pipe's read end and ``read`` from its write end
       fail with ``EBADF``.
   * - ``test_tmpfs_open_dir_write``
     - Opening a tmpfs directory with ``O_RDWR|O_DIRECTORY``,
       ``O_WRONLY|O_DIRECTORY`` or plain ``O_WRONLY`` fails with
       ``EISDIR``, with ``O_TMPFILE`` with ``EOPNOTSUPP``; the directory
       is unchanged.
   * - ``test_tmpfs_inode_numbers``
     - Three files and a directory have nonzero, distinct ``st_ino``,
       different from their parent's, and ``readdir`` reports the same
       numbers in ``d_ino``.
   * - ``test_tmpfs_pread_pwrite``
     - ``fstl pio`` on tmpfs: ``pread``/``pwrite`` do not move the
       offset, a write after a seek past the end extends the file, the
       gap reads as zeros and the data before the old end is intact.
   * - ``test_tmpfs_two_descriptors``
     - ``fstl twofd`` on tmpfs: 100 bytes and then 4096 bytes written
       through one descriptor are read through a second descriptor that
       read the same place before.
   * - ``test_tmpfs_write_verify``
     - 70000 pattern bytes written to tmpfs read back and ``stat``
       reports the size.
   * - ``test_tmpfs_truncate``
     - ``ftruncate``, ``truncate`` and ``O_TRUNC`` on tmpfs shrink and
       zero-extend.
   * - ``test_tmpfs_extend_after_seek``
     - ``ftruncate`` extending a tmpfs file whose offset was moved to
       its start keeps the data, zero-fills the extension and leaves the
       offset.
   * - ``test_tmpfs_readv_writev``
     - ``readv``/``writev`` on tmpfs fill and write the areas in order;
       an ``iov_len`` sum above ``SSIZE_MAX`` fails with ``EINVAL``
       (``writev`` keeps the offset); wrong access mode gives ``EBADF``.
   * - ``test_tmpfs_append``
     - ``O_APPEND`` writes on tmpfs land at the end.
   * - ``test_tmpfs_rmdir_deleted_full``
     - 40 files created and unlinked in a tmpfs directory; ``rmdir`` of
       it succeeds.
   * - ``test_tmpfs_umount_inside``
     - ``umount`` of a directory inside tmpfs fails with ``EINVAL``, the
       mount stays.
   * - ``test_tmpfs_wrong_access_mode``
     - ``write``, ``pwrite`` and ``fwrite`` on a file open for reading
       only, and ``read``, ``pread`` and ``fread`` on one open for
       writing only, fail with ``EBADF`` (stdio sets the error
       indicator); the read-only file is unchanged.
   * - ``test_fat_write_verify``
     - 70000 pattern bytes written to FAT read back and ``stat``
       reports the size.
   * - ``test_fat_pread_pwrite``
     - ``fstl pio`` on FAT (as for tmpfs), including ``fstat`` sizes of
       the open file after it was extended.
   * - ``test_fat_two_descriptors``
     - ``fstl twofd`` on FAT (as for tmpfs).
   * - ``test_fat_extend_after_seek``
     - ``ftruncate`` extending a FAT file after a seek to its start
       keeps the data and zero-fills only the extension.
   * - ``test_fat_readv_writev``
     - As ``test_tmpfs_readv_writev``, on FAT.
   * - ``test_fat_rmdir_deleted_full``
     - As many files as fill the directory's cluster are created and
       unlinked; ``rmdir`` of the directory succeeds.
   * - ``test_fat_rmdir_deleted_partial``
     - Three files created and unlinked; ``rmdir`` succeeds.
   * - ``test_fat_umount_inside``
     - ``umount`` of a directory inside the FAT volume fails with
       ``EINVAL``, the mount stays.
   * - ``test_fat_statfs``
     - ``statfs`` of the FAT volume: a block size that is a multiple of
       512, at most 2048 blocks, ``bfree`` not above ``blocks``.
   * - ``test_tmpfs_offset_limits``
     - ``lseek(fd, -1, SEEK_SET)`` fails with ``EINVAL``, a
       ``SEEK_CUR`` beyond the largest ``off_t`` with ``EOVERFLOW`` and
       ``pwrite`` at the largest ``off_t`` with ``EFBIG``; offset and
       size are unchanged.
   * - ``test_tmpfs_unlink_256_opens``
     - Two task groups open a file 128 times each; after ``unlink`` and
       a new file of the same name, all 256 descriptors read the old
       data with ``st_nlink`` 0 and the new file holds the new data.
   * - ``test_mmap_anon_partial_unmap``
     - Three pages ``MAP_PRIVATE|MAP_ANONYMOUS``: ``munmap`` of the last
       page returns 0, the first two keep their data, ``munmap`` of them
       returns 0.
   * - ``test_tmpfs_munmap_shared_page``
     - ``munmap`` of the second page of a ``MAP_SHARED`` two-page tmpfs
       file keeps its size, the first page and the file data.
   * - ``test_tmpfs_grow_mapped``
     - With a 4 KiB ``MAP_SHARED`` mapping, ``ftruncate`` to 64 KiB and
       ``pwrite`` at 32 KiB succeed; the gap reads as zeros and
       ``read`` returns what was stored through the mapping.
   * - ``test_fat_msync_readonly``
     - As ``test_v9fs_msync_readonly``, on FAT.
   * - ``test_vfs_fchdir_file``
     - ``fchdir`` of a regular file fails with ``ENOTDIR``.
   * - ``test_vfs_cwd_rename_parent``
     - After ``rename`` of a parent of the current directory,
       ``getcwd`` gives the new path and a relative ``open`` creates the
       file there.
   * - ``test_tmpfs_umount_cwd``
     - ``umount`` of a tmpfs that holds the current directory fails with
       ``EBUSY`` and the mount stays; after ``chdir("/")`` it succeeds.
   * - ``test_procfs_readdir_after_exit``
     - ``/proc`` opened while a child runs; after the child is reaped,
       ``readdir`` to the end lists the caller's PID, ``uptime`` and
       ``meminfo``.
   * - ``test_shm_exit_mapped``
     - More rounds than the page pool holds: each child creates a 64 KiB
       shared memory object, maps and unlinks it and exits without
       ``munmap``; every round succeeds.
   * - ``test_shm_grow_mapped``
     - ``ftruncate`` of a mapped 64 KiB shared memory object to 128 KiB
       succeeds and sets the size; the mapping keeps its data.

``fs`` record locks
-------------------

Source: ``ntfc/tests/fs/test_fs_lock.py``. POSIX ``fcntl()`` record
locks on a tmpfs file, checked by ``fstl lock <case>`` in one process.
Same sessions as the ``fs`` module.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tmpfs_lock_getlk_own``
     - ``F_GETLK`` of the lock owner reports ``F_UNLCK``.
   * - ``test_tmpfs_lock_wrong_access_mode``
     - A shared lock on a write-only and an exclusive lock on a
       read-only descriptor fail with ``EBADF`` (``F_SETLK``,
       ``F_SETLKW``).
   * - ``test_tmpfs_lock_einval``
     - An invalid ``l_type`` (``F_SETLK``, ``F_GETLK``) and ranges
       before the file start fail with ``EINVAL``.

``fs`` flash file systems
-------------------------

Source: ``ntfc/tests/fs/test_fs_flash.py``. POSIX file operations on
littlefs and SmartFS, checked by ``fstl``; every test runs once per file
system of the build, in its own directory. littlefs is mounted at
``/mnt/lfs`` on the RAM MTD of the simulator (``/dev/rammtd``, 128 KiB)
or on a virtio-blk disk of QEMU (``/dev/virtblk0``, 4 MiB,
``testenv/littlefs.sh``); SmartFS is made with ``mksmartfs`` on
``/dev/smart0`` (RAM MTD) and mounted at ``/mnt/smart``. A power loss is
``SIGKILL`` to QEMU; what the node reported before it is read from the
QEMU console log. Sessions: ``sim-littlefs``, ``sim-smartfs``,
``qemu-armv8a-littlefs``, ``rv-virt-littlefs`` and
``qemu-intel64-littlefs``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_flash_write_verify``
     - 30000 pattern bytes (70000 on a volume of 1 MiB or more) read
       back, also with 777-byte reads; ``st_size`` matches.
   * - ``test_flash_append_reopen``
     - 5000 bytes appended after a reopen continue the 3000 before.
   * - ``test_flash_pread_pwrite``
     - ``pread``/``pwrite`` keep the offset; ``lseek`` past the end
       leaves a gap of zeros; the file holds 10004 bytes.
   * - ``test_flash_two_descriptors``
     - A second descriptor reads what the first one wrote: a part of a
       block and whole blocks.
   * - ``test_flash_truncate``
     - ``ftruncate`` shrinks and extends with zeros; ``truncate`` and
       ``O_TRUNC`` leave an empty file.
   * - ``test_flash_extend_after_seek``
     - ``ftruncate`` extension after a seek to the start keeps the data
       and the offset.
   * - ``test_flash_readv_writev``
     - ``readv``/``writev`` fill and write the areas in order; a failed
       ``writev`` leaves the offset.
   * - ``test_flash_append``
     - ``O_APPEND`` writes land at the end after a seek to the start.
   * - ``test_flash_lseek_negative``
     - ``lseek`` to offset -1 fails with ``EINVAL``.
   * - ``test_flash_fsync``
     - ``fsync`` and ``fdatasync`` succeed; 65536 bytes read back after
       ``umount`` and ``mount``.
   * - ``test_flash_wrong_access_mode``
     - ``write``/``pwrite`` on a read-only and ``read``/``pread`` on a
       write-only descriptor fail with ``EBADF``.
   * - ``test_flash_rename_file``
     - ``rename`` to a new name: the old name gives ``ENOENT``, the new
       one the data, the directory one entry.
   * - ``test_flash_rename_replace``
     - ``rename`` onto an existing file replaces it.
   * - ``test_flash_rename_same``
     - ``rename`` of a file to its own name succeeds and changes
       nothing.
   * - ``test_flash_rename_dir``
     - ``rename`` moves a directory with a subdirectory and a file into
       another directory.
   * - ``test_flash_nested_dirs``
     - A file below 12 nested directories reads back.
   * - ``test_flash_readdir``
     - 20 files and 2 directories are listed once each with their type
       and size, again after ``rewinddir``; an unlinked file is gone.
   * - ``test_flash_inode_numbers``
     - Three files and a directory have distinct nonzero ``st_ino``,
       equal to ``d_ino``.
   * - ``test_flash_rmdir_deleted_full``
     - ``rmdir`` of a directory whose 40 files were unlinked succeeds.
   * - ``test_flash_errno``
     - 21 failing calls (``open``, ``stat``, ``unlink``, ``mkdir``,
       ``rmdir``, ``rename``, ``opendir``) return the POSIX errno; the
       directory tree and the file are unchanged.
   * - ``test_flash_statfs``
     - ``statfs``: block size and blocks above 0, ``bfree`` not above
       ``blocks``; a file of 20 blocks takes at least 20 free blocks.
   * - ``test_flash_umount_inside``
     - ``umount`` of a directory inside the volume fails with
       ``EINVAL``; the volume stays mounted.
   * - ``test_flash_remount``
     - A directory and a 20000-byte file are there after ``umount`` and
       ``mount`` without formatting.
   * - ``test_flash_power_loss_rename``
     - QEMU targets. The node replaces ``cur`` by ``rename`` of a
       synced file for ever, each version different in size and data;
       QEMU is killed at a random time, 8 times. After each boot the
       volume mounts without formatting, a file written before is
       intact and ``cur`` is one whole version: the last one whose
       ``rename`` had started or the one before it.
   * - ``test_flash_power_loss_append``
     - QEMU targets. The node appends 300 bytes and calls ``fsync`` for
       ever and reports the size after each ``fsync``; QEMU is killed
       at a random time, 8 times, a new file each time. After each boot
       the volume mounts without formatting and every file holds at
       least the bytes reported synced.

``ext4`` module
---------------

Source: ``ntfc/tests/ext4/test_ext4.py``. lwext4 against e2fsprogs: the
host makes each file system, the node mounts it at ``/mnt/ext4``, the
host checks what the node wrote with ``e2fsck``, ``debugfs`` and
``dumpe2fs``. Virtio-blk on QEMU, a loop device on hostfs on the
simulator; the power loss tests need QEMU. Sessions: ``sim-ext4``,
``qemu-armv8a-ext4``, ``qemu-intel64-ext4`` and ``rv-virt-ext4``.


``fs`` SPIFFS, NXFFS and mnemofs
--------------------------------

Source: ``ntfc/tests/fs/test_fs_flashfs.py``. File operations on the
three file systems, checked by ``fstl``, each test on new FLASH. SPIFFS
and NXFFS (256-byte pages, 4 KiB erase blocks, 256 KiB) and mnemofs
(512-byte pages, 16 KiB erase blocks, 512 KiB) are on an MTD device made
with ``lomtd`` on a host file; mnemofs also runs on the virtual NAND
device (``/dev/nand``: 128-byte pages, bad blocks). NXFFS has no append,
no overwrite and no truncate: those tests run on the other two. A power
loss is ``SIGKILL`` to QEMU. Sessions: ``sim-flashfs``,
``rv-virt-flashfs``, ``qemu-intel64-flashfs`` and
``qemu-armv8a-flashfs`` (SPIFFS and NXFFS only).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ext4_read_host_files``
     - Files of ``mke2fs -d`` (3 MiB, nested, 200-byte name) have the host's names, sizes and content; ext2 is mounted read only. ext4 (4 KiB and 1 KiB blocks), ext3, ext2.
   * - ``test_ext4_read_hole``
     - A hole of a sparse host file reads zeros.
   * - ``test_ext4_mount_ext2_write``
     - ext2 mounts read-write.
   * - ``test_ext4_read_indexed_dir``
     - 600 files of an ``e2fsck -D`` indexed directory are listed and found.
   * - ``test_ext4_write_indexed_dir``
     - 120 entries added to and some removed from an indexed directory; no ``e2fsck`` error.
   * - ``test_ext4_symlink``
     - Host links (relative, 86 bytes, ``..``, chain, to a directory, absolute) reach the file.
   * - ``test_ext4_symlink_error``
     - A loop gives ``ELOOP``, a dangling link ``ENOENT``.
   * - ``test_ext4_symlink_created``
     - A 59 and a 200 byte link made by the node in used blocks pass ``e2fsck``.
   * - ``test_ext4_hard_links``
     - Link counts and inode numbers of host and node links.
   * - ``test_ext4_stat_host_inode``
     - ``stat()`` gives mode, 16 and 32 bit owners, size, times and inode of ``debugfs stat``.
   * - ``test_ext4_stat_root``
     - ``stat()`` of the mount point gives inode 2.
   * - ``test_ext4_change_attributes``
     - ``chmod``, ``chown`` and ``utimens`` reach the inode.
   * - ``test_ext4_create_mode``
     - New file and directory have the mode of the call.
   * - ``test_ext4_create_times``
     - New inodes carry the current time.
   * - ``test_ext4_write_checked_by_host``
     - Create, append, truncate, remove, rename and link: ``e2fsck -fn`` passes and ``debugfs rdump`` equals the same operations on the host.
   * - ``test_ext4_mkdir``
     - Eight directories made after 2000 files were listed pass ``e2fsck``, then hold a file.
   * - ``test_ext4_rmdir``
     - An empty host directory is removed.
   * - ``test_ext4_rmdir_emptied``
     - A directory of several blocks whose 300 files were deleted is removed; the volume passes ``e2fsck``.
   * - ``test_ext4_remove_error``
     - ``rmdir`` of a directory with content, ``rename`` of a directory over it and ``unlink`` of a directory fail and remove nothing.
   * - ``test_ext4_rename_directory``
     - A directory moved to another parent passes ``e2fsck``.
   * - ``test_ext4_open_file_kept``
     - An open file stays readable and ``fstat()``-able after ``unlink`` and ``rename``.
   * - ``test_ext4_write_hole``
     - A write beyond the end leaves a hole of zeros.
   * - ``test_ext4_large_file``
     - A 5 GiB sparse file is read around 4 GiB and appended to.
   * - ``test_ext4_large_file_stat``
     - ``st_size`` of the 5 GiB file.
   * - ``test_ext4_no_space``
     - A full file system gives ``ENOSPC``; the space is free again after ``rm``.
   * - ``test_ext4_statfs``
     - ``statfs()`` gives the superblock counts.
   * - ``test_ext4_read_only_mount``
     - With data ``ro`` changes fail with ``EROFS`` and the image keeps every byte.
   * - ``test_ext4_read_only_open``
     - ``open()`` for writing fails with ``EROFS``.
   * - ``test_ext4_mount_rdonly_flag``
     - ``mount -o ro`` (``MS_RDONLY``) mounts read only.
   * - ``test_ext4_journal_replay``
     - A transaction written with ``debugfs journal_write`` is replayed by the mount.
   * - ``test_ext4_journal_sequence``
     - The journal transaction ID grows with every clean umount.
   * - ``test_ext4_power_loss_append``
     - QEMU killed 6 times during fsynced appends: ``e2fsck`` passes after journal replay and synced bytes are there.
   * - ``test_ext4_power_loss_rename``
     - QEMU killed 6 times while ``rename()`` replaces a file: the file is one whole version.
   * - ``test_ext4_persistence``
     - Files survive umount and mount.


   * - ``test_flashfs_write_verify``
     - Files of 0, 1, 251, 4096 and 30000 bytes read back, also after a
       remount.
   * - ``test_flashfs_append_reopen``
     - 500 bytes appended after a reopen continue the 3000 before.
   * - ``test_flashfs_append_after_seek``
     - ``O_APPEND`` writes land at the end after a seek to the start.
   * - ``test_flashfs_overwrite``
     - 2500 bytes in the middle of a file replaced with 100-byte and
       512-byte writes; the rest is unchanged, also after a remount.
   * - ``test_flashfs_overwrite_grow``
     - ``dd`` overwrites a 700-byte file with 1536 bytes in 512-byte
       writes; the content is right after a remount.
   * - ``test_flashfs_gap``
     - A write past the end leaves a gap of zeros.
   * - ``test_flashfs_truncate``
     - ``truncate`` of 5000 bytes to 0, 2000 and 7000: size, data and
       zeros.
   * - ``test_flashfs_offset_after_write``
     - ``lseek(fd, 0, SEEK_CUR)`` after each write gives the bytes
       written.
   * - ``test_flashfs_dup``
     - Writes through a descriptor and its ``dup`` continue each other.
   * - ``test_flashfs_rewrite``
     - 100 versions of a 10000-byte file read back; another file is
       intact, also after a remount.
   * - ``test_mnemofs_page_numbers``
     - 1000 versions of a file on a 1 MiB volume, which has more blocks
       than a block has pages.
   * - ``test_flashfs_concurrent``
     - Four threads write and verify 8000 bytes each (not NXFFS).
   * - ``test_flashfs_many_files``
     - 64 files of 100 bytes are listed and read after a remount.
   * - ``test_flashfs_full_volume``
     - Files written until ``ENOSPC`` are whole, also after a remount.
   * - ``test_flashfs_space_reuse``
     - After 8 files are removed from a full volume a new one fits.
   * - ``test_flashfs_fill_one_file``
     - A file written until ``ENOSPC`` holds what ``write`` reported.
   * - ``test_flashfs_statfs``
     - Type and size of the volume; a 20000-byte file takes free blocks
       (not NXFFS).
   * - ``test_flashfs_name_length``
     - A name of the maximum length works, a longer one gives
       ``ENAMETOOLONG``.
   * - ``test_flashfs_directory_entries``
     - ``readdir`` returns three files, then the end without an error.
   * - ``test_flashfs_slash_in_name``
     - SPIFFS and NXFFS keep ``/`` in a file name.
   * - ``test_flashfs_directories``
     - mnemofs: ``mkdir``, files at two levels after a remount,
       ``rmdir`` of a full and an empty directory.
   * - ``test_flashfs_rename_replaces``
     - ``rename`` onto an existing file replaces it.
   * - ``test_flashfs_rename_open_file``
     - SPIFFS: a descriptor reads and writes its file after ``rename``.
   * - ``test_flashfs_unlink_open_file``
     - ``unlink`` of an open file removes the name and keeps the data
       until ``close``, or fails with ``EBUSY`` and changes nothing.
   * - ``test_flashfs_errno``
     - ``ENOENT``, ``EEXIST``, ``EBADF`` and ``EINVAL`` of ``open``,
       ``stat``, ``unlink``, ``write`` and ``lseek``.
   * - ``test_flashfs_umount_busy``
     - ``umount2`` with an open file fails with ``EBUSY``; the file
       stays readable.
   * - ``test_nxffs_write_once``
     - Append and ``O_RDWR`` are refused and leave the file; it can be
       written anew.
   * - ``test_nxffs_second_writer_waits``
     - A second ``open`` for writing waits until the first writer
       closes.
   * - ``test_nxffs_optimize``
     - Files are intact after ``FIOC_OPTIMIZE`` with removed files
       between them, also after a remount.
   * - ``test_nxffs_optimize_open_file``
     - A file moved by ``FIOC_OPTIMIZE`` is read on through an open
       descriptor.
   * - ``test_nxffs_reformat``
     - ``FIOC_REFORMAT`` gives ``EBUSY`` through an open file; through
       the mount point it leaves an empty volume that takes files.
   * - ``test_spiffs_host_image``
     - The node reads and extends an image the host made in the layout
       of ``spiffsgen.py``, with and without the magic number.
   * - ``test_spiffs_node_image``
     - The host finds the files the node wrote, replaced, renamed and
       removed in the image.
   * - ``test_mnemofs_format_options``
     - ``autoformat`` keeps a volume, ``forceformat`` empties it, a
       mount of erased FLASH without them fails.
   * - ``test_flashfs_power_loss``
     - QEMU targets. The node creates files for ever; QEMU is killed at
       a random time, 5 times. After each boot the volume mounts without
       formatting and every file reported closed is whole.
   * - ``test_spiffs_interrupted_update``
     - The host makes the FLASH contents of a power loss between the two
       writes that update a file: the files are whole, a new one too.
   * - ``test_nxffs_interrupted_write``
     - The same for a power loss before a file is closed.

``fs`` host-made images
-----------------------

Source: ``ntfc/tests/fs/test_fs_vol_image.py``. The host makes a ROMFS
image (``genromfs``) or a FAT12/16/32 image (``mkfs.vfat``, ``mtools``)
in ``img/`` of the virtio 9P share; the node binds it to ``/dev/loop0``
(``losetup``) and mounts it at ``/mnt/img``. All file data is the
``fstl`` pattern. Sessions: ``qemu-armv8a-v9fs`` and ``rv-virt-v9fs``
(``DEV_LOOP``, ``FAT_LFN``, ``FAT_LCNAMES``).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_romfs_image_tree``
     - Every directory of the image lists the host entries with their
       types and sizes; 14 files of 0 to 70001 bytes, up to three
       directories deep, read back; ``umount`` and ``losetup -d``
       succeed.
   * - ``test_romfs_image_symlink``
     - ``lstat`` of a symbolic link: link type, target length as size.
   * - ``test_romfs_image_readlink``
     - ``readlink`` returns the target of two symbolic links.
   * - ``test_romfs_image_symlink_open``
     - ``stat`` and ``open`` of a symbolic link reach the target file,
       beside the link and in the parent directory.
   * - ``test_romfs_image_read_only``
     - ``open`` for writing, with ``O_TRUNC``, ``O_APPEND`` or
       ``O_CREAT`` of a missing file, ``truncate``, ``unlink``,
       ``mkdir``, ``rmdir`` and ``rename`` fail with ``EROFS``; the
       tree is unchanged.
   * - ``test_romfs_image_open_existing``
     - ``O_RDONLY``, also with ``O_CREAT``, opens an existing file.
   * - ``test_fat_image_read``
     - FAT12, FAT16, FAT32: the node lists and reads the files the host
       copied in: 8.3, long and mixed-case names, two directory levels;
       ``fsck.vfat -n`` finds no fault afterwards.
   * - ``test_fat_image_write``
     - FAT12, FAT16, FAT32: after ``umount`` the host finds the volume
       consistent (``fsck.vfat -n``) and reads the names and bytes the
       node wrote: 70000 bytes, long names, an appended, a renamed and
       an empty file; an unlinked file is gone.
   * - ``test_fat_image_create_umount``
     - FAT12, FAT16, FAT32: an empty file created just before
       ``umount`` is on the volume the host reads.

``fs`` hostfs
-------------

Source: ``ntfc/tests/fs/test_fs_hostfs.py``. A new host directory is
mounted at ``/mnt/host`` (``mount -t hostfs -o fs=<dir>``): with host
calls on the simulator, through semihosting on QEMU (``-semihosting``).
Each test gets an empty directory made on the host and checks the host
side directly. Semihosting has no directory, truncate or attribute
calls: those tests run on the simulator only. Sessions: ``sim-hostfs``,
``qemu-armv8a-v9fs``, ``rv-virt-v9fs``, ``rv-virt64-v9fs`` and
``rv-virt64-v9fs-knsh``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_hostfs_host_to_node``
     - The node reads 300 KiB plus 4099 bytes the host wrote.
   * - ``test_hostfs_node_to_host``
     - The host reads the 300 KiB the node wrote; the node reads them
       back; ``st_size`` matches.
   * - ``test_hostfs_append_reopen``
     - 5000 bytes appended after a reopen continue the 3000 before.
   * - ``test_hostfs_pread_pwrite``
     - ``pread``/``pwrite`` keep the offset; the host file holds 10004
       bytes with a gap of zeros.
   * - ``test_hostfs_two_descriptors``
     - A second descriptor reads what the first one wrote.
   * - ``test_hostfs_rename_file``
     - ``rename`` renames the host file; the data reads back.
   * - ``test_hostfs_unlink``
     - ``unlink`` removes the host file; ``open`` then gives ``ENOENT``.
   * - ``test_hostfs_open_missing``
     - ``open`` of a missing file and, on the simulator, ``O_CREAT``
       below a missing directory fail with ``ENOENT``; the host
       directory stays empty.
   * - ``test_hostfs_truncate``
     - Simulator. ``ftruncate``, ``truncate`` and ``O_TRUNC``; the host
       file ends empty.
   * - ``test_hostfs_append``
     - Simulator. ``O_APPEND`` writes land at the end after a seek.
   * - ``test_hostfs_fsync``
     - Simulator. ``fsync`` and ``fdatasync`` succeed; the host reads
       65536 bytes.
   * - ``test_hostfs_mkdir_rmdir``
     - Simulator. ``mkdir`` and ``rmdir`` make and remove a host
       directory.
   * - ``test_hostfs_readdir``
     - Simulator. 30 host files and a directory are listed once each
       with their type and size.
   * - ``test_hostfs_stat_fields``
     - Simulator. ``stat`` size, mode, ``mtime`` and ``atime`` match
       the host.
   * - ``test_hostfs_errno``
     - Simulator. 16 failing calls return the POSIX errno and leave
       the host directory unchanged.

``fsmisc`` module
-----------------

Sessions: ``sim-fs-misc``, ``qemu-armv8a-fs-misc``,
``rv-virt-fs-misc``, ``qemu-intel64-fs-misc``.
Images, archives and served directories are made in a host directory the
node mounts at ``/mnt/host`` (see :doc:`architecture`); file data is the
``fstl`` pattern.

``fsmisc`` unionfs
------------------

Source: ``ntfc/tests/fsmisc/test_unionfs.py``. The union of two of FAT,
ROMFS (host-made images on loop devices), tmpfs and userfs is mounted at
``/mnt/u``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_unionfs_merge``
     - FAT over ROMFS and ROMFS over FAT: the two mount points are
       gone, every directory lists the entries of both trees once,
       files of file system 1 hide those of file system 2.
   * - ``test_unionfs_lstat``
     - ``lstat`` gives type and size of files of both file systems and
       of a prefix directory.
   * - ``test_unionfs_many``
     - A directory with 40 and one with 100 files, 25 names in both:
       every name once, with the right size.
   * - ``test_unionfs_prefix``
     - A prefix on the first, the second, both (different, equal) file
       systems, or equal to a directory of the other one: the tree
       appears below the prefix.
   * - ``test_unionfs_prefix_rewinddir``
     - ``rewinddir`` of a root directory with prefix entries lists all
       entries again.
   * - ``test_unionfs_prefix_lookalike``
     - A name that only starts with a prefix: ``ENOENT``.
   * - ``test_unionfs_write_upper``
     - FAT over ROMFS: files and directories are created, overwritten
       and removed.
   * - ``test_unionfs_tmpfs``
     - tmpfs over ROMFS: files of both are read, a new file is written
       and read back.
   * - ``test_unionfs_write_lower_dir``
     - A file is created in a directory that only the read-only file
       system 2 has.
   * - ``test_unionfs_fat_image``
     - After ``umount`` the host finds the FAT volume consistent
       (``fsck.vfat -n``) and reads the files the node wrote; the ROMFS
       image is unchanged.
   * - ``test_unionfs_creat_lower_file``
     - ``open`` with ``O_CREAT`` of a file of file system 2 leaves its
       data.
   * - ``test_unionfs_excl_lower_file``
     - ``O_CREAT | O_EXCL`` fails with ``EEXIST`` for files of both
       file systems.
   * - ``test_unionfs_readonly_upper``
     - ROMFS over FAT: new files and directories, and changes of files
       of file system 2, are written.
   * - ``test_unionfs_readonly_upper_file``
     - ROMFS over FAT: writing a ROMFS file fails with ``EROFS``, or
       the new data reads back.
   * - ``test_unionfs_type_conflict``
     - A name that is a file in one and a directory in the other file
       system has the type of file system 1 for ``stat``, ``readdir``,
       ``open`` and ``opendir``.
   * - ``test_unionfs_rename_fat``
     - ``rename`` moves a file of a FAT volume.
   * - ``test_unionfs_rename``
     - ``rename`` moves a file of each of two userfs volumes; the host
       finds them under the new names.
   * - ``test_unionfs_userfs_one_dir``
     - A directory that only the first or the second of two userfs
       volumes has lists its files, again after ``rewinddir``.
   * - ``test_unionfs_rename_dir``
     - ``rename`` moves a directory with a file.
   * - ``test_unionfs_rename_over``
     - ``rename`` over an existing file of file system 1, 2 or both:
       the old name is gone, the new one has the data.
   * - ``test_unionfs_rmdir_lower_files``
     - ``rmdir`` fails with ``ENOTEMPTY`` or ``EEXIST`` while either
       file system has a file in the directory.
   * - ``test_unionfs_io``
     - ``fstl pio``, ``trunc``, ``append``, ``sync`` and ``iov`` pass.
   * - ``test_unionfs_concurrent``
     - Four threads write their files, then four threads read one file.
   * - ``test_unionfs_offset``
     - ``fstl rdpos`` cases on a file of the lower ROMFS.
   * - ``test_unionfs_umount_busy``
     - ``umount`` with an open file: ``EBUSY``, the file reads on;
       after ``close`` it succeeds.
   * - ``test_unionfs_umount_after_dup``
     - After use of ``dup`` descriptors the union reads and unmounts.
   * - ``test_unionfs_mount_error``
     - Paths that are missing, a directory, a device or not given:
       ``mount`` fails, both file systems stay mounted and intact.
   * - ``test_unionfs_mount_no_options``
     - ``mount`` without options fails and the node goes on.
   * - ``test_unionfs_remount``
     - 20 cycles of ``umount`` and ``mount``, the tree is right each
       time.

``fsmisc`` CROMFS
-----------------

Source: ``ntfc/tests/fsmisc/test_cromfs.py``. The host builds
``tools/gencromfs.c`` of the NuttX tree and makes an image of a tree;
``fstl cromload`` loads it.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_cromfs_tree``
     - Directories, types, sizes and data (0 to 70001 bytes, around the
       512-byte block) are those of the host.
   * - ``test_cromfs_compressed``
     - Compressible files: the image is smaller than the data, size and
       CRC-32 match for three read sizes.
   * - ``test_cromfs_attributes``
     - ``statfs`` and ``stat`` give the values of the image header and
       nodes; file modes are kept.
   * - ``test_cromfs_dot_paths``
     - Files open through ``.`` and ``..``.
   * - ``test_cromfs_path_errors``
     - Missing names: ``ENOENT``; ``opendir`` of a file: ``ENOTDIR``.
   * - ``test_cromfs_path_through_file``
     - A path through a file: ``ENOTDIR``.
   * - ``test_cromfs_trailing_slash``
     - Directory paths with a trailing slash work.
   * - ``test_cromfs_offset``
     - ``fstl rdpos`` cases on a compressed file.
   * - ``test_cromfs_read_only``
     - ``open`` for writing, with ``O_TRUNC`` or ``O_CREAT``,
       ``truncate``, ``unlink``, ``mkdir``, ``rmdir`` and ``rename``
       fail with ``EROFS``.
   * - ``test_cromfs_concurrent``
     - Eight threads read one file at different offsets.
   * - ``test_cromfs_umount_busy``
     - ``umount`` with an open file: ``EBUSY``, the file reads on;
       after ``close`` it succeeds.

``fsmisc`` zipfs
----------------

Source: ``ntfc/tests/fsmisc/test_zipfs.py``. Archives are written and
read by ``zipfile`` of Python on the host.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_zipfs_read``
     - Stored and deflated archive: names, sizes and data are those of
       the host.
   * - ``test_zipfs_streamed``
     - The same for archives with data descriptors.
   * - ``test_zipfs_variants``
     - The same with an archive comment, data in front of the archive,
       and ZIP64 fields.
   * - ``test_zipfs_empty_archive``
     - An archive without files mounts and lists nothing.
   * - ``test_zipfs_large``
     - 3 MiB of zeros and 1 MiB of pattern: size and CRC-32 match.
   * - ``test_zipfs_offset``
     - ``fstl rdpos`` cases on a stored and a deflated file.
   * - ``test_zipfs_read_only``
     - ``open`` for writing, with ``O_TRUNC`` or ``O_CREAT``,
       ``truncate``, ``unlink``, ``mkdir`` and ``rename`` fail with
       ``EROFS``.
   * - ``test_zipfs_concurrent``
     - Four threads read one file at different offsets.
   * - ``test_zipfs_umount_busy``
     - ``umount`` with an open file: ``EBUSY``, the file reads on;
       after ``close`` it succeeds.
   * - ``test_zipfs_damaged``
     - 12 kinds of damage (cut, garbage, bad data, CRC, offsets,
       method, encryption flag), stored and deflated: ``mount``,
       ``open`` or ``read`` fails, or the data is right; an intact
       archive mounts afterwards.
   * - ``test_wzipfs_host_reads``
     - ``zipfile`` on the host tests and reads the archive the node
       wrote with ``method=store`` and ``method=deflate``.
   * - ``test_wzipfs_existing_archive``
     - A backing file with data: ``EEXIST``, the file is unchanged.

``fsmisc`` userfs
-----------------

Source: ``ntfc/tests/fsmisc/test_userfs.py``. ``uftl`` serves a host
directory at ``/mnt/ufs``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_userfs_read_tree``
     - The node lists and reads the tree the host made.
   * - ``test_userfs_write_tree``
     - The host finds the files, directories, renames and removals of
       the node.
   * - ``test_userfs_run_returns``
     - ``userfs_run`` returns ``OK`` after ``umount``.
   * - ``test_userfs_small_mxwrite``
     - ``mxwrite`` of 16, 128 and 512: writes of that size, reads,
       ``stat`` and ``readdir`` work.
   * - ``test_userfs_daemon_error``
     - ``open``, ``opendir``, ``unlink``, ``mkdir``, ``rmdir``,
       ``rename`` and ``stat`` return each of four errors of the
       daemon.
   * - ``test_userfs_daemon_io_error``
     - The same for ``read``, ``write`` and ``fsync``.
   * - ``test_userfs_long_path``
     - A file 12 directories deep is read and written.
   * - ``test_userfs_concurrent``
     - Eight threads read one file, four write their own.
   * - ``test_userfs_umount_refused``
     - ``umount`` with an open file: ``EBUSY``, the file reads on;
       after ``close`` it succeeds.
   * - ``test_userfs_two_daemons``
     - Two daemons serve two directories at once.

``sixlowpan`` module
--------------------

Source: ``ntfc/tests/sixlowpan/test_sixlowpan.py``. One sim node whose
only network device is ``wpan0``, a 6LoWPAN loopback radio: every frame
the adaptation layer sends is received by the same node, so traffic to
the node's own link-local address passes IPHC compression (RFC 6282),
fragmentation and reassembly (RFC 4944 5.3) in both directions.
``nettl -6`` echoes the data; ``/proc/net/wpan0`` counts the frames
(``RX Received``), the lower bound checked is ceil(size / 127) frames
per packet and direction (IEEE 802.15.4 frames carry at most 127
octets). NuttX compresses a packet only from
``CONFIG_NET_6LOWPAN_COMPRESSION_THRESHOLD`` bytes of payload (63);
smaller ones go with the uncompressed IPv6 dispatch. Sessions:
``sim-sixlowpan`` (``CONFIG_IEEE802154_LOOPBACK``, 16-bit short
address, 127-byte frames) and ``sim-pktradio``
(``CONFIG_PKTRADIO_LOOPBACK``, 1-byte address, 128-byte frames).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_sixlowpan_link_local_address``
     - ``ifconfig wpan0`` shows ``fe80::ff:fe00:XXXX`` with XXXX the
       link address shown as ``HWaddr`` (RFC 6282 3.2.2, RFC 4944 6).
   * - ``test_sixlowpan_udp_echo``
     - UDP datagrams of 16, 64, 120, 500 and 1228 bytes to port 61616
       (ports compressed to 4 bits, RFC 6282 4.3.3) and 5101 (ports
       inline): 4 datagrams echoed with ``lost=0`` and at least
       ceil(size / 127) frames per datagram and direction.
   * - ``test_sixlowpan_udp_fragment_burst``
     - 50 datagrams of 1228 bytes back to back, all echoed.
   * - ``test_sixlowpan_udp_interleaved``
     - A background and a foreground client each send 20 datagrams of
       1228 bytes to their own server at the same time; both report
       ``lost=0`` (fragments of different datagrams interleave, told
       apart by datagram_tag).
   * - ``test_sixlowpan_udp_over_mtu``
     - sendto() of one 1236-byte datagram (IPv6 length 1284, above the
       1280-octet MTU of RFC 4944) fails with ``EMSGSIZE``.
   * - ``test_sixlowpan_tcp_echo``
     - TCP streams of 3000, 4096 and 65536 bytes (nettl writes 2048-byte
       chunks and reads each back) echoed intact, at least
       ceil(bytes / 127) frames per direction.
   * - ``test_sixlowpan_ping6``
     - ``ping6 -c 2 -s`` 16, 300 and 1200 to the node's own address:
       2 replies, at least ceil(size / 127) frames per packet.

``sqlite`` module
-----------------

Source: ``ntfc/tests/sqlite/test_sqlite.py``. One node, databases on the
v9fs share (``/mnt/v9fs``), FAT on the 128 MiB disk (``/mnt/fat``) and
FAT on the 8 MiB disk (``/mnt/full``), see :doc:`architecture`. Each test
gets an empty directory; a power-off is ``SIGKILL`` to QEMU, the commits
reported before it are read from the QEMU console log. Sessions:
``qemu-armv8a-sqlite``, ``qemu-armv8a-sqlite-knsh`` (kernel build),
``qemu-intel64-sqlite``. ``[fs]`` is ``v9fs`` or
``fat``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_sqlite_crash``
     - ``[delete|truncate|wal-fs]``, ``synchronous=EXTRA`` for ``DELETE``,
       ``FULL`` else. Five power-offs: at a random time during 3-row
       transactions, and with a transaction stopped just before and just
       after its commit point. After each boot ``integrity_check`` ``ok``,
       whole transactions only, every row reported committed present and
       intact; the transaction stopped before the commit point absent
       (``WAL``: absent or present), the one stopped after it present.
   * - ``test_sqlite_large``
     - 8 MiB in 256 transactions with a 16-page cache survives a
       power-off; a 512-row transaction that spilled pages is rolled back
       by a power-off before its ``COMMIT``; committed, it survives one.
   * - ``test_sqlite_shrink``
     - ``[delete|wal-fs]``: with ``auto_vacuum`` ``FULL`` a commit deleting
       half of 60 rows truncates the file, then ``VACUUM`` does; each time
       the rows are inserted again and all are intact after reopen.
   * - ``test_sqlite_rollback``
     - ``[full|off-fs]``: ``ROLLBACK`` of a transaction that spilled pages
       leaves the 30 committed rows intact, with ``synchronous`` ``FULL``
       and ``OFF``.
   * - ``test_sqlite_conc``
     - ``[threads|tasks-immediate|deferred-delete|wal-fs]``: 8 connections
       (threads of one task, or tasks: kernel build only) start together,
       50 read-modify-write transactions each, ``SQLITE_BUSY`` retried:
       counter 400, every row once, ``integrity_check`` ``ok``.
   * - ``test_sqlite_visible``
     - ``[delete|wal-v9fs|fat|fat-root]``: five times, a connection sees
       the row another connection of the process committed, in ``WAL``
       mode five more times after a WAL restart (``fat-root``: database in
       the volume root directory).
   * - ``test_sqlite_handoff``
     - ``[delete|wal-fs]``: a writer connection commits once the reader
       connection of the process ended its read, in one thread and from
       other threads.
   * - ``test_sqlite_fcntl_lock``
     - POSIX record locks: a second descriptor and another thread of the
       process replace the process lock, another task sees it with the
       process ID and cannot take it, ``close()`` of one descriptor drops
       all of them.
   * - ``test_sqlite_shm_map``
     - A byte stored through a ``MAP_SHARED`` mapping of a file is seen
       through the mapping of another task, and the other way round.
   * - ``test_sqlite_multi``
     - One transaction over two attached databases commits; a connection
       opened while another reads keeps to its own file.
   * - ``test_sqlite_full``
     - ``[delete|wal]`` on a freshly formatted ``/mnt/full`` filled with
       one-block files: with 0, 1, 4 and 16 blocks free a 2 MB transaction
       fails with ``SQLITE_FULL`` (``write()``: ``ENOSPC``), the rows stay
       intact; with the space freed transactions commit again, also after
       reopen.

``router`` module
-----------------

Sources: ``ntfc/tests/router/test_router_*.py``, helpers
``ntfc/tests/_router_common.py``. One node forwards between host A and
host B (see :doc:`architecture`); ``router_ifs`` addresses both node
interfaces once per module, waits for carrier and has the node ping
each host. A ping passes when 3 of 3 echo requests are answered.
Sessions: ``qemu-armv8a-router``,
``rv-virt-router``, ``rv-virt64-router``, ``qemu-intel64-router`` (all
tests); ``qemu-armv8a-router-hp2``, ``rv-virt-router-hp2``,
``rv-virt64-router-hp2``,
``qemu-intel64-router-hp2`` (``test_router_duplex`` only, two
high-priority work queue threads).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_router_port_up``
     - Each side: the NIC with the side's MAC is ``RUNNING`` and its host
       pings the node's IPv4 and IPv6 address.
   * - ``test_router_ping``
     - IPv4 and IPv6: A pings B and B pings A.
   * - ``test_router_ttl``
     - IPv4 and IPv6: replies from B arrive with TTL 63; a request with
       TTL 1 gets ``Time exceeded`` from the node.
   * - ``test_router_reject``
     - ``iptables -A FORWARD -d 10.52.0.1 -j REJECT``: A gets
       ``Destination Net Unreachable`` from the node; A reaches B again
       after ``-D``.
   * - ``test_router_tcp``
     - IPv4 and IPv6, A to B and B to A: 256 KiB echoed intact.
   * - ``test_router_udp``
     - IPv4 and IPv6, A to B and B to A: 200 datagrams of 1024 bytes
       echoed intact.
   * - ``test_router_iperf``
     - A to B and B to A: 10 s of iperf2 TCP at 5 Mbit/s or more.
   * - ``test_router_port_flap``
     - The B side TAP is down for 3 s during an iperf run: the iperf
       client exits with a report of transferred bytes; A and B ping
       each other and echo TCP afterwards.
   * - ``test_nat_ping``
     - IPv4 and IPv6, MASQUERADE on the B interface, host B without a
       route to A: A pings B.
   * - ``test_nat_tcp``
     - As ``test_nat_ping``: 64 KiB echoed intact; B sees the connection
       from the node's B address.
   * - ``test_nat_udp``
     - As ``test_nat_ping``: 50 datagrams echoed intact, all from the
       node's B address.
   * - ``test_nat_tracking``
     - As ``test_nat_ping``: 4 concurrent connections from A echo 64 KiB
       each intact; B sees 4 different ports of the node's B address.
   * - ``test_nat_port_inuse``
     - As ``test_nat_ping``: A connects to B from port P, B sees P;
       ``nettl -b tcp-inuse -p P`` on the node: TCP bind() to the
       wildcard address and P fails ``EADDRINUSE``; the stream still
       echoes intact.
   * - ``test_nat_icmp_error``
     - IPv4, as ``test_nat_ping``: a datagram from A to a closed UDP
       port of B; A's connected socket gets the port unreachable error
       (``IP_RECVERR``: ``ECONNREFUSED``, type 3 code 3, from B) with
       the sent payload (RFC 5508 REQ-4).
   * - ``test_filter_syn_drop``
     - ``nettl -s -C 2`` on the node; a connection from A echoes, then
       ``iptables -A INPUT -p tcp --syn --dport <port> -j DROP``: a new
       connect() times out, the open connection still echoes; after
       ``-D`` a new connection echoes.
   * - ``test_filter_limit``
     - Variants: limit in ``/second``, in ``/minute``, default burst.
       ``iptables -A INPUT -p icmp --icmp-type 8 -m limit ...
       -j ACCEPT``, then a DROP rule: which of 200 echo requests sent
       20 ms apart are answered fits the rule's token bucket. The bounds
       come from the send and reply times of each request on host A.
   * - ``test_filter_limit_recharge``
     - Limit 5/second, burst 5: after the bucket was emptied and left
       idle for 3 s, 50 requests sent at once fit a full bucket of 5.
   * - ``test_router_duplex``
     - With MASQUERADE, three rounds: A runs an iperf2 client sending
       to B and one receiving from B (``-R``), 4 streams each, at the
       same time for 20 s; every stream reports transferred bytes;
       after each round both node addresses answer and A pings B. Then
       ``ifconfig`` returns.
   * - ``test_router_ifdown_ifup``
     - Each side: after ``ifdown`` the side's host gets no reply from
       the node and A cannot reach B; after ``ifup`` and readdressing
       both work again.


``mrouter`` module
------------------

Sources: ``ntfc/tests/mrouter/test_mrouter_*.py``, helpers
``ntfc/tests/_mroute_common.py``. Multicast forwarding configured by
``routetl mrd`` with the ``MRT_*`` options, and a second IPv4 subnet on
the B side interface (see :doc:`architecture`).

Sessions: ``qemu-armv8a-mrouter``, ``rv-virt-mrouter``,
``qemu-intel64-mrouter``.

.. list-table::
   :header-rows: 1

   * - Test
     - PASS criterion
   * - ``test_mrouter_no_daemon``
     - No routing application: a group datagram from A does not reach
       B.
   * - ``test_mrouter_forward``
     - IPv4 and IPv6, A to B and B to A: a group with a ``(*,G)`` entry
       arrives intact, with its source, TTL 8 as 7.
   * - ``test_mrouter_other_group``
     - IPv4 and IPv6: a group without an entry is not forwarded.
   * - ``test_mrouter_wrong_parent``
     - A datagram from a vif that is not the parent of the entry is
       dropped.
   * - ``test_mrouter_oif_list``
     - An entry that lists only the parent forwards nothing.
   * - ``test_mrouter_ttl_threshold``
     - Threshold 4 on B: TTL 5 is forwarded, TTL 4 is not.
   * - ``test_mrouter_ttl_expired``
     - TTL 1 is not forwarded and gets no ICMP error.
   * - ``test_mrouter_link_local``
     - ``224.0.0.1`` and ``224.0.0.251`` with an entry stay on their
       link.
   * - ``test_mrouter_large``
     - Datagrams of 1472 and 4000 bytes (fragmented) arrive intact.
   * - ``test_mrouter_remove``
     - Forwarding stops after ``MRT_DEL_MFC``, ``MRT_DEL_VIF``,
       ``MRT_FLUSH`` (entries, vifs), ``MRT_DONE``, closing the socket,
       and exit of the application.
   * - ``test_mrouter_dup``
     - After ``dup()`` and closing the original, the duplicate is still
       the router.
   * - ``test_mrouter_link_down``
     - ``ifdown`` of the egress stops forwarding; after ``ifup`` it
       resumes without new configuration.
   * - ``test_mrouter_errno``
     - IPv4 and IPv6: second ``MRT_INIT``, UDP socket, ``MRT_DONE``
       without ownership, vif in use or out of range, unknown interface
       index, missing vif or entry, parent out of range fail with the
       errno of Linux.
   * - ``test_mrouter_version``
     - IPv4 and IPv6: ``MRT_VERSION`` reads ``0x0305``.
   * - ``test_mrouter_reinit``
     - IPv4 and IPv6: another socket can become router after
       ``MRT_DONE`` or a close.
   * - ``test_mrouter_igmp_report``
     - The router socket receives the IGMP report of host B for a group
       the node did not join.
   * - ``test_mrouter_limited_broadcast``
     - A datagram to ``255.255.255.255`` from A does not reach B (RFC
       1812 5.3.5.1).
   * - ``test_mrouter_martian_source``
     - Multicast, limited and directed broadcast source: a group
       datagram is not forwarded (RFC 1122 3.2.1.3).
   * - ``test_mrouter_martian_unicast``
     - The same sources on a unicast datagram to B: not forwarded.
   * - ``test_mrouter_alias_listed``
     - ``ifconfig`` shows the primary and the alias address.
   * - ``test_mrouter_alias_ifaddr``
     - ``SIOCGIFADDR`` of the alias and of the interface return their
       addresses.
   * - ``test_mrouter_alias_ifaddr_missing``
     - ``SIOCGIFADDR`` of an unused alias fails ``EADDRNOTAVAIL``.
   * - ``test_mrouter_alias_ping``
     - B pings both addresses; replies come from the pinged address.
   * - ``test_mrouter_alias_ping_other_interface``
     - A pings the B side address and the alias of the node.
   * - ``test_mrouter_alias_forward``
     - A pings and echoes 64 KiB of TCP with a host of the second
       subnet.
   * - ``test_mrouter_alias_udp_source``
     - The node sends UDP to the second subnet from the alias address.
   * - ``test_mrouter_alias_tcp_source``
     - The node connects over TCP to the second subnet from the alias
       address.
   * - ``test_mrouter_alias_getsockname``
     - ``getsockname()`` after a UDP ``connect()`` gives the alias
       address.
   * - ``test_mrouter_alias_udp_server``
     - A UDP server on any address answers on the alias address.
   * - ``test_mrouter_alias_masquerade``
     - MASQUERADE: the second subnet sees the alias address.
   * - ``test_mrouter_alias_martian_source``
     - Echo requests with the directed broadcast of either subnet as
       source get no reply; a host source does.
   * - ``test_mrouter_alias_down``
     - ``ifdown`` of the alias removes it and leaves the interface up.
   * - ``test_mrouter_alias_delete``
     - ``SIOCDIFADDR`` of the alias removes only the alias.
   * - ``test_mrouter_alias_second``
     - Two aliases and the primary address answer.
   * - ``test_mrouter_alias_table_full``
     - A third alias (table full) leaves the other addresses.

``crypto`` module
-----------------

Source: ``ntfc/tests/crypto/test_virtio_crypto.py``. Sessions
``qemu-armv8a-virtio-crypto``, ``qemu-intel64-virtio-crypto`` and
``rv-virt-virtio-crypto``: QEMU's built-in cryptodev backend serves a
virtio-crypto device; ``cryptotl`` (``apps/cryptotl``) uses
``/dev/crypto`` and QEMU's ``query-stats`` counters show what the device
served.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_virtio_crypto_encrypt``
     - SP 800-38A CBC (F.2) and CTR (F.5) with 128, 192 and 256 bit
       keys give the published ciphertext; the device served 64 bytes.
   * - ``test_virtio_crypto_decrypt``
     - The same vectors decrypt to the plaintext on the device.
   * - ``test_virtio_crypto_cbc_chaining``
     - One block per request (``COP_FLAG_UPDATE``) gives the same
       result as one request.
   * - ``test_virtio_crypto_in_place``
     - Source and destination in one buffer.
   * - ``test_virtio_crypto_interleaved_sessions``
     - Three CBC sessions used block by block in turn keep their own
       key and chain.
   * - ``test_virtio_crypto_session_churn``
     - 600 sessions created, used and destroyed; more than the backend
       holds at once.
   * - ``test_virtio_crypto_parallel``
     - Four threads with different modes and keys, 100 requests each,
       every result correct.
   * - ``test_virtio_crypto_one_session_both_ways``
     - One session encrypts and then decrypts (``crypt_op.op``).
   * - ``test_virtio_crypto_large``
     - 4, 64 and 512 KiB: one request equals 1 KiB chained requests and
       decrypts back; byte counters match.
   * - ``test_virtio_crypto_invalid_request``
     - A 120 bit key and a 15 byte CBC request fail; the next request
       works.
   * - ``test_virtio_crypto_unoffered_service``
     - A SHA-256 or HMAC session, which the device does not offer, fails;
       the device keeps serving AES.

``rpproxy`` modules
-------------------

Source: ``ntfc/tests/rpproxy/``. Sessions ``qemu-armv8a-rpproxy`` and
``qemu-intel64-rpproxy``: two QEMU
nodes (rptun over ivshmem). Node 0 owns a virtio I2C bus, a virtio
SPI controller (``_vhost_user.py``) and the software crypto driver and
exports them (``rpdrvtl server``, ``apps/rpdrvtl``); node 1 registers the
RPMsg proxies (``rpdrvtl client``) and uses them with ``i2ctl``,
``spitl`` and ``cryptotl -r``. The device logs show what reached the bus.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_rpproxy_i2c_write``
     - A 63 byte write from node 1 reaches the EEPROM unchanged.
   * - ``test_rpproxy_i2c_write_read``
     - A write-read transfer stays one group on the bus; 64 bytes read.
   * - ``test_rpproxy_i2c_ten_bit_address``
     - A 10-bit address transfer reaches the 10-bit EEPROM.
   * - ``test_rpproxy_i2c_absent_device``
     - An absent address gives node 1 the errno node 0 gets; the next
       transfer works.
   * - ``test_rpproxy_spi_full_duplex``
     - 64 bytes exchanged and looped back.
   * - ``test_rpproxy_spi_half_duplex_write``
     - Write without receive.
   * - ``test_rpproxy_spi_half_duplex_read``
     - Read without transmit.
   * - ``test_rpproxy_spi_transfer_params``
     - Chip select, mode, word size and frequency reach the device.
   * - ``test_rpproxy_spi_sequence``
     - A three transfer sequence with deselect between transfers.
   * - ``test_rpproxy_crypto_cbc``
     - SP 800-38A F.2 encrypt and decrypt on the other core.
   * - ``test_rpproxy_crypto_cbc_chaining``
     - One block per request gives the same result.
   * - ``test_rpproxy_crypto_interleaved_sessions``
     - Three remote sessions used in turn.
   * - ``test_rpproxy_crypto_session_churn``
     - 100 sessions in turn, with 8 client slots.
   * - ``test_rpproxy_crypto_parallel``
     - Four threads at once, every result correct.
   * - ``test_rpproxy_crypto_large``
     - 1, 4 and 64 KiB requests, one-shot equal to chained.
   * - ``test_rpproxy_crypto_digest``
     - SHA-256 and HMAC-SHA-256 fed in two requests.
   * - ``test_rpproxy_crypto_one_session_both_ways``
     - One remote session encrypts and then decrypts.
   * - ``test_rpproxy_crypto_invalid_request``
     - A 120 bit key is refused; the session after it works.
   * - ``test_rpproxy_crypto_partial_block``
     - A 15 byte AES-CBC request is refused.

The same session runs the rpmsg character device tests
(``ntfc/tests/rpproxy/test_rpmsg_char.py``, ``apps/rpchartl``): node 1
against an echo server on node 0, expectations from Linux
``rpmsg_char``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_rpmsg_char_message_boundaries``
     - Each read returns one message of 1, 100 and 400 bytes.
   * - ``test_rpmsg_char_short_read_discards``
     - A short read drops the rest of the message.
   * - ``test_rpmsg_char_nonblock_read``
     - ``EAGAIN`` on an empty queue with ``O_NONBLOCK``.
   * - ``test_rpmsg_char_poll``
     - ``POLLIN`` only while a message is queued.
   * - ``test_rpmsg_char_two_readers``
     - Two blocked readers get one message each.
   * - ``test_rpmsg_char_burst_in_order``
     - 50 queued messages read back in order.
   * - ``test_rpmsg_char_oversized_write``
     - ``EMSGSIZE`` for a message larger than an rpmsg buffer.
   * - ``test_rpmsg_char_destroy_wakes_reader``
     - ``RPMSG_DESTROY_EPT_IOCTL`` ends a blocked read with ``EPIPE``
       and removes the node.
   * - ``test_rpmsg_char_release``
     - ``RPMSG_RELEASE_DEV_IOCTL`` removes the node.

``cyphal`` module
-----------------

Source: ``ntfc/tests/cyphal/test_cyphal.py``. ``cyphaltl``
(libopencyphal on SocketCAN) on the node; pycyphal and raw frames on
the host, on the vcan bus ``can0`` (CTU CAN FD on QEMU). Raw frame
expectations are quoted from the Cyphal Specification in the tests.
Sessions: ``sim-cyphal``, ``qemu-armv8a-cyphal``,
``qemu-intel64-cyphal``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_cyphal_publish``
     - pycyphal receives 3 messages of the node in order, classic CAN and CAN FD, 1 to 1000 bytes.
   * - ``test_cyphal_echo``
     - The node receives 3 pycyphal messages and republishes them intact, 1 to 1000 bytes, frames 1 ms apart.
   * - ``test_cyphal_can_id``
     - CAN ID fields of a message: priority, flags, reserved bits, subject-ID, node-ID; 29-bit data frame.
   * - ``test_cyphal_transfer_id_wrap``
     - 40 single frame transfers: tail bytes count the transfer-ID modulo 32.
   * - ``test_cyphal_multi_frame``
     - Full MTU frames, start/end/toggle bits, payload, zero padding and big-endian CRC-16/CCITT-FALSE.
   * - ``test_cyphal_discard``
     - A transfer with a wrong CRC or reserved bit 23 or 7 set is dropped; the next one arrives.
   * - ``test_cyphal_reserved_bits_ignored``
     - A transfer with reserved bits 22 and 21 clear is received.
   * - ``test_cyphal_duplicate``
     - A repeated transfer is received once.

``dronecan`` module
-------------------

Source: ``ntfc/tests/dronecan/test_dronecan.py``. ``dronecantl``
(libdronecan on ``/dev/can0``) on the node; pydronecan on the host, on
the vcan bus ``can0``. libdronecan needs a 32-bit target. Sessions:
``sim-dronecan`` (32-bit sim).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_dronecan_node_status``
     - NodeStatus at least every second: uptime and transfer-ID count up, healthy, operational, vendor code.
   * - ``test_dronecan_get_node_info``
     - 3 GetNodeInfo requests return name, versions, unique ID and status.
   * - ``test_dronecan_key_value``
     - KeyValue messages with 0 to 58 byte keys come back intact from the node.
   * - ``test_dronecan_key_value_burst``
     - 20 short KeyValue messages sent back to back all come back.

``opcua`` module
----------------

Source: ``ntfc/tests/opcua/test_opcua.py``. The S2OPC server
(``apps/examples/s2opc``, ``CONFIG_EXAMPLES_S2OPC``) on node 0; asyncua
and raw UACP messages on the host. Expected results are quoted from
OPC 10000-4, -5 and -6 in the tests. Sessions: ``sim-opcua``,
``qemu-armv8a-opcua``, ``rv-virt-opcua``, ``qemu-intel64-opcua``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_opcua_hello_ack``
     - UACP Hello with 8192, 65535 and 1000000 byte buffers: the Acknowledge buffers are at least 8192 and not larger than asked.
   * - ``test_opcua_uacp_error``
     - Unknown MessageType or an EndpointUrl over 4096 bytes: Error with ``Bad_TcpMessageTypeInvalid`` / ``Bad_TcpEndpointUrlInvalid``, connection closed, the server still serves.
   * - ``test_opcua_get_endpoints``
     - One endpoint: SecurityMode None, anonymous users only.
   * - ``test_opcua_username_rejected``
     - A session with user name and password is refused (``Bad_IdentityTokenInvalid`` or ``Rejected``).
   * - ``test_opcua_server_status``
     - ServerState is Running; CurrentTime advances with real time.
   * - ``test_opcua_write_read``
     - Boolean, Byte, Int16, UInt32 and String (13 and 60000 bytes) values are read back after a write.
   * - ``test_opcua_write_type_mismatch``
     - Writing a String to an Int16 gives ``Bad_TypeMismatch`` and keeps the value.
   * - ``test_opcua_read_errors``
     - Unknown node: ``Bad_NodeIdUnknown``; Value of an Object: ``Bad_AttributeIdInvalid``.
   * - ``test_opcua_browse_next``
     - Browse with one reference per node, then BrowseNext, returns every reference once.
   * - ``test_opcua_subscription``
     - A data MonitoredItem reports the first value and 5 changes in order.
   * - ``test_opcua_concurrent_sessions``
     - 5 sessions are open at once, each reads 20 times.
   * - ``test_opcua_client_abort``
     - After 3 clients drop with a TCP RST the server serves a new session.
   * - ``test_opcua_session_leak``
     - Used heap grows under 8 KiB over 20 more sessions.
   * - ``test_opcua_server_restart``
     - Twice: SIGINT ends the server and a new one on the same port serves a session.

``tls`` module
--------------

Source: ``ntfc/tests/tls/test_tls.py``, helpers
``ntfc/tests/_tls_common.py``. ``tlstl`` (Mbed TLS) on node 0 against
OpenSSL peers on the host (Python ``ssl``). Each session the host
creates a P-256 test PKI with ``openssl ca``: CA, server certificates
for ``tls.testlab`` (valid, expired 1 day ago, valid from tomorrow,
wrong name, signed by an unknown CA) and ``node.testlab`` for the node
server; files go to a tmpfs at ``/tl`` over TFTP. Before each test the
node clock is set from a host SNTP server, unless it is within 60 s.
Sessions: ``sim-tls``, ``qemu-armv8a-tls``, ``rv-virt-tls``,
``rv-virt64-tls``, ``qemu-intel64-tls``. "Heap freed": ``free`` reports no more used
bytes than before the test, once tlstl has exited; "no IOB leaked": the
``net_leak`` check of the ``ip`` driver tests.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_tls_client_interop``
     - TLS 1.2 and 1.3 (host allows one): node client echoes 256 KiB
       intact through the host server; both sides send ``close_notify``.
   * - ``test_tls_server_interop``
     - TLS 1.2 and 1.3: the host client verifies the node certificate
       and echoes 256 KiB intact through the node server; the node
       answers ``close_notify`` and reports PASS.
   * - ``test_tls_cert_clock_unset``
     - After a reboot, before NTP, the node client rejects the valid
       certificate as not yet valid (``MBEDTLS_X509_BADCERT_FUTURE``
       only, ``MBEDTLS_ERR_X509_CERT_VERIFY_FAILED``).
   * - ``test_tls_cert_reject``
     - TLS 1.2 and 1.3, expired / not yet valid / wrong name / unknown
       CA: the handshake fails with
       ``MBEDTLS_ERR_X509_CERT_VERIFY_FAILED``, the verification flags
       are exactly ``EXPIRED`` / ``FUTURE`` / ``CN_MISMATCH`` /
       ``NOT_TRUSTED``, no application data is exchanged, heap freed.
   * - ``test_tls_cert_alert``
     - The host server receives the alert RFC 8446 6.2 names:
       ``certificate_expired`` for the expired and the not yet valid
       certificate, ``unknown_ca`` for the unknown CA.
   * - ``test_tls_peer_reset``
     - Node client (receiving) or server (echoing): the host sends
       128 KiB, then a TCP RST. The node reports the end as a reset
       with ``ECONNRESET``; heap freed, no IOB leaked.
   * - ``test_tls_truncation``
     - Node client or server: the host sends 128 KiB, then a TCP FIN
       without ``close_notify``. The node receives the 128 KiB intact
       and reports the end of stream as truncation (FAIL ``end=eof``),
       not as a clean close; heap freed.
   * - ``test_tls_handshake_lossy``
     - netem on ``tl-br0`` in both directions (20 ms +- 10 ms delay, 5%
       loss, 25% reordering), TLS 1.2 and 1.3, node client and server:
       5 sessions of 16 KiB echo all pass, each read within 30 s.
   * - ``test_tls_concurrent_sessions``
     - Node client or server: 16 sessions, 4 at a time, 32 KiB echo
       each, all end with ``close_notify``; heap freed, no IOB leaked.
   * - ``test_tls_server_restart``
     - The node closes a finished server session first (TIME_WAIT); a
       new server on the same port (``SO_REUSEADDR``) binds and serves
       another session.
   * - ``test_tls_session_churn``
     - 40 back-to-back node client sessions of 1 KiB all pass; heap
       freed, no IOB leaked, NSH answers.

``hw`` module
-------------

Source: ``ntfc/tests/hw/test_hw_*.py``, board tables in
``ntfc/tests/hw/_hw_rig.py``, boards in :doc:`hardware`. Real boards,
run with ``tools/hw/run.sh``. Every test runs one ``hwtl`` subcommand
(``apps/hwtl``) and passes on ``hwtl: PASS``. Tests are parametrized by
the board's entries; a board without entries for a test skips it.
Tests without entries run on every board.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_hw_clock_accuracy``
     - The board ``CLOCK_MONOTONIC`` time between two newlines that the
       host sends 20 s apart is within 2 % of the host time.
   * - ``test_hw_eth_console_under_load``
     - 300 ``echo`` replies on the console are intact while the host
       floods the board with UDP.
   * - ``test_hw_eth_ifdown_ifup``
     - 5 ``ifdown``/``ifup`` cycles: the board answers pings after each,
       and the free IOBs (``/proc/mempool``) are the same after the cycles.
   * - ``test_hw_eth_ping_burst``
     - 500 host pings 10 ms apart (56 and 1472 bytes), no loss.
   * - ``test_hw_eth_ping_sizes``
     - Host pings of every payload size 1..1472 with two patterns, no
       loss and no wrong data in the replies.
   * - ``test_hw_eth_tcp_throughput``
     - Median of 3 board iperf runs, board to host and host to board,
       is not below the board floor (``FLOORS``).
   * - ``test_hw_eth_udp_lossless``
     - Host UDP at 15 Mbit/s for 5 s: the board receives at least 99 %.
   * - ``test_hw_eth_udp_overload``
     - Host UDP at 50 Mbit/s: the board rate is not below the board floor
       and the board answers pings after it.
   * - ``test_hw_oneshot_delay``
     - Per entry (``<dev> <us>``, 0 = half the maximum delay): the delay
       fires, early by at most 1 tick, late by at most 2 ticks + 2 ms
       (``CONFIG_ONESHOT``).
   * - ``test_hw_rng_fips``
     - Per entry (``<dev> <blocks>``): every 2500-byte block passes the
       FIPS 140-2 monobit and poker tests, no two equal consecutive
       32-bit words in the stream (``CONFIG_DEV_RANDOM``).
   * - ``test_hw_rtc_alarm``
     - Per entry (``<dev> <id> <s>``): the alarm is active after it is set
       and fires not before ``<s>`` and at most 1 s later
       (``CONFIG_RTC_ALARM``).
   * - ``test_hw_rtc_cancel``
     - Per entry (``<dev> <id> <s>``): an alarm cancelled right after it is
       set is inactive and does not fire (``CONFIG_RTC_ALARM``).
   * - ``test_hw_rtc_periodic``
     - Per entry (``<dev> <period_ms> <ms>``): the wakeups counted in
       ``<ms>`` are within 1 of ``<ms>`` / period (``CONFIG_RTC_PERIODIC``).
   * - ``test_hw_rtc_time``
     - Per entry (``<dev> <ms>``): the time set (31 Dec 23:59:58) is read
       back, and after ``<ms>`` the RTC advanced by the elapsed time
       within 1 s, across the year rollover (``CONFIG_RTC_DRIVER``).
   * - ``test_hw_sched_fifo``
     - Two busy ``SCHED_FIFO`` threads A then B of equal priority: B does
       not run within 500 ms (POSIX 2.8.4 thread lists). Skipped with
       ``CONFIG_DISABLE_PTHREAD`` or ``CONFIG_SMP``.
   * - ``test_hw_timer_period``
     - Per entry (``<dev> <period_us> <ms>``): the expirations counted in
       ``<ms>`` are within 2 % (+1) of ``<ms>`` / period
       (``CONFIG_TIMER``).

Sessions of the ``hw`` module (``modules: Testlab_Hw``, defconfig
``configs/hw-rig1`` of the board):

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Session
     - Devices
   * - ``nucleo-g071rb-hw-rig1``
     - ``/dev/lptimer1``, ``/dev/lponeshot2``
   * - ``nucleo-c092rc-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer3``, ``/dev/oneshot14``, ``/dev/oneshot16``
   * - ``nucleo-c562re-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/lptimer1``, ``/dev/oneshot6``
   * - ``nucleo-f091rc-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/oneshot6``, ``/dev/oneshot14``
   * - ``nucleo-f446re-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/oneshot6``, ``/dev/oneshot5``
   * - ``nucleo-f722ze-hw-rig1``
     - ``/dev/lptimer1``
   * - ``nucleo-f767zi-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer5``, ``/dev/timer6``, ``/dev/lptimer1``, ``/dev/oneshot7``
   * - ``nucleo-l552ze-hw-rig1``
     - ``/dev/timer2``, ``/dev/lptimer1``, ``/dev/lptimer3``, ``/dev/oneshot6``, ``/dev/lponeshot2``
   * - ``nucleo-u083rc-hw-rig1``
     - ``/dev/timer2``, ``/dev/lptimer2``, ``/dev/oneshot6``, ``/dev/lponeshot3``
   * - ``nucleo-u3c5zi-q-hw-rig1``
     - ``/dev/lptimer1``, ``/dev/lptimer3``, ``/dev/lponeshot2``, ``/dev/lponeshot4``
   * - ``nucleo-l073rz-hw-rig1``
     - ``/dev/lptimer1``
   * - ``nucleo-l476rg-hw-rig1``
     - ``/dev/timer2``, ``/dev/lptimer1``, ``/dev/oneshot6``, ``/dev/lponeshot2``
   * - ``nucleo-f303ze-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/oneshot6``
   * - ``nucleo-c071rb-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer3``, ``/dev/oneshot14``, ``/dev/oneshot16``
   * - ``nucleo-h533re-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/lptimer1``, ``/dev/oneshot6``, ``/dev/lponeshot2``, ``/dev/random``
   * - ``nucleo-h743zi-hw-rig1``
     - ``/dev/timer2``, ``/dev/timer7``, ``/dev/lptimer1``, ``/dev/lptimer3``, ``/dev/lptimer5``, ``/dev/oneshot6``, ``/dev/lponeshot2``, ``/dev/lponeshot4``, ``/dev/random``
   * - ``stm32h573i-dk-hw-rig1``
     - ``/dev/rtc0``

Ethernet sessions (the Ethernet tests above, defconfig ``configs/hw-net1``
of the board): ``nucleo-f439zi-hw-net1``, ``stm32h573i-dk-hw-net1``.
``nuc-hw-net1`` runs the same tests on the x86-64 PC (`PXE sessions` in
:doc:`hardware`), which has no throughput floors.

``web`` module
--------------

Source: ``ntfc/tests/web/test_web_uip.py`` (uIP web server, HTTP/1.0)
and ``ntfc/tests/web/test_web_thttpd.py`` (thttpd, HTTP/1.1), helpers
``ntfc/tests/_web_common.py``. Clients: raw sockets and curl on the
host. Expectations: RFC 1945, RFC 9110, RFC 9112, RFC 3875 and the
Kconfig help. See "Web servers" in :doc:`architecture`. Sessions:
``sim-web``, ``qemu-armv8a-web``, ``rv-virt-web``, ``qemu-intel64-web``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_uip_get``
     - GET with HTTP/1.0 and 1.1 returns 11 sizes from 1 to 200000 bytes intact, around the TCP segment, the server buffer and 64 KiB.
   * - ``test_uip_get_empty``
     - An empty file: 200, or 204 without ``Content-Length``.
   * - ``test_uip_curl``
     - curl downloads 200000 bytes with HTTP/1.0 and 1.1.
   * - ``test_uip_curl_keepalive``
     - curl gets three files over one connection.
   * - ``test_uip_head``
     - HEAD: status and length of GET, no content.
   * - ``test_uip_not_found``
     - Missing files give 404.
   * - ``test_uip_method_unknown``
     - Unknown methods give 501.
   * - ``test_uip_malformed``
     - Nine malformed requests are refused; the server goes on.
   * - ``test_uip_split_request``
     - A request split at every byte, within a line, between CR and LF, before the last CR LF.
   * - ``test_uip_uri_longest``
     - The longest path of ``HTTPD_MAXPATH`` is served.
   * - ``test_uip_uri_too_long``
     - Longer URIs up to 9000 bytes give a 4xx code.
   * - ``test_uip_header_many``
     - 200 header fields, more than the buffer, are read.
   * - ``test_uip_header_too_long``
     - A 9000-byte field gives a 4xx code.
   * - ``test_uip_header_empty_value``
     - A field without a value is accepted.
   * - ``test_uip_traversal``
     - ``..``, plain and escaped, does not reach a file outside the document root.
   * - ``test_uip_uri_decode``
     - ``%xx`` in a URI is decoded.
   * - ``test_uip_simple_request``
     - An HTTP/0.9 request gets the file alone.
   * - ``test_uip_keepalive``
     - Five files over one connection, closed after the request without ``keep-alive``.
   * - ``test_uip_keepalive_not_found``
     - 404 responses keep the connection.
   * - ``test_uip_keepalive_end``
     - No data after the client ended a kept-alive connection.
   * - ``test_uip_timeout``
     - A client silent before or within the request gets 408 after 3 s.
   * - ``test_uip_cgi``
     - A CGI function sends 0 to 10000 bytes.
   * - ``test_uip_parallel``
     - 33 downloads by 5 clients are intact.
   * - ``test_uip_abort``
     - Clients that reset or close within the request end their server thread.
   * - ``test_uip_sendfile_reset``
     - sendfile() returns when the peer resets the connection while it looks for the hardware address.
   * - ``test_uip_leak``
     - Good, bad and unfinished requests leave no thread, connection, heap or IOB behind.
   * - ``test_thttpd_get``
     - GET with HTTP/1.0 and 1.1 returns 17 sizes from 1 to 200000 bytes intact.
   * - ``test_thttpd_get_empty``
     - An empty file has no content.
   * - ``test_thttpd_curl``
     - curl downloads two files with HTTP/1.0 and 1.1.
   * - ``test_thttpd_head``
     - HEAD: status and length of GET, no content.
   * - ``test_thttpd_not_found``
     - Missing files give 404.
   * - ``test_thttpd_method_unknown``
     - Unknown methods give 501.
   * - ``test_thttpd_malformed``
     - Seven malformed requests are refused; the server goes on.
   * - ``test_thttpd_error_status_line``
     - The answer to a malformed request has an HTTP status line.
   * - ``test_thttpd_split_request``
     - As ``test_uip_split_request``.
   * - ``test_thttpd_uri_too_long``
     - A 20000-byte URI gives 414.
   * - ``test_thttpd_header_many``
     - 10 and 1000 header fields: served or a 4xx code.
   * - ``test_thttpd_header_empty_value``
     - A field without a value is accepted.
   * - ``test_thttpd_traversal``
     - ``..``, plain and escaped, does not reach a file outside the document root.
   * - ``test_thttpd_uri_decode``
     - ``%xx`` in a URI is decoded.
   * - ``test_thttpd_simple_request``
     - An HTTP/0.9 request gets the file alone.
   * - ``test_thttpd_version``
     - The response has version 1.0 or 1.1 whatever the request has.
   * - ``test_thttpd_absolute_form``
     - A whole URI as request target is accepted.
   * - ``test_thttpd_field_invalid``
     - 400 for no or two Host fields, a space before the colon and invalid ``Content-Length`` fields.
   * - ``test_thttpd_range``
     - A 206 response holds exactly the range it declares.
   * - ``test_thttpd_range_ignored``
     - ``Range`` is ignored with an unknown unit and with HEAD.
   * - ``test_thttpd_modified_since``
     - ``If-Modified-Since``: 304 for the date of the file, the file for an old date.
   * - ``test_thttpd_index``
     - A directory URI returns ``index.html``.
   * - ``test_thttpd_redirect``
     - A directory URI without a slash is redirected, with its query.
   * - ``test_thttpd_cgi_env``
     - A CGI program gets its meta-variables and arguments.
   * - ``test_thttpd_cgi_query_empty``
     - ``QUERY_STRING`` is set without a query.
   * - ``test_thttpd_cgi_post``
     - Bodies of 1 to 70000 bytes reach the CGI program.
   * - ``test_thttpd_cgi_post_buffered``
     - So does a body that comes with the header.
   * - ``test_thttpd_cgi_post_split``
     - So does a body in late segments.
   * - ``test_thttpd_cgi_post_chunked``
     - A chunked body is decoded or refused with 411.
   * - ``test_thttpd_cgi_output``
     - 0 to 100000 bytes of CGI output arrive intact.
   * - ``test_thttpd_cgi_status``
     - ``Status`` of the program is the status of the response.
   * - ``test_thttpd_cgi_location``
     - ``Location`` of the program gives 302.
   * - ``test_thttpd_cgi_newline``
     - LF in the CGI header becomes CR LF.
   * - ``test_thttpd_cgi_head``
     - HEAD on a CGI program has no content.
   * - ``test_thttpd_cgi_unknown``
     - A missing CGI program is an error.
   * - ``test_thttpd_parallel``
     - 51 downloads by 8 clients are intact.
   * - ``test_thttpd_parallel_cgi``
     - Four CGI programs at a time do not mix their output.
   * - ``test_thttpd_idle``
     - 14 silent clients are dropped in favour of a new one.
   * - ``test_thttpd_abort``
     - Clients that reset or close at six points do not stop the server.
   * - ``test_thttpd_cgi_abort``
     - A client that resets within the CGI output or closes within the body ends the program, not the server.
   * - ``test_thttpd_leak``
     - As ``test_uip_leak``, for files and for CGI programs.

``webscript`` module
--------------------

Source: ``ntfc/tests/webscript/test_web_mmap.py`` (mapped files and
``%!`` scripts) and ``ntfc/tests/webscript/test_web_thttpd_default.py`` (thttpd with its
default buffer) in sessions ``sim-web-mmap``, ``qemu-armv8a-web-mmap``,
``rv-virt-web-mmap``, ``qemu-intel64-web-mmap``; ``ntfc/tests/webscript/test_web_classic.py``
(files compiled in) in sessions ``sim-web-classic``,
``qemu-armv8a-web-classic``, ``rv-virt-web-classic``,
``qemu-intel64-web-classic``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_mmap_get``
     - GET returns 1 to 65537 bytes intact.
   * - ``test_mmap_not_found``
     - Missing files and pages give 404.
   * - ``test_mmap_script``
     - Script pages: text only, function calls, includes, ``%`` in the text, more than 65535 bytes.
   * - ``test_mmap_script_http10``
     - An HTTP/1.0 client gets a page without chunks.
   * - ``test_mmap_traversal``
     - ``..`` does not lead out of the document root.
   * - ``test_mmap_parallel``
     - 20 pages by 5 clients are intact.
   * - ``test_mmap_abort``
     - Clients that reset a page do not stop the server.
   * - ``test_mmap_leak``
     - Script pages leave no thread, connection, heap or IOB behind.
   * - ``test_classic_get``
     - Every plain file of the example is intact.
   * - ``test_classic_script``
     - Every script page has its text and included files.
   * - ``test_classic_index``
     - ``/`` is the index page.
   * - ``test_classic_error_page``
     - 404 sends ``404.html``.
   * - ``test_classic_name_exact``
     - A URI that only starts like a file name gives 404.
   * - ``test_classic_abort``
     - Clients that reset a page do not stop the server.
   * - ``test_classic_leak``
     - Requests leave no thread, connection, heap or IOB behind.
   * - ``test_thttpd_default_get``
     - GET returns 1 to 5000 bytes intact.
   * - ``test_thttpd_default_range``
     - A 206 response has a whole header section.
   * - ``test_thttpd_default_cgi_end``
     - The connection closes after a CGI program ended.
   * - ``test_thttpd_default_leak``
     - As ``test_mmap_leak``, for files.

``pgrp`` module
---------------

Source: ``ntfc/tests/pgrp/test_pgrp.py``. Process groups, sessions and
the foreground group of a pseudo-terminal (``pgrptl``), one node. The
terminal tests run in a new session that takes the pseudo-terminal as its
controlling terminal.

.. list-table::
   :header-rows: 1

   * - Session
     - Manifest
   * - ``sim-pgrp``
     - ``ntfc/manifest-ci-sim.yaml``
   * - ``qemu-armv8a-pgrp``
     - ``ntfc/manifest-ci-qemu-armv8a.yaml``
   * - ``qemu-armv8a-pgrp-knsh``
     - ``ntfc/manifest-ci-qemu-armv8a.yaml``
   * - ``qemu-intel64-pgrp``
     - ``ntfc/manifest-ci-qemu-intel64.yaml``
   * - ``qemu-intel64-pgrp-knsh``
     - ``ntfc/manifest-ci-qemu-intel64.yaml``
   * - ``rv-virt-pgrp``
     - ``ntfc/manifest-ci-rv-virt.yaml``
   * - ``rv-virt64-pgrp-knsh``
     - ``ntfc/manifest-ci-rv-virt64.yaml``
   * - ``nuc-hw-pgrp``
     - ``ntfc/manifest-hw-nuc.yaml``
   * - ``nuc-hw-pgrp-knsh``
     - ``ntfc/manifest-hw-nuc.yaml``

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_pgrp_zombie_kill``
     - ``kill(-pgrp, 0)``, ``killpg()`` and a signal succeed for a group of which only a zombie is left; ``ESRCH`` after the wait.
   * - ``test_pgrp_zombie_getpgid``
     - ``getpgid()`` and ``getsid()`` of a zombie child.
   * - ``test_pgrp_zombie_join``
     - ``setpgid()`` of another child joins a group that only a zombie is in.
   * - ``test_pgrp_zombie_spawn_join``
     - ``POSIX_SPAWN_SETPGROUP`` joins such a group.
   * - ``test_pgrp_zombie_setsid``
     - ``setsid()`` gives ``EPERM`` while a zombie is in the group with the caller's ID.
   * - ``test_pgrp_leader_gone``
     - After the leader is waited for, the group ID still works with ``getpgid()``, ``kill()``, a spawn join, ``killpg()`` and ``waitpid()``.
   * - ``test_pgrp_wait_moved``
     - ``waitpid()`` by group follows children that moved with ``setpgid()`` and ``setsid()``.
   * - ``test_pgrp_thread_signal``
     - ``killpg()`` and ``kill(-pgrp)`` run the handler of a four-thread member once each; its threads see the same IDs.
   * - ``test_pgrp_thread_setpgid``
     - ``setpgid(0, 0)`` in a second thread moves the process.
   * - ``test_pgrp_thread_spawn``
     - A child that a second thread spawns: ``getppid()``, group and ``waitpid(-pgrp)`` as for any child.
   * - ``test_pgrp_thread_fork``
     - ``setpgid()`` moves a child that a second thread forked (skip without ``fork()``).
   * - ``test_pgrp_exec_group``
     - ``execvp()`` keeps the process ID, group, session and parent of a group leader.
   * - ``test_pgrp_exec_session``
     - The same for a session leader.
   * - ``test_pgrp_spawn_fail_nochild``
     - ``posix_spawn()`` with a group that does not exist gives ``EPERM`` and makes no child.
   * - ``test_pgrp_orphan_ttin``
     - ``SIGTTIN`` and ``SIGTTOU`` do not stop an orphaned group; they stop another group.
   * - ``test_pgrp_orphan_parent_exit``
     - After the parent exits, ``SIGTSTP`` does not stop the child.
   * - ``test_pgrp_tty_intr_background``
     - INTR signals each foreground process and no background one.
   * - ``test_pgrp_tty_susp``
     - SUSP stops the foreground group; ``waitpid()`` reports both stops and both continues.
   * - ``test_pgrp_tty_winsize``
     - ``tcsetwinsize()`` sends ``SIGWINCH`` to the foreground group, not for an unchanged size.
   * - ``test_pgrp_tcgetsid``
     - ``tcgetsid()`` gives the session ID also with another group in the foreground.
   * - ``test_pgrp_tcsetpgrp_no_group``
     - ``tcsetpgrp()`` to a group that does not exist: ``EPERM``.
   * - ``test_pgrp_tcsetpgrp_session``
     - ``tcsetpgrp()`` to a group of another session: ``EPERM``.

``partition`` module
--------------------

Sources: ``ntfc/tests/partition/test_partition_{gpt,mbr,node,tools}.py``.
GPT and MBR partition tables on one node with two disks, one with
512-byte and one with 4096-byte logical blocks (see
:doc:`architecture`). The tables are made on the host or by ``mkgpt``
and ``mkmbr``; ``partx`` on the host has to find the same partitions.

.. list-table::
   :header-rows: 1

   * - Session
     - Manifest
   * - ``sim-partition``
     - ``ntfc/manifest-ci-sim.yaml``
   * - ``qemu-armv8a-partition``
     - ``ntfc/manifest-ci-qemu-armv8a.yaml``
   * - ``rv-virt-partition``
     - ``ntfc/manifest-ci-rv-virt.yaml``
   * - ``qemu-intel64-partition``
     - ``ntfc/manifest-ci-qemu-intel64.yaml``

GPT parser:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_gpt_partitions``
     - One-block, adjacent and last possible partition, 35-character
       name: start, size and name as on the host.
   * - ``test_gpt_entry_slots``
     - 4, 128 and 256 entries: used entries between unused ones and the
       last entry are found.
   * - ``test_gpt_all_entries``
     - 128 partitions in 128 entries.
   * - ``test_gpt_entry_size``
     - ``SizeOfPartitionEntry`` 256 and 512: both partitions are found.
   * - ``test_gpt_empty``
     - A valid table without entries in use: success, no partition.
   * - ``test_gpt_header_size_block``
     - ``HeaderSize`` 512 with its CRC is valid.
   * - ``test_gpt_backup``
     - Signature, CRCs, ``MyLBA``, ``HeaderSize`` or entry array of the
       primary damaged: the partitions come from the backup.
   * - ``test_gpt_backup_place``
     - Primary header wiped or its ``AlternateLBA`` damaged: the backup
       in the last LBA is used.
   * - ``test_gpt_header_size_huge``
     - ``HeaderSize`` 0xffffffff in the primary: the backup is used.
   * - ``test_gpt_bad_backup``
     - Backup header or entries wiped: the primary is used.
   * - ``test_gpt_both_damaged``
     - Both copies damaged: no partition, also not the protective one.
   * - ``test_gpt_num_entries_huge``
     - Both headers claim 33554433 entries: no partition.
   * - ``test_gpt_num_entries_round``
     - Both headers claim 33554431 entries: no partition.
   * - ``test_gpt_entry_small``
     - Both headers claim entries of 1, 16 or 64 bytes: no partition.
   * - ``test_gpt_protective_slot``
     - Record of type 0xEE in slot 1, 2 or 3 of the MBR: the GPT is
       used.
   * - ``test_gpt_stale``
     - A legacy MBR in front of an old GPT: the MBR partitions.
   * - ``test_gpt_entry_range``
     - An entry after the disk, over a table or with its end before its
       start gives no partition; the other two are found.
   * - ``test_gpt_entry_overlap``
     - Overlapping entries are reported as written.
   * - ``test_gpt_4k``
     - GPT on 4096-byte logical blocks.

MBR parser:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_mbr_primary``
     - One to four primary partitions, up to the first and last sector,
       unordered, with empty records.
   * - ``test_mbr_empty``
     - Four empty records: success, no partition.
   * - ``test_mbr_return_value``
     - ``parse_block_partition()`` returns 0 for a valid MBR.
   * - ``test_mbr_no_signature``
     - Without 0xaa55: an error, no partition.
   * - ``test_mbr_host_tool``
     - Three partitions written by ``mpartition``.
   * - ``test_mbr_extended``
     - Extended partition of type 0x05, 0x0f, 0x85 with one logical
       drive.
   * - ``test_mbr_logical``
     - Two and five logical drives.
   * - ``test_mbr_ebr_no_signature``
     - EBR without signature: only the primary partition.
   * - ``test_mbr_ebr_bad_link``
     - A link to its own EBR or outside the disk: the parser returns,
       the existing partitions are reported once.
   * - ``test_mbr_ebr_loop``
     - A loop of links between three EBRs: the parser returns, only existing
       partitions are reported.
   * - ``test_mbr_after_disk``
     - A partition that starts or ends after the disk is not reported
       beyond it.
   * - ``test_mbr_overlap``
     - Overlapping records: the MBR is not valid, no partition.
   * - ``test_mbr_4k``
     - MBR on 4096-byte logical blocks.

Partition nodes:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_partition_info``
     - ``BIOC_PARTINFO`` and ``BIOC_GEOMETRY`` of three registered
       partitions.
   * - ``test_partition_mbr_nodes``
     - MBR partitions registered by index read as the image.
   * - ``test_partition_read``
     - Reads at the start, across, at and after the end: the data of the
       partition, then 0.
   * - ``test_partition_write``
     - Writes at the start and end change only these sectors; across and
       after the end nothing outside changes.
   * - ``test_partition_driver_end``
     - Block driver ``read`` and ``write`` across, at and after the end:
       nothing outside is read or written, the node still works.
   * - ``test_partition_fat``
     - Host-made FAT in two adjacent partitions: files in both
       directions, ``ENOSPC``, ``fsck.fat``; nothing outside changes.
   * - ``test_partition_unregister``
     - ``unlink()`` of a node, then registering it again.

``mkgpt`` and ``mkmbr``:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_mkgpt_write``
     - Names, sizes, types, reserved space and ``-1``: ``partx`` and the
       node see the same, both copies are valid, free space unchanged.
   * - ``test_mkgpt_rewrite``
     - A second run replaces the table with new GUIDs.
   * - ``test_mkgpt_protective_mbr``
     - Protective record: flag, type, start, size; other records zero.
   * - ``test_mkgpt_protective_chs``
     - ``StartingCHS`` 0x000200.
   * - ``test_mkgpt_bad_partition``
     - Eleven bad partition lists fail and leave the disk unchanged.
   * - ``test_mkgpt_largest``
     - The largest size in KiB that fits.
   * - ``test_mkgpt_file``
     - Partitions from a file with a comment, a blank line and spaces.
   * - ``test_mkgpt_entries``
     - 128 partitions are written, 129 are refused.
   * - ``test_mkgpt_read``
     - ``mkgpt read`` shows a table made on the host.
   * - ``test_mkgpt_read_damaged``
     - ``mkgpt read`` fails for a damaged header, entry or MBR.
   * - ``test_mkgpt_4k``
     - 4096-byte logical blocks: a valid table or an error (simulator
       only).
   * - ``test_mkmbr_write``
     - Four partitions, then one; type 0x83, only sector 0 changes.
   * - ``test_mkmbr_auto``
     - ``auto auto`` takes the rest of the disk.
   * - ``test_mkmbr_bad_pairs``
     - Nine bad argument lists fail and leave the disk unchanged.


``aio`` module
--------------

Source: ``ntfc/tests/aio/test_aio.py``. One node on bridge ``tl-br0`` runs
``aiotl`` (``apps/aiotl``); files are on a tmpfs, the TCP peer is on the
host. Expectations cite POSIX.1-2024. Sessions: ``sim-aio``, ``rv-virt-aio``
(one CPU), ``qemu-armv8a-aio``, ``qemu-intel64-aio`` (SMP).


``ppp`` module
--------------

Source: ``ntfc/tests/ppp``. The PPP client (``netutils/pppd``) and chat
scripts (``netutils/chat``) run by ``ppptl`` (``apps/ppptl``) on the node
end of the serial line, the host is the PPP peer or the modem (see
``PPP link (ppp)`` in ``Documentation/architecture.rst``). Sessions:
``sim-ppp``, ``rv-virt-ppp``, ``qemu-armv8a-ppp``, ``qemu-intel64-ppp``.

``ntfc/tests/ppp/test_ppp_link.py``: framing (RFC 1662), LCP (RFC 1661), IPCP (RFC 1332)
and PAP (RFC 1334).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_lcp_configure_request``
     - The node sends a Configure-Request with address and control field
       and every control character escaped, and repeats it unchanged
       while unanswered.
   * - ``test_lcp_configure_ack``
     - No options, MRU, ACCM, Magic-Number, PFC and ACFC, PAP and all of
       them get a Configure-Ack with the same Identifier and options.
   * - ``test_lcp_configure_reject``
     - Unknown options (alone, between known ones, two) get a
       Configure-Reject with exactly these; the next request is
       acknowledged.
   * - ``test_lcp_configure_nak``
     - CHAP gets a Configure-Nak that asks for PAP, which is then
       acknowledged.
   * - ``test_lcp_accm_partial``
     - An ACCM of XON and XOFF is acknowledged, or the value of the
       Configure-Nak is.
   * - ``test_lcp_ack_wrong_identifier``
     - A Configure-Ack with another Identifier is ignored.
   * - ``test_lcp_ack_wrong_options``
     - A Configure-Ack with other options is ignored.
   * - ``test_lcp_nak_received``
     - The request after a Configure-Nak has a new Identifier; LCP opens.
   * - ``test_lcp_reject_received``
     - A rejected option is missing in the next request.
   * - ``test_lcp_renegotiation``
     - A Configure-Request on an open link gets a Configure-Ack and a
       Configure-Request.
   * - ``test_lcp_invalid_length``
     - A packet with Length 0, 3 or beyond its end gets no answer; the
       next request is acknowledged.
   * - ``test_lcp_invalid_option_length``
     - The same for an option with Length 0 or beyond the end (Length 0
       may be answered).
   * - ``test_lcp_padding``
     - Octets after the Length are ignored.
   * - ``test_lcp_terminate_request``
     - Terminate-Request gets a Terminate-Ack with its Identifier.
   * - ``test_lcp_code_reject``
     - An unknown Code gets a Code-Reject with the packet.
   * - ``test_lcp_protocol_reject``
     - A packet of an unsupported protocol gets a Protocol-Reject with
       the protocol and the packet.
   * - ``test_lcp_protocol_reject_identifier``
     - Two Protocol-Rejects have different Identifiers.
   * - ``test_lcp_protocol_reject_not_opened``
     - Before LCP is opened there is no Protocol-Reject.
   * - ``test_lcp_echo_reply``
     - Echo-Request with 0, 1, 256 and 768 octets gets an Echo-Reply with
       the same Identifier and data and Magic-Number 0.
   * - ``test_lcp_echo_not_opened``
     - Before LCP is opened there is no Echo-Reply.
   * - ``test_lcp_echo_request``
     - The Echo-Requests of the node have Magic-Number 0 and a new
       Identifier after each reply.
   * - ``test_lcp_discard_request``
     - Discard-Request gets no answer.
   * - ``test_lcp_full_mru``
     - An Echo-Request of 1500 octets is answered.
   * - ``test_lcp_framing_after_options``
     - With ACCM 0, PFC and ACFC negotiated a Terminate-Ack still has the
       default framing.
   * - ``test_frame_bad_fcs``
     - Frames with a wrong FCS or a changed octet are ignored, the next
       one is answered.
   * - ``test_frame_escaped_octets``
     - A frame with every octet escaped that may be is understood.
   * - ``test_frame_inserted_control``
     - XOFF and XON inserted into a frame are removed.
   * - ``test_frame_abort``
     - A frame that ends with the escape octet is ignored.
   * - ``test_frame_shared_flag``
     - Five frames with one flag between them are all answered.
   * - ``test_frame_short``
     - After a frame of only an FCS, or address, control and FCS, the
       node still answers.
   * - ``test_frame_header_octets``
     - After a frame of only 0xff and 0x03 octets with a good FCS the node still answers.
   * - ``test_ipcp_address``
     - The node asks for 0.0.0.0, then for the address of the
       Configure-Nak; ``ifconfig`` shows it and the address of the peer.
   * - ``test_ipcp_configure_reject``
     - Van Jacobson compression and DNS options get a Configure-Reject
       with exactly these.
   * - ``test_ipcp_ack_wrong_identifier``
     - A Configure-Ack with another Identifier is ignored.
   * - ``test_ipcp_reject_received``
     - A rejected IP-Address is missing in the next request.
   * - ``test_ipcp_terminate_request``
     - IPCP Terminate-Request gets a Terminate-Ack.
   * - ``test_ipcp_code_reject``
     - An unknown IPCP Code gets a Code-Reject with the packet.
   * - ``test_ipcp_before_lcp``
     - IPCP gets no answer before LCP is opened.
   * - ``test_pap_accepted``
     - The node sends its name and password, and starts IPCP after an
       Authenticate-Ack with a message of 0, 7 or 255 octets.
   * - ``test_pap_repeated``
     - An unanswered Authenticate-Request is repeated.
   * - ``test_pap_identifier``
     - Two Authenticate-Requests have different Identifiers.
   * - ``test_pap_refused``
     - After an Authenticate-Nak there is no IPCP; the node negotiates
       again and the link opens once accepted.
   * - ``test_pap_ipcp_before_auth``
     - IPCP gets no answer during authentication.

``ntfc/tests/ppp/test_ppp_ip.py``: IPv4 over the link.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_ppp_ping``
     - ICMP echo of 1, 56 and 268 octets in both directions, one datagram
       per frame.
   * - ``test_ppp_tcp``
     - ``nettl`` TCP echo of 16 KiB, each side as the client, with
       default framing and with ACCM 0, PFC and ACFC.
   * - ``test_ppp_udp``
     - ``nettl`` UDP echo of 40 datagrams of 200 octets, as above.
   * - ``test_ppp_mru``
     - With MRU 128 no datagram of the node is longer.
   * - ``test_ppp_tcp_line_errors``
     - TCP echo is intact while every tenth datagram to the node is
       corrupted.
   * - ``test_ppp_peer_terminates``
     - After Terminate-Request the node acknowledges and opens a new
       link; ping works.
   * - ``test_ppp_peer_restarts``
     - The link comes back within 120 s after the peer lost its state.
   * - ``test_ppp_line_loss``
     - The link comes back within 180 s after the line was dead.
   * - ``test_ppp_pap_traffic``
     - TCP echo on a link opened with PAP.
   * - ``test_ppp_scripts``
     - The disconnect and the connect script run before LCP, again after
       the peer closed the link.
   * - ``test_ppp_connect_script_retried``
     - A connect script that failed is run again; the link opens.

``ntfc/tests/ppp/test_ppp_chat.py``: chat scripts, language of chat(8) of the ppp
package.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Test
     - PASS criterion
   * - ``test_aio_offsets``
     - 4 threads write, then read, 128 interleaved 1 KiB blocks of one
       file, 16 requests in flight, 8 rounds: every block at its offset.
   * - ``test_aio_append``
     - The same with 200-byte ``O_APPEND`` records: each record is in
       the file once and in one piece.
   * - ``test_aio_read_eof``
     - Reads across, at and after the end of a file: 5, 0 and 0 bytes,
       error status 0.
   * - ``test_aio_pipe``
     - A read of an empty pipe is ``EINPROGRESS`` until an
       ``aio_write()`` feeds it; ``aio_offset`` is ignored.
   * - ``test_aio_pty``
     - The same on both sides of a raw pseudo terminal.
   * - ``test_aio_write_epipe``
     - Write to a pipe without a reader: ``aio_error()`` ``EPIPE``,
       ``aio_return()`` -1.
   * - ``test_aio_tcp_copy``
     - 128 KiB of random data from the host to a file and back, all with
       AIO: the host gets the same bytes.
   * - ``test_aio_tcp_reset``
     - The host resets the connection: the read in progress ends with
       ``ECONNRESET``.
   * - ``test_aio_fsync_order``
     - 7 writes and ``aio_fsync()``, 100 rounds: no write is in progress
       when ``aio_fsync()`` is done.
   * - ``test_aio_fsync_pipe``
     - ``aio_fsync()`` of a pipe: ``EINVAL``, from the call or as error
       status.
   * - ``test_aio_queue_full``
     - ``CONFIG_FS_NAIOC`` + 4 reads of an empty pipe: each
       ``aio_read()`` returns 0 or fails with ``EAGAIN`` before the pipe
       has data.
   * - ``test_aio_signal``
     - ``SIGEV_SIGNAL`` on 6 writes: 6 signals, ``SI_ASYNCIO``, each
       value once.
   * - ``test_aio_signal_none``
     - ``SIGEV_NONE``: no signal handler runs.
   * - ``test_aio_thread``
     - ``SIGEV_THREAD`` on 6 writes: one call each, with its value.
   * - ``test_aio_thread_own``
     - ``CONFIG_SCHED_LPNTHREADS`` + 1 notification functions run at the
       same time.
   * - ``test_aio_thread_reuse``
     - 2000 writes with ``SIGEV_THREAD`` on one control block, submitted
       as soon as the last one is done: 2000 calls.
   * - ``test_lio_signal``
     - ``LIO_NOWAIT`` with a signal, above and below the priority of the
       workers: one signal per list, after its last request.
   * - ``test_lio_signal_nop_last``
     - The same with ``LIO_NOP`` as last element.
   * - ``test_lio_signal_failed_request``
     - The same with a read of a file open for writing only: ``EBADF``
       for it, 0 for the others, one signal.
   * - ``test_lio_thread``
     - ``SIGEV_THREAD`` for a list that waits for a pipe: no call before
       the data, one after it.
   * - ``test_aio_suspend_completed``
     - ``aio_suspend()`` with a completed request in the list returns 0
       at once.
   * - ``test_aio_suspend_other_request``
     - Other requests complete during a 500 ms timeout: ``EAGAIN`` after
       500 ms.
   * - ``test_aio_suspend_signal``
     - A signal ends ``aio_suspend()`` with ``EINTR``; the request
       completes later.
   * - ``test_aio_suspend_two_threads``
     - Two threads wait for one request each: each returns within 2 s of
       its completion, in both orders.
   * - ``test_aio_suspend_loop``
     - 1500 reads complete before, during and after the start of
       ``aio_suspend()``: it returns 0 every time.
   * - ``test_lio_wait_failed_request``
     - ``LIO_WAIT`` with a request that fails: ``EIO``, the others are
       done.
   * - ``test_lio_wait_signal``
     - A signal ends ``LIO_WAIT`` with ``EINTR``; the requests complete
       later.
   * - ``test_lio_too_many``
     - ``AIO_LISTIO_MAX`` + 1 elements: ``EINVAL`` and nothing written;
       ``AIO_LISTIO_MAX`` are accepted.
   * - ``test_aio_cancel_blocked``
     - Cancel one of 7 reads of an empty pipe, then all: return values,
       error states and signals agree, the other reads get their data, a
       read of another pipe is not touched.
   * - ``test_aio_cancel_list``
     - A list with canceled requests: one list signal, after the last
       request is done.
   * - ``test_aio_cancel_other_task``
     - Another task cancels everything on its descriptor of the same
       number: ``AIO_ALLDONE``, no request of the first task is
       canceled.
   * - ``test_aio_close_file``
     - ``close()`` with 8 writes in progress, the descriptor number used
       again: each write is complete in its file or ``ECANCELED``.
   * - ``test_aio_close_pipe``
     - ``close()`` with a read in progress: ``ECANCELED``, or the read
       gets the data written later.
   * - ``test_aio_exit``
     - 20 tasks end with 8 writes in progress: every block complete or
       absent, 8 new requests can be queued.
   * - ``test_aio_exit_blocked``
     - A task ends with reads of an empty pipe in progress: it is gone
       within 10 s of the data.


   * - ``test_chat_dialog``
     - Each string is sent, with a carriage return, after the expected
       one arrived.
   * - ``test_chat_timeout``
     - Without the expected string the script fails after the time limit
       and sends no more.
   * - ``test_chat_timeout_keyword``
     - ``TIMEOUT`` replaces the default time limit.
   * - ``test_chat_timeout_zero``
     - After ``TIMEOUT 0`` the script still waits for the expected string.
   * - ``test_chat_match``
     - The expected string is found on its own line, inside other text
       and after a partial match.
   * - ``test_chat_no_terminator``
     - ``\c`` suppresses the line terminator, in the last and in another
       string.
   * - ``test_chat_quotes_and_escapes``
     - Quoted spaces, ``\\``, ``\r`` and ``\n`` are sent and expected.
   * - ``test_chat_echo``
     - ``ECHO ON`` shows the output of the modem, ``ECHO OFF`` does not.
   * - ``test_chat_say``
     - ``SAY`` prints on the console and sends nothing.
   * - ``test_chat_abort``
     - An ``ABORT`` string ends the script before the time limit.

``realtime`` module
-------------------

Source: ``ntfc/tests/realtime/test_realtime.py``, parser
``ntfc/tests/_rtbench.py``. Latency of a 1 kHz ``SCHED_FIFO`` thread
(``rtbench``), 60000 cycles per run after 1000 warm-up cycles, deadline
1 ms. Method and scenarios: :doc:`realtime`. Sessions: ``nuc-hw-rtbench``
on NuttX, ``nuc-hw-rtbench-linux-plain`` and ``nuc-hw-rtbench-linux-rt`` on
Linux (``ntfc/manifest-hw-nuc.yaml``).

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Test
     - PASS criterion
   * - ``test_rtbench_clock``
     - ``CLOCK_MONOTONIC`` never goes back, no read fails, 20 s of the
       target are 20 s of the host (0.2 %), and the timer frequency is
       ``timer_hz`` of the session config, if it has one.
   * - ``test_rtbench_periodic_idle``
     - No missed deadline and no skipped cycle on an idle system.
   * - ``test_rtbench_periodic_same_core``
     - The same with a load of lower priority on the CPU of the thread.
   * - ``test_rtbench_periodic_other_core``
     - The same with the load on another CPU.
   * - ``test_rtbench_udp``
     - 10000 UDP requests at 1 kHz to the host: each reply arrives within
       50 ms. The latency is printed and saved only.
   * - ``test_linux_rt_setup``
     - Linux only: real-time throttling and timer migration are off, idle
       CPUs poll, the CPU of the thread is isolated and has no tick, the
       governor of every CPU is ``performance``, and the kernel is the one
       of the session.
   * - ``test_linux_cyclictest``
     - Linux only: idle (``idle``) and with the load on the CPU of the
       thread (``same-core``), the averages of ``rtbench`` and
       ``cyclictest`` differ by 25 % at most. The maxima are printed only.

Upstream NTFC tests
-------------------

Sessions ``nuc-hw-ostest`` and ``nuc-hw-ostest-knsh``
(``ntfc/manifest-hw-nuc.yaml``) run
`nuttx-ntfc-testing <https://github.com/apache/nuttx-ntfc-testing>`_ on
hardware. The tests are described there; none of them is in this
repository.
