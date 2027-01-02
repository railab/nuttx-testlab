.. SPDX-License-Identifier: Apache-2.0

Architecture
============

This page describes what exists in the repository today: how NuttX
sources are fetched, how the in-repo test app is built into NuttX, how
NTFC drives it on each target, and how the Docker runner and CI
workflows tie that together. It does not describe planned scenarios.

Flow overview
-------------

.. code-block:: text

   sources.env / repo_init.sh          (fetch NuttX + nuttx-apps)
             |
             v
   apps/  (symlinked into external/apps/external)
             |
             v
   NTFC build  (ntfc/configs/<target>/<scenario>/config.yaml:
                one defconfig per node (boards/ in this repo),
                "python -m ntfc test ...")
             |
             v
   target  (sim process, or qemu-system-* under QEMU)
             |
             v
   results / CI  (result/<timestamp>/<session>/report/...,
                  GITHUB_STEP_SUMMARY, uploaded result-<target> artifact)

Sources
-------

``sources.env`` holds the default repositories and refs of NuttX,
nuttx-apps, NTFC and the upstream NTFC tests:

.. code-block:: text

   NUTTX_REPO="${NUTTX_REPO:-https://github.com/apache/nuttx}"
   NUTTX_REF="${NUTTX_REF:-master}"
   APPS_REPO="${APPS_REPO:-https://github.com/apache/nuttx-apps}"
   APPS_REF="${APPS_REF:-master}"
   NTFC_REPO="${NTFC_REPO:-https://github.com/apache/nuttx-ntfc}"
   NTFC_REF="${NTFC_REF:-main}"
   NTFC_TESTING_REPO="${NTFC_TESTING_REPO:-https://github.com/apache/nuttx-ntfc-testing}"
   NTFC_TESTING_REF="${NTFC_TESTING_REF:-main}"

Each value can be overridden by an environment variable of the same
name. ``repo_init.sh``:

1. Sources ``sources.env``.
2. Refuses to run if ``external/`` already exists, unless ``-f``/
   ``--force`` is given (which removes it first).
3. Shallow-fetches ``NUTTX_REPO``/``NUTTX_REF`` into ``external/nuttx``,
   ``APPS_REPO``/``APPS_REF`` into ``external/apps`` and
   ``NTFC_REPO``/``NTFC_REF`` into ``external/nuttx-ntfc`` (``git init``,
   ``git remote add origin``, ``git fetch --depth 1``,
   ``git checkout FETCH_HEAD``; a ref may be a branch, a tag, or a
   full 40-character commit SHA).
4. Creates ``apps/`` if missing and symlinks it as
   ``external/apps/external`` so the NuttX build system picks up this
   repository's apps as an out-of-tree app directory.
5. Writes ``external/sources.txt`` with one line per source
   (``<name> <repo> <ref> <resolved-sha>``), used later for the
   step/job summary.

``repo_init.sh --ntfc-testing`` adds ``NTFC_TESTING_REPO``/
``NTFC_TESTING_REF`` as ``external/nuttx-ntfc-testing`` to an
``external/`` that exists. ``tools/hw/run.sh`` calls it for the sessions
that run these tests (``ostest`` sessions in :doc:`hardware`).

``external/`` is not tracked in git.

Test apps
---------

``apps/`` is a NuttX out-of-tree ``apps`` repository root: ``apps/Makefile``
includes ``$(APPDIR)/Directory.mk`` and ``apps/CMakeLists.txt`` calls
``nuttx_add_subdirectory()`` / ``nuttx_generate_kconfig()``, both with
``MENUDESC = "nuttx-testlab"``. Each test app under it ships its own
``Kconfig``, ``Makefile``, ``CMakeLists.txt`` and ``Make.defs``, matching
upstream ``nuttx-apps`` layout.

``apps/gaitl``
~~~~~~~~~~~~~~

``gaitl`` (``CONFIG_TESTLAB_GAITL``, ``depends on
NETDB_GETADDRINFO_A``) checks ``getaddrinfo_a()`` and the ``gai_*()``
functions; one case per run::

   gaitl <case> [name address]...

Verdict: ``gaitl: PASS <case>`` or ``gaitl: FAIL <reason>``. The names
are served by the host DNS server of ``ntfc/tests/_host_services.py``
(``delays`` holds back the answer of a name). The ``gai`` defconfigs
have the DNS cache off and a 10 s DNS receive timeout.

``apps/aiotl``
~~~~~~~~~~~~~~

``aiotl`` (``CONFIG_TESTLAB_AIOTL``, ``depends on FS_AIO && PIPES``)
checks POSIX asynchronous I/O on files, pipes, pseudo terminals and TCP
sockets; one case per run::

   aiotl <case>
   aiotl tcp_copy|tcp_reset <address> <port>

Verdict: ``aiotl: PASS <case>`` or ``aiotl: FAIL <reason>``. Files are
``/tl/aiotl.dat`` and ``/tl/aiotl2.dat``.

``apps/nettl``
~~~~~~~~~~~~~~

``nettl`` (``apps/nettl/nettl_main.c``) is a TCP/UDP data-integrity
echo tool, built when ``CONFIG_TESTLAB_NETTL`` is set (``depends on
NET_TCP || NET_UDP``). Kconfig sub-options: ``TESTLAB_NETTL_PROGNAME``
(program name, default ``nettl``), ``TESTLAB_NETTL_PRIORITY`` (default
``100``), ``TESTLAB_NETTL_STACKSIZE`` (default
``DEFAULT_TASK_STACKSIZE``), ``TESTLAB_NETTL_BUFSIZE`` (I/O buffer
size, default ``512``).

CLI::

   nettl -s [-u] [-p port] [-t sec]
   nettl -c addr [-u] [-p port] [-n count] [-l len] [-t sec]

- ``-s`` runs as server, ``-c addr`` runs as client connecting/sending
  to ``addr``; exactly one of the two must be given.
- ``-u`` selects UDP instead of the default, TCP.
- ``-p port`` listen/connect port, default ``5001``.
- ``-n count`` client only: TCP byte count (default ``65536``) or UDP
  datagram count, ``1`` to ``0xfffffffe`` since the UDP sequence number
  is a ``uint32_t`` and ``0xffffffff`` is the end-of-stream marker
  (default ``100``).
- ``-l len`` client only, UDP only: payload length per datagram in
  bytes, ``1`` to ``CONFIG_TESTLAB_NETTL_BUFSIZE``; default is
  ``min(512, CONFIG_TESTLAB_NETTL_BUFSIZE)``.
- ``-t sec`` socket receive timeout (``SO_RCVTIMEO``), default ``10``;
  fails if it cannot be set.

TCP/UDP server-only options (used by the ``ip`` regression tests, see
:doc:`test-cases`), full CLI::

   nettl -s [-u] [-p port] [-n count] [-l len] [-t sec] [-w] [-D sec]
            [-L n [-E]] [-S [-R bytes]]
   nettl -c addr [-u] [-p port] [-n count] [-l len] [-t sec] [-k idle [-P]]
            [-r pps] [-d] [-N] [-X]

- ``-k idle`` TCP client only: before the transfer, enable keep-alive
  (``idle`` s idle, 1 s interval, 3 probes) and wait idle in
  ``recv()`` for the ``-t`` timeout. Prints ``nettl: idle ok`` on the
  timeout, else ``nettl: recv failed <errno>`` and fails.
- ``-P`` with ``-k``: wait in ``poll(POLLIN)`` instead of ``recv()``;
  on an event prints ``nettl: poll revents 0x<revents> so_error
  <SO_ERROR>`` and fails.
- ``-r pps`` UDP client only: send ``-n`` datagrams at ``pps`` per
  second (``0``: as fast as possible) without waiting for echoes, then
  the end marker once. A ``sendto()`` that fails with ``ENOBUFS`` or
  ``ENOMEM`` is counted in ``busy=``, any other failure in ``err=``;
  passes when ``err == 0`` and at least one datagram was sent.
- ``-d`` TCP client only: send and read the echo at the same time on a
  nonblocking socket instead of chunk by chunk.
- ``-N`` TCP client only: only connect, on a nonblocking socket. Prints
  ``nettl: connect returned <ret> errno <errno>`` and, if connect()
  returned ``EINPROGRESS``, ``nettl: connect poll <ret> revents
  0x<revents> so_error <SO_ERROR>`` after ``poll(POLLOUT)`` with the
  ``-t`` timeout; passes if the connection was established.
- ``-X`` TCP client only: wait for the peer's FIN, then send one byte
  every 100 ms (``MSG_NOSIGNAL``) until a send fails, then once more,
  then once without ``MSG_NOSIGNAL`` with a ``SIGPIPE`` handler; passes
  if the first error is ``EPIPE`` or ``ECONNRESET``, both later ones
  ``EPIPE`` and ``SIGPIPE`` was caught once (``first= again= sig=
  sigpipe=`` on the verdict line).
- ``-I`` UDP client only: ``sendmsg()`` of a two-element iov whose
  lengths sum past ``SSIZE_MAX``; passes when it fails with ``EINVAL``
  and prints ``iov=<errno> ret=<ret>`` on the verdict line.
- ``-M`` UDP client only: one ``sendto()`` of ``-l`` + 4 bytes; passes
  when it fails with ``EMSGSIZE`` and prints ``msgsize=<errno>
  ret=<ret>`` on the verdict line.
- ``-x`` UDP client only: connect(), send() one datagram, recv(),
  send(); passes when the recv() or the second send() fails with
  ``ECONNREFUSED`` and prints ``recv=<errno> send=<errno>`` on the
  verdict line.

- ``-w`` TCP server only: after accept(), send ``-n`` bytes of
  pattern data to the client (no echo) then close; does not combine
  with ``-u``.
- ``-D sec`` TCP server or ``-S``: sleep ``sec`` seconds after printing
  the ``listening`` line and before calling accept() or the first recv().
- ``-S`` UDP server only: receive-only sink, no echo. Verifies the
  datagrams until the end marker or the ``-t`` timeout; passes when at
  least one datagram arrived and all were intact.
- ``-R bytes`` with ``-S``: set ``SO_RCVBUF``; fails if the option
  cannot be set.
- ``-L n`` UDP server only, ``1`` to ``4``: open ``n`` sockets with
  ``SO_REUSEADDR`` bound to the same port and poll all of them until
  each has received ``-n`` datagrams of ``-l`` bytes each (or the
  ``-t`` timeout elapses); no echo. With ``-w`` or ``-L``, ``-n``/
  ``-l`` are server-side options instead of client-only.
- ``-E`` with ``-L`` only: wait with epoll_wait() instead of poll().
- ``-U`` IP server only: bind without ``SO_REUSEADDR``.

Modes of their own::

   nettl -q name [-a nameserver]
   nettl -Q addr
   nettl -K case -i ifname [-t sec]
   nettl -G ifname [-6] [-p port] [-t sec]
   nettl -Z conns -c addr [-p port] [-t sec]

- ``-q name`` (``nettl_dns.c``, ``CONFIG_NETDB_DNSCLIENT``):
  ``getaddrinfo()`` with ``AF_UNSPEC``; prints ``nettl: addr <address>``
  for each result and passes with at least one. ``-a nameserver`` adds
  a name server with ``dns_add_nameserver()`` for this lookup only.
- ``-Q addr``: ``getnameinfo()`` with ``NI_NAMEREQD``; prints
  ``nettl: name <host>``.
- ``-K case -i ifname`` (``nettl_pkt.c``, ``CONFIG_NET_PKT``): raw
  packet socket cases with 114-byte frames of ethertype ``0x88b5``:
  ``sendto`` and ``badif`` (sendto() on an unbound socket to
  ``ifname`` or to an unused interface index, ``ENODEV``), ``rcvtimeo``
  (recv() with a 500 ms ``SO_RCVTIMEO``, ``EAGAIN``), ``recvfrom`` and
  ``pollbind`` (print ``nettl: bound <errno>``, receive one frame and
  print ``ret=<length> from=<sll_addr>``; ``pollbind`` binds the socket
  300 ms after
  poll() started).
- ``-G ifname`` (``nettl_mcast.c``, ``CONFIG_NET_UDP`` and
  ``CONFIG_NETDEV_IFINDEX``): one UDP socket on ``-p port`` that executes
  the one-datagram commands of its peer and answers them: ``J<group>``
  and ``L<group>`` join and leave a group on ``ifname``, ``O<0|1>`` sets
  ``IP(V6)_MULTICAST_LOOP``, ``S<group>`` sends the probe ``P`` to a
  group, ``C`` reports the probes received, ``E<data>`` echoes the
  datagram, ``Q`` ends the run. Answers are ``<cmd> ok`` or
  ``<cmd> err <errno>``; verdict ``nettl: PASS mcast cmds=<n>
  probes=<n>``.
- ``-Z conns`` (``nettl_churn.c``, ``CONFIG_NET_TCP``, IPv4, needs
  pthreads): for ``-t`` seconds, rounds that close up to 14 TCP sockets
  during a non-blocking connect() to ``addr``, keep every other free
  connection (at most ``conns``) in an open socket and call socket()
  once for each closed socket ``CONFIG_NET_TCP_RTO`` deciseconds after
  its close(), while three threads send UDP datagrams to ``addr``;
  passes when no socket() failed and prints ``held=<n> rounds=<n>
  sockets=<n> failed=<n>`` (and ``errno=<errno>`` of the first failure)
  on the verdict line.

Protocol: both sides fill/verify a deterministic byte pattern,
``byte(offset) = (offset * 31 + 7) mod 256``, keyed by the byte's
position in the logical stream (TCP) or datagram (UDP).

- TCP: the client sends ``count`` bytes of pattern data in
  ``CONFIG_TESTLAB_NETTL_BUFSIZE``-sized chunks and reads back the
  server's lock-step echo of each chunk, checking the pattern on
  receipt. The server echoes every byte it receives until the client
  closes the connection.
- UDP: each datagram is a 4-byte big-endian sequence number followed
  by ``len`` bytes of pattern data (offset ``seq * len``). The server
  echoes each datagram verbatim to its sender until it receives a
  datagram whose sequence number is ``0xffffffff`` (sent with no
  payload), which ends its loop without a reply; a failed echo
  ``sendto()`` counts in ``err=``. The client sends each sequence
  number once and waits for its echo: no echo within the ``-t``
  timeout counts in ``lost=``; a failed ``sendto()``/``recv()`` and
  any other datagram (duplicate or late echo) count in ``err=``;
  ``tx=`` is the number of datagrams sent. After the last sequence
  number it sends the ``0xffffffff`` end marker once.

