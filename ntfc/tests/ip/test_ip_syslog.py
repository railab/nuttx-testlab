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

"""SYSLOG messages in the RFC 5424 format and the SYSLOG file channel.

node0 writes messages with ``logtl`` (``apps/logtl``); the host reads the
RAMLOG with ``dmesg`` and parses every line as an RFC 5424 message.
``dmesg`` prints the whole RAMLOG each time, so every test marks its
messages with a token of its own.

Sources: RFC 5424 (The Syslog Protocol), POSIX.1-2024 ``closelog()``
(``syslog()``, ``setlogmask()``), NuttX ``drivers/syslog/Kconfig``.
"""

import re
import uuid
from typing import Any, Dict, List, Tuple

import pytest

pytestmark = [
    pytest.mark.dep_config(
        "CONFIG_RAMLOG_SYSLOG", "CONFIG_SYSLOG_RFC5424", "CONFIG_TESTLAB_LOGTL"
    ),
    pytest.mark.cmd_check("logtl_main"),
]

NODE = 0
LOGDIR = "/tllog"
LOGFILE = f"{LOGDIR}/log"

# RFC 5424, 6.2.1, Table 1 (Syslog Message Facilities) and Table 2
# (Syslog Message Severities): numerical codes of the facilities and the
# severity levels that POSIX <syslog.h> names.

FACILITIES = {"user": 1}
FACILITIES.update({f"local{i}": 16 + i for i in range(8)})

SEVERITIES = {
    "emerg": 0,
    "alert": 1,
    "crit": 2,
    "err": 3,
    "warning": 4,
    "notice": 5,
    "info": 6,
    "debug": 7,
}

# RFC 5424, 6: "SYSLOG-MSG = HEADER SP STRUCTURED-DATA [SP MSG]",
# "HEADER = PRI VERSION SP TIMESTAMP SP HOSTNAME SP APP-NAME SP PROCID
# SP MSGID", "PRI = "<" PRIVAL ">"", "PRIVAL = 1*3DIGIT ; range 0 ..
# 191", "VERSION = NONZERO-DIGIT 0*2DIGIT"; 6.2.1: "The only time a
# value of "0" follows the "<" is for the Priority value of "0".
# Otherwise, leading "0"s MUST NOT be used."

MESSAGE_RE = re.compile(
    r"<(0|[1-9][0-9]{0,2})>([1-9][0-9]{0,2})"
    r" ([!-~]+) ([!-~]{1,255}) ([!-~]{1,48}) ([!-~]{1,128}) ([!-~]{1,32})"
    r" (-|(?:\[.*\])+)(?: (.*))?",
    re.DOTALL,
)

# RFC 5424, 6: "TIMESTAMP = NILVALUE / FULL-DATE "T" FULL-TIME",
# "TIME-SECFRAC = "." 1*6DIGIT", "TIME-OFFSET = "Z" / TIME-NUMOFFSET".

TIMESTAMP_RE = re.compile(
    r"-|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})"
)


DEFAULT_FACILITY_BUG = (
    "libs/libc/syslog/lib_syslog.c:140: vsyslog() passes the priority to "
    "nx_vsyslog() as given; the default facility that openlog() stores "
    "(lib_openlog.c:78, ol_facility) is never read, so a "
    "message without a facility is written with facility 0 "
    "(drivers/syslog/vsyslog_rfc5424.c:215 prints the priority as "
    "PRIVAL), not with LOG_USER"
)


class KnownBugError(Exception):
    """The node shows exactly the symptom of a known bug."""


def _core() -> Any:
    """Return the NTFC core handler of the node under test.

    :return: ``ProductCore`` for product 0, core 0
    """
    return pytest.products[NODE].core(0)


def _conf(name: str) -> str:
    """Return a configuration value of the node, without quotes.

    :param name: ``CONFIG_`` option
    :return: value
    """
    return str(_core().conf.kv_check(name)).strip('"')


def _token() -> str:
    """Return a token that marks the messages of one test.

    :return: ``tl`` and 6 hexadecimal digits
    """
    return "tl" + uuid.uuid4().hex[:6]


def _run(cmd: str, verdict: str) -> str:
    """Run a command on the node and check its verdict line.

    :param cmd: command line
    :param verdict: text the output must contain, empty for none
    :return: console output
    """
    out = str(
        _core()
        .sendCommandReadUntilPattern(cmd, pattern=r"nsh> ", timeout=30)
        .output
    )
    assert verdict in out, f"{cmd}: {out}"
    return out


