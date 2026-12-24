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

"""uIP web server (netutils/webserver) with files compiled in.

The files are those of apps/examples/webserver/httpd-fs, converted by
nuttx/tools/mkfsdata.pl, with the script functions of the example; the
host compares with the same directory.
"""

import re
from pathlib import Path

import pytest
from _web_common import (
    UIP_PORT,
    bug,
    build,
    check_content,
    connect,
    dechunk,
    exchange,
    in_parallel,
    no_leak,
    request,
    reset,
    serve,
    signature,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_WEBTL"),
    pytest.mark.dep_config("CONFIG_NETUTILS_HTTPD_CLASSIC"),
    pytest.mark.cmd_check("webtl_main"),
]

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "external/apps/examples/webserver/httpd-fs"
)
PLAIN = ["404.html", "fade.png", "footer.html", "header.html", "style.css"]
PAGES = ["files", "index", "stats", "tcp"]

#: Listen backlog of the server
CLIENTS = 5

NAME_BUG = bug(
    "netutils/webserver/httpd_fs.c: httpd_fs_strcmp() takes a URI that "
    "only starts with the name of a file"
)


@pytest.fixture(autouse=True)
def server() -> None:
    """Run the server."""
    serve("webtl", UIP_PORT, {}, "/404.html")


def _source(name: str) -> bytes:
    """Return a file of the example.

    :param name: file name
    :return: content
    """
    return (SOURCE / name).read_bytes()


def _expanded(name: str) -> "re.Pattern[bytes]":
    """Build the pattern of a script page.

    :param name: page name
    :return: text of the page with its included files; the output of a
     function matches anything
    """
    out = b""
    for part in re.split(rb"(%![^\n]*\n)", _source(name)):
        if part.startswith(b"%!: /"):
            out += re.escape(_source(part[5:].strip().decode()))
        elif part.startswith(b"%!"):
            out += b".*?"
        else:
            out += re.escape(part)
    return re.compile(out, re.S)


@pytest.mark.parametrize("name", PLAIN)
def test_classic_get(name: str) -> None:
    """GET returns every byte of a compiled-in file."""
    resp = request(UIP_PORT, f"/{name}")
    check_content(resp, _source(name))
    assert resp.length == len(_source(name))


@pytest.mark.parametrize("name", PAGES)
def test_classic_script(name: str) -> None:
    """A script page has all its text and its included files."""
    resp = dechunk(request(UIP_PORT, f"/{name}.shtml", version="1.1"))
    assert resp.status == 200, resp
    assert _expanded(f"{name}.shtml").fullmatch(resp.rest), resp.rest


def test_classic_index() -> None:
    """The root URI returns the index page of the example."""
    resp = dechunk(request(UIP_PORT, "/", version="1.1"))
    assert resp.status == 200, resp
    assert _expanded("index.shtml").fullmatch(resp.rest), resp.rest


def test_classic_error_page() -> None:
    """The error document 404.html is sent with 404.

    Kconfig ``NETUTILS_HTTPD_ERRPATH``: "Path used in error return
    packets."
    """
    check_content(request(UIP_PORT, "/missing"), _source("404.html"), 404)


@pytest.mark.parametrize(
    "name", [pytest.param("style.cssX", marks=NAME_BUG), "style.cs"]
)
def test_classic_name_exact(name: str) -> None:
    """A URI that only starts like a file name is 404 (Not Found).

    RFC 1945 9.4: "The server has not found anything matching the
    Request-URI."
    """
    resp = request(UIP_PORT, f"/{name}")
    with signature(r"HTTP/1\.0 200 "):
        assert resp.status == 404, resp


@pytest.mark.skip(
    reason="crash: httpd_send_datachunk() of netutils/webserver/httpd.c "
    "asserts that send() sent everything, which fails after a reset"
)
def test_classic_abort() -> None:
    """Clients that reset a script page do not stop the server."""
    for _ in range(5):
        sock = connect(UIP_PORT)
        sock.sendall(build("/files.shtml"))
        sock.recv(10)
        reset(sock)
    check_content(request(UIP_PORT, "/style.css"), _source("style.css"))


def _load() -> None:
    """Get every file at the same time and cause errors."""
    names = [*PLAIN, *(f"{page}.shtml" for page in PAGES), "missing"] * 4
    in_parallel(lambda n: request(UIP_PORT, f"/{n}"), names, CLIENTS)
    exchange(UIP_PORT, b"GARBAGE\r\n\r\n")


def test_classic_leak(net_leak: object) -> None:
    """Requests leave no heap, thread, connection or buffer behind."""
    no_leak(_load, net_leak)
