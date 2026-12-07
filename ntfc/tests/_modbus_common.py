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

"""Shared Modbus helpers: pymodbus host slave and nxmbclient parsing.

``nxmbserver`` (examples/nxmbserver) has a fixed register map: coils and
discrete inputs 0, input register ``i`` holds ``i * 10``, holding
register ``i`` starts at ``i * 100``; 100 of each.

``nxmbclient`` (system/nxmbclient) prints one ``<addr> <value>`` line
(tab separated) per read item and ``OK`` after a write.

Serial line (RTU and ASCII): the node's serial device (:data:`NODE_DEV`)
and the host's :data:`HOST_DEV` are the two ends of one line
(``testenv/modbus-rtu.sh``), used at :data:`BAUD` with slave :data:`UNIT`.
"""

import asyncio
import re
import threading
from types import TracebackType
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

import pytest
import serial
from pymodbus.simulator import DataType, SimData, SimDevice

REGS = 100

HOST_DEV = "/dev/ttyTL1"

BAUD = 19200
UNIT = 1

# The node's end of the serial line, by CONFIG_ARCH: the sim UART, the
# 16550 COM2 (qemu-intel64) or the virtio-serial console (rv-virt, and
# ttyS2 on qemu-armv8a, where the PL011 console is ttyS1).

NODE_DEV = {
    "sim": "/dev/ttyTL0",
    "x86_64": "/dev/ttyS1",
    "risc-v": "/dev/ttyS1",
    "arm64": "/dev/ttyS2",
}

ILLEGAL_DATA_ADDRESS = 2
ILLEGAL_DATA_VALUE = 3


class HostSlave:
    """pymodbus slave on the host with a known register map.

    Coil ``i`` is ``i % 3 == 0``, discrete input ``i`` is ``i % 2 == 0``,
    holding register ``i`` is ``1000 + i``, input register ``i`` is
    ``2000 + i`` (``i`` < 100). Every write request is recorded as
    ``(function code, address, values)``.
    """

    def __init__(self, make_server: Callable[[SimDevice], Any]) -> None:
        """Prepare the slave.

        :param make_server: returns a pymodbus server (e.g.
         ``ModbusTcpServer``) for the simulated device; called in the
         slave's event loop
        """
        self.writes: List[Tuple[int, int, List[Any]]] = []
        self._make_server = make_server
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._server: Any = None
        self._error: Optional[BaseException] = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    async def _action(
        self,
        func: int,
        start: int,
        addr: int,
        count: int,
        regs: List[int],
        values: Optional[List[Any]],
    ) -> None:
        """Record write requests.

        :param func: request function code
        :param start: address of ``regs[0]``
        :param addr: request address
        :param count: request count
        :param regs: current registers
        :param values: values to write, None for reads
        """
        if values is not None:
            self.writes.append((func, addr, list(values)))

    def _device(self) -> SimDevice:
        """Build the simulated device.

        :return: device with the register map in the class docstring
        """
        coils = [i % 3 == 0 for i in range(REGS)]
        discrete = [i % 2 == 0 for i in range(REGS)]
        return SimDevice(
            id=1,
            simdata=(
                [SimData(0, values=coils, datatype=DataType.BITS)],
                [SimData(0, values=discrete, datatype=DataType.BITS)],
                [
                    SimData(
                        0,
                        values=[1000 + i for i in range(REGS)],
                        datatype=DataType.REGISTERS,
                    )
                ],
                [
                    SimData(
                        0,
                        values=[2000 + i for i in range(REGS)],
                        datatype=DataType.REGISTERS,
                    )
                ],
            ),
            action=self._action,
        )

    def _run(self) -> None:
        """Serve in this thread's event loop.

        ``_ready`` is set only once the server listens (or failed to), so
        a client started after :meth:`__enter__` cannot be refused.
        """
        asyncio.set_event_loop(self._loop)

        async def listen() -> None:
            self._server = self._make_server(self._device())
            await self._server.serve_forever(background=True)

        try:
            self._loop.run_until_complete(listen())
        except RuntimeError as exc:
            self._error = exc
            return
        finally:
            self._ready.set()
        self._loop.run_forever()

    def __enter__(self) -> "HostSlave":
        """Start serving.

        :return: this slave
        """
        self._thread.start()
        assert self._ready.wait(10), "pymodbus slave did not start"
        assert self._error is None, f"pymodbus slave: {self._error}"
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Stop serving.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        assert self._server is not None
        asyncio.run_coroutine_threadsafe(
            self._server.shutdown(), self._loop
        ).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)


