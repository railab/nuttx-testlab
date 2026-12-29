.. SPDX-License-Identifier: Apache-2.0

Hardware sessions
=================

Real boards, one connected at a time, one defconfig per session. No
wiring. Tests: ``hw`` module in :doc:`test-cases`; an x86-64 PC booted
over the network: `PXE sessions`_.

Running
-------

Host tools: ``arm-none-eabi-gcc``, ``cmake``, ``ninja``,
``STM32_Programmer_CLI`` from STM32CubeProgrammer on ``PATH``.

.. code-block:: sh

   ./repo_init.sh                  # sources.env, NUTTX_REPO/NUTTX_REF/... overrides
   python3 -m venv .venv
   .venv/bin/pip install -r ntfc/requirements.txt -e ./external/nuttx-ntfc
   tools/hw/probes.sh              # attached ST-LINK/J-Link: serial, tty
   tools/hw/run.sh <board> <board>-hw-rig1 [testpath]

``tools/hw/run.sh <board> <session> [testpath]``:

- Runs ``repo_init.sh`` if ``external/`` is missing and refuses an
  ``external/`` fetched from other sources than the requested ones
  (``external/sources.txt``).
- Looks the session up in ``ntfc/manifest-hw-<board>.yaml`` and renders
  its ``config.yaml.in`` to ``result/hw/<board>/<session>/config.yaml``:
  ``@PORT@`` is ``HW_PORT`` or the only ``/dev/ttyACM*`` (error if none
  or several), ``@PROBE@`` is ``HW_PROBE`` or the USB serial number of
  the console's probe (J-Link: leading zeros dropped). Templates without
  ``@PROBE@`` need no probe (`PXE sessions`_).
- Runs ``python -m ntfc test --confpath ... --testpath ... --modules ...
  --flash`` on the host: build, flash, reset, tests. NTFC results go to
  ``result/<timestamp>/``.

Ports and probe serials are never committed.

Sessions
--------

Defconfig ``hw-rig1``: upstream ``nsh`` + ``hwtl``, ``SIG_DEFAULT``,
``NSH_MAXARGUMENTS=32``, ``LINE_MAX=256`` and the board devices below,
registered by the STM32 board common code
(``BOARD_STM32_COMMON_TIMn_TIMER``/``_ONESHOT``,
``BOARD_STM32_COMMON_LPTIMn_TIMER``/``_ONESHOT``) or, for the RTC, by
the board bringup, and ``/dev/random`` from ``STM32_RNG`` where listed.
Session names are
``<board>-hw-rig1``. All boards are flashed with ``STM32_Programmer_CLI
-c port=SWD sn=<probe> mode=UR -d nuttx.bin 0x08000000 -v -rst``.

nucleo-g071rb
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: LPTIM1 ``/dev/lptimer1``.
Oneshots: LPTIM2 ``/dev/lponeshot2``.

nucleo-c092rc
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM3 ``/dev/timer3``. Oneshots: TIM14 ``/dev/oneshot14``, TIM16
``/dev/oneshot16``.

nucleo-c562re
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``, LPTIM1 ``/dev/lptimer1``. Oneshots: TIM6
``/dev/oneshot6``.

nucleo-f091rc
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``. Oneshots: TIM6 ``/dev/oneshot6``, TIM14
``/dev/oneshot14``.

nucleo-f446re
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``. Oneshots: TIM6 ``/dev/oneshot6``, TIM5
``/dev/oneshot5``. ``/dev/oneshot5`` is 32-bit: no half-maximum delay
entry.

nucleo-f722ze
-------------

Console USART3 (PD8/PD9, ST-LINK VCP). Timers: LPTIM1 ``/dev/lptimer1``.

nucleo-f767zi
-------------