Verdict line (always exactly one, to stdout) and process exit code:

.. list-table::
   :header-rows: 1

   * - Mode
     - Verdict line format
     - PASS condition (exit ``EXIT_SUCCESS``/``0``)
   * - TCP server
     - ``nettl: PASS|FAIL rx=<n> err=<n>``
     - no socket/accept error and ``err == 0``
   * - TCP client
     - ``nettl: PASS|FAIL tx=<n> rx=<n> err=<n>``
     - ``err == 0 && rx == count``
   * - UDP server
     - ``nettl: PASS|FAIL rx=<n> err=<n>``
     - no socket error and ``err == 0``
   * - UDP client
     - ``nettl: PASS|FAIL tx=<n> rx=<n> lost=<n> err=<n>``
     - ``lost == 0 && err == 0``
   * - TCP server (``-w``)
     - ``nettl: PASS|FAIL rx=0 err=<n>``
     - no socket/accept error and ``err == 0`` (``err`` counts a
       failed send)
   * - UDP server (``-L n``)
     - ``nettl: PASS|FAIL rx=<n> err=<n>``
     - no socket error and ``err == 0`` (``err`` also counts, per
       listener, any datagram not received by the ``-t`` timeout)

- ``-V`` (``CONFIG_NET_VSOCK``): vsock stream instead of TCP; ``-c``
  takes a CID, ``-p`` is the vsock port. Not with ``-u``, ``-6``,
  ``-g``, ``-k``, ``-C``, ``-N``, ``-X``. A vsock server sets
  ``SO_REUSEADDR`` only with ``-A``.

Any FAIL condition, or a socket/connect/bind/accept error, makes the
process exit ``EXIT_FAILURE`` (``1``); a usage error (bad option, bad
numeric argument, both/neither of ``-s``/``-c``, or a UDP ``-l`` out of
range) prints usage and exits ``EXIT_FAILURE`` before printing any
verdict line.

``apps/exittl``
~~~~~~~~~~~~~~~

``exittl`` (``CONFIG_TESTLAB_EXITTL``, flat builds with pthreads) checks
that ``exit()`` ends a whole task. It starts a child task (``task_create``)
whose second thread installs a ``SIGTERM`` handler and waits in
``pause()``; the child's main thread then calls ``exit()``. The handler
sets a flag that the parent reads (flat build: shared memory).

- Verdict: ``exittl: PASS pid=<n>`` if the child is gone (``kill(pid, 0)``
  fails with ``ESRCH``) within 5 s and the handler never ran, else
  ``exittl: FAIL pid=<n> alive=<0|1> handler=<0|1>``; exit 0 on PASS.
- ``exittl wait`` (``CONFIG_SCHED_WAITPID``): with ``SA_NOCLDWAIT``, and
  with ``SIGCHLD`` set to ``SIG_IGN`` (``CONFIG_SIG_DEFAULT``), starts
  children of 200 and 600 ms and expects ``waitpid(-1)`` to fail with
  ``ECHILD`` after both ended; after each, with ``SIG_DFL``,
  ``waitpid()`` must return a child's exit status 7. Verdict
  ``exittl: PASS|FAIL wait ignore=run|notbuilt`` (``notbuilt``: no
  ``CONFIG_SIG_DEFAULT``, the ``SIG_IGN`` case is not built).

``apps/inputtl``
~~~~~~~~~~~~~~~~

``inputtl -m|-k|-t -d dev [-n count] [-T sec]`` (``CONFIG_TESTLAB_INPUTTL``)
opens a mouse, keyboard or touchscreen device nonblocking, prints
``inputtl: ready <dev>``, then one line per report read
(``inputtl: mouse buttons= x= y=``, ``inputtl: key type= code=``,
``inputtl: touch npoints= flags=0x.. x= y=``). Verdict ``inputtl: PASS
n=<count>`` when ``count`` reports (default 1) arrived within ``sec``
seconds (default 10), else ``inputtl: FAIL n=<got>``.

``apps/posixtl``
~~~~~~~~~~~~~~~~

``posixtl`` (``CONFIG_TESTLAB_POSIXTL``, POSIX timers, pthreads, full
signals) checks POSIX timers, ``setitimer()`` and the ``si_pid`` of
signals sent by a thread against the POSIX text quoted at each case.
``posixtl <case>`` runs one case.

- Verdict: ``posixtl: PASS <case>`` or ``posixtl: FAIL <case> <reason>``;
  exit 0 on PASS.

``apps/schedtl``
~~~~~~~~~~~~~~~~

``schedtl`` (``CONFIG_TESTLAB_SCHEDTL``, needs pthreads, message queues,
``PRIORITY_INHERITANCE`` and ``PRIORITY_PROTECT``) checks the order in
which SCHED_FIFO threads run against the POSIX text quoted at each case.
``schedtl <case>`` runs one case: the main thread sets up threads with
explicit priorities (on SMP all on CPU 0), each thread writes one tag
per event to a log, and the log is compared with the required order.

- Verdict: ``schedtl: PASS <case> log=<log>`` or ``schedtl: FAIL <case>
  log=<log> want=<order> <reason>``; exit 0 on PASS.

``apps/pgrptl``
~~~~~~~~~~~~~~~

``pgrptl`` (``CONFIG_TESTLAB_PGRPTL``, needs
``SCHED_PROCESS_GROUPS``, ``SCHED_CHILD_STATUS``,
``SIG_SIGSTOP_ACTION``, pipes and pthreads) checks process groups and
sessions against the POSIX text quoted in
``ntfc/tests/pgrp/test_pgrp.py``. ``pgrptl <case>`` runs one case; the
children are ``pgrptl`` again and take commands over pipes. The terminal
cases (``term_*``) run in a ``POSIX_SPAWN_SETSID`` child that opens a
pseudo-terminal and takes it with ``TIOCSCTTY``. Defconfigs
``configs/pgrp`` (flat) and ``configs/pgrp-knsh`` (``pgrp64-knsh`` for
``rv-virt64``: the kernel build of ``v9fs-knsh``, programs loaded over
9P); they add ``PSEUDOTERM``, ``TTY_SIGINT``, ``TTY_SIGTSTP`` and
``SERIAL_WINSIZE``.

- Verdict: ``pgrptl: PASS <case>``, ``pgrptl: FAIL <case> line <n>
  errno <e>: <expression>`` or ``pgrptl: SKIP <case> <reason>``.

``apps/logtl``
~~~~~~~~~~~~~~

``logtl`` (``CONFIG_TESTLAB_LOGTL``) writes ``syslog()`` messages:

- ``logtl emit <token> <facility>.<level>...``: one message
  ``<token> <facility>.<level>`` per argument; facilities ``user``,
  ``local0`` to ``local7`` and ``none`` (no facility), levels ``emerg``
  to ``debug``.
- ``logtl mask <token> <level>...``: sets the ``setlogmask()`` mask of
  the levels, writes one message ``<token> <level>`` per level
  (``LOG_LOCAL1``) and restores the mask; checks the return values of
  ``setlogmask()``.
- ``logtl file <path> <token> <count>`` (``CONFIG_SYSLOG_FILE``, flat
  build): opens a SYSLOG file channel, writes ``count`` messages
  ``<token> i=<n>`` and closes the channel.
- Verdict: ``logtl: PASS <command> ...`` or
  ``logtl: FAIL <command> <reason>``; exit 0 on PASS.

``apps/cantl``
~~~~~~~~~~~~~~

``cantl`` (``CONFIG_TESTLAB_CANTL``, needs ``NET_CAN``)::

   cantl -s ifname [-n count] [-i id] [-f] [-g gap_ms]
   cantl -r ifname [-n count] [-i id] [-f] [-t sec]

Also builds with ``CAN`` alone (no ``NET_CAN``) to drive the CAN
character driver instead of SocketCAN; pass a device path starting
with ``/`` in place of the ifname, e.g. ``cantl -s /dev/can0 ...``.

- Defaults: 50 frames, ID ``0x123``, classic CAN (``-f``: CAN FD, 64-byte
  payload), receiver idle timeout 10 s.
- Payload: 4-byte big-endian sequence + bytes ``(seq * 31 + 7 + k) & 0xff``.
- The receiver sets an exact ``CAN_RAW_FILTER`` on ``-i`` and prints
  ``cantl: listening`` when ready.
- Verdict: ``cantl: PASS|FAIL tx=<n>`` (sender),
  ``cantl: PASS|FAIL rx=<n> lost=<n> err=<n>`` (receiver); exit 0 on PASS.
- On the character driver backend, the receiver installs the exact ID
  as a ``CANIOC_ADD_STDFILTER`` hardware filter when the lower-half
  driver supports it, else filters in software (e.g. the sim character
  driver, which always returns ``-ENOTTY`` for ``CANIOC_*``).

``apps/canopt``
~~~~~~~~~~~~~~~

``canopt`` (``CONFIG_TESTLAB_CANOPT``, needs ``NET_CAN`` or ``CAN``)::

   canopt <check> <ifname|/dev/canN> [-F id/mask]... [-Z] [-M] [-f] [-q]
          [-m none|us|ns] [-n count] [-g gap_ms] [-l 0|1] [-o 0|1] [-t sec]

- One CAN feature check per run. SocketCAN checks (ifname): ``sockopt``,
  ``optbits``, ``rcvbuf``, ``rcvtimeo``, ``rx``, ``tx``, ``fdrx``,
  ``legacy``, ``ts``, ``loopback``, ``poll``, ``hup``, ``name``,
  ``conns``, ``sndbuf``, ``proto``. Character driver
  checks (device path): ``crx``, ``ctx``, ``cioctl``, ``calign``,
  ``cnonblock``, ``coverflow``, ``cfionread``, ``ciflush``, ``crtr``.
  See :doc:`test-cases` for what each one verifies.
- Frame tables (``canopt_table.c``, mirrored in
  ``ntfc/tests/_canopt_common.py``): 18 classic frames (SFF, EFF, RTR,
  DLC 0..8) and 11 CAN FD frames (lengths 0..64, BRS/ESI); payload byte
  ``k`` is ``((id & 0xff) + 7 * k + len) & 0xff``. CAN ID ``0x7fe`` ends a
  host sequence, ``0x7fd`` frames only wake up a blocked reader.
- Checks that need host traffic print ``canopt: ready`` first.
- Verdict: ``canopt: PASS|FAIL <check> ...``; exit 0 on PASS.

``apps/cangwtl``
~~~~~~~~~~~~~~~~

``cangwtl`` (``CONFIG_TESTLAB_CANGWTL``, needs ``NET_CANFORWARD`` and
``NETLINK_ROUTE``)::

   cangwtl add|del|replace [-s if] [-d if] [-F flags]
           [-f id:mask|id~mask] [-g gwtype] [-m hexdata]
   cangwtl flush|list

Sends the CAN gateway requests of the Linux ``cangw`` tool over netlink
(``-s``/``-d`` take a name or an index). Verdict: ``cangwtl: PASS <cmd>
n=<n>`` or ``cangwtl: FAIL <cmd> errno=<n>``.

``apps/conode``
~~~~~~~~~~~~~~~

``conode`` (``CONFIG_TESTLAB_CONODE``, Lely CANopen with ``CSDO``,
``MASTER``, ``RPDO``, ``TPDO``, ``SYNC``, ``EMCY``, ``NG``, ``LSS``,
``NMTBOOT``, ``NMTCFG``) is a SocketCAN CANopen node::

   conode -i id [-m] [-L] [-r id,...] [-s sync_ms] [-b hb_ms]
          [-c hbc_ms] [-g guard_ms] [-l life_factor] [-t type]
          [-v vendor] [-d ifname] [slave_id ...]

- Every node: heartbeat ``-b`` ms (default 100), TPDO1 ``0x180 + id``
  on each SYNC with a counter (``0x2100``, +1 per SYNC in OPERATIONAL);
  RPDOs for TPDO1 of the ``-r`` nodes, checked for gaps.
- Master (``-m``): SYNC producer (``-s``, default 100 ms), heartbeat
  consumer for each slave (``-c``, default 500 ms). On a slave's boot-up
  it writes ``0x2000`` = ``boots << 16 | id << 8 | slave`` over SDO,
  reads it back and sends NMT start. ``-r`` defaults to the slaves.
  With ``-L`` it runs the CiA 302 'boot slave' process instead,
  expecting device type ``-t`` and vendor-ID ``-v`` (0: any);
  ``0x2208[id]`` is the error status of node ``id`` (``'0'``: booted).
- Slave: LSS slave (``0x2214``: node-ID of the last LSS store); life
  guarding with ``-g``/``-l`` (``0x100C``/``0x100D``) while ``-b`` is 0,
  ``0x2212``/``0x2213`` count the events occurred/resolved.
- EMCY producer (``0x1003``, ``0x1014``, ``0x1015``): writing
  ``er << 16 | eec`` to ``0x2300`` raises an error, writing ``eec`` to
  ``0x2301`` clears it (0: all). ``0x2101`` (16 bit) and ``0x2102``
  (8 bit) are PDO-mappable; PDO mappings have 8 entries.
- Objects indexed by node-ID: ``0x2201``/``0x2202``/``0x2203`` PDOs
  received/skipped/not increasing, ``0x2204`` last NMT state,
  ``0x2205``/``0x2206`` heartbeat timeouts/recoveries, ``0x2207``
  boot-ups; ``0x2210`` non-zero clears the PDO counts; ``0x2211``
  frames the socket did not accept; ``0x2001`` is free.
- Console: ``conode: st <id> <state>``, ``conode: hb <id>
  timeout|resolved``, ``conode: boot <id> PASS|FAIL ...``, ``conode:
  lg occurred|resolved``, ``conode: lss store <id>``. SIGTERM
  prints ``conode: PASS|FAIL rx=<n> lost=<n> bad=<n> txerr=<n>
  errno=<n>`` and exits.

``apps/fstl``
~~~~~~~~~~~~~

