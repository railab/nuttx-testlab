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

"""thttpd (netutils/thttpd) with static files and CGI programs in BINFS.

The server repeats the HTTP version of the request in its answer, so it
claims HTTP/1.1 (RFC 9112 with the semantics of RFC 9110) as well as
HTTP/1.0 (RFC 1945); RFC 3875 defines its CGI interface.  Client: raw
sockets and curl on the host.
"""

import fcntl
import re
import socket
import subprocess
import sys
import termios
import time
from contextlib import suppress
from typing import Dict, List

import pytest
from _net_common import HOST_IP
from _web_common import (
    NODE,
    SECRET,
    THTTPD_PORT,
    Response,
    broken_by,
    bug,
    build,
    check_content,
    connect,
    content,
    exchange,
    in_parallel,
    no_leak,
    open_conns,
    recv_all,
    request,
    reset,
    serve,
    settle,
    signature,
    tasks,
)

pytestmark = [
    pytest.mark.dep_config("CONFIG_TESTLAB_WEBTL"),
    pytest.mark.dep_config("CONFIG_NETUTILS_THTTPD"),
    pytest.mark.cmd_check("webcgi_main"),
]

#: Around the I/O buffer of the server, the TCP segment and 64 KiB
SIZES = [1, 255, 256, 257, 511, 512, 513, 1459, 1460, 1461]
SIZES += [1023, 1024, 1025, 65535, 65536, 65537, 200000]

FILES = {f"{size}.bin": content(size) for size in SIZES}
FILES["empty.bin"] = b""
FILES["a.txt"] = b"a.txt of the test\n"
FILES["index.html"] = b"<html>index of the test</html>\n"
FILES["page.html"] = b"<html>page of the test</html>\n"

CGI = "/cgi-bin/webcgi"

#: ``CONFIG_THTTPD_LISTEN_BACKLOG``
CLIENTS = 8

#: Two connections fewer than ``CONFIG_THTTPD_NFILE_DESCRIPTORS``
MAX_CONNS = 14

#: Connections of the node that clients can hold at a time:
#: ``CONFIG_NET_TCP_PREALLOC_CONNS`` but the listener and
#: ``CONFIG_NET_TCP_SYN_RESERVE``
NODE_CONNS = 13


NOT_FOUND_BUG = bug(
    "netutils/thttpd/libhttpd.c: httpd_start_request() answers 500 when "
    "stat() fails"
)
HEAD_ERROR_BUG = bug(
    "netutils/thttpd/libhttpd.c: send_response() sends the error page for "
    "HEAD, too"
)
STATUS_LINE_BUG = bug(
    "netutils/thttpd/libhttpd.c: send_mime() starts the status line with "
    "UNKNOWN before httpd_parse_request() set the protocol"
)
URI_BUG = bug(
    "netutils/thttpd/thttpd.c: handle_read() answers 400 to a URI longer "
    "than the read buffer"
)
VERSION_BUG = bug(
    "netutils/thttpd/libhttpd.c: send_mime() repeats the version of the "
    "request"
)
FIELD_BUG = bug(
    "netutils/thttpd/libhttpd.c: httpd_parse_request() checks neither "
    "repeated Host fields, nor whitespace before the colon, nor the "
    "Content-Length value"
)
RANGE_BUG = bug(
    "netutils/thttpd/thttpd.c: read_buffer() fills the buffer beyond the "
    "end of the range"
)
RANGE_IGNORE_BUG = bug(
    "netutils/thttpd/libhttpd.c: httpd_parse_request() takes any range "
    "unit and any method"
)
DATE_BUG = bug(
    "netutils/thttpd/tdate_parse.c: tdate_parse() is compiled out "
    "(TDATE_PARSE_WORKS), so If-Modified-Since has no effect"
)
INDEX_BUG = bug(
    "netutils/thttpd/Kconfig: THTTPD_INDEX_NAMES becomes one string with "
    "all names in index_names[] of libhttpd.c"
)
HEADER_BUG = bug(
    "netutils/thttpd/libhttpd.c: add_response() cuts the header section at "
    "CONFIG_THTTPD_IOBUFFERSIZE"
)
QUERY_BUG = bug(
    "netutils/thttpd/thttpd_cgi.c: create_environment() does not set an "
    "empty QUERY_STRING"
)
POST_BUG = bug(
    "netutils/thttpd/thttpd_cgi.c: cgi_child() writes the buffered body to "
    "the CGI program before it reads the output, with cgi() waiting: the "
    "server hangs"
)

