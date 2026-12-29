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

"""Network helpers of the hardware sessions: a board and its host."""

import re
import socket
import time
from typing import Any

import pytest


def nsh(cmd: str, pattern: str = "", timeout: int = 10) -> str:
    """Run a shell command on the board.

    :param cmd: command
    :param pattern: pattern that ends the output (default: the prompt)
    :param timeout: timeout in seconds
    :return: output up to ``pattern``
    """
    core = pytest.product.core(0)
    ret = core.sendCommandReadUntilPattern(
        cmd,
        pattern=pattern or re.escape(core.prompt.decode()),
        timeout=timeout,
    )
    return str(ret.output)


def board_ip() -> str:
    """Return the DHCP address of eth0, waiting for it.

    A build without ``CONFIG_NETINIT_DHCPC`` asks for it here, when the link
    is up: the DHCP client gives up at once if it is not.

    :return: IPv4 address of the board
    """
    core: Any = pytest.product.core(0)
    renew = not core.conf.kv_check("CONFIG_NETINIT_DHCPC")
    for _ in range(30):
        out = nsh("ifconfig eth0")
        found = re.search(r"inet addr:(\d+\.\d+\.\d+\.\d+)", out)
        if found and found.group(1) != "0.0.0.0":
            return found.group(1)
        if renew and "RUNNING" in out:
            nsh("renew eth0", timeout=30)
        elif renew and "DOWN" in out:
            nsh("ifup eth0", timeout=15)
        time.sleep(1)
    pytest.fail("eth0 has no address")
    return ""


def host_ip(ip: str) -> str:
    """Return the host address on the route to the board.

    :param ip: address of the board
    :return: IPv4 address of the host
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 9))
        return str(s.getsockname()[0])
    finally:
        s.close()
