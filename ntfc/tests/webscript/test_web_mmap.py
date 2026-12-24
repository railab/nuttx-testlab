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

"""uIP web server (netutils/webserver) with mapped files and scripts.

The server maps files into memory, runs the ``%!`` lines of ``.shtml``
pages and sends these pages with the chunked transfer coding.  A line
``%!: <file>`` includes a file, ``%! <name> <arguments>`` calls a
registered function: ``webtl-bytes <n>`` sends n pattern bytes.
"""

from typing import Dict, List

import pytest
from _web_common import (
    UIP_PORT,
    Response,
    bug,
    build,
    check_content,
    connect,
    content,
    dechunk,
    exchange,
    in_parallel,
    no_leak,
    reboot,
    request,
    reset,
    serve,
    signature,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_WEBTL"),
    pytest.mark.dep_config("CONFIG_NETUTILS_HTTPD_MMAP"),
    pytest.mark.cmd_check("webtl_main"),
]

SIZES = [1, 1460, 5000, 65537]
FILES: Dict[str, bytes] = {f"{size}.bin": content(size) for size in SIZES}
FILES["part.html"] = b"<p>included part</p>\n"

#: Text without a script line, longer than the I/O buffer of the server
TEXT = b"".join(b"<p>line %06d of the page</p>\n" % i for i in range(300))

#: More than 65535 bytes of text
LONG = b"".join(b"<p>line %06d of the page</p>\n" % i for i in range(2500))

#: Script pages by name: source and expected content
PAGES: Dict[str, List[bytes]] = {
    "text": [TEXT, TEXT],
    "call": [
        b"<p>\n%! webtl-bytes 700\n</p>\n",
        b"<p>\n" + content(700) + b"</p>\n",
    ],
    "calls": [
        b"%! webtl-bytes 5\n%! webtl-bytes 3000\nend\n",
        content(5) + content(3000) + b"end\n",
    ],
    "include": [
        b"%!: /f/part.html\n<p>\n%!: /f/part.html\n</p>\n",
        FILES["part.html"] + b"<p>\n" + FILES["part.html"] + b"</p>\n",
    ],
    "percent": [b"<p>100% of 5%</p>\n", b"<p>100% of 5%</p>\n"],
    "long": [b"%! webtl-bytes 5\n" + LONG, content(5) + LONG],
}
FILES.update({f"{name}.shtml": page[0] for name, page in PAGES.items()})

#: Listen backlog of the server
CLIENTS = 5

PLAIN_BUG = bug(
    "netutils/webserver/httpd.c: httpd_sendfile() has no code to send a "
    "mapped file, only its header section"
)
INCLUDE_BUG = bug(
    "netutils/webserver/httpd.c: handle_script() passes the rest of the "
    "page as the file name of an include to httpd_mmap_open()"
)
LONG_BUG = bug(
    "include/netutils/httpd.h: ht_scriptlen is 16 bits wide, a page loses "
    "65536 bytes after a script line"
)
CHUNKED_BUG = bug(
    "netutils/webserver/httpd.c: httpd_send_headers() sets "
    "Transfer-Encoding for clients of HTTP/1.0, too"
)
TRAVERSAL_BUG = bug(
    "netutils/webserver/httpd_mmap.c: httpd_mmap_open() opens a path with "
    "'..' below the document root"
)
LEAK_BUG = bug(
    "netutils/webserver/httpd_mmap.c: httpd_mmap_close() does not close the "
    "file of a script page, whose length handle_script() counted down to 0"
)


@pytest.fixture(autouse=True)
def server() -> None:
    """Run the server."""
    serve("webtl", UIP_PORT, FILES, "/f/1.bin")


def _page(name: str, version: str = "1.1") -> Response:
    """Get a script page and decode its transfer coding.

    :param name: key of ``PAGES``
    :param version: HTTP version of the request
    :return: response with the content in ``rest``
    """
    resp = request(UIP_PORT, f"/f/{name}.shtml", version=version)
    return dechunk(resp)


@PLAIN_BUG
@pytest.mark.parametrize("size", SIZES)
def test_mmap_get(size: int) -> None:
    """GET returns every byte of a mapped file."""
    resp = request(UIP_PORT, f"/f/{size}.bin")
    assert resp.length == size, resp
    with signature("0 bytes for "):
        check_content(resp, FILES[f"{size}.bin"])


def test_mmap_not_found() -> None:
    """A missing file is 404 (Not Found)."""
    assert request(UIP_PORT, "/f/missing").status == 404
    assert request(UIP_PORT, "/f/missing.shtml").status == 404


@pytest.mark.parametrize(
    "name",
    ["text", "call", "calls", "percent"]
    + [
        pytest.param("include", marks=INCLUDE_BUG),
        pytest.param("long", marks=LONG_BUG),
    ],
)
def test_mmap_script(name: str) -> None:
    """A script page is its text with the output of its script lines."""
    known = {
        "include": "chunk size cut after 0 bytes",
        "long": rf"{len(PAGES['long'][1]) - 65536} bytes for ",
    }
    with signature(known.get(name, "no known bug")):
        check_content(_page(name), PAGES[name][1])


@CHUNKED_BUG
def test_mmap_script_http10() -> None:
    """A client of HTTP/1.0 gets a script page without chunks.

    RFC 9112 6.1: "A server MUST NOT send a response containing
    Transfer-Encoding unless the corresponding request indicates HTTP/1.1
    (or later minor revisions)."
    """
    resp = request(UIP_PORT, "/f/call.shtml")
    with signature("'Transfer-Encoding', 'chunked'"):
        assert resp.get("Transfer-Encoding") is None, resp
    check_content(resp, PAGES["call"][1])


@TRAVERSAL_BUG
def test_mmap_traversal() -> None:
    """``..`` does not lead out of the document root.

    RFC 1945 12.5: "an HTTP server must disallow any such construct in
    the Request-URI if it would otherwise allow access to a resource
    outside those intended to be accessible via the HTTP server."
    """
    raw = exchange(UIP_PORT, build("/../priv/secret.txt"))
    with signature(r"HTTP/1\.0 200 "):
        assert Response(raw).status >= 400, raw


def test_mmap_parallel() -> None:
    """Clients at the same time get the same page."""
    for resp in in_parallel(lambda _: _page("calls"), range(20), CLIENTS):
        check_content(resp, PAGES["calls"][1])


@pytest.mark.skip(
    reason="crash: httpd_send_datachunk() of netutils/webserver/httpd.c "
    "asserts that send() sent everything, which fails after a reset"
)
def test_mmap_abort() -> None:
    """Clients that reset a script page do not stop the server."""
    for _ in range(5):
        sock = connect(UIP_PORT)
        sock.sendall(build("/f/long.shtml", version="1.1"))
        sock.recv(10)
        reset(sock)
    check_content(_page("text"), PAGES["text"][1])


@LEAK_BUG
@pytest.mark.parametrize("name", ["text", "call"])
def test_mmap_leak(name: str, net_leak: object) -> None:
    """Script pages leave no heap, thread, connection or buffer behind."""

    def load() -> None:
        in_parallel(lambda _: _page(name), range(40), CLIENTS)

    reboot()
    serve("webtl", UIP_PORT, FILES, "/f/1.bin")
    with signature("heap grew"):
        no_leak(load, net_leak)