CHUNKED_BUG = bug(
    "netutils/thttpd/libhttpd.c: httpd_parse_request() ignores "
    "Transfer-Encoding, the CGI program gets no body"
)
NEWLINE_BUG = bug(
    "netutils/thttpd/thttpd_cgi.c: cgi_interpose_output() copies the header "
    "of the CGI program without changing LF to CR LF"
)
CGI_HEAD_BUG = bug("netutils/thttpd/thttpd_cgi.c: cgi() answers 501 to HEAD")
CGI_RESET_BUG = bug(
    "netutils/thttpd/fdwatch.c: fdwatch_check_fd() hides POLLERR, so a "
    "reset connection stays open, and thttpd_cgi.c: cgi_child() keeps the "
    "input pipe of the CGI program open, which waits for the rest for ever"
)
CGI_LEAK_BUG = bug(
    "netutils/thttpd/thttpd_cgi.c: cgi_child() does not free the argument "
    "vector of make_argp()"
)


@pytest.fixture(autouse=True)
def server() -> None:
    """Run the server."""
    serve("thttpd", THTTPD_PORT, FILES, "/f/a.txt")


def _alive() -> None:
    """Check that the server still sends a file."""
    check_content(request(THTTPD_PORT, "/f/a.txt"), FILES["a.txt"])


def _status(raw: bytes) -> int:
    """Return the status code after any protocol name.

    :param raw: bytes received
    :return: status code
    """
    found = re.match(rb"\S+ (\d{3}) ", raw)
    assert found, raw[:200]
    return int(found.group(1))


def _env(resp: Response) -> Dict[str, str]:
    """Parse the output of the ``env`` command of ``webcgi``.

    :param resp: response of the program
    :return: values by meta-variable name
    """
    assert resp.status == 200, resp
    lines = resp.rest.decode("latin-1").splitlines()
    return dict(ln.split("=", 1) for ln in lines if "=" in ln)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
@pytest.mark.parametrize("size", SIZES)
def test_thttpd_get(size: int, version: str) -> None:
    """GET returns every byte of a file with its size and closes."""
    resp = request(THTTPD_PORT, f"/f/{size}.bin", version=version)
    check_content(resp, FILES[f"{size}.bin"])
    assert resp.length == size


def test_thttpd_get_empty() -> None:
    """An empty file is no error and has no content."""
    resp = request(THTTPD_PORT, "/f/empty.bin")
    assert resp.status in (200, 204), resp
    assert resp.rest == b""


@pytest.mark.parametrize("http", ["--http1.0", "--http1.1"])
def test_thttpd_curl(http: str) -> None:
    """The curl program downloads two files.

    :param http: HTTP version option of curl
    """
    base = f"http://{NODE}:{THTTPD_PORT}/f"
    ret = subprocess.run(  # noqa: S603
        ["curl", "-sSf", "-m", "30", http,  # noqa: S607
         f"{base}/200000.bin", f"{base}/a.txt"],
        capture_output=True,
        timeout=60,
    )  # fmt: skip
    assert ret.returncode == 0, ret.stderr
    assert ret.stdout == FILES["200000.bin"] + FILES["a.txt"]


@pytest.mark.parametrize(
    "name", ["1461.bin", pytest.param("missing", marks=HEAD_ERROR_BUG)]
)
def test_thttpd_head(name: str) -> None:
    """HEAD is answered like GET, without content.

    RFC 9110 9.3.2: "The HEAD method is identical to GET except that the
    server MUST NOT send content in the response."
    """
    get = request(THTTPD_PORT, f"/f/{name}")
    head = request(THTTPD_PORT, f"/f/{name}", method="HEAD")
    with signature("<HTML>"):
        assert head.rest == b"", head
    assert head.status == get.status, head
    assert head.length in (None, get.length), head


