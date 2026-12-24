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

"""Setup of the RPMsg driver proxies.

Node 0 owns the VirtIO I2C bus, the SPI controller and the software
crypto driver and exports them (``rpdrvtl server``); node 1 registers the
proxies (``rpdrvtl client``).
"""

import pytest
from _rpmsg_common import cpuname, verdict

VERDICT_RE = r"rpdrvtl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"


@pytest.fixture(scope="session")
def proxies() -> None:
    """Export the drivers on node 0 and register the proxies on node 1."""
    assert verdict(0, "rpdrvtl server", VERDICT_RE) == "rpdrvtl: PASS"
    ret = verdict(1, f"rpdrvtl client {cpuname(0)}", VERDICT_RE)
    assert ret == "rpdrvtl: PASS"