``fstl`` (``CONFIG_TESTLAB_FSTL``) runs one file system check per call
and prints one verdict line ``fstl: PASS|FAIL <check> ...``; exit 0 on
PASS. It uses only POSIX calls, so it works on any file system::

   fstl write|verify <path> <size> [-s seed] [-b bufsize] [-a]
   fstl pio|twofd|trunc|append|sync <path>
   fstl conc <dir> <n> <size>
   fstl ls <dir> [-n count] [-q]
   fstl stat|statfs|path <path>
   fstl chmod <path> <octal>
   fstl utime <path> <sec>
   fstl deep <dir> <depth>
   fstl err <op> <path> [path2] <ERRNO[|ERRNO]|OK>
   fstl mount <fstype> <target> <data> <ERRNO|OK>
   fstl mountdev <dev> <fstype> <target> <data> <ERRNO|OK>
   fstl umount <target> <ERRNO|OK>
   fstl fdkeep <unlink|rename> <path> <path2>
   fstl exec <path|name> <status|ERRNO> [args...]
   fstl dirents <dir> [-n count] [-L]
   fstl crc <path>
   fstl rdpos set|cur|end|beyond|neg|pread|dup <path> <size> [-s seed]
   fstl rdconc <path> <size> [-n threads] [-s seed]
   fstl busy <mnt> <path> <size> [-s seed]
   fstl cromload <file>

- Pattern: the 4-byte word at offset ``w`` (multiple of 4) is
  ``w ^ (seed * 0x9e3779b9)``, little-endian, so no two words of a file
  below 4 GiB are equal (``pattern()`` in ``ntfc/tests/_fs_common.py``).
- ``ls`` checks every entry against ``lstat`` (``d_ino == st_ino``,
  non-zero, ``d_type``), duplicates, the end of the directory (``NULL``
  with ``errno`` 0, twice) and ``rewinddir``; it prints
  ``fstl: ent <name> d_ino= st_ino= type= size=`` lines unless ``-q``.
- ``err`` runs one call (``open``, ``wronly``, ``creat``, ``excl``,
  ``opendir``, ``mkdir``, ``rmdir``, ``unlink``, ``stat``, ``rename``,
  ``symlink``, ``readlink``, ``seekneg``, ...) and compares its errno;
  ``rd*``/``wr*`` ops open the file for reading/writing only and then
  write/read it (``write``/``read``, ``pwrite``/``pread``,
  ``fwrite``/``fread``), ``piperdwrite``/``pipewrread`` use the wrong
  end of a pipe.
- ``fdkeep`` keeps a file open over ``unlink`` (and a new ``path2``) or
  ``rename``; the descriptor must still read the old data and
  ``fstat()`` it.
- ``conc`` runs ``n`` threads that each write and read back
  ``<dir>/conc<i>.bin`` (seed ``i + 1``); ``exec`` runs a program with
  ``posix_spawn`` (``posix_spawnp`` for a name) and checks its exit
  status, or the errno of the spawn.
- ``twofd`` writes 100 bytes and then 4096 bytes through one descriptor
  and reads them through a second one that read the same place before;
  verdict ``fstl: PASS|FAIL twofd partial=<n> whole=<n>``, the bytes
  read with their old value.
- For files that are only read: ``crc`` prints size and CRC-32 (that of
  zlib), ``rdpos`` checks the file offset, ``rdconc`` reads at
  pseudo-random offsets in several threads, ``busy`` expects ``EBUSY``
  from ``umount`` while the file is open. ``dirents -L`` uses ``stat``
  instead of ``lstat``.
- ``cromload`` (``CONFIG_TESTLAB_FSTL_CROMFS``) copies a gencromfs image
  to ``g_cromfs_image``, the one CROMFS image of a build, here in RAM.

``apps/uftl``
~~~~~~~~~~~~~

``uftl`` (``CONFIG_TESTLAB_UFTL``) is a userfs daemon that serves a
directory of another file system until it is unmounted. With ``op`` and
``errno`` this operation fails with that error. It refuses ``umount``
with ``EBUSY`` while files are open and prints ``uftl: PASS|FAIL
ret=<n> open=<n>`` at its end::

   uftl <dir> <mnt> <mxwrite> [op errno] &

``apps/fusetl``
~~~~~~~~~~~~~~~

``fusetl`` (``CONFIG_TESTLAB_FUSETL``) is a FUSE server over
``/dev/fuse`` with an in-memory file system, and checks around it. Each
run prints ``fusetl: PASS|FAIL <check> ...``::

   fusetl <check>              server thread, mounted at /mnt/fuse
   fusetl serve <dir> &        serve dir until it is unmounted
   fusetl seekcur|pollreg|unlinkopen <dir>

virtio-fs sessions: ``ntfc/tests/_virtiofs.py`` is the QEMU product's
``exec_path``. It starts one ``virtiofsd`` (vhost-user) per ``--share``
directory (``build/virtiofs/<product>/a`` and ``b``, tags ``tlfs`` and
``tlfs2``) and replaces itself with QEMU, whose memory is a shared
``memory-backend-memfd``.

``apps/elftl``
~~~~~~~~~~~~~~

``elftl`` (``CONFIG_TESTLAB_ELFTL``) is built as a loadable ELF module
(``=m``) and run from a file system::

   elftl args [arg...] | exit <n> | relocs | libc | stack

- ``relocs``: 320 global functions ``elftl_f000`` ... ``elftl_f319``
  called through a table of pointers, entry ``i`` returns ``x + i``.
- ``stack``: prints the stack size (``/proc/self/stack``) and priority
  the loader gave the task (``nx_stacksize``/``nx_priority`` of the
  file: ``TESTLAB_ELFTL_STACKSIZE``, default 24576, and
  ``TESTLAB_ELFTL_PRIORITY``, default 90).
- The same directory builds ``elfsym``, which calls ``getpid``,
  ``gettid`` and ``putchar``, and ``elfproc fds|sig|argmax <path>``,
  which starts itself (``<path>``) with ``posix_spawn()`` and reports
  what the child got: descriptors with and without ``FD_CLOEXEC``,
  signal actions and mask, arguments and environment of ``{ARG_MAX}``
  bytes.
- Verdict: ``elftl: PASS|FAIL ...`` / ``elfsym: PASS|FAIL ...`` /
  ``elfproc: PASS|FAIL <mode> ...``.

``apps/cyphaltl``
-----------------

``cyphaltl`` (``CONFIG_TESTLAB_CYPHALTL``, needs
``CANUTILS_LIBOPENCYPHAL``), a Cyphal/CAN node with node-ID 42 on
``can0``::

   cyphaltl [-e] [-f] [-c count] [-s size]

Without ``-e`` it publishes ``count`` messages of ``size`` pattern bytes
on subject 1000. With ``-e`` it republishes on subject 1002 what it
receives on subject 1001, until ``count`` transfers or 5 s without
frames. ``-f`` uses CAN FD. Verdict: ``cyphaltl: PASS|FAIL tx=<n>`` or
``rx=<n>``.

``apps/dronecantl``
-------------------

``dronecantl`` (``CONFIG_TESTLAB_DRONECANTL``, needs
``CANUTILS_LIBDRONECAN``), a DroneCAN node with node-ID 42 on
``/dev/can0``::

   dronecantl [-c count] [-t seconds]

It publishes NodeStatus every second, answers GetNodeInfo and
republishes KeyValue messages, for ``seconds`` or until ``count`` of
them. Verdict: ``dronecantl: PASS|FAIL rx=<n>``.

``apps/tlstl``
~~~~~~~~~~~~~~

``tlstl`` (``CONFIG_TESTLAB_TLSTL``, needs ``CRYPTO_MBEDTLS`` with TLS,
X.509 and PEM parsing) is an Mbed TLS client/server::

   tlstl -c addr -A ca [-H host] [-R] [-p port] [-V 12|13] [-n bytes]
         [-r n] [-N n] [-t sec]
   tlstl -s -C cert -K key [-p port] [-V 12|13] [-n bytes] [-r n]
         [-N n] [-t sec]

- Client: verifies the server against ``-A`` (PEM) and ``-H`` (SNI and
  name check, default ``addr``), echoes ``-n`` bytes (default 65536)
  of the ``nettl`` pattern chunk by chunk, then sends ``close_notify``
  and waits for the peer's. ``-R``: receive only, until the peer ends
  the stream.
- Server: certificate ``-C`` and key ``-K`` (PEM), port ``-p`` (default
  5101), no client authentication; echoes until the peer's
  ``close_notify`` and answers it. Prints ``tlstl: listening on
  <port>`` when ready.
- ``-V`` allows only TLS 1.2 or 1.3 (default both); ``-r`` sessions in
  total (default 1), ``-N`` at a time (threads, default 1, max 8);
  ``-t`` read timeout (default 10 s); ``-n`` with ``-R`` or ``-s``:
  bytes each session must receive (default any).
- A session passes when the handshake succeeds, the data is intact,
  all ``-n`` bytes arrive and the peer ends with ``close_notify``.
  How the peer ended the stream: ``notify``, ``eof`` (TCP FIN without
  ``close_notify``), ``reset`` (``ECONNRESET``), ``timeout``,
  ``error``.
- Verdict: ``tlstl: PASS|FAIL ver=<TLS version> sessions=<ok>/<n>
  tx=<n> rx=<n> end=<end> ret=-0x<mbedtls error> verify=0x<X.509
  flags> errno=<n>``, fields of the first failed session (else the
  last); a failed session also prints ``tlstl: session <i> ...``. Exit
  0 on PASS.

``apps/webtl``
~~~~~~~~~~~~~~

``webtl`` (``CONFIG_TESTLAB_WEBTL``, needs ``NETUTILS_WEBSERVER`` or
``NETUTILS_THTTPD``) builds the HTTP servers of ``nuttx-apps`` and gives
them something to run:

- ``webtl``: the uIP web server on port 80. The URI ``/fn/bytes?<n>``
  (``HTTPD_CGIPATH``) and the script line ``%! webtl-bytes <n>`` send
  ``<n>`` bytes of the ``nettl`` pattern. With ``HTTPD_CLASSIC`` it
  serves the files and script functions of
  ``apps/examples/webserver``. Prints ``webtl: FAIL server returned
  errno=<n>`` when the server ends.
- ``webtl sendfile <address> <port> <path>``: connects to a server, waits
  for one byte, deletes the ARP entry of the server and calls
  ``sendfile()``. Verdict: ``webtl: PASS|FAIL sendfile ret=<n>
  errno=<n>``, PASS when it fails with ``ECONNRESET`` or ``EPIPE``.
- ``webcgi``: a CGI program for ``thttpd``; the query is the command:
  ``env`` (arguments and meta-variables, default), ``echo`` (request
  body), ``bytes+<n>``, ``status+<code>``, ``location+<uri>``, ``lf``
  (header with LF line ends).

``apps/netpolltl``
~~~~~~~~~~~~~~~~~~

``netpolltl`` (``CONFIG_TESTLAB_NETPOLLTL``) writes a pattern to a file::

   netpolltl write <path> <bytes> <seed>

- One ``write()`` of ``<bytes>`` bytes (at most 16384); byte ``i`` is
  ``"0123456789abcdefghijklmnopqrstuvwxyz"[(i + seed) % 36]``.
- Verdict: ``netpolltl: PASS write n=<n> ms=<ms>`` or
  ``netpolltl: FAIL write ...``; exit 0 on PASS.

``apps/routetl``
~~~~~~~~~~~~~~~~

``routetl`` (``CONFIG_TESTLAB_ROUTETL``) configures multicast routing and
queries interface addresses::

   routetl mrd [-6] &
   routetl srcaddr <ipv4>
   routetl ifaddr <ifname>
   routetl deladdr <ifname>

- ``mrd`` reads operations from the FIFO ``/dev/routetl``: ``init``,
  ``done``, ``version``, ``addvif <vif> <ifname|#index>``,
  ``delvif <vif>``, ``addmfc <group> <parent> <ttl,...>``,
  ``delmfc <group> <parent>``, ``flush mfc|vifs``, ``dup``, ``reopen``,
  ``quit``; ``other <op>`` and ``udp <op>`` run on a second routing
  socket or a UDP socket. It prints the IGMP messages it receives.
- ``srcaddr``: ``getsockname()`` after a UDP ``connect()``; ``ifaddr``:
  ``SIOCGIFADDR``; ``deladdr``: ``SIOCDIFADDR``.
- Verdict: ``routetl: PASS <op>`` or ``routetl: FAIL <op> <errno>``.

``apps/sertl``
~~~~~~~~~~~~~~

``sertl`` (``CONFIG_TESTLAB_SERTL``) echoes a serial device::

   sertl [-n bytes] [-t sec] <dev>

- Opens ``<dev>``, sets raw mode (with ``SERIAL_TERMIOS``), prints
  ``sertl: ready dev=<dev>`` and writes back every byte read until
  ``-n`` bytes (default 256) arrived or ``-t`` s (default 10) passed.
- Verdict: ``sertl: PASS|FAIL dev=<dev> rx=<n>``; exit 0 on PASS.
  ``sertl: FAIL dev=<dev> termios errno=<n>`` if raw mode cannot be set.

``apps/gsmtl``
~~~~~~~~~~~~~~

``gsmtl`` (``CONFIG_TESTLAB_GSMTL``) holds GSMMUX virtual ports open::

   gsmtl <dev> [<dev> [<dev>]]

- Opens the ports raw and ``O_NONBLOCK``, prints ``gsmtl: ready``.
- Console commands: ``s`` status; ``w <n> <len>`` writes ``<len>``
  pattern bytes (byte ``i`` is ``i * 7 + 13``) to the ``<n>``-th port,
  answered by ``gsmtl: queued``; ``q`` status and exit.
- Verdict: ``gsmtl: PASS status|quit p<n>=<count>:<fnv1a>:<hex of the
  first 64 bytes>`` per port; ``gsmtl: FAIL ...`` on an open error or
  after 120 s without events.

``apps/ppptl``
~~~~~~~~~~~~~~

``ppptl`` (``CONFIG_TESTLAB_PPPTL``) runs the PPP client or a chat
script on a serial device::

   ppptl pppd [-u user] [-p password] [-c hex] [-d hex] <dev>
   ppptl chat [-t sec] [-e] <dev> <hex>

- Scripts are given in hexadecimal (two digits per character), ``-`` is
  the empty script. ``-c`` / ``-d``: connect and disconnect script.
- ``pppd``: prints ``ppptl: ready pid=<pid> dev=<dev>`` and runs
  ``pppd()`` until ``SIGTERM``.
- ``chat``: ``-t`` default time limit (5 s), ``-e`` start with echo on.
- Verdict: ``ppptl: PASS pppd stopped`` or ``ppptl: FAIL pppd ret=<n>
  errno=<n>``; ``ppptl: PASS|FAIL chat ret=<n> ms=<duration>``.