def client_lines(out: str) -> List[str]:
    """Split the output of an ``nxmbclient`` command into lines.

    :param out: console output, starting with the echoed command line
    :return: non-empty output lines after the command line, without the
     prompt
    """
    lines = [line.strip() for line in out.replace("\r", "").split("\n")]
    lines = [line for line in lines[1:] if line and line != "nsh>"]
    assert not any(line.startswith("nsh:") for line in lines), lines
    return lines


def items(lines: List[str]) -> Dict[int, int]:
    """Parse the ``<addr> <value>`` lines of an ``nxmbclient`` read.

    :param lines: nxmbclient output lines
    :return: value by address
    """
    found = {}
    for line in lines:
        match = re.fullmatch(r"(\d+)\s+(\d+)", line)
        if match:
            found[int(match.group(1))] = int(match.group(2))
    return found


def serial_core() -> Any:
    """Return the NTFC core handler of the serial line node.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[0].core(0)


def node_dev() -> str:
    """Return the node's end of the serial line.

    :return: device path on the node
    """
    return NODE_DEV[str(serial_core().conf.kv_check("CONFIG_ARCH"))]


def check_node_dev() -> None:
    """Check that the node end of the line exists."""
    dev = node_dev()
    ret = serial_core().sendCommand(f"ls {dev}", dev.split("/")[-1])
    assert ret == 0, f"no {dev} on the node"


def flush_host() -> None:
    """Drop the bytes the line stored while the host end was closed.

    The line is a pseudoterminal pair: unlike a wire, it keeps what the
    node sent while nothing on the host had it open (the request of a
    NuttX master to a silent line).
    """
    with serial.Serial(HOST_DEV) as port:
        port.reset_input_buffer()


def serial_client(transport: str, cmd: str, timeout: int = 15) -> List[str]:
    """Run ``nxmbclient`` against the host end of the line.

    :param transport: ``rtu`` or ``ascii``
    :param cmd: nxmbclient command and arguments
    :param timeout: command timeout in seconds
    :return: output lines after the command line
    """
    out = (
        serial_core()
        .sendCommandReadUntilPattern(
            f"nxmbclient -t {transport} -d {node_dev()} -b {BAUD} {cmd}",
            pattern=r"nsh> ",
            timeout=timeout,
        )
        .output
    )
    return client_lines(out)


class NodeSlave:
    """``nxmbserver`` running in the background on the serial line node."""

    def __init__(self, transport: str) -> None:
        """Prepare, not started.

        :param transport: ``rtu`` or ``ascii``
        """
        self.transport = transport
        self.pid = 0

    def start(self) -> None:
        """Start ``nxmbserver`` in the background."""
        out = (
            serial_core()
            .sendCommandReadUntilPattern(
                f"nxmbserver -t {self.transport} -d {node_dev()} "
                f"-b {BAUD} -p none &",
                pattern=r"Server running",
                timeout=10,
            )
            .output
        )
        found = re.search(r"nxmbserver \[(\d+):", out)
        assert found and "Server running" in out, out
        self.pid = int(found.group(1))

    def stop(self) -> None:
        """Stop ``nxmbserver`` with SIGINT, if started."""
        if self.pid:
            pid, self.pid = self.pid, 0
            ret = serial_core().sendCommand(
                f"kill -2 {pid}", "Shutting down", timeout=10
            )
            assert ret == 0, "nxmbserver did not stop"