Console USART3 (PD8/PD9, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM5 ``/dev/timer5``, TIM6 ``/dev/timer6``, LPTIM1 ``/dev/lptimer1``.
Oneshots: TIM7 ``/dev/oneshot7``.

nucleo-l552ze
-------------

NUCLEO-L552ZE-Q. Console LPUART1 (PG7/PG8, ST-LINK VCP). Timers: TIM2
``/dev/timer2``, LPTIM1 ``/dev/lptimer1``, LPTIM3 ``/dev/lptimer3``.
Oneshots: TIM6 ``/dev/oneshot6``, LPTIM2 ``/dev/lponeshot2``.

nucleo-u083rc
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
LPTIM2 ``/dev/lptimer2``. Oneshots: TIM6 ``/dev/oneshot6``, LPTIM3
``/dev/lponeshot3``.

nucleo-u3c5zi-q
---------------

Console USART1 (PA9/PA10, ST-LINK VCP). Timers: LPTIM1
``/dev/lptimer1``, LPTIM3 ``/dev/lptimer3``. Oneshots: LPTIM2
``/dev/lponeshot2``, LPTIM4 ``/dev/lponeshot4``.

nucleo-l073rz
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: LPTIM1 ``/dev/lptimer1``.

nucleo-l476rg
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
LPTIM1 ``/dev/lptimer1``. Oneshots: TIM6 ``/dev/oneshot6``, LPTIM2
``/dev/lponeshot2``.

nucleo-f303ze
-------------

Console USART3 (PD8/PD9, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``. Oneshots: TIM6 ``/dev/oneshot6``.

nucleo-c071rb
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM3 ``/dev/timer3``. Oneshots: TIM14 ``/dev/oneshot14``, TIM16
``/dev/oneshot16``.

nucleo-h533re
-------------

Console USART2 (PA2/PA3, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``, LPTIM1 ``/dev/lptimer1``. Oneshots: TIM6
``/dev/oneshot6``, LPTIM2 ``/dev/lponeshot2``. RNG ``/dev/random``.

nucleo-h743zi
-------------

Console USART3 (PD8/PD9, ST-LINK VCP). Timers: TIM2 ``/dev/timer2``,
TIM7 ``/dev/timer7``, LPTIM1 ``/dev/lptimer1``, LPTIM3
``/dev/lptimer3``, LPTIM5 ``/dev/lptimer5``. Oneshots: TIM6
``/dev/oneshot6``, LPTIM2 ``/dev/lponeshot2``, LPTIM4
``/dev/lponeshot4``. RNG ``/dev/random``.

stm32h573i-dk
-------------

Console USART1 (PA9/PA10, ST-LINK VCP). RTC ``/dev/rtc0`` clocked from
the LSE (``STM32_RTC``, ``RTC_ALARM`` with alarms A and B,
``RTC_PERIODIC``).

Ethernet sessions
-----------------

Defconfig ``hw-net1``: upstream ``netnsh`` + ``netutils/iperf``,
``NET_ETH_PKTSIZE=1514``, ``NET_STATISTICS``, NSH ``ifup``/``ifdown``.
The board Ethernet port is on the host LAN; the board gets its address
by DHCP and the host address is the one on the route to the board.
Session names are ``<board>-hw-net1``:

- ``nucleo-f439zi-hw-net1``: board ``nucleo-f429zi`` (STM32F429ZI
  configuration, the F439ZI is the same chip with the crypto processor),
  console USART3 (ST-LINK VCP), LAN8742A PHY.
- ``stm32h573i-dk-hw-net1``: console USART1 (ST-LINK VCP), LAN8742A PHY.

PXE sessions
------------

An x86-64 PC (Intel NUC, board name ``nuc``) that boots over the
network and has its console on a 16550 PCI serial card (AX99100,
``125b:9100``), 115200 8N1. One host NIC is cabled to the PC, network
boot is first in its boot order. No debug probe.

Host tools: ``dnsmasq``, ``grub-mknetdir`` with the ``x86_64-efi`` and
``i386-pc`` GRUB modules, and an x86-64 ``gcc``.

.. code-block:: sh

   sudo ip addr add 10.0.1.1/24 dev <nic>
   sudo PXE_IF=<nic> tools/hw/pxe/serve.sh          # keep running
   HW_PORT=/dev/<tty> tools/hw/run.sh nuc nuc-hw-smoke

- ``serve.sh``: DHCP and TFTP server on ``PXE_IF``, network
  ``PXE_NET`` (default ``10.0.1``, host ``.1``), TFTP root
  ``PXE_TFTP`` (default ``/srv/tftp``).
- ``stage.sh <image>``: NTFC ``flash`` command. Copies the image, a NuttX
  ELF file or a Linux bzImage, to the TFTP root, writes the ``grub.cfg``
  that boots it and removes images that were staged more than a day ago.
  The TFTP root must be writable for the user that runs the session.
- ``reboot.sh <port>``: NTFC ``reboot`` command. Sends ``reboot``, then
  the force-panic character for a shell that does not run
  (``TTY_FORCE_PANIC``, ``BOARD_RESET_ON_ASSERT=2``). A PC that takes no
  serial interrupts, or that hangs in Linux, needs a power cycle.

Defconfigs ``hw-nuc-*`` of the ``qemu-intel64`` board: 12 CPUs
(``SMP``), console on the PCI serial card. Sessions:

- ``nuc-hw-smoke``: defconfig ``hw-nuc-smoke``, the tests of
  ``ntfc/tests/smoke``; the options of the ``smoke-smp`` defconfig and
  the Intel igc Ethernet driver.
- ``nuc-hw-pgrp``: defconfig ``hw-nuc-pgrp``, the tests of
  ``ntfc/tests/pgrp`` in a flat build.
- ``nuc-hw-pgrp-knsh``: defconfig ``hw-nuc-pgrp-knsh``, the same tests in
  a kernel build. The programs are in the ROMFS that the board links into
  the image (``genromfs`` and ``xxd`` on the host).
- ``nuc-hw-net1``: defconfig ``hw-nuc-net1``, the Ethernet tests of
  ``ntfc/tests/hw/test_hw_eth.py`` on ``eth0`` (igc), the NIC that is also
  used for PXE. ``serve.sh`` gives the address. The link comes up seconds
  after ``ifup`` and the DHCP client does not wait for it, so the build
  has no ``NETINIT_DHCPC`` and the test runs ``renew eth0``.
- ``nuc-hw-rtbench``: defconfig ``hw-nuc-rtbench``, the latency tests of
  ``ntfc/tests/realtime`` (:doc:`realtime`). Idle CPUs poll
  (``ARCH_X86_64_IDLE_NOP``): CPU load and power are high for the whole
  session. The ``rtbench`` block of its config has the CPUs and
  priorities. The host builds the UDP peer with ``gcc``.
- ``nuc-hw-rtbench-linux-plain``, ``nuc-hw-rtbench-linux-rt``: the same
  tests on Linux, without and with PREEMPT_RT. The ``linux`` key of the
  session in the manifest is the image: ``run.sh`` builds it if
  ``build/linux/<image>`` is missing, and stages it. The kernel has no
  driver of the second NIC (e1000e), so that ``eth0`` is the igc NIC as on
  NuttX.
- ``nuc-hw-ostest``: defconfig ``hw-nuc-ostest``, the upstream NTFC
  tests (``ostest``, cmocka suites, file system, memory and driver tests)
  from ``external/nuttx-ntfc-testing``, which ``run.sh`` fetches with
  ``repo_init.sh --ntfc-testing``. Tests of programs or options that the
  build does not have are skipped.
- ``nuc-hw-ostest-knsh``: defconfig ``hw-nuc-ostest-knsh``, the same
  tests in a kernel build.

NTFC keeps the build of a session: remove ``build/hw/nuc/<defconfig>``
after a change of the defconfig, and ``build/linux/<image>`` after a change
in ``tools/linux`` or ``apps/rtbench``.