``apps/usbtl``
~~~~~~~~~~~~~~

``usbtl`` (``CONFIG_TESTLAB_USBTL``) drives USB host class devices::

   usbtl blk <dev> <r|w> <offset> <len> [-s seed] [-b size]
   usbtl size <dev>
   usbtl kbd <dev> <n> [-t sec]
   usbtl mouse <dev> <n> [-t sec]

- ``blk``: writes or checks the ``fstl`` pattern at a byte offset of a
  block device (the word at device offset ``w`` holds
  ``w ^ seed * 0x9e3779b9``), ``-b`` bytes per call (default 65536).
- ``size``: ``stat()`` and ``fstat()`` size of ``<dev>``.
- ``kbd`` / ``mouse``: print ``usbtl: ready <check> dev=<dev>``, then one
  line per keyboard event (``type=`` ``code=``) or mouse report
  (``buttons=`` ``x=`` ``y=`` ``wheel=``) until ``<n>`` arrived or
  ``-t`` s (default 10) passed.
- Verdict: ``usbtl: PASS|FAIL <check> dev=<dev> ...``; exit 0 on PASS.

``apps/ptptl``
~~~~~~~~~~~~~~

``ptptl`` (``CONFIG_TESTLAB_PTPTL``, depends on ``NETUTILS_PTPD``) runs
the PTP daemon in a task (``ptpd_start()`` blocks in its caller)::

   ptptl [-c] [-i iface] [-d none|e2e|p2p] [-r] [-k clock] [-t sec]
         [-w sec] [-o ns]

- Master with BMCA by default; ``-c`` client only. ``-i`` interface
  (``eth0``), ``-d`` delay mechanism (``e2e``), ``-r`` IEEE 802.3
  transport instead of UDP/IPv4, ``-k`` clock (``realtime`` or
  ``/dev/ptpN``).
- Every second ``ptpd_status()`` is printed as ``ptptl: status t=<s>
  valid=<0|1> gm=<id> p1= class= steps= delta=<ns> adj=<ns> drift=<ppb>
  path=<ns> ann= sync= dreq= pdreq= txsync= txann= now=<sec.nsec>``
  (ages in ms since that packet, -1 if never).
- Runs ``-t`` s (default 30), then ``ptpd_stop()`` and ``waitpid()``.
  Verdict ``ptptl: PASS|FAIL synced=<0|1> first=<s> stop=<rc>
  exit=<status>``: client PASS when the source was valid with
  ``|delta| <= -o`` (default 50 ms) in three consecutive polls within
  ``-w`` s (default 30); master PASS when Sync and Announce went out in
  the last 5 s or a better master was selected.

``apps/hwtl``
~~~~~~~~~~~~~

``hwtl`` (``CONFIG_TESTLAB_HWTL``) runs device checks in the hardware
sessions (:doc:`hardware`)::

   hwtl <check> <args...>

- Checks: ``timer``, ``oneshot``, ``clock``, ``sched``; ``hwtl`` without arguments prints their arguments.
  A check whose driver is not configured reports an error.
- Verdict: ``hwtl: PASS|FAIL <check> <details>``; exit 0 on PASS.
- ``timer <dev> <period_us> <ms>``: sets the period, counts the
  expiration signals for ``<ms>`` against ``CLOCK_MONOTONIC``; PASS
  within 2 % (+1) of ``<ms>`` / period.
- ``oneshot <dev> <us>``: starts one delay of ``<us>`` (0: half the
  maximum delay) and measures it with ``CLOCK_MONOTONIC``; PASS when it
  fires early by at most one tick, late by at most two ticks + 2 ms.
- ``clock``: prints ``hwtl: clock ready``, reports the
  ``CLOCK_MONOTONIC`` time between the next two newlines on stdin.
- ``sched fifo``: two busy ``SCHED_FIFO`` threads A then B one priority
  below ``hwtl``; counts read after 500 ms. PASS: A ran, B did not.
  Needs one CPU (no ``CONFIG_SMP``).

``apps/sqltl``
~~~~~~~~~~~~~~

``sqltl`` (``CONFIG_TESTLAB_SQLTL``, needs ``LIB_SQLITE``) runs one SQLite
check per call on a mounted file system::

   sqltl write <db> <txns> [-j mode] [-s sync] [-c pages] [-r rows] [-l len] [-k before|after]
   sqltl verify <db> [-a rows] [-n rows] [-u rows] [-r rows]
   sqltl big <db> <rows> [-j mode] [-s sync] [-c pages] [-l len] [-x|-w]
   sqltl shrink <db> [-j mode] [-s sync]
   sqltl conc <db> <workers> <txns> [-j mode] [-s sync] [-d] [-p] [-t sec]
   sqltl handoff|visible <db> [-j mode]
   sqltl lock|shm <file>
   sqltl full <db> <dir> [-j mode] [-s sync]
   sqltl multi <dir> [-j mode] [-s sync]

- Table ``t(id, len, data)``: ids ``1..n`` without gaps, ``data`` is ``len``
  bytes, byte ``i`` is byte ``i & 3`` of ``(i & ~3) ^ (id * 0x9e3779b9)``
  (little-endian); ``len`` is ``-l`` or ``16 + id * 977 mod 6000``.
- ``-j`` journal_mode, ``-s`` synchronous, ``-c`` cache_size in pages,
  ``-r`` rows per transaction (default 3).
- ``write`` prints ``sqltl: commit <rows>`` after each ``COMMIT`` returned.
  ``-k``: the last ``COMMIT`` prints ``sqltl: wait point=...`` and waits to
  be killed just before or just after its commit point (deletion or
  truncation of the rollback journal, sync of the WAL after the commit
  frame), hooked in a VFS wrapping the default one.
- ``big`` runs one transaction and prints ``sqltl: row <id>`` every 32
  rows; ``-x`` rolls it back and checks the table, ``-w`` prints
  ``sqltl: wait`` before the ``COMMIT`` and waits to be killed.
- ``verify``: ``PRAGMA integrity_check`` is ``ok``, every row intact, the
  row count ``>= -a``, ``<= -u``, a multiple of ``-r`` and ``== -n``.
- ``conc``: workers with own connections, threads or with ``-p`` tasks
  (``sqltl concw``), run read-modify-write transactions on a counter
  (``BEGIN IMMEDIATE``, ``-d``: ``BEGIN``), retrying ``SQLITE_BUSY`` for up
  to ``-t`` seconds.
- ``lock`` and ``shm`` start ``sqltl lockprobe`` / ``sqltl shmprobe`` as
  the other task.
- SQLite's error log goes to the console as ``sqltl: log <rc> <msg>``.
- Verdict: ``sqltl: PASS|FAIL <check> ...``; exit 0 on PASS.

``apps/cryptotl``
~~~~~~~~~~~~~~~~~

``cryptotl`` (``CONFIG_TESTLAB_CRYPTOTL``) sends requests with published
test vectors through ``/dev/crypto``::

   cryptotl [-r] kat cbc128|cbc192|cbc256|ctr128|ctr192|ctr256 enc|dec
            [step] [inplace]
   cryptotl [-r] hash sha256|hmac256
   cryptotl [-r] sessions count | interleave | bad
   cryptotl [-r] threads iterations | big bytes

``-r`` asks for a driver of a remote core (``CRYPTOCAP_F_REMOTE``).
Results are printed as ``cryptotl: <name>=<value>``; verdict
``cryptotl: PASS|FAIL <mode>``.

``apps/rpdrvtl``, ``apps/rpchartl``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``rpdrvtl server`` exports the VirtIO I2C bus, the SPI controller and the
crypto drivers over RPMsg; ``rpdrvtl client <cpu>`` registers the proxies
as ``/dev/i2c0``, ``/dev/spi0`` and a crypto driver.

``rpchartl <cpu> <name> <mode>`` creates ``/dev/rpmsg-<name>``. ``serve``
echoes messages (``two`` and ``burst`` are answered with messages of its
own); ``boundaries``, ``truncate``, ``nonblock``, ``poll``, ``readers``,
``burst``, ``oversize`` and ``destroy`` run one check against it;
``release`` removes the device. Verdict ``rpchartl: PASS|FAIL <mode>``.

``apps/rpsocktl``
~~~~~~~~~~~~~~~~~

``rpsocktl`` (``CONFIG_TESTLAB_RPSOCKTL``, needs ``NET_RPMSG``) runs one
``AF_RPMSG`` socket check per call::

   rpsocktl -s [-m echo|send|close|select] [-n bytes] [-t sec] name
   rpsocktl -s -u -c cpu [-t sec] name
   rpsocktl -c cpu [-u] [-q] [-m check] [-n bytes] [-t sec] name
   rpsocktl -e check

- Server (``-s``): stream socket bound to ``name`` (any CPU), prints
  ``rpsocktl: listening name=<name>`` and accepts one connection.
  ``echo`` echoes until end of stream; ``send`` sends ``-n`` bytes,
  shutdown(``SHUT_WR``), waits for end of stream; ``close`` sends ``-n``
  bytes and closes; ``select`` first waits in select() on the listener.
  ``-u``: datagram socket connected to ``cpu``, echoes each datagram
  until ``-t`` s pass without one. Verdict ``rpsocktl: PASS|FAIL server
  mode=<m> rx= tx= sel= peer=<accept() CPU> peer2=<getpeername() CPU>
  errno=``.
- Client (``-c``): connects to ``name`` on ``cpu`` (bounded by ``-t``,
  default 10 s, with ``SIGALRM``), then one check: ``eof``,
  ``selecteof``, ``readv``, ``peer``, ``isconn``, ``epipe``,
  ``refused`` (stream); ``bounds``, ``trunc``, ``msgsize`` (``-u``).
  ``eof`` and ``readv`` wait in the call for the data and the end of
  the stream; ``eof -q`` reads 1 s after connecting, when both are
  queued. ``selecteof`` calls select() once recv() has returned the end
  of the stream.
- Local (``-e``): one call on a socket without a peer: ``dgramlisten``,
  ``unboundlisten``, ``listen0``, ``acceptnl``, ``recvnc``, ``sendnc``,
  ``peernc``, ``shutnc``.
- Data byte ``off`` of a stream or datagram is ``(off * 31 + 7 + seed)
  & 0xff``. Verdict ``rpsocktl: PASS|FAIL <check> ...``; exit 0 on PASS.
  See :doc:`test-cases` for what each check expects.

``apps/sndtl``
~~~~~~~~~~~~~~

``sndtl`` (``CONFIG_TESTLAB_SNDTL``, ``AUDIO`` without multi-session)
drives an audio device with the upper-half ioctls (reserve, configure,
``AUDIOIOC_GETBUFFERINFO``, private buffers, ``AUDIO_MQ_KERNEL``)::

   sndtl -q dev
   sndtl -i dev [-r rate] [-n ch] [-b bits]
   sndtl -p|-c dev [-r rate] [-n ch] [-b bits] [-l bytes]
         [-f byte | -s id] [-P bufs [-W ms]] [-t sec]

- ``-q`` prints ``sndtl: caps type= formats=``, ``subformats=`` and
  ``channels= rates=`` from ``AUDIOIOC_GETCAPS``; ``-i`` configures and
  prints ``sndtl: bufinfo nbuffers= size=``.
- ``-p`` plays ``-l`` bytes (default 48 kHz, 2 channels, 16 bit, 19200
  bytes): the marker ``SNDTL<id>`` (``-s``, two hex digits) then the
  nettl pattern, or only ``-f`` bytes; the last buffer holds only the
  rest. ``-P``/``-W`` pause for ``ms`` after ``bufs`` buffers came back.
- ``-c`` captures ``-l`` bytes into buffers pre-filled with 0xff.
- Verdict ``sndtl: PASS play bytes= ms=``, ``sndtl: PASS capture
  bytes= nonzero= ms=`` (``ms`` from start to the last buffer back),
  ``sndtl: PASS query|info``, else ``sndtl: FAIL ...``.

``apps/fbtl``
~~~~~~~~~~~~~

``fbtl`` (``CONFIG_TESTLAB_FBTL``, ``VIDEO_FB`` with ``FB_UPDATE``)::

   fbtl [-d dev] -i
   fbtl [-d dev] -f x,y,w,h,rgb [-w] [-u]
   fbtl [-d dev] -p yoffset

- ``-i`` prints ``fbtl: info fmt= xres= yres= bpp= stride= fblen=
  xvirt= yvirt=``.
- ``-f`` fills a rectangle (``y`` may reach into the next frames) with
  ``0xRRGGBB`` in the framebuffer format through ``mmap()``, or
  ``lseek()``/``write()`` with ``-w``, then ``FBIO_UPDATE`` (not with
  ``-u``).
- ``-p`` calls ``FBIOPAN_DISPLAY`` with that ``yoffset``.
- Verdict ``fbtl: PASS|FAIL``.

``apps/i2ctl``
~~~~~~~~~~~~~~

``i2ctl [-d dev] -a addr [-T] {-w hex | -z | -r len}...``
(``CONFIG_TESTLAB_I2CTL``, ``I2C_DRIVER``) sends the messages in one
``I2CIOC_TRANSFER`` at 100 kHz: ``-w`` writes the bytes, ``-z`` is a
zero-length write, ``-r`` reads; ``-T`` uses 10-bit addressing. Prints
``i2ctl: rx=<hex>`` per read message, verdict ``i2ctl: PASS`` or
``i2ctl: FAIL errno=<n>``.

``apps/gpiotl``
~~~~~~~~~~~~~~~

``gpiotl`` (``CONFIG_TESTLAB_GPIOTL``, flat build, ``DRIVERS_VIRTIO_GPIO``
and ``GPIO_LOWER_HALF``)::

   gpiotl -r count
   gpiotl -d dev [-t type] [-w 0|1] [-R]
   gpiotl -d dev -i type [-n count] [-T sec]

- ``-r`` registers lines 0 to ``count`` - 1 of the first virtio GPIO
  device as ``/dev/gpioN`` with ``gpio_lower_half()``, as board code
  would; verdict ``gpiotl: PASS registered <count>``.
- ``-t`` sets the pin type (``in``, ``out``, ``high``, ``low``,
  ``rising``, ``falling``, ``both``), ``-w`` writes, ``-R`` prints
  ``gpiotl: value=<v>``; verdict ``gpiotl: PASS|FAIL``.