@NOT_FOUND_BUG
@pytest.mark.parametrize("where", ["f", "nosuch"])
def test_thttpd_not_found(where: str) -> None:
    """A missing file is 404 (Not Found).

    RFC 1945 9.4: "The server has not found anything matching the
    Request-URI."
    """
    resp = request(THTTPD_PORT, f"/{where}/missing")
    with signature(r"HTTP/1\.0 500 "):
        assert resp.status == 404, resp


@pytest.mark.parametrize("method", ["BREW", "DELETE", "TRACE"])
def test_thttpd_method_unknown(method: str) -> None:
    """A method that the server does not implement is 501.

    RFC 9110 15.6.2: "This is the appropriate response when the server
    does not recognize the request method and is not capable of
    supporting it for any resource."
    """
    resp = request(THTTPD_PORT, "/f/a.txt", method=method)
    assert resp.status == 501, resp


MALFORMED = {
    "nothing": b"\r\n\r\n",
    "word": b"GARBAGE\r\n\r\n",
    "no-target": b"GET\r\n\r\n",
    "relative": b"GET f/a.txt HTTP/1.0\r\n\r\n",
    "bad-escape": b"GET /f/%zz HTTP/1.0\r\n\r\n",
    "nul": b"GET /f/a%00.txt HTTP/1.0\r\n\r\n",
    "binary": bytes(range(128, 256)) * 2 + b"\r\n\r\n",
}


@pytest.mark.parametrize("case", list(MALFORMED))
def test_thttpd_malformed(case: str) -> None:
    """A malformed request is refused and the server keeps serving.

    RFC 9110 15.5.1, 400: "the server cannot or will not process the
    request due to something that is perceived to be a client error".
    Another 4xx or 5xx code and closing the connection are accepted too.
    """
    raw = exchange(THTTPD_PORT, MALFORMED[case])
    if raw:
        assert _status(raw) >= 400, raw
    _alive()


@STATUS_LINE_BUG
@pytest.mark.parametrize("case", ["word", "no-target"])
def test_thttpd_error_status_line(case: str) -> None:
    """The answer to a malformed request starts with an HTTP version.

    RFC 9112 4: ``status-line = HTTP-version SP status-code SP [
    reason-phrase ]``; RFC 9110 2.2: "A sender MUST NOT generate protocol
    elements that do not match the grammar defined by the corresponding
    ABNF rules."
    """
    raw = exchange(THTTPD_PORT, MALFORMED[case])
    with signature("UNKNOWN 400 "):
        assert raw.startswith(b"HTTP/1."), raw[:80]


@pytest.mark.parametrize("split", ["bytes", "line", "cr-lf", "end"])
def test_thttpd_split_request(split: str) -> None:
    """A request arrives in any number of TCP segments."""
    data = build("/f/a.txt", version="1.1", headers=[("X-Test", "split")])
    line = data.index(b"\r\n")
    cuts: List[int] = {
        "bytes": list(range(1, len(data))),
        "line": [10, line + 2, line + 8],
        "cr-lf": [line + 1],
        "end": [len(data) - 2],
    }[split]
    pause = 0.02 if split == "bytes" else 0.5
    resp = Response(exchange(THTTPD_PORT, data, cuts, pause))
    check_content(resp, FILES["a.txt"])


@URI_BUG
def test_thttpd_uri_too_long() -> None:
    """A URI longer than the server takes is 414.

    RFC 9112 3: "A server that receives a request-target longer than any
    URI it wishes to parse MUST respond with a 414 (URI Too Long) status
    code".
    """
    raw = exchange(THTTPD_PORT, build("/f/" + "n" * 20000, version="1.1"))
    with signature("UNKNOWN 400 "):
        assert _status(raw) == 414, raw[:200]


@pytest.mark.parametrize("count", [10, 1000])
def test_thttpd_header_many(count: int) -> None:
    """A large header section is served or refused with a 4xx code.

    RFC 9110 5.4: "A server that receives a request header field line,
    field value, or set of fields larger than it wishes to process MUST
    respond with an appropriate 4xx (Client Error) status code."
    """
    headers = [(f"X-Test-{i}", "v" * 60) for i in range(count)]
    raw = exchange(THTTPD_PORT, build("/f/a.txt", headers=headers))
    if _status(raw) == 200:
        check_content(Response(raw), FILES["a.txt"])
    else:
        assert 400 <= _status(raw) < 500, raw[:200]
    _alive()


