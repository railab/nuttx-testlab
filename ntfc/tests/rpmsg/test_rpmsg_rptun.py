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

"""``/proc/rpmsg`` of the two rpmsg nodes.

Kconfig ``RPMSG_PROCFS``: "Add /proc/rpmsg, which lists the local and
the remote CPU of every registered rpmsg device."
"""

import re

from _rpmsg_common import cpuname, run


def _linked(node: int) -> bool:
    """Tell whether ``/proc/rpmsg`` of a node lists the other node.

    :param node: product index
    :return: True if a line names this CPU and the other one
    """
    out = run(node, "cat /proc/rpmsg")
    line = rf"^{cpuname(node)}\s+{cpuname(1 - node)}\s*$"
    return re.search(line, out.replace("\r", ""), re.MULTILINE) is not None


def test_rpmsg_procfs_cpus() -> None:
    """``/proc/rpmsg`` of each node lists its CPU and the other node's."""
    assert _linked(0), run(0, "cat /proc/rpmsg")
    assert _linked(1), run(1, "cat /proc/rpmsg")