- ``-i`` sets an interrupt type, registers ``SIGUSR1`` with
  ``GPIOC_REGISTER``, prints ``gpiotl: ready`` and counts signals until
  ``count`` (default 1) or ``sec`` (default 10); then unregisters and
  sets the pin to ``in``. Verdict ``gpiotl: PASS|FAIL irq n=<got>``.

``apps/spitl``
~~~~~~~~~~~~~~

``spitl [-d dev] [-c cs] [-m mode] [-b bits] [-f hz] [-K]
{-x hex | -w hex | -r len}...`` (``CONFIG_TESTLAB_SPITL``,
``SPI_DRIVER``) sends one ``SPIIOC_TRANSFER`` sequence to device
``SPIDEV_ID(SPIDEVTYPE_USER, cs)`` (default mode 0, 8 bits, 1 MHz):
``-x`` full duplex, ``-w`` transmit only, ``-r`` receive only. Each
transfer is deselected after it, with ``-K`` only the last one. Prints
``spitl: rx<i>=<hex>`` per receiving transfer, verdict ``spitl: PASS``
or ``spitl: FAIL errno=<n>``.

``apps/parttl``
~~~~~~~~~~~~~~~

``parttl`` (``CONFIG_TESTLAB_PARTTL``, ``depends on BLOCK_PARTITION``,
flat builds) uses the kernel's partition interface::

   parttl list <dev>
   parttl reg <dev> <dir>
   parttl nodes <dev> <prefix>
   parttl info <node>
   parttl rd|wr <node> <sector> <count>

- ``list``: ``parse_block_partition()``; prints ``parttl: part index=
  first= n= bs= name=`` for each partition it reports. More than 512
  reports end the run (``endless``).
- ``reg``: ``parse_block_partition()`` without a handler, which registers
  the named partitions in ``<dir>``; ``nodes`` registers
  ``<prefix><index>`` with ``register_blockpartition()``.
- ``info``: ``BIOC_PARTINFO`` of a partition node.
- ``rd``, ``wr``: one call of the block driver's ``read`` or ``write``;
  prints its return value and the number of buffer bytes changed.
- Verdict: ``parttl: PASS|FAIL <command> ...``.

``apps/rpmbtl``
~~~~~~~~~~~~~~~

``rpmbtl`` (``CONFIG_TESTLAB_RPMBTL``, ``DRIVERS_VIRTIO_RPMB``) sends one
RPMB request to ``/dev/rpmb`` with ``MMC_IOC_MULTI_CMD`` (512-byte
frames, the last one device-writable)::

   rpmbtl [-d dev] -k keyhex
   rpmbtl [-d dev] -c noncehex
   rpmbtl [-d dev] -w addr -n counter -s seed -m machex
   rpmbtl [-d dev] -r addr -o noncehex

- ``-k`` programs the key, ``-w`` writes half sector ``addr`` with byte
  ``i`` = ``(seed + i * 31 + 7) & 0xff`` and the given MAC (both with a
  result read frame), ``-c`` reads the write counter, ``-r`` reads.
- Prints the response ``rpmbtl: resp= result= counter= address=
  count=``, ``nonce=``, ``mac=`` and ``frame=`` (bytes 228 to 511 in
  hex); ``CONFIG_LINE_MAX=160`` for the MAC argument. Verdict
  ``rpmbtl: PASS`` when the ioctl succeeded, else ``rpmbtl: FAIL
  errno=<n>``.

``apps/rtbench``
~~~~~~~~~~~~~~~~

``rtbench`` (``CONFIG_TESTLAB_RTBENCH``, ``depends on NET_IPv4 &&
NET_UDP``) measures real-time latency, see :doc:`realtime`. The same
source builds on Linux; the UDP peer is the host build::

   rtbench clock    -r <id> [-n <reads>] [-T <s>]
   rtbench periodic -r <id> -c <cpu> -p <prio> [-n <cycles>] [-w <warmup>]
                    [-i <period us>] [-d <deadline us>]
   rtbench load     -r <id> -c <cpu> -p <prio> [-T <s>]
   rtbench udp      -r <id> -c <cpu> -p <prio> -H <address> [-P <port>]
                    [-b <bytes>] [-t <timeout ms>] [options of periodic]
   rtbench echo     -r <id> [-P <port>] [-n <packets>] [-t <timeout ms>]

Output: ``RTBENCH_BEGIN <id>``, one JSON object (schema ``rtbench.v2``),
``RTBENCH_END <id> PASS|FAIL``; ``load`` and ``echo`` print
``RTBENCH_READY <id> <mode>`` when they start to work. The parser is
``ntfc/tests/_rtbench.py``. ``tools/ci/unit-tests.sh`` tests the metrics
(``apps/rtbench/test``) and the parser on the host.

NTFC configs
------------

Each target has one NTFC config per scenario at
``ntfc/configs/<target>/<scenario>/config.yaml`` (``smoke`` below,
``ip-pair`` in `Host network (ip-pair)`_), keyed under ``config:``
(``cwd: './external'``, ``build_dir: './build/<target>/smoke'``) and
``product:`` (one ``core0`` running the built image). Each core's
``defconfig`` points at a defconfig in this repo's ``boards/`` tree
(path relative to ``external/nuttx``, e.g.
``../../boards/sim/sim/sim/configs/smoke``), not at an upstream NuttX
defconfig. ``ntfc/tests/ntfc.yaml`` declares the NTFC module name
``"Testlab"`` with one requirement, ``CONFIG_SYSTEM_NSH: True``.

Defconfigs
----------

``boards/<arch>/<chip>/<board>/configs/<scenario>/defconfig`` mirrors
the upstream NuttX board path and holds the full configuration for that
scenario (an out-of-tree configuration, see NuttX's
``CMakeLists.txt``): ``CONFIG_ARCH_BOARD_CUSTOM=y``,
``CONFIG_ARCH_BOARD_CUSTOM_DIR`` set to the upstream board directory
(e.g. ``"./boards/sim/sim/sim"``, the leading ``./`` keeps the board's
own ``Kconfig`` sourced instead of the empty out-of-tree stub),
``CONFIG_ARCH_BOARD_CUSTOM_DIR_RELPATH=y`` and
``CONFIG_ARCH_BOARD_CUSTOM_NAME``. No board source is copied into this
repo; the upstream board directory under ``external/nuttx`` is used
as-is. ``config.yaml`` has no ``kv:`` overrides: nodes of one scenario
that differ get one defconfig each, e.g. ``ip-pair-node0`` and
``ip-pair-node1`` for the two `Host network (ip-pair)`_ nodes (IPv4,
IPv6 and, on ``sim``, MAC address).

``rv-virt64`` (64-bit, ``ARCH_CHIP_QEMU_RV64``) uses the same upstream
board directory as ``rv-virt``, so its defconfigs put ``64`` after the
scenario name: ``smoke64``, ``ip-pair64-node0``, ``modbus-rtu64``,
``v9fs64``, ``v9fs64-knsh``, ``router64``, ``router64-hp2``, ``tls64``.
Each is the ``rv-virt`` defconfig with the sizes of the upstream
``*64`` configurations (``IOB_BUFSIZE=1534``, ``NET_LL_GUARDSIZE=32``)
and twice its stack sizes (``DEFAULT_TASK_STACKSIZE=4096`` where
``rv-virt`` keeps the default 2048).

Every flat-build defconfig enables stack overflow detection
(``CONFIG_STACK_COLORATION``, ``CONFIG_DEBUG_ASSERTIONS``,
``CONFIG_STACKCHECK_MARGIN``): a thread that writes into the last
margin bytes of its stack asserts at its next context switch. The
margin (256 on ``rv-virt``, 512 elsewhere) is at least the stack frame
of 99% of the functions in the image (``gcc -fstack-usage``), so a
thread cannot step over it without writing into it.

.. list-table::
   :header-rows: 1

   * - Target
     - defconfig
     - device / exec_path
     - exec_args
   * - ``sim``
     - ``boards/sim/sim/sim/configs/smoke``
     - ``sim``
     - (none; runs as a host process)
   * - ``qemu-armv8a``
     - ``boards/arm64/qemu/qemu-armv8a/configs/smoke``
     - ``qemu`` / ``qemu-system-aarch64``
     - ``-cpu cortex-a53 -nographic -machine
       virt,virtualization=on,gic-version=3 -net none -chardev
       stdio,id=con,mux=on -serial chardev:con -mon
       chardev=con,mode=readline``
   * - ``rv-virt``
     - ``boards/risc-v/qemu-rv/rv-virt/configs/smoke``
     - ``qemu`` / ``qemu-system-riscv32``
     - ``-semihosting -M virt,aclint=on -cpu rv32 -smp 1 -bios none
       -nographic``
   * - ``rv-virt64``
     - ``boards/risc-v/qemu-rv/rv-virt/configs/smoke64``
     - ``qemu`` / ``qemu-system-riscv64``
     - ``-semihosting -M virt,aclint=on -cpu rv64 -smp 1 -bios none
       -nographic``
   * - ``qemu-intel64``
     - ``boards/x86_64/qemu/qemu-intel64/configs/smoke``
     - ``qemu`` / ``qemu-system-x86_64``
     - ``-m 1G -cpu host -enable-kvm -nographic -serial mon:stdio``

Manifests
---------

