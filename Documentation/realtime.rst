.. SPDX-License-Identifier: Apache-2.0

Real-time latency
=================

How ``rtbench`` (``apps/rtbench``) measures and what its results mean.
Tests: ``realtime`` module in :doc:`test-cases`. The system under test:
`PXE sessions` in :doc:`hardware`.

Measurement
-----------

A ``SCHED_FIFO`` thread, pinned to one CPU, sleeps to absolute times on a
fixed grid (``clock_nanosleep()``, ``TIMER_ABSTIME``, 1 kHz) and reads
``CLOCK_MONOTONIC`` when it wakes. For cycle *i* with planned time *R*,
wake-up time *W* and period *T*:

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Field
     - Meaning
   * - ``lat_min_ns``, ``lat_max_ns``, ``lat_sum_ns``
     - Latency *W(i) - R(i)*; the sum divided by ``count`` is the average.
   * - ``misses``
     - Cycles with a latency above the deadline (``-d``).
   * - ``skips``
     - Planned times that had passed before the thread woke. The next cycle
       is the next planned time in the future.
   * - ``slack_min_ns``
     - Smallest time left to the deadline.
   * - ``period_err_max_ns``
     - Largest *abs(W(i) - W(i-1) - T)*, not across a skip.
   * - ``adj_change_max_ns``
     - Largest latency change between two cycles, not across a skip.
   * - ``burst_max``
     - Most misses and skips in a row.
   * - ``violations``
     - The first 64 misses, skips and new maxima: cycle ``c``, time ``t``,
       kind ``k``, value ``v``. ``violations_dropped`` counts the rest.

Memory is locked and the stack is touched before the first cycle; nothing
is allocated or printed while cycles are measured. The thread gets its
priority before it moves to its CPU: in the other order it does not run on
a CPU with a load of higher priority until the load ends, and the result
is one without load.

Scenarios
---------

- *idle*: no load.
- *same-core*: a load thread of lower priority on the CPU of the measured
  thread, which has to preempt it.
- *other-core*: the load on another CPU; it competes for the shared cache
  and the memory.

The load writes a 16 MiB buffer in a loop. It starts before the
measurement and ends after it; the test checks both.

Results
-------

- A run passes without misses and skips. The largest latency of a run is
  the largest one seen, not an upper bound: compare several runs, and look
  at the maximum before the average.
- Only times that the target takes with its own clock are real-time
  results. The UDP latency includes the network stack and the scheduling
  of the host, which is not real-time. It is saved, but does not decide
  the verdict; ``wake_max_ns`` of the UDP run is a target time.
- QEMU results say nothing about hardware.
- Compare systems with the same idle mode. The ``hw-nuc-rtbench``
  defconfig polls when idle (``ARCH_X86_64_IDLE_NOP``) and Linux runs with
  ``idle=poll``; with a halted CPU the wake-up of the CPU is part of the
  latency.

``test_rtbench_clock`` compares the clock of the target with the clock of
the host first: all latencies are wrong if it is too fast or too slow.

Every run is saved as ``rtbench/<run id>.json`` in the result directory
of the session, with the name of the session (``product``), the
``scenario``, the start of the SHA-256 of the image (``image``) and the
answer to ``uname`` (``system``).

Comparison with Linux
---------------------

``tools/linux/build.sh plain|rt`` builds a Linux image for the same PC
with Buildroot, in ``build/linux/<variant>/``. ``plain`` has
``PREEMPT_NONE``, ``rt`` the PREEMPT_RT patch. Kernel, patch and Buildroot
have fixed versions and checked hashes. The first build needs about 150 MB
of downloads and builds a toolchain. Host tools: ``bc``, ``cpio``,
``curl``, ``make``, ``rsync``, ``unzip``, ``xz``, ``gcc`` with a static C
library.

The image is one file: the kernel contains the root file system and the
command line. Both variants have the same settings:

- Command line (``CONFIG_CMDLINE`` in ``linux.config``): 12 CPUs, polling
  when idle, CPU 2 isolated without tick and RCU callbacks, interrupts on
  CPU 0, watchdogs off. The RCU threads have a higher priority than the
  load, which would starve them on its CPU.
- ``sysctl.conf``: no limit for real-time threads, no timer migration.
- Kernel: 1000 Hz, ``performance`` governor. SELinux, auditing, scheduler
  statistics and the debug options of ``x86_64_defconfig`` in the kernel
  entry code are off. ``build.sh`` fails if the kernel config is not as in
  ``linux*.config``.

``test_linux_rt_setup`` checks the main settings on the running system.
``test_linux_cyclictest`` compares the average of ``rtbench`` with the one
of ``cyclictest``, idle and with the load on the same CPU. ``cyclictest``
shows a larger maximum: it has no warm-up, and its first 50 cycles alone
reach 22 us on ``plain`` with the load. All other tests are the same as on
NuttX. The priorities differ, but not their
order: measured thread above the load, on Linux also above the interrupt
threads (50).

The systems still differ in ways that cost Linux time, and the result is
one of the whole systems, not of their schedulers:

- Linux runs ``rtbench`` as a process with its own address space and enters
  the kernel with a system call. In the flat NuttX build ``rtbench`` is part
  of the kernel image: no system calls, no memory protection.
- Linux has the CPU vulnerability mitigations that its default config
  selects for the CPU. NuttX has none.
- ``nohz_full`` removes the tick from CPU 2, but makes every kernel entry on
  it slower.
- NuttX does not control the CPU frequency, it keeps the setting of the
  firmware. Linux uses the ``performance`` governor.

One session is one boot of one system. To compare, repeat the sessions in
changing order and print all results:

.. code-block:: sh

   sessions="nuc-hw-rtbench nuc-hw-rtbench-linux-plain nuc-hw-rtbench-linux-rt"
   for i in 1 2 3 4 5; do
     for s in $(shuf -e $sessions); do
       HW_PORT=/dev/<tty> tools/hw/run.sh nuc "$s" || true
     done
   done
   python tools/hw/rtbench_report.py

Runs of different images are in different rows. ``avg`` is over all
cycles, ``max`` the median of the maxima of the runs and ``worst`` the
largest of them, in us. ``misses`` counts missed and skipped cycles,
``failed`` runs without ``PASS``.
