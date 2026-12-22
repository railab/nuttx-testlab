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

"""Start ``virtiofsd`` back-ends and run QEMU (the product ``exec_path``).

::

    _virtiofs.py --share DIR SOCKET [--share ...] -- qemu-system-... ...

Each share is a host directory (created) served on a vhost-user socket.
QEMU replaces this process; a ``virtiofsd`` exits when QEMU closes its
connection.  Its log is ``SOCKET.log``.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time

FALLBACK = "/usr/libexec/virtiofsd"


def serve(daemon: str, share: str, path: str) -> None:
    """Start one ``virtiofsd`` and wait for its socket.

    :param daemon: ``virtiofsd`` program
    :param share: host directory to serve
    :param path: vhost-user socket to create
    """
    os.makedirs(share, exist_ok=True)
    if os.path.exists(path):
        os.unlink(path)
    with open(path + ".log", "wb") as log:
        child = subprocess.Popen(  # noqa: S603 - fixed program
            [
                daemon,
                f"--socket-path={path}",
                f"--shared-dir={share}",
                "--sandbox=none",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    deadline = time.time() + 10
    while not os.path.exists(path):
        assert child.poll() is None, f"virtiofsd exited, see {path}.log"
        assert time.time() < deadline, f"no virtiofsd socket {path}"
        time.sleep(0.05)


def main() -> None:
    """Start the back-ends, then run QEMU."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--share", nargs=2, action="append", required=True)
    parser.add_argument("qemu", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    daemon = shutil.which("virtiofsd") or FALLBACK
    for share, path in args.share:
        serve(daemon, share, path)
    qemu = args.qemu[1:] if args.qemu[:1] == ["--"] else args.qemu
    sys.stdout.flush()
    os.execvp(qemu[0], qemu)  # noqa: S606 - the product's QEMU


if __name__ == "__main__":
    main()