def test_thttpd_header_empty_value() -> None:
    """A header field may have an empty value.

    RFC 9110 5.5: ``field-value = *field-content``.
    """
    resp = request(THTTPD_PORT, "/f/a.txt", headers=[("X-Test", "")])
    check_content(resp, FILES["a.txt"])


@pytest.mark.parametrize(
    "path", ["", "f/", "f/./"], ids=["root", "dir", "deep"]
)
@pytest.mark.parametrize("dots", ["..", "%2e%2e", "..%2f"])
def test_thttpd_traversal(dots: str, path: str) -> None:
    """``..`` does not lead out of the document root.

    RFC 1945 12.5: "an HTTP server must disallow any such construct in
    the Request-URI if it would otherwise allow access to a resource
    outside those intended to be accessible via the HTTP server."
    """
    up = f"{dots}/" * (path.count("/") - path.count("./") + 1)
    raw = exchange(THTTPD_PORT, build(f"/{path}{up}priv/secret.txt"))
    assert SECRET not in raw, raw
    if raw:
        assert Response(raw).status >= 400, raw


@pytest.mark.parametrize("name", ["%61.txt", "a%2Etxt"])
def test_thttpd_uri_decode(name: str) -> None:
    """An escaped request target names the same file.

    RFC 1945 5.1.2: "The origin server must decode the Request-URI in
    order to properly interpret the request."
    """
    check_content(request(THTTPD_PORT, f"/f/{name}"), FILES["a.txt"])


def test_thttpd_simple_request() -> None:
    """An HTTP/0.9 request gets the file alone.

    RFC 1945 5: "If an HTTP/1.0 server receives a Simple-Request, it must
    respond with an HTTP/0.9 Simple-Response."
    """
    assert exchange(THTTPD_PORT, b"GET /f/a.txt\r\n") == FILES["a.txt"]


@VERSION_BUG
@pytest.mark.parametrize("sent", ["1.9", "2.0", "9.9"])
def test_thttpd_version(sent: str) -> None:
    """The server does not claim a version that it does not implement.

    RFC 9110 6.2: "A server MUST NOT send a version to which it is not
    conformant."
    """
    data = f"GET /f/a.txt HTTP/{sent}\r\nHost: {NODE}\r\n\r\n".encode()
    resp = Response(exchange(THTTPD_PORT, data))
    with signature(f"HTTP/{sent} 200 "):
        assert resp.version in ("1.0", "1.1"), resp


def test_thttpd_absolute_form() -> None:
    """The request target may be a whole URI.

    RFC 9112 3.2.2: "A server MUST accept the absolute-form in requests
    even though most HTTP/1.1 clients will only send the absolute-form to
    a proxy."
    """
    target = f"http://{NODE}:{THTTPD_PORT}/f/a.txt"
    resp = request(THTTPD_PORT, target, version="1.1")
    check_content(resp, FILES["a.txt"])


BAD_FIELDS = {
    "no-host": b"",
    "two-hosts": b"Host: a\r\nHost: b\r\n",
    "space-colon": b"Host: a\r\nX-Test : b\r\n",
    "content-length": b"Host: a\r\nContent-Length: 1x\r\n",
    "content-length-negative": b"Host: a\r\nContent-Length: -5\r\n",
    "content-lengths": b"Host: a\r\nContent-Length: 1\r\n"
    b"Content-Length: 2\r\n",
}


@pytest.mark.parametrize(
    "case",
    ["no-host"]
    + [
        pytest.param(case, marks=FIELD_BUG)
        for case in BAD_FIELDS
        if case != "no-host"
    ],
)
def test_thttpd_field_invalid(case: str) -> None:
    """Header fields that make a request ambiguous are refused.

    RFC 9112 3.2: "A server MUST respond with a 400 (Bad Request) status
    code to any HTTP/1.1 request message that lacks a Host header field
    and to any request message that contains more than one Host header
    field line".  5.1: "A server MUST reject, with a response status code
    of 400 (Bad Request), any received request message that contains
    whitespace between a header field name and colon."  6.3, invalid
    Content-Length: "If the unrecoverable error is in a request message,
    the server MUST respond with a 400 (Bad Request) status code and then
    close the connection."
    """
    data = b"GET /f/a.txt HTTP/1.1\r\n" + BAD_FIELDS[case] + b"\r\n"
    raw = exchange(THTTPD_PORT, data)
    with signature(r"HTTP/1\.1 200 "):
        assert _status(raw) == 400, raw[:200]