``ntfc/manifest-ci-<target>.yaml`` (one per target: ``sim``,
``qemu-armv8a``, ``rv-virt``, ``rv-virt64``, ``qemu-intel64``) lists
``options:``
(``fail_fast: false``, ``parallel: false``) and ``sessions:``, each a
``name``, a ``confpath`` (the target's ``config.yaml``) and a
``testpath`` (a test module or directory). Every manifest has three
sessions: ``<target>-smoke`` (``ntfc/tests/smoke``),
``<target>-ip-pair`` (``ntfc/tests/ip``, ``resources: [tl-br0]``) and
``<target>-modbus-rtu`` (``ntfc/tests/modbus``, ``resources:
[ttyTL0]``, see `Host serial line (modbus-rtu)`_). ``rv-virt64`` also has
``<target>-ip-pair-knsh``, a kernel build of the ``ip-pair`` nodes. ``sim`` and
``qemu-intel64`` also have ``<target>-can-bus`` and ``<target>-can-char``
(``ntfc/tests/can``, ``resources: [can0]``, see `Host SocketCAN bus
(can-bus)`_); ``qemu-intel64-can-char-kvaser`` runs
``test_can_char_filter.py`` on a single Kvaser node. All QEMU targets
also have ``<target>-v9fs``, and all but
``rv-virt`` have ``<target>-v9fs-knsh`` (``ntfc/tests/fs``, see `Host
share (v9fs)`_). ``qemu-armv8a`` and ``qemu-intel64`` also have
``<target>-sqlite`` and ``qemu-armv8a`` has ``qemu-armv8a-sqlite-knsh``
(``ntfc/tests/sqlite``, see `Host share and disks (sqlite)`_).
``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64`` also have
``<target>-virtio-blk-rng`` (``ntfc/tests/virtio``, see `Host disks and
entropy files (virtio-blk-rng)`_). All QEMU
targets also have ``<target>-router``
(``ntfc/tests/router``) and ``<target>-router-hp2`` (its
``test_router_duplex``), both ``resources: [tl-rbr0]``, see
`Routed networks (router)`_. Every manifest also has ``<target>-tls``
(``ntfc/tests/tls``, ``resources: [tl-br0]``), see `TLS (tls)`_.
``sim``, ``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64`` also have
``<target>-web`` (``ntfc/tests/web``), ``<target>-web-mmap`` and
``<target>-web-classic`` (``ntfc/tests/webscript``), all ``resources:
[tl-br0]``, see `Web servers (web, web-mmap, web-classic)`_.
``qemu-armv8a`` also has ``qemu-armv8a-rpmsg`` (``ntfc/tests/rpmsg``),
see `RPMSG pair (rpmsg)`_.
It also has ``qemu-armv8a-vhost-i2c`` and ``qemu-armv8a-vhost-spi``
(``ntfc/tests/vhost``), see `vhost pair (vhost-i2c, vhost-spi)`_.
``qemu-armv8a`` and ``qemu-intel64`` also have ``<target>-rpproxy``
(``ntfc/tests/rpproxy``), see `RPMsg driver proxies (rpproxy)`_.
``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64`` also have
``<target>-virtio-crypto`` (``ntfc/tests/crypto``), see `virtio crypto
(virtio-crypto)`_.
``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64`` also have
``<target>-ip-autoconf`` (``ntfc/tests/ip/test_ip_autoconf.py``,
``resources: [tl-br0]``): node0 of ``ip-pair`` alone, defconfig
``ip-autoconf`` (``CONFIG_NET_ICMPv6_AUTOCONF``,
``CONFIG_ICMPv6_AUTOCONF_RDNSS``, ``CONFIG_NETDEV_MULTIPLE_IPv6``, no
static IPv6 address).

``qemu-armv8a`` and ``qemu-intel64`` have ``<target>-usb-xhci``
(``ntfc/tests/usb``), see `USB host (usb-xhci)`_.

``sim``, ``qemu-armv8a``, ``rv-virt`` and ``qemu-intel64`` have
``<target>-fs-misc`` (``ntfc/tests/fsmisc``): unionfs, CROMFS, zipfs and
userfs. Images and archives are made on the host in a shared directory,
mounted at ``/mnt/host``: hostfs on ``sim``, 9P on QEMU (see `Host share
(v9fs)`_).

Host network (ip-pair)
----------------------

``testenv/ip-pair.sh {start|stop|status}`` creates bridge ``tl-br0``
(``10.42.0.1/24`` with broadcast ``10.42.0.255``, and ``fc00::1/112``,
the host side) and TAPs
``tl-tap0``/``tl-tap1``. Node IPs come from ``CONFIG_NETINIT_IPADDR``
and ``CONFIG_NETINIT_IPv6ADDR_8`` (gateways ``10.42.0.1``, ``fc00::1``).
A veth pair ``tl-ptp0``/``tl-ptp1`` (``52:54:00:2a:00:02``,
``10.42.1.2/24``, ``arp_ignore 1``, no IPv6) gives host daemons that need
software TX timestamps (``ptp4l``) a bridge port; the bridge device
itself reports none.

.. list-table::
   :header-rows: 1

   * - Node
     - IP
     - IPv6
     - MAC
     - Attached via
   * - node0
     - ``10.42.0.10``
     - ``fc00::10``
     - ``52:54:00:2a:00:10``
     - ``tl-tap0``
   * - node1
     - ``10.42.0.11``
     - ``fc00::11``
     - ``52:54:00:2a:00:11``
     - ``tl-tap1``

.. list-table::
   :header-rows: 1

   * - Target
     - defconfig
     - NIC
   * - ``sim``
     - ``boards/sim/sim/sim/configs/ip-pair-node0``, ``-node1``
     - own TAP joined to ``tl-br0`` (``CONFIG_SIM_NET_BRIDGE``)
   * - ``qemu-armv8a``
     - ``boards/arm64/qemu/qemu-armv8a/configs/ip-pair-node0``, ``-node1``
     - ``virtio-net-device``
   * - ``rv-virt``
     - ``boards/risc-v/qemu-rv/rv-virt/configs/ip-pair-node0``, ``-node1``
     - ``virtio-net-device``
   * - ``rv-virt64``
     - ``boards/risc-v/qemu-rv/rv-virt/configs/ip-pair64-node0``,
       ``-node1``; kernel build ``ip-pair64-knsh-node0``, ``-node1``
     - ``virtio-net-device``
   * - ``qemu-intel64``
     - ``boards/x86_64/qemu/qemu-intel64/configs/ip-pair-node0``, ``-node1``
     - ``e1000``

The ``ip-pair64-knsh`` nodes load every program from their build
directory over 9P, as ``v9fs64-knsh`` (see `Host share (v9fs)`_), with a
6 MiB kernel heap (the kernel page tables map 8 MiB of kernel text and
data), a 16 MiB page pool for the processes, the kernel stacks of
``v9fs64-knsh`` and ``TLS_LOG2_MAXSTACK=15`` for the 16 KiB Paho MQTT
stacks. Their session runs the ``ip`` modules on defconfigs without the
NTP client, the ``ftpd`` example, ``ptptl`` with the PTP daemon
(``task_create()``) and MQTT-C.

Driver tests check for buffer leaks: the ``net_leak`` fixture
(``_netleak.py``) reads the free IOBs (``nfree`` of the ``g_iob`` pools in
``echo info > /proc/mempool``) on every node before a test; the
test ends with ``net_leak.check()``, which fails when a node it used has
fewer IOBs free afterwards (30 s settle time). Each count is the highest
of three reads, each after a ping to the host: a driver that reclaims sent
packets lazily may still hold the ping's own packet at one read.
With ``CONFIG_NETDEV_STATISTICS`` it also prints the driver RX/TX counter
deltas from ``/proc/net/<dev>``. After a failed test the driver tests
reboot both nodes.

Host SocketCAN bus (can-bus)
-----------------------------

``testenv/can-bus.sh {start|stop|status}`` creates host vcan ``can0``;
all nodes and the host share it as one bus. ``can-bus`` nodes use
SocketCAN (``ifup can0``), ``can-char`` nodes the CAN character driver
(``/dev/can0``). All CAN defconfigs also build the Lely CANopen examples
``coslave`` and ``comaster``, the ``can-bus`` ones also ``conode``;
lely-core is downloaded at build time from
``CONFIG_CANUTILS_LELYCANOPEN_URL``, pinned to a commit.
The ``canopen-net`` scenario runs four sim nodes from one defconfig,
``boards/sim/sim/sim/configs/canopen-net`` (``conode``,
``CONFIG_USEC_PER_TICK=1000`` for SYNC periods down to 2 ms); node-ID
and role come from the ``conode`` command line.

.. list-table::
   :header-rows: 1

   * - Target
     - defconfig
     - Joins ``can0`` via
   * - ``sim``
     - ``boards/sim/sim/sim/configs/can-bus``
     - ``CONFIG_SIM_CANDEV_SOCK`` (host ``can0``)
   * - ``qemu-intel64``
     - ``boards/x86_64/qemu/qemu-intel64/configs/can-bus-ctucanfd``
       (node0), ``can-bus-kvaser`` (node1); ``can-char-ctucanfd``,
       ``can-char-kvaser``
     - QEMU ``can-host-socketcan,if=can0``; node0 ``ctucan_pci``
       (``CAN_CTUCANFD``, CAN FD), node1 ``kvaser_pci``
       (``CAN_KVASER``, classic)
   * - ``qemu-armv8a``
     - ``boards/arm64/qemu/qemu-armv8a/configs/can-bus`` (both nodes)
     - as ``qemu-intel64``, ``ctucan_pci`` on both nodes; GICv2
       (``ARM64_GIC_VERSION=2``, ``gic-version=2``) for PCI INTx

The ``qemu-intel64`` CAN, ip-pair and router nodes run
``-cpu host,+invtsc,vmware-cpuid-freq=on`` with
``ARCH_INTEL64_CORE_FREQ_KHZ=0`` and ``ARCH_INTEL64_TSC_FREQ_VMWARE``:
NuttX reads the TSC frequency from CPUID ``0x40000010`` instead of
assuming one, so its clock keeps real time (CANopen heartbeat and SYNC
periods, ARP request intervals, ``iptables`` rate limits).

Host CAN gateway buses (can-gw)
-------------------------------

``testenv/can-gw.sh {start|stop|status}`` creates host vcan ``can1``, a
second bus beside ``can0``. The single node of
``boards/{arm64/qemu/qemu-armv8a,x86_64/qemu/qemu-intel64}/configs/can-gw``
(``NET_CANFORWARD_ASYNC``, CAN FD) joins both with the two channels of
``ctucan_pci``; ``can-gw-periodic`` (``qemu-armv8a``) sets
``NET_CANFORWARD_WORK_PERIOD_MS=10``.

Host serial line (modbus-rtu)
-----------------------------

``testenv/modbus-rtu.sh {start|stop|status}`` runs ``socat`` joining
two host pseudoterminals back to back: ``/dev/ttyTL0`` is opened by the
target, ``/dev/ttyTL1`` by the tests.

.. list-table::
   :header-rows: 1

   * - Target
     - Node UART
     - Wiring
   * - ``sim``
     - ``CONFIG_SIM_UART0_NAME="/dev/ttyTL0"``, the same path on the
       node
     - the sim process opens ``/dev/ttyTL0``
   * - ``qemu-armv8a``
     - virtio-serial, ``/dev/ttyS2`` (``ttyS1`` is the PL011 console)
     - ``-device virtio-serial-device -chardev
       serial,id=mb0,path=/dev/ttyTL0 -device virtconsole,chardev=mb0``
   * - ``rv-virt``, ``rv-virt64``
     - virtio-serial, ``/dev/ttyS1``
     - as ``qemu-armv8a``
   * - ``qemu-intel64``
     - 16550 COM2 (``0x2f8``, IRQ 3, RX trigger 1 byte), ``/dev/ttyS1``
     - ``-chardev serial,id=mb0,path=/dev/ttyTL0 -serial chardev:mb0``

Defconfigs: ``boards/<arch>/<chip>/<board>/configs/modbus-rtu``. The
line runs without parity: Linux pseudoterminals reject ``PARENB``.

PPP link (ppp)
--------------

``ppptl pppd`` holds the node end of the serial line of `Host serial line
(modbus-rtu)`_. The host end is a PPP peer written in Python
(``ntfc/tests/_ppp_peer.py``: framing, LCP, IPCP, PAP); it passes the
datagrams to the host's IP stack through the TUN interface ``tl-ppp0``
that ``testenv/ppp.sh {start|stop|status}`` creates. Host 10.64.64.1,
node 10.64.64.2, MTU 296 (``NET_TUN_PKTSIZE``).

Defconfigs: ``boards/<arch>/<chip>/<board>/configs/ppp``.

Host share (v9fs)
-----------------

``testenv/v9fs.sh {start|stop|status}`` creates
``build/v9fs/<target>-<scenario>`` for each
``ntfc/configs/<target>/v9fs*`` and the QEMU targets of ``flashfs`` and
``fs-misc``; QEMU (started in the repo root) exports
it with ``-fsdev local,id=tlfs,path=...,security_model=none`` and mount
tag ``tlshare``. ``security_model=none``
keeps host modes and owners as they are, so the tests read them on the
host directly. The ``fs`` tests empty the directory at the start of a
session and copy the build's loadable programs to ``bin/``.

.. list-table::
   :header-rows: 1

   * - Target
     - Device
     - Transport
   * - ``qemu-armv8a``
     - ``virtio-9p-device``
     - virtio-mmio (``DRIVERS_VIRTIO_MMIO``)
   * - ``rv-virt``, ``rv-virt64``
     - ``virtio-9p-device``
     - virtio-mmio
   * - ``qemu-intel64``
     - ``virtio-9p-pci``
     - virtio-pci (``DRIVERS_VIRTIO_PCI``, ``PCI_MSIX``)

Defconfigs ``boards/<arch>/<chip>/<board>/configs/v9fs``: ``FS_V9FS``,
``V9FS_VIRTIO_9P``, ``fstl``, ``elftl=m``, ``ELF`` with the generated
system symbol table (``EXECFUNCS_HAVE_SYMTAB``,
``EXECFUNCS_SYSTEM_SYMTAB``), ``NSH_FILE_APPS`` and
``PATH_INITIAL="/mnt/v9fs/bin"``. NSH starts directly
(``INIT_ENTRYPOINT="nsh_main"``). ``qemu-armv8a`` and ``qemu-intel64``
set ``FS_LARGEFILE`` (64-bit ``off_t``); ``rv-virt`` and ``rv-virt64``
keep the default 32-bit ``off_t``.

``boards/arm64/qemu/qemu-armv8a/configs/v9fs-knsh`` is a kernel build
(upstream ``knsh``) with no programs in the image: a second 9P device,
tag ``tlbin``, exports the NTFC build directory read-only (NTFC starts
QEMU in that directory for kernel builds, so the paths in its
``config.yaml`` are relative to it), and
``INIT_MOUNT`` mounts it at ``/system`` so ``/system/bin/init`` (NSH),
``fstl`` and ``elftl`` load from it. ``PATH`` is
``/system/bin:/mnt/v9fs/bin``; ``TLS_LOG2_MAXSTACK=15`` allows the
24 KiB ``elftl`` stack.

``boards/x86_64/qemu/qemu-intel64/configs/v9fs-knsh`` is the same for
``qemu-intel64`` (upstream ``knsh_romfs`` address layout, both 9P
devices on PCI). As upstream ``knsh_romfs_pci`` it sets
``DEV_SIMPLE_ADDRENV``, which gives the virtio drivers
``up_addrenv_pa_to_va()`` (x86_64 has no own one), and leaves
``TLS_ALIGNED`` off, so the stack size has no power-of-two limit.

``boards/risc-v/qemu-rv/rv-virt/configs/v9fs64-knsh`` is the same for
``rv-virt64`` (upstream ``knsh64``, ``DEV_SIMPLE_ADDRENV``). It runs in
S-mode under QEMU's default OpenSBI (no ``-bios none``), keeps
``RISCV_SEMIHOSTING_HOSTFS`` (without it the board registers a ROMFS
image for ``/system``) and doubles the upstream kernel stacks
(``DEFAULT_TASK_STACKSIZE=4096`` for the kernel threads,
``ARCH_KERNEL_STACKSIZE=6144`` for system calls): loading a program
from 9P needs more than the upstream sizes.

6LoWPAN loopback (sixlowpan, pktradio)
--------------------------------------

Defconfigs ``boards/sim/sim/sim/configs/sixlowpan`` and ``pktradio``
(from upstream ``sim:sixlowpan`` and ``sim:pktradio``): IPv6 only,
``NET_6LOWPAN`` with HC06, one loopback radio registered as ``wpan0``
and brought up by ``netinit`` (``NETINIT_NOMAC``). ``sixlowpan`` uses
``IEEE802154_LOOPBACK`` (``WIRELESS_IEEE802154``, 16-bit short address
``cd:ab``, 127-byte frames); ``pktradio`` uses ``PKTRADIO_LOOPBACK``
(``WIRELESS_PKTRADIO``, 1-byte address, frames of ``IOB_BUFSIZE`` =
128). Both add ``nettl`` with a 2048-byte buffer, ``ping6``,
``NETDEV_STATISTICS`` and ``NET_STATISTICS`` (frame and packet
counters in ``/proc/net``), ``IOB_NBUFFERS=96`` for 1280-byte
datagrams and ``SIM_WALLTIME_SIGNAL``. No host network is involved:
the frames loop back inside the node. Sessions ``sim-sixlowpan`` and
``sim-pktradio`` run ``ntfc/tests/sixlowpan``.

Host share and disks (sqlite)
-----------------------------

``testenv/sqlite.sh {start|stop|status}`` creates
``build/sqlite/<target>-<scenario>/`` for each
``ntfc/configs/<target>/sqlite*``: ``share/`` (virtio 9P, tag ``tlshare``)
and sparse raw images ``disk0.img`` (128 MiB) and ``disk1.img`` (8 MiB) for
two virtio-blk disks. The tests format both disks with ``mkfatfs`` and
tell them apart by size. QEMU also writes the console to ``console.log``
there (``-chardev stdio,...,logfile=``); a power-off is ``SIGKILL`` to
QEMU.

.. list-table::
   :header-rows: 1

   * - Target
     - Devices
   * - ``qemu-armv8a``
     - ``virtio-9p-device``, ``virtio-blk-device`` (virtio-mmio)
   * - ``qemu-intel64``
     - ``virtio-9p-pci``, ``virtio-blk-pci``

Defconfigs ``boards/<arch>/<chip>/<board>/configs/sqlite``: ``LIB_SQLITE``
(the amalgamation is generated from the SQLite release at build time,
with the host ``tclsh``), ``sqltl``, ``FS_V9FS``, ``FS_FAT`` with
``FAT_LFN``, ``DRIVERS_VIRTIO_BLK``, ``FS_LOCK_BUCKET_SIZE`` (``fcntl``
record locks), ``FS_RAMMAP`` (``mmap`` of the WAL index), ``LIBC_DLFCN``,
``PTHREAD_MUTEX_TYPES`` (recursive mutexes) and ``FS_LARGEFILE``.

``boards/arm64/qemu/qemu-armv8a/configs/sqlite-knsh`` is the same on the
``v9fs-knsh`` kernel build, so that ``conc -p`` workers are processes,
without the disks and FAT:
``ARCH_HEAP_NPAGES=2048`` (8 MiB heap per process),
``ARCH_PGPOOL_SIZE`` 128 MiB (QEMU ``-m 256M``) and
``TLS_LOG2_MAXSTACK=16`` for the 32 KiB ``sqltl`` stack.

Flash file systems (littlefs, smartfs, hostfs)
----------------------------------------------

``testenv/littlefs.sh {start|stop|status}`` creates
``build/littlefs/<target>-<scenario>/disk0.img`` (4 MiB, sparse) for each
``ntfc/configs/<target>/littlefs*`` that gives QEMU a virtio-blk disk;
QEMU writes the console to ``console.log`` there. A power-off is
``SIGKILL`` to QEMU.

Defconfigs ``boards/<arch>/<chip>/<board>/configs/littlefs``: ``fstl``,
``FS_LITTLEFS`` and, on QEMU, ``DRIVERS_VIRTIO_BLK`` with
``FS_LITTLEFS_BLOCK_SIZE_FACTOR=8`` (4 KiB blocks on 512-byte sectors);
on the simulator ``RAMMTD``: the board mounts littlefs on ``/dev/rammtd``
at ``/mnt/lfs``. ``boards/sim/sim/sim/configs/smartfs``: ``RAMMTD``,
``MTD_SMART``, ``FS_SMARTFS`` and ``FSUTILS_MKSMARTFS``: the board
registers ``/dev/smart0``. ``boards/sim/sim/sim/configs/hostfs``:
``FS_HOSTFS`` with ``SIM_HOSTFS``. Sessions ``sim-littlefs``,
``sim-smartfs``, ``qemu-armv8a-littlefs``, ``rv-virt-littlefs`` and
``qemu-intel64-littlefs`` run ``ntfc/tests/fs/test_fs_flash.py``; ``sim-hostfs`` runs
``ntfc/tests/fs/test_fs_hostfs.py``.

ext2/3/4 (lwext4)
-----------------

``testenv/ext4.sh {start|stop|status}`` creates
``build/ext4/<target>-ext4/disk0.img`` (64 MiB) for each
``ntfc/configs/<target>/ext4`` that gives QEMU a virtio-blk disk. Each
test remakes the file system in that image with the host ``mke2fs -d``,
the node mounts it at ``/mnt/ext4`` and the host checks it after umount
with ``e2fsck``, ``debugfs`` and ``dumpe2fs``
(``ntfc/tests/_ext4_common.py``). On the simulator the image is on
hostfs and attached to ``/dev/loop0``.

Defconfigs ``boards/<arch>/<chip>/<board>/configs/ext4``: ``fstl``,
``FS_LWEXT4``, ``FS_LARGEFILE``, ``FS_PERMISSION``, ``FS_LINKS``,
``NAME_MAX=255`` and ``DRIVERS_VIRTIO_BLK`` (QEMU) or ``DEV_LOOP`` with
``FS_HOSTFS`` (sim). Sessions ``sim-ext4``, ``qemu-armv8a-ext4``,
``qemu-intel64-ext4`` and ``rv-virt-ext4`` run ``ntfc/tests/ext4``.


FLASH on a host file (flashfs)
------------------------------

``FILEMTD`` with ``MTD_LOOP`` (``lomtd``) makes an MTD device on a file
that the host creates for each test: ``flash.img`` in a directory mounted
with hostfs (simulator) or in ``build/v9fs/<target>-flashfs``
(``testenv/v9fs.sh``) mounted with v9fs (QEMU). The host can fill the file
with an image, read it back, and it survives a ``SIGKILL`` to QEMU; the
console goes to ``build/v9fs/<target>-flashfs.log``. ``fstl nxinit``
gives the device to NXFFS, as board code does. ``MTD_NAND_RAM`` with the
``nand`` program is the virtual NAND device; ``qemu-armv8a`` has neither
it nor mnemofs.

Host disks and entropy files (virtio-blk-rng)
---------------------------------------------

``testenv/virtio-blk-rng.sh {start|stop|status}`` creates
``build/virtio-blk-rng/<target>-virtio-blk-rng/`` for each
``ntfc/configs/<target>/virtio-blk-rng``: four sparse raw images, each
starting with the label ``TLBLK:<name>``, and two files of random bytes.

.. list-table::
   :header-rows: 1

   * - File
     - QEMU device
   * - ``data.img`` (8 MiB)
     - virtio-blk
   * - ``ro.img`` (4 MiB)
     - virtio-blk, ``readonly=on``
   * - ``err.img`` (16 MiB)
     - virtio-blk on ``blkdebug``: ``EIO`` for reads of sector 100,
       writes of sector 200 and every flush
   * - ``blk4k.img`` (6 MiB)
     - virtio-blk, ``logical_block_size=4096``
   * - ``rng0.bin``
     - virtio-rng on ``rng-random,filename=``
   * - ``rng1.bin``
     - virtio-rng on ``rng-random,filename=``, ``max-bytes=64``,
       ``period=100``

virtio-mmio devices on ``qemu-armv8a`` and ``rv-virt``, PCI devices on
``qemu-intel64``. Defconfigs
``boards/<arch>/<chip>/<board>/configs/virtio-blk-rng``:
``DRIVERS_VIRTIO_BLK``, ``DRIVERS_VIRTIO_RNG``, ``fstl`` and
``FS_LARGEFILE``.

Host disks with partition tables (partition)
--------------------------------------------

``testenv/partition.sh {start|stop|status}`` creates
``build/partition/<target>-partition/`` with two 8 MiB virtio-blk disks
for each QEMU target: ``disk.img`` (512-byte blocks) and ``blk4k.img``
(``logical_block_size=4096``). The simulator has two loop devices
(``losetup``, ``-b 4096`` for the second) on files of a host directory
mounted with hostfs. A test writes a whole image to the host file, then
the node parses it.

``ntfc/tests/_part_images.py`` builds the GPT and MBR images and checks
a GPT against the UEFI Specification; ``partx`` and ``mpartition`` on
the host are the independent reader and writer. Defconfigs
``boards/<arch>/<chip>/<board>/configs/partition``: ``GPT_PARTITION``,
``MBR_PARTITION``, ``FSUTILS_MKGPT``, ``FSUTILS_MKMBR``, ``FS_FAT``,
``DEV_URANDOM`` (GUIDs), ``fstl`` and ``parttl``. Sessions ``sim-partition``,
``qemu-armv8a-partition``, ``rv-virt-partition`` and
``qemu-intel64-partition`` run ``ntfc/tests/partition``.

Routed networks (router)
------------------------

``testenv/router.sh {start|stop|status}`` creates two host networks in
network namespaces, so the host kernel cannot route between them: host A
(``tl-ra``, ``10.51.0.1/24``, ``fc00::1/112``) and host B (``tl-rb``,
``10.52.0.1/24``, ``fc00::1:1/112``). Each namespace reaches a bridge
(``tl-rbr0``, ``tl-rbr1``) over a veth pair; the node's two NICs attach
to the bridges through ``tl-rtap0`` and ``tl-rtap1``. A's default route
and B's routes to ``10.51.0.0/24`` and ``fc00::/112`` point at the node.

.. list-table::
   :header-rows: 1

   * - Side
     - Node IP
     - Node IPv6
     - Node MAC
     - TAP
   * - A
     - ``10.51.0.10``
     - ``fc00::10``
     - ``52:54:00:33:00:10``
     - ``tl-rtap0``
   * - B
     - ``10.52.0.10``
     - ``fc00::1:10``
     - ``52:54:00:33:00:20``
     - ``tl-rtap1``

The tests find each node interface by its MAC and address it from NSH.
Defconfigs ``boards/<arch>/<chip>/<board>/configs/router`` and
``router-hp2`` enable ``NET_IPFORWARD``, ``NET_NAT``, ``NET_IPFILTER``,
``iptables``, ``ip6tables`` and SMP with 4 CPUs; ``router-hp2`` also
runs two high-priority work queue threads (``SCHED_HPNTHREADS=2``), so
the work of both NICs can run at the same time.

.. list-table::
   :header-rows: 1

   * - Target
     - ``router`` NICs (A, B)
     - ``router-hp2`` NICs (A, B)
   * - ``qemu-armv8a``
     - ``e1000`` (PCI, GICv2 with ``ARM64_GICV2M`` MSI), ``virtio-net-device``
     - ``virtio-net-device``, ``virtio-net-device``
   * - ``rv-virt``, ``rv-virt64``
     - ``virtio-net-device``, ``virtio-net-device``
     - ``virtio-net-device``, ``virtio-net-device``
   * - ``qemu-intel64``
     - ``e1000``, ``e1000e``
     - ``virtio-net-pci``, ``virtio-net-pci``

The ``qemu-intel64`` ``router`` defconfig also builds ``NET_IGB``:
``-device igb`` in its ``config.yaml`` selects that NIC.

``<target>-mrouter`` (``qemu-armv8a``, ``rv-virt``, ``qemu-intel64``;
``resources: [tl-rbr0]``) runs ``ntfc/tests/mrouter``. Its defconfig
``mrouter`` is ``router`` plus ``NET_IPFORWARD_BROADCAST``,
``NET_IPFORWARD_MULTICAST``, ``NET_IGMP_SOCKET``,
``NETDEV_MULTIPLE_IPv4`` (3 addresses), ``PIPES`` and ``routetl``.
``routetl mrd`` is a multicast routing application: it runs the
operations written to ``/dev/routetl`` (``MRT_*`` options) and prints a
verdict for each.

TLS (tls)
---------

One node on ``tl-br0`` with node0's addresses (``tl-tap0``). Defconfigs
``boards/<arch>/<chip>/<board>/configs/tls``: ``CRYPTO_MBEDTLS`` (TLS
1.2 and 1.3, ``MBEDTLS_HAVE_TIME_DATE``), ``MBEDTLS_THREADING_PTHREAD``,
``tlstl``, ``DEV_URANDOM``, NTP and TFTP clients, no RTC (the clock
starts at ``CONFIG_START_YEAR`` until NTP sets it).

.. list-table::
   :header-rows: 1

   * - Target
     - Entropy (``/dev/urandom``)
   * - ``sim``
     - ``DEV_URANDOM_XORSHIFT128``
   * - ``qemu-armv8a``, ``rv-virt``, ``rv-virt64``
     - ``virtio-rng-device`` (``DRIVERS_VIRTIO_RNG``)
   * - ``qemu-intel64``
     - RDRAND (``DEV_URANDOM_ARCH``)

``test_tls_handshake_lossy`` adds a netem qdisc to ``tl-br0`` (host to
node) and redirects the bridge's ingress (node to host) to ``ifb``
device ``tl-ifb0`` with the same netem qdisc.

Web servers (web, web-mmap, web-classic)
----------------------------------------

One node on ``tl-br0`` with node0's IPv4 address (``tl-tap0``), the
client is the host. The document root is ``/web/www``: ``f`` is a tmpfs
filled over TFTP, ``cgi-bin`` a binfs; ``/web/priv`` is outside of it.

.. list-table::
   :header-rows: 1

   * - Defconfig
     - Port 80 (``webtl``)
     - Port 8080 (``thttpd``)
   * - ``web``
     - ``HTTPD_SENDFILE``, keep-alive, 3 s receive timeout
     - 1024-byte I/O buffer, no ``SCHED_CHILD_STATUS``
   * - ``web-mmap``
     - ``HTTPD_MMAP``, scripts, chunked transfer coding
     - default I/O buffer (256 bytes), ``SCHED_CHILD_STATUS``
   * - ``web-classic``
     - ``HTTPD_CLASSIC``, files of ``apps/examples/webserver``, scripts
     - --

``NXINIT`` needs ``SCHED_CHILD_STATUS``, so ``web`` starts ``nsh_main``.

RPMSG pair (rpmsg)
------------------

Two ``qemu-armv8a`` nodes map one file, ``/dev/shm/tl-rpmsg-armv8a``,
as ivshmem (``ivshmem-plain``, ``memory-backend-file,share=yes``, 4
MiB) and talk over rptun (``RPTUN_IVSHMEM``, polled, no interrupts).
Defconfigs ``boards/arm64/qemu/qemu-armv8a/configs/rpmsg-node0`` (CPU
``server``, rptun master, ``RPTUN_IVSHMEM_NAME="0:proxy:m"``) and
``rpmsg-node1`` (CPU ``proxy``, ``"0:server:s"``, ``RAM_START``
``0x40200000``), derived from upstream ``rpserver``/``rpproxy``.

.. list-table::
   :header-rows: 1

   * - Node
     - Services
   * - node0
     - ``NET_RPMSG``, ``FS_RPMSGFS_SERVER``, ``SYSLOG_RPMSG_SERVER``,
       ``DRIVERS_VIRTIO_RPMSG``
   * - node1
     - ``NET_RPMSG``, ``FS_RPMSGFS``, ``SYSLOG_RPMSG`` (4 KiB buffer,
       server ``server``), ``SYSLOG_CHARDEV``, ``DRIVERS_VHOST_RPMSG``

The rptun handshake in the shared memory does not survive a reboot of
the pair, and NTFC boots every node twice per session (once to probe
it). Node 0 therefore runs ``sh -c 'rm -f <file>; exec
qemu-system-aarch64 -kernel $IMAGE_ELF ...'``: each boot starts from a
new, zeroed file, and node 1, started after node 0, maps that one.

vhost pair (vhost-i2c, vhost-spi)
---------------------------------

Two ``qemu-armv8a`` nodes on ivshmem and rptun, booted as the RPMSG
pair. Node 1 (defconfig ``vhost-<bus>-node1``, ``"0:server:s"``) is the
virtio device: ``DRIVERS_VHOST_I2C``/``SPI`` forwards to its
``/dev/i2c0``/``spi0``, itself a ``vhost-user`` device emulated by
``_vhost_user.py`` as in the `vhost-user devices (i2c, gpio, spi,
rpmb)`_ sessions. Node 0 (``vhost-<bus>-node0``, ``"0:proxy:m"``) has no
bus of its own and runs ``DRIVERS_VIRTIO_I2C``/``SPI`` and the tool.

RPMsg driver proxies (rpproxy)
------------------------------

The same pair as ``rpmsg``, on ``qemu-armv8a`` and ``qemu-intel64``
(PCI ``ivshmem-plain``), with ``/dev/shm/tl-rpproxy-<arch>``.
Defconfigs ``rpproxy-node0`` and ``rpproxy-node1``. Node 0 runs QEMU
under two ``_vhost_user.py`` wrappers (I2C and SPI, see `vhost-user
devices (i2c, gpio, spi, rpmb)`_).

.. list-table::
   :header-rows: 1

   * - Node
     - Options
   * - node0
     - ``I2C_RPMSG_SERVER``, ``SPI_RPMSG_SERVER``,
       ``CRYPTO_RPMSG_SERVER``, ``CRYPTO_SW_AES`` and
       ``CRYPTO_CRYPTODEV_SOFTWARE_CRYPTO``,
       ``RPMSG_CHAR``,
       ``DRIVERS_VIRTIO_I2C``, ``DRIVERS_VIRTIO_SPI``
   * - node1
     - ``I2C_RPMSG``, ``SPI_RPMSG``, ``CRYPTO_RPMSG``,
       ``RPMSG_CHAR``

No upstream board registers the I2C, SPI or crypto proxies, so
``rpdrvtl`` calls their initialize functions.

virtio crypto (virtio-crypto)
-----------------------------

QEMU runs ``-object cryptodev-backend-builtin`` and
``virtio-crypto-device`` (``virtio-crypto-pci`` on ``qemu-intel64``) with
a QMP socket; defconfigs ``configs/virtio-crypto``
(``DRIVERS_VIRTIO_CRYPTO``, ``CRYPTO_CRYPTODEV``, ``CRYPTO_SW_AES``).

vhost-user RTC (virtio-rtc)
---------------------------

The ``virtio-rtc`` sessions run ``_vhost_user.py --device rtc --state P``
as in the `vhost-user devices (i2c, gpio, spi, rpmb)`_ sessions, with one
``vhost-user-device`` or ``vhost-user-device-pci`` (``virtio-id=17``,
``num_vqs=2``). The device takes its offered features, its clocks (type,
capabilities, reading at start) and the status of its answers from a
plan, which the ``plan`` control request writes to ``P`` and the next
start of the wrapper reads once: a test saves a plan and reboots the
node. Defconfigs ``configs/virtio-rtc`` (``DRIVERS_VIRTIO_RTC``,
``RTC_EXTERNAL``, ``RTC_ALARM``). ``CONFIG_RTC`` needs an RTC of the
chip: the PL031 on ``qemu-armv8a``, the CMOS RTC on ``qemu-intel64``;
``rv-virt`` has none, so it has no ``virtio-rtc`` session.

vhost-user devices (i2c, gpio, spi, rpmb)
-----------------------------------------

The ``virtio-i2c``, ``virtio-gpio``, ``virtio-spi`` and ``virtio-rpmb``
sessions run
``python3 ntfc/tests/_vhost_user.py --device i2c|gpio|spi|rpmb --socket S
--ctl C -- qemu-system-... -kernel $IMAGE_ELF`` as ``exec_path``: the
script listens on ``S``, starts QEMU with the same stdio and serves the
emulated VIRTIO device on QEMU's vhost-user connection
(``-chardev socket,path=S``); it exits with QEMU. Guest RAM is a shared
``memory-backend-memfd``. Tests use ``VhostCtl`` on the JSON-lines
control socket ``C`` to read the request log and device state and to
drive GPIO inputs.

.. list-table::
   :header-rows: 1

   * - Device
     - QEMU device (mmio, pci)
     - Emulation
   * - I2C (ID 34)
     - ``vhost-user-i2c-device``, ``vhost-user-i2c-pci``
     - AT24C02-like EEPROMs at 0x50 and 10-bit 0x2a5
   * - GPIO (ID 41)
     - ``vhost-user-device``, ``vhost-user-device-pci``
       (``virtio-id=41``, ``num_vqs=2``, ``config_size=8``)
     - 8 named lines, ``VIRTIO_GPIO_F_IRQ``, inputs driven by the test
   * - SPI (ID 45)
     - ``vhost-user-spi-device``, ``vhost-user-spi-pci``
     - 2 chip selects, MISO wired to MOSI
   * - RPMB (ID 28)
     - ``vhost-user-device``, ``vhost-user-device-pci``
       (``virtio-id=28``, ``config_size=3``)
     - 128 KiB, HMAC-SHA256 MACs; the test can reset it to factory state

The SPI device model is not in Ubuntu 24.04's QEMU 8.2: the
``virtio-spi`` sessions run ``/opt/qemu-11/bin/qemu-system-*``, a QEMU
11.1 the Docker image builds for these and the ``ctucan_pci`` sessions.

The ``virtio-gpio`` defconfigs enable ``IOEXPANDER_DUMMY``, the only
driver without hardware that selects ``IOEXPANDER_INT_ENABLE``, which
the virtio GPIO driver needs for line interrupts.

USB host (usb-xhci)
-------------------

QEMU ``qemu-xhci`` (``p2=8,p3=8``) with the NuttX xHCI PCI driver
(``USBHOST_XHCI_PCI``, needs MSI-X: ``ARM64_GICV2M`` on
``qemu-armv8a``). Root ports 1-4 hold ``usb-kbd``, ``usb-mouse``,
``usb-serial`` (FTDI, chardev ``/tmp/tl-usbser0.sock``) and a 4-port
``usb-hub``; ports 5-8 and the hub ports are free. Tests plug and
unplug devices over QMP (``/tmp/tl-usb-qmp.sock``, helper
``ntfc/tests/_qmp.py``) and inject input with ``input-send-event``.
Disks are ``usb-storage`` on raw images under ``build/usb``, written
and checked by the host. Defconfigs
``boards/<arch>/<chip>/<board>/configs/usb-xhci``: ``USBHOST_HUB``,
``USBHOST_MSC``, ``USBHOST_HIDKBD``, ``USBHOST_HIDMOUSE``,
``USBHOST_FT232R``, ``FS_FAT``, ``SCHED_LPNTHREADS=2``, ``fstl``,
``sertl``, ``usbtl``.

Hardware sessions
-----------------

Per board ``ntfc/manifest-hw-<board>.yaml`` and
``ntfc/configs/hw/<board>/<defconfig>/config.yaml.in`` (``device:
serial``, ``@PORT@``/``@PROBE@`` placeholders), run on the host with
``tools/hw/run.sh``; boards and sessions in :doc:`hardware`. Manifest
sessions use ``testpath: ntfc/tests`` with the NTFC module
``Testlab_Hw``, which ``run.sh`` passes as ``--modules``. Sessions of
the ``nuc`` board boot over PXE (``tools/hw/pxe``) and use the
``testpath`` of an existing module, without ``modules``.

Docker image and runner
------------------------

``tools/docker/Dockerfile`` builds an ``ubuntu:24.04``-based image with
the build toolchain (``build-essential``, ``cmake``, ``ninja-build``,
``gcc-14``/``g++-14``), QEMU packages (``qemu-system-arm``,
``qemu-system-misc``, ``qemu-system-x86``), ``can-utils``, ``socat``,
``iperf`` (iperf2), ``mosquitto`` and ``mosquitto-clients`` (MQTT broker
and host clients), ``libcoap3-bin`` (libcoap ``coap-client-notls`` and
``coap-server-notls``), ``linuxptp`` (``ptp4l``, ``pmc``), ``tcl``
(``tclsh`` for the SQLite build), ``kconfiglib``, ``pymodbus``,
``pyserial``, ``python-can`` and ``canopen`` (pip), and a Linux-kernel
``scripts/config`` fetched as ``kconfig-tweak``; the ARM64 and RISC-V
bare-metal cross-toolchains and the ARM (``arm-none-eabi``, used by the
hardware build check) toolchain are downloaded and unpacked under
``/opt``. RISC-V has two: the xPack ``riscv-none-elf`` (as in upstream
CI, the default) and riscv-collab's ``riscv32-unknown-elf`` (built with
``--enable-tls``). ``rv-virt-python`` uses the latter, as CPython keeps
its thread state in ``__thread``: the defconfig sets
``RISCV_TOOLCHAIN_GNU_RV32`` and ``SCHED_THREAD_LOCAL``, and
``config.yaml`` hides the xPack directory from CMake
(``dcmake: CMAKE_IGNORE_PATH``). ``rv-virt64`` has no ``python``
session: the image has no 64-bit RISC-V toolchain with native TLS. The entrypoint is ``/usr/local/bin/testlab-entrypoint``
(``entrypoint.sh``), working directory ``/work``.

