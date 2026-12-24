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

"""thttpd (netutils/thttpd) with its default buffer size and child status.

``CONFIG_THTTPD_IOBUFFERSIZE`` has its default value and
``CONFIG_SCHED_CHILD_STATUS`` keeps the status of ended children until
the parent waits for them.
"""

import pytest
from _web_common import (
    THTTPD_PORT,
    bug,
    check_content,
    content,
    no_leak,
    reboot,
    request,
    serve,
    signature,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_WEBTL"),
    pytest.mark.dep_config("CONFIG_NETUTILS_THTTPD"),
    pytest.mark.dep_config("CONFIG_SCHED_CHILD_STATUS"),
    pytest.mark.cmd_check("webcgi_main"),
]

SIZES = [1, 255, 256, 257, 5000]
FILES = {f"{size}.bin": content(size) for size in SIZES}

HEADER_BUG = bug(
    "netutils/thttpd/libhttpd.c: add_response() cuts the header section at "
    "CONFIG_THTTPD_IOBUFFERSIZE, by default too small for a 206 response"
)
CGI_END_BUG = bug(
    "netutils/thttpd/thttpd_cgi.c: cgi_child() waits with kill() for the "
    "end of a child that it never waits for with waitpid()"
)


@pytest.fixture(autouse=True)
def server() -> None:
    """Run the server."""
    serve("thttpd", THTTPD_PORT, FILES, "/f/1.bin")


@pytest.mark.parametrize("size", SIZES)
def test_thttpd_default_get(size: int) -> None:
    """GET returns every byte of a file with its size."""
    resp = request(THTTPD_PORT, f"/f/{size}.bin")
    check_content(resp, FILES[f"{size}.bin"])
    assert resp.length == size


@HEADER_BUG
def test_thttpd_default_range() -> None:
    """The header section of a partial response is complete.

    RFC 9110 15.3.7.1: "the server generating the 206 response MUST
    generate a Content-Range header field".
    """
    want = [("Range", "bytes=4000-")]
    with signature("no end of the header section"):
        resp = request(THTTPD_PORT, "/f/5000.bin", headers=want)
    if resp.status == 200:
        check_content(resp, FILES["5000.bin"])
        return
    assert resp.status == 206, resp
    assert resp.get("Content-Range") == "bytes 4000-4999/5000", resp


@CGI_END_BUG
def test_thttpd_default_cgi_end() -> None:
    """The connection closes after a CGI program ended.

    RFC 1945 7.2.2, response without Content-Length: "Otherwise, the
    body length is determined by the closing of the connection by the
    server."
    """
    with signature("^TimeoutError"):
        resp = request(THTTPD_PORT, "/cgi-bin/webcgi?bytes+1000")
    check_content(resp, content(1000))


def test_thttpd_default_leak(net_leak: object) -> None:
    """Requests leave no heap, thread, connection or buffer behind."""

    def load() -> None:
        for size in SIZES * 4:
            request(THTTPD_PORT, f"/f/{size}.bin")

    reboot()
    serve("thttpd", THTTPD_PORT, FILES, "/f/1.bin")
    no_leak(load, net_leak)
