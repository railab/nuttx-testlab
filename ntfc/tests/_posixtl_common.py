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
"""Run one ``posixtl <case>`` (``apps/posixtl``) and check its verdict."""

import re

import pytest


def posixtl_pass(case: str, timeout: int = 30) -> None:
    """Run ``posixtl <case>`` on core 0 and assert its PASS verdict.

    :param case: posixtl case name
    :param timeout: seconds to wait for the verdict line
    """
    pattern = rf"posixtl: (PASS|FAIL) {case}\b[^\r\n]*(?=[\r\n])"
    out = (
        pytest.product.core(0)
        .sendCommandReadUntilPattern(
            f"posixtl {case}", pattern=pattern, timeout=timeout
        )
        .output
    )
    found = re.search(pattern, out)
    assert found, out
    assert found.group(1) == "PASS", found.group(0)