``tools/docker/run.sh``::

   tools/docker/run.sh [--image IMG] <manifest-name>

It resolves the repo root with ``git rev-parse --show-toplevel``,
creates ``result/`` there, and runs the image (default
``nuttx-testlab``, or ``--image``, or ``TESTLAB_IMAGE`` if set) with
``--rm --init --privileged``, mounting the repo read-only at ``/src``
and ``result/`` at ``/out``, passing through ``NUTTX_REPO``,
``NUTTX_REF``, ``APPS_REPO``, ``APPS_REF``, ``NTFC_REPO``,
``NTFC_REF``, ``TESTLAB_SESSION`` and ``TESTLAB_TESTPATH``, and setting
``TESTLAB_OWNER`` to the invoking host user's ``uid:gid`` so the
container can hand ownership of ``/out`` back at the end.

``entrypoint.sh`` (``testlab-entrypoint <manifest-name>``, e.g.
``ci-sim``, resolving to ``ntfc/manifest-ci-sim.yaml``):

1. ``rsync``s ``/src`` into ``/work`` (excluding ``external``,
   ``build``, ``result`` and ``.venv``).
2. Runs ``repo_init.sh`` (NuttX, nuttx-apps and NTFC sources into
   ``external/``), creates a venv and ``pip install``s
   ``ntfc/requirements.txt`` and ``external/nuttx-ntfc``. Runs
   ``start`` on every ``testenv/*.sh``.
3. If ``TESTLAB_SESSION`` is unset, runs
   ``python -m ntfc test --manifest <manifest>`` (the whole manifest);
   otherwise looks up that session's ``confpath``/``testpath`` in the
   manifest and runs
   ``python -m ntfc test --confpath <confpath> --testpath <testpath>``,
   where ``testpath`` is overridden by ``TESTLAB_TESTPATH`` if that is
   also set (``TESTLAB_TESTPATH`` without ``TESTLAB_SESSION`` is a
   usage error, exit ``2``).
4. On exit (success or failure), runs ``stop`` on every
   ``testenv/*.sh``, copies ``result/`` and
   ``external/sources.txt`` into ``/out``, then ``chown``s ``/out`` to
   ``TESTLAB_OWNER`` if that is set.

The container's own exit status is the NTFC run's exit status.

CI workflows
------------

- ``pr.yml`` (``pull_request``, and ``push`` to ``master``): job
  ``lint`` runs ``checkpatch.sh``/nxstyle on tracked ``apps/*.c``,
  ``apps/*.h`` and ``apps/*CMakeLists.txt`` files, ``shellcheck`` on
  tracked ``*.sh`` files, ``tox -c ntfc/tox.ini``, a Sphinx ``-W``
  docs build, and ``tools/ci/check-docs.py``; job ``changes`` detects
  whether ``tools/docker/**`` changed and whether the hardware build
  inputs (``boards/``, ``apps/``, ``tools/docker/``,
  ``tools/ci/build-hw.sh``, ``hw-build.yml``) changed (``pull_request``:
  diff against the PR base SHA; ``push``: diff against
  ``github.event.before``, treating an all-zero ``before`` -- a branch's
  first push -- as a change); job ``tests`` calls the reusable
  ``tests.yml`` with ``build_image`` set to the docker result; job
  ``hw-build`` calls ``hw-build.yml`` only when the hardware inputs
  changed.
- ``tests.yml`` (reusable, ``workflow_call``/``workflow_dispatch``):
  inputs ``targets`` (``all`` or one of ``sim``, ``qemu-armv8a``,
  ``rv-virt``, ``rv-virt64``, ``qemu-intel64``), ``session``,
  ``testpath``, ``image``,
  ``build_image``, ``nuttx_repo``/``nuttx_ref``/``apps_repo``/
  ``apps_ref``. For each target in the matrix it loads the host
  ``can``, ``can_raw``, ``vcan`` and ``vhost_vsock`` modules with
  ``tools/ci/load-modules.sh`` (installing
  ``linux-modules-extra-$(uname -r)`` only if one is missing), pulls
  ``ghcr.io/<repo>/testlab:latest`` (or ``image``), building
  ``tools/docker`` locally instead if ``build_image`` is set or the
  pull fails; runs
  ``tools/docker/run.sh --image <image> "ci-<target>"`` with
  ``TESTLAB_SESSION``/``TESTLAB_TESTPATH`` set from the ``session``/
  ``testpath`` inputs; writes a job summary with
  ``tools/ci/summary.sh result "<target>"``; and uploads ``result/`` as
  artifact ``result-<target>``.
- ``nightly.yml``: ``schedule`` (``0 1 * * *``, i.e. 01:00 UTC
  daily) and manual ``workflow_dispatch``; calls ``tests.yml`` with no
  inputs (so all targets, upstream ``master``) and ``hw-build.yml``.
- ``hw-build.yml`` (reusable, also called by ``pr.yml``): in the image
  (pulled, or built when ``build_image`` is set or the pulled image has
  no ``arm-none-eabi-gcc``), ``tools/ci/build-hw.sh`` builds every
  ``boards/*/*/*/configs/hw-*`` defconfig and fails one whose options
  are not all in the resulting ``.config`` (kconfig only warns about
  unknown symbols and unmet dependencies); nothing runs on hardware.
- ``docker-image.yml``: on ``push`` to ``master`` when
  ``tools/docker/**`` changes, or manual ``workflow_dispatch``; builds
  ``tools/docker`` and pushes it to
  ``ghcr.io/<repo>/testlab:latest`` and
  ``ghcr.io/<repo>/testlab:sha-<sha>``.

Results and artifacts
----------------------

``entrypoint.sh`` copies the NTFC ``result/`` directory (NTFC's own
output layout, a ``<timestamp>/<session>/report/...`` tree per run)
and ``external/sources.txt`` into ``/out``, which ``run.sh`` mounts
from the host's ``result/`` directory -- so on the host the full path
is ``result/result/<timestamp>/<session>/report/...``.
``tools/ci/summary.sh <result-dir> <title>`` prints a Markdown
heading, a table built from
``sources.txt`` (columns ``source``, ``repo``, ``ref``, ``sha``), and
the contents of every ``report/result_summary.txt`` found directly
under ``<result-dir>/result/*/`` or ``<result-dir>/result/*/*/``,
used by ``tests.yml`` to populate ``GITHUB_STEP_SUMMARY``. The CI
workflow additionally uploads the whole ``result/`` tree as the
``result-<target>`` GitHub Actions artifact (30-day retention).