def _logged(token: str) -> List[Tuple[int, str, str, str, str]]:
    """Read the RAMLOG and parse the messages of a test.

    Every line with the token must be one RFC 5424 message (see
    :data:`MESSAGE_RE`).

    :param token: token of the test
    :return: PRIVAL, VERSION, HOSTNAME, APP-NAME and MSG of each message
     with the token, sorted
    """
    out = _run("dmesg", "dmesg").split("dmesg", 1)[1]
    found = []
    for line in out.splitlines():
        text = line.strip("\r")
        if token not in text:
            continue
        match = MESSAGE_RE.fullmatch(text)
        assert match, f"not an RFC 5424 message: {text!r}"
        assert TIMESTAMP_RE.fullmatch(match.group(3)), text
        prival = int(match.group(1))
        assert prival <= 191, text
        found.append(
            (
                prival,
                match.group(2),
                match.group(4),
                match.group(5),
                match.group(9),
            )
        )
    return sorted(found)


def _emit(token: str, priorities: List[str]) -> None:
    """Write one message for each priority on the node.

    :param token: token of the test
    :param priorities: ``<facility>.<level>`` names, ``none`` for no
     facility
    """
    for i in range(0, len(priorities), 2):
        pair = priorities[i : i + 2]
        _run(
            f"logtl emit {token} {' '.join(pair)}",
            f"logtl: PASS emit n={len(pair)}",
        )


def test_syslog_message() -> None:
    """A syslog() message is one line with an RFC 5424 message.

    Format of the line: see :func:`_logged`.

    RFC 5424, 6.2.2: "This document uses a VERSION value of "1"."

    6.2.4: "The HOSTNAME field identifies the machine that originally
    sent the syslog message."; the node's host name is
    ``CONFIG_LIBC_HOSTNAME``.

    6.2.5: "The APP-NAME field SHOULD identify the device or application
    that originated the message."; the application is ``logtl``.

    6.2.1: "The Priority value is calculated by first multiplying the
    Facility number by 8 and then adding the numerical value of the
    Severity. [...] a "local use 4" message (Facility=20) with a
    Severity of Notice (Severity=5) would have a Priority value of 165."
    """
    token = _token()
    _emit(token, ["local4.notice"])
    hostname = _conf("CONFIG_LIBC_HOSTNAME")
    assert hostname, "no host name configured"
    expect = (165, "1", hostname, "logtl", f"{token} local4.notice")
    assert _logged(token) == [expect]


def test_syslog_priority() -> None:
    """PRI is the facility times 8 plus the severity of syslog().

    RFC 5424, 6.2.1: "The Priority value is calculated by first
    multiplying the Facility number by 8 and then adding the numerical
    value of the Severity."; Table 1: "1 user-level messages", "16
    local use 0 (local0)" to "23 local use 7 (local7)"; Table 2: "0
    Emergency" to "7 Debug".

    POSIX ``syslog()``: "Values of the priority argument are formed by
    OR'ing together a severity-level value and an optional facility
    value."
    """
    token = _token()
    levels = list(SEVERITIES)
    priorities = [
        f"{facility}.{levels[(i * 3) % 8]}"
        for i, facility in enumerate(FACILITIES)
    ]
    priorities += [f"user.{level}" for level in levels]
    priorities += ["local7.emerg", "local7.debug", "local0.emerg"]
    _emit(token, priorities)
    expect = []
    for priority in priorities:
        facility, level = priority.split(".")
        expect.append(
            (
                FACILITIES[facility] * 8 + SEVERITIES[level],
                f"{token} {priority}",
            )
        )
    got = [(msg[0], msg[4]) for msg in _logged(token)]
    assert got == sorted(expect)


def _messages(
    facility: int, token: str, levels: List[str]
) -> List[Tuple[int, str]]:
    """Return the messages of ``logtl emit <token> none.<level>...``.

    :param facility: numerical code of the facility
    :param token: token of the test
    :param levels: severity levels
    :return: PRIVAL and MSG of each message, sorted
    """
    return sorted(
        (facility * 8 + SEVERITIES[level], f"{token} none.{level}")
        for level in levels
    )


@pytest.mark.xfail(
    strict=True, reason=DEFAULT_FACILITY_BUG, raises=KnownBugError
)
def test_syslog_default_facility() -> None:
    """A message without a facility gets the facility LOG_USER.

    POSIX ``syslog()``: "If no facility value is specified, the current
    default facility value is used." and ``openlog()``: "The initial
    default facility is LOG_USER."

    RFC 5424, 6.2.1, Table 1: "1 user-level messages".
    """
    token = _token()
    levels = ["alert", "warning", "debug"]
    _emit(token, [f"none.{level}" for level in levels])
    got = [(msg[0], msg[4]) for msg in _logged(token)]
    if got == _messages(0, token, levels):
        raise KnownBugError(got)
    assert got == _messages(FACILITIES["user"], token, levels)


