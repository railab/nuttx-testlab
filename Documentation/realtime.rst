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
  defconfig polls when idle (``ARCH_X86_64_IDLE_NOP``); with a halted CPU
  the wake-up of the CPU is part of the latency.

Every run is saved as ``rtbench/<run id>.json`` in the result directory
of the session, with the name of the session (``product``) and the
``scenario``.