#: Range field value and the first and last byte of the 1461-byte file
RANGES = {
    "first": ("bytes=0-0", 0, 0),
    "middle": ("bytes=100-299", 100, 299),
    "buffer": ("bytes=256-511", 256, 511),
    "open": ("bytes=1000-", 1000, 1460),
    "last": ("bytes=1460-1460", 1460, 1460),
    "beyond": ("bytes=1400-99999", 1400, 1460),
}


@pytest.mark.parametrize(
    "case",
    [pytest.param(c, marks=RANGE_BUG) for c in ("first", "middle", "buffer")]
    + ["open", "last", "beyond"],
)
def test_thttpd_range(case: str) -> None:
    """A partial response holds the range that it declares.

    RFC 9110 14.2: "A server MAY ignore the Range header field."
    15.3.7.1: "the server generating the 206 response MUST generate a
    Content-Range header field, describing what range of the selected
    representation is enclosed, and a content consisting of the range."
    """
    value, first, last = RANGES[case]
    data = FILES["1461.bin"]
    resp = request(
        THTTPD_PORT, "/f/1461.bin", version="1.1", headers=[("Range", value)]
    )
    if resp.status == 200:
        check_content(resp, data)
        return
    assert resp.get("Content-Range") == f"bytes {first}-{last}/{len(data)}"
    with signature(r"\d+ bytes for \d+: "):
        check_content(resp, data[first : last + 1], 206)


@RANGE_IGNORE_BUG
@pytest.mark.parametrize("case", ["unit", "head"])
def test_thttpd_range_ignored(case: str) -> None:
    """A Range field that does not apply is ignored.

    RFC 9110 14.2: "A server MUST ignore a Range header field received
    with a request method that is unrecognized or for which range
    handling is not defined.  For this specification, GET is the only
    method for which range handling is defined."  "An origin server MUST
    ignore a Range header field that contains a range unit it does not
    understand."
    """
    method, value = {
        "unit": ("GET", "lines=2-5"),
        "head": ("HEAD", "bytes=2-5"),
    }[case]
    resp = request(
        THTTPD_PORT,
        "/f/1461.bin",
        method=method,
        version="1.1",
        headers=[("Range", value)],
    )
    with signature(r"HTTP/1\.1 206 "):
        assert resp.status == 200, resp
    assert resp.length == 1461, resp


@DATE_BUG
def test_thttpd_modified_since() -> None:
    """A conditional GET sends the file only when it changed.

    RFC 1945 9.3: "If the client has performed a conditional GET request
    and access is allowed, but the document has not been modified since
    the date and time specified in the If-Modified-Since field, the
    server must respond with this status code and not send an Entity-Body
    to the client."
    """
    date = request(THTTPD_PORT, "/f/a.txt").get("Last-Modified")
    assert date, "no Last-Modified field"
    old = [("If-Modified-Since", "Sun, 06 Nov 1994 08:49:37 GMT")]
    check_content(
        request(THTTPD_PORT, "/f/a.txt", headers=old), FILES["a.txt"]
    )
    same = [("If-Modified-Since", date)]
    resp = request(THTTPD_PORT, "/f/a.txt", headers=same)
    with signature(r"HTTP/1\.0 200 "):
        assert resp.status == 304, resp
    assert resp.rest == b"", resp


@INDEX_BUG
def test_thttpd_index() -> None:
    """A directory URI ending with a slash returns its index file.

    Kconfig ``THTTPD_INDEX_NAMES``: "A list of index filenames to check."
    """
    resp = request(THTTPD_PORT, "/f/")
    with signature(r"HTTP/1\.0 403 "):
        check_content(resp, FILES["index.html"])