@pytest.mark.parametrize(
    "allowed",
    [
        pytest.param(
            ["emerg", "alert", "crit", "err", "warning"], id="upto-warning"
        ),
        pytest.param(["err", "debug"], id="err-and-debug"),
        pytest.param(["emerg"], id="emerg-only"),
    ],
)
def test_syslog_setlogmask(allowed: List[str]) -> None:
    """Only the messages of the priorities in the log mask are logged.

    POSIX ``setlogmask()``: "The setlogmask() function shall set the log
    priority mask for the current process to maskpri and return the
    previous mask. If the maskpri argument is 0, the current log mask is
    not modified. Calls by the current process to syslog() with a
    priority not set in maskpri shall be rejected. The default log mask
    allows all priorities to be logged."

    ``logtl mask`` sets the mask of the named levels, checks the return
    values of ``setlogmask()`` and writes one message of each of the 8
    levels (facility ``LOG_LOCAL1``).

    :param allowed: severity levels in the mask
    """
    token = _token()
    _run(f"logtl mask {token} {' '.join(allowed)}", "logtl: PASS mask")
    got = [(msg[0], msg[4]) for msg in _logged(token)]
    assert got == sorted(
        (FACILITIES["local1"] * 8 + SEVERITIES[level], f"{token} {level}")
        for level in SEVERITIES
        if level in allowed
    )


def _log_files() -> Dict[str, int]:
    """List the log files on the node.

    :return: size by file name
    """
    out = _run(f"ls -l {LOGDIR}", "")
    return {
        name: int(size)
        for size, name in re.findall(
            r"^\s*[-rwx]{10}\s+(\d+)\s.*\s(log\S*)\s*$", out, re.M
        )
    }


def _log_tokens(name: str) -> List[str]:
    """Return the tokens of the messages in a log file, in file order.

    :param name: file name in :data:`LOGDIR`
    :return: tokens, each one once
    """
    out = _run(f"cat {LOGDIR}/{name}", "")
    tokens: List[str] = []
    for token in re.findall(r" (tl[0-9a-f]{6}[a-z]) i=\d+", out):
        if token not in tokens:
            tokens.append(token)
    return tokens


@pytest.mark.dep_config("CONFIG_SYSLOG_FILE", "CONFIG_BUILD_FLAT")
def test_syslog_file_rotation() -> None:
    """The log file is rotated at the size limit, old files are kept.

    NuttX ``drivers/syslog/Kconfig``, ``SYSLOG_FILE_ROTATIONS``: "If
    enabled (set to a non-zero number), the log file size will be
    checked before opening. If it is larger than the specified limit it
    will be "rotated", i.e. the old file will be kept as a backup, and a
    new empty file will be created. The number of rotations specifies
    the number of old log files to keep."

    ``SYSLOG_FILE_SIZE_LIMIT``: "File size limit when the log is rotated
    automatically. If a log file is found larger than this limit, it
    will be rotated."

    ``syslog_file_channel()`` (include/nuttx/syslog/syslog.h): "If the
    file exists, syslog_file_channel() will append new SYSLOG data to
    the end of the file. If it does not, then syslog_file_channel() will
    create the file."

    ``logtl file`` opens the file channel, writes its messages and
    closes the channel.  Two short runs stay in one file; every later
    run finds the file of the long run before it over the limit.
    """
    limit = int(_conf("CONFIG_SYSLOG_FILE_SIZE_LIMIT"))
    keep = int(_conf("CONFIG_SYSLOG_FILE_ROTATIONS"))
    assert keep >= 2, "less than 2 rotations configured"
    if _core().sendCommand("mount", LOGDIR, timeout=10) != 0:
        _core().sendCommand(f"mount -t tmpfs {LOGDIR}", timeout=10)
        assert _core().sendCommand("mount", LOGDIR, timeout=10) == 0
    for name in _log_files():
        _run(f"rm {LOGDIR}/{name}", "")
    base = _token()
    small = 2
    big = limit // 30 + 1

    _run(f"logtl file {LOGFILE} {base}a {small}", "logtl: PASS file")
    _run(f"logtl file {LOGFILE} {base}b {small}", "logtl: PASS file")
    files = _log_files()
    assert list(files) == ["log"] and files["log"] < limit, files
    assert _log_tokens("log") == [f"{base}a", f"{base}b"]

    _run(f"logtl file {LOGFILE} {base}c {big}", "logtl: PASS file")
    files = _log_files()
    assert list(files) == ["log"] and files["log"] > limit, files
    history = [[f"{base}a", f"{base}b", f"{base}c"]]

    for step in "defgh"[: keep + 2]:
        _run(f"logtl file {LOGFILE} {base}{step} {big}", "logtl: PASS file")
        files = _log_files()
        old = history[::-1][:keep]
        assert sorted(files) == sorted(
            ["log"] + [f"log.{i}" for i in range(len(old))]
        ), files
        assert files["log"] > limit, files
        assert _log_tokens("log") == [f"{base}{step}"]
        for i, tokens in enumerate(old):
            assert _log_tokens(f"log.{i}") == tokens, f"log.{i}"
        history.append([f"{base}{step}"])
