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

"""Host share of the fs-misc scenario."""

import re
import shutil
import tempfile
from pathlib import Path
from typing import Iterator

import pytest
from _fs_common import kv, qemu_arg, run
from _fs_misc import HOST, mounts, nsh


@pytest.fixture(scope="session")
def host_root() -> Iterator[Path]:
    """Return the host directory of the share.

    :return: host path
    """
    if kv("CONFIG_SIM_HOSTFS"):
        with tempfile.TemporaryDirectory(prefix="tlfsmisc") as tmp:
            yield Path(tmp)
        return
    root = qemu_arg(r"-fsdev\s+local,id=tlfs,\S*?path=")
    assert root.is_dir(), f"{root} missing (testenv/v9fs.sh start)"
    yield root


def _clean() -> bool:
    """Unmount everything a test mounted and free the loop devices.

    :return: True if nothing is left
    """
    for path in reversed([m for m in mounts() if m.startswith("/mnt/")]):
        if path != HOST:
            run(f"umount {path}")
    for name in re.findall(r"loop\d", run("ls /dev")):
        run(f"losetup -d /dev/{name}")
    left = [m for m in mounts() if m.startswith("/mnt/") and m != HOST]
    return not left and not re.search(r"loop\d", run("ls /dev"))


@pytest.fixture
def share(request: pytest.FixtureRequest, host_root: Path) -> Iterator[Path]:
    """Create the empty work directory ``/mnt/host/t`` of a test.

    A node that failed a test (also an expected failure) is rebooted.

    :param request: pytest request
    :param host_root: host directory of the share
    :return: host path of the work directory
    """
    if HOST not in mounts():
        if kv("CONFIG_SIM_HOSTFS"):
            nsh(f"mount -t hostfs -o fs={host_root} {HOST}")
        else:
            nsh(f"mount -t v9fs -o trans=virtio,tag=tlshare {HOST}")
    work = host_root / "t"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    yield work
    report = getattr(request.node, "rep_call", None)
    passed = report is not None and report.passed
    if not passed or not _clean():
        for product in pytest.products:
            assert product.reboot(), f"{product.name}: reboot failed"
        assert not passed, "mounts or loop devices left by the test"
    shutil.rmtree(work)