@pytest.mark.parametrize(
    "query",
    ["", pytest.param("?" + "q" * 1000, marks=HEADER_BUG)],
    ids=["bare", "query"],
)
def test_thttpd_redirect(query: str) -> None:
    """A directory URI without the slash is redirected to the one with it.

    RFC 9110 15.4.3: "The server SHOULD generate a Location header field
    in the response containing a preferred URI reference for the new
    permanent URI."  Section 2.2: "A sender MUST NOT generate protocol
    elements that do not match the grammar".
    """
    with signature("no end of the header section"):
        resp = request(THTTPD_PORT, f"/f{query}")
    assert resp.status in (301, 302, 307, 308), resp
    location = resp.get("Location")
    assert location is not None, resp
    path = re.sub(r"^http://[^/]*", "", location)
    assert path == f"/f/{query}", location


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_thttpd_cgi_env(version: str) -> None:
    """A CGI program gets the meta-variables and the search words.

    RFC 3875 4.1: REQUEST_METHOD, SERVER_PROTOCOL, SERVER_PORT,
    REMOTE_ADDR, GATEWAY_INTERFACE, SCRIPT_NAME and SERVER_SOFTWARE "MUST
    be set" for every request; 4.4: the search words of a query without
    "=" are the command-line arguments.
    """
    resp = request(
        THTTPD_PORT,
        f"{CGI}?env+two+th%20ree",
        version=version,
        headers=[("User-Agent", "testlab/1"), ("Cookie", "a=b")],
    )
    env = _env(resp)
    assert env["REQUEST_METHOD"] == "GET"
    assert env["SERVER_PROTOCOL"] == f"HTTP/{version}"
    assert env["SERVER_PORT"] == str(THTTPD_PORT)
    assert env["REMOTE_ADDR"] == HOST_IP
    assert env["GATEWAY_INTERFACE"].startswith("CGI/1.")
    assert env["SCRIPT_NAME"] == CGI
    assert env["SERVER_SOFTWARE"]
    assert env["QUERY_STRING"] == "env+two+th%20ree"
    assert env["HTTP_USER_AGENT"] == "testlab/1"
    assert env["HTTP_COOKIE"] == "a=b"
    args = re.findall(rb"^arg (.*)$", resp.rest, re.M)
    assert args == [b"env", b"two", b"th ree"]


@QUERY_BUG
def test_thttpd_cgi_query_empty() -> None:
    """QUERY_STRING is set without a query, too.

    RFC 3875 4.1.7: "The server MUST set this variable; if the Script-URI
    does not include a query component, the QUERY_STRING MUST be defined
    as an empty string ("")."
    """
    env = _env(request(THTTPD_PORT, CGI))
    assert env["REQUEST_METHOD"] == "GET"
    with signature("QUERY_STRING unset"):
        assert env.get("QUERY_STRING") == "", "QUERY_STRING unset"


@pytest.mark.parametrize("size", [1, 255, 511, 512, 513, 5000, 70000])
def test_thttpd_cgi_post(size: int) -> None:
    """A CGI program reads the whole request body, sent after the header.

    RFC 3875 4.2: "The server MUST make at least that many bytes
    available for the script to read."
    """
    body = content(size)
    data = build(f"{CGI}?echo", method="POST", body=body)
    raw = exchange(THTTPD_PORT, data, [len(data) - size], 0.2)
    check_content(Response(raw), body)


@POST_BUG
def test_thttpd_cgi_post_buffered() -> None:
    """A request body that arrives with the header is passed on.

    The read buffers are first enlarged to ``CONFIG_THTTPD_MAXREALLOC``.
    While the server starts the CGI program of one client, the whole
    requests of the others arrive, so that one read takes the header and
    the body.  RFC 3875 4.2: "The server MUST make at least that many
    bytes available for the script to read."
    """
    _grow_buffers()
    body = content(3500)
    data = build(f"{CGI}?echo", method="POST", body=body)
    for _ in range(5):
        with signature("^TimeoutError"):
            answers = in_parallel(
                lambda _: exchange(THTTPD_PORT, data), range(4), 4
            )
        for raw in answers:
            check_content(Response(raw), body)


def test_thttpd_cgi_post_split() -> None:
    """A request body that arrives late is passed on.

    RFC 3875 4.2: "The server MUST make at least that many bytes
    available for the script to read."
    """
    body = content(2000)
    data = build(f"{CGI}?echo", method="POST", body=body)
    head = len(data) - len(body)
    raw = exchange(THTTPD_PORT, data, [head, head + 700, head + 701], 0.5)
    check_content(Response(raw), body)


@CHUNKED_BUG
def test_thttpd_cgi_post_chunked() -> None:
    """A chunked request body is decoded for the CGI program.

    RFC 9112 7.1: "A recipient MUST be able to parse and decode the
    chunked transfer coding."  RFC 9110 15.5.12 lets a server refuse a
    request without Content-Length with 411.
    """
    data = build(
        f"{CGI}?echo",
        method="POST",
        version="1.1",
        headers=[("Transfer-Encoding", "chunked")],
    )
    data += b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
    resp = Response(exchange(THTTPD_PORT, data))
    if resp.status != 411:
        with signature("0 bytes for 11"):
            check_content(resp, b"hello world")


@pytest.mark.parametrize("size", [0, 1, 511, 512, 513, 100000])
def test_thttpd_cgi_output(size: int) -> None:
    """The whole output of a CGI program reaches the client."""
    check_content(request(THTTPD_PORT, f"{CGI}?bytes+{size}"), content(size))


@pytest.mark.parametrize("code", [200, 404, 503])
def test_thttpd_cgi_status(code: int) -> None:
    """The Status field of the CGI program is the status of the response.

    RFC 3875 6.3.3: "The Status header field contains a 3-digit integer
    result code that indicates the level of success of the script's
    attempt to handle the request."
    """
    resp = request(THTTPD_PORT, f"{CGI}?status+{code}")
    check_content(resp, f"status {code}\n".encode(), code)


def test_thttpd_cgi_location() -> None:
    """A Location field of the CGI program redirects the client.

    RFC 3875 6.2.3: "For an HTTP client request, the server MUST generate
    a 302 'Found' HTTP response message."
    """
    uri = f"http://{NODE}/f/a.txt"
    resp = request(THTTPD_PORT, f"{CGI}?location+{uri}")
    assert resp.status == 302, resp
    assert resp.get("Location") == uri


@NEWLINE_BUG
def test_thttpd_cgi_newline() -> None:
    """LF line ends in the CGI header become CR LF.

    RFC 3875 6.3.4: "The server MUST translate the header data from the
    CGI header syntax to the HTTP header syntax if these differ."
    """
    with signature("MalformedError"):
        resp = request(THTTPD_PORT, f"{CGI}?lf")
    check_content(resp, b"lf\n")
    assert resp.get("X-Testlab") == "lf"


@CGI_HEAD_BUG
def test_thttpd_cgi_head() -> None:
    """HEAD on a CGI program returns its header section alone.

    RFC 9110 9.1: "All general-purpose servers MUST support the methods
    GET and HEAD."  RFC 3875 4.3.3: "the server MUST discard the
    message-body when reading the response from the script."
    """
    resp = request(THTTPD_PORT, f"{CGI}?bytes+100", method="HEAD")
    with signature(r"HTTP/1\.0 501 "):
        assert resp.status == 200, resp
    assert resp.rest == b"", resp


def test_thttpd_cgi_unknown() -> None:
    """A CGI program that does not exist is an error, not a hang."""
    resp = request(THTTPD_PORT, "/cgi-bin/nosuch")
    assert resp.status >= 400, resp
    _alive()


def test_thttpd_parallel() -> None:
    """Clients at the same time get their own file, whole."""
    names = [f"{size}.bin" for size in SIZES] * 3
    answers = in_parallel(
        lambda n: request(THTTPD_PORT, f"/f/{n}"), names, CLIENTS
    )
    for name, resp in zip(names, answers):
        check_content(resp, FILES[name])


def test_thttpd_parallel_cgi() -> None:
    """CGI programs run at the same time without mixing their output."""
    sizes = [1000 * i for i in range(1, 5)]
    answers = in_parallel(
        lambda n: request(THTTPD_PORT, f"{CGI}?bytes+{n}"), sizes, len(sizes)
    )
    for size, resp in zip(sizes, answers):
        check_content(resp, content(size))


def test_thttpd_idle() -> None:
    """Silent clients that fill the server are dropped for a new one.

    Kconfig ``THTTPD_IDLE_READ_LIMIT_SEC``: "How many seconds to allow
    for reading the initial request on a new connection."
    """
    socks: List[socket.socket] = []
    try:
        for _ in range(MAX_CONNS):
            socks.append(connect(THTTPD_PORT))
        with connect(THTTPD_PORT, timeout=40) as sock:
            sock.sendall(build("/f/a.txt"))
            check_content(Response(recv_all(sock)), FILES["a.txt"])
    finally:
        for sock in socks:
            sock.close()


def _wait_stall(sock: socket.socket) -> None:
    """Wait until the server cannot send more, as nobody reads.

    :param sock: connected socket
    """
    held, before = 0, -1
    while held != before:
        time.sleep(0.5)
        before = held
        raw = fcntl.ioctl(sock, termios.FIONREAD, b"\0" * 4)
        held = int.from_bytes(raw, sys.byteorder)


def _abort(kind: int) -> None:
    """Open a connection and end it early.

    :param kind: 0 reset at once, 1 close at once, 2 reset within the
     request, 3 close within the request, 4 reset within the response,
     5 close after the request, 6 reset while a CGI program waits to
     send more, 7 close within the request body of a CGI program

    The server resets a client when connections that already ended fill
    its listen queue: that ends the connection early, too.
    """
    data = build("/f/200000.bin")
    if kind == 6:
        data = build(f"{CGI}?bytes+1000000")
    elif kind == 7:
        data = build(f"{CGI}?echo", method="POST", body=content(3000))[:-1000]
    with suppress(ConnectionResetError):
        sock = connect(THTTPD_PORT)
        if kind in (2, 3):
            sock.sendall(data[:12])
        elif kind >= 4:
            sock.sendall(data)
        if kind in (4, 6):
            sock.recv(1000)
        if kind == 6:
            _wait_stall(sock)
        if kind % 2:
            sock.close()
        else:
            reset(sock)


def test_thttpd_abort() -> None:
    """Clients that give up at any point do not stop the server."""
    for kind in range(6):
        _abort(kind)
        _alive()
    in_parallel(_abort, list(range(6)), CLIENTS)
    _alive()


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(6, id="output"),
        pytest.param(7, id="body", marks=CGI_RESET_BUG),
    ],
)
def test_thttpd_cgi_abort(kind: int) -> None:
    """The end of a client ends its CGI program, not the server."""
    settle(lambda: open_conns() == 0, "open connections")
    before = tasks()
    _abort(kind)
    with broken_by("^TimeoutError|threads left"):
        _alive()
        settle(lambda: tasks() <= before, "threads")


def _grow_buffers() -> None:
    """Send the longest request over all connections at a time.

    The server keeps the buffers of a connection for the next one.
    """
    socks: List[socket.socket] = []
    try:
        for _ in range(NODE_CONNS):
            socks.append(connect(THTTPD_PORT))
        for sock in socks:
            sock.sendall(build("/f/" + "n" * 20000))
            recv_all(sock)
    finally:
        for sock in socks:
            sock.close()


def _files_load() -> None:
    """Run good, bad, parallel and aborted requests for files."""
    test_thttpd_parallel()
    for data in (
        *MALFORMED.values(),
        build("/f/missing"),
        build("/f"),
        build("/f/" + "n" * 20000),
        build("/f/a.txt", method="BREW"),
    ):
        exchange(THTTPD_PORT, data)
    for _ in range(3):
        in_parallel(_abort, list(range(6)), CLIENTS)
    _alive()


def _cgi_load() -> None:
    """Run CGI programs that end well."""
    for _ in range(5):
        test_thttpd_cgi_output(1)
    test_thttpd_cgi_post(5000)
    test_thttpd_parallel_cgi()


@pytest.mark.parametrize(
    "load", ["files", pytest.param("cgi", marks=CGI_LEAK_BUG)]
)
def test_thttpd_leak(load: str, net_leak: object) -> None:
    """Good, bad and aborted requests leave nothing behind.

    See :func:`_web_common.no_leak`.
    """
    work = {"files": _files_load, "cgi": _cgi_load}[load]
    _grow_buffers()
    with signature("heap grew"):
        no_leak(work, net_leak)
