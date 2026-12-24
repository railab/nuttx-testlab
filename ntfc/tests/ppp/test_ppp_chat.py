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

"""Chat scripts (``netutils/chat``) against a modem played by the host.

``ppptl chat`` runs one script on the node end of the serial line.  The
script language is the one of chat(8) of the ppp package
(https://github.com/ppp-project/ppp, ``chat/chat.8``), the source of all
quotes; only keywords and escapes that ``netutils/chat`` has are tested.
"""

from threading import Event
from typing import Iterator

import pytest
from _ppp_common import HOST_DEV, KnownBugError, bug, run_chat
from _ppp_peer import Peer

pytestmark = [
    pytest.mark.cmd_check("ppptl_main"),
    pytest.mark.dep_config("CONFIG_NETUTILS_CHAT"),
]


TIMEOUT_BUG = (
    "netutils/chat/chat.c: chat_expect() returns 0 when it leaves its loop "
    "because the time is over, at once for TIMEOUT 0, so the script goes on "
    "as if the expected string had arrived"
)
MATCH_BUG = (
    "netutils/chat/chat.c: chat_expect() drops the character that ends a "
    "partial match instead of comparing it with the start of the string"
)
NO_TERMIN_BUG = (
    "netutils/chat/chat.c: chat_tokenise() clears no_termin for every "
    "character, also for the delimiter after \\c, so \\c works only at the "
    "end of the script"
)
ECHO_BUG = (
    "netutils/chat/chat.c: chat_line_run() compares the argument of ECHO, "
    'which has the line terminator appended, with "ON" and sets echo if '
    "they differ: every argument enables echoing"
)
ABORT_BUG = "netutils/chat/chat.c: chat_line_run() ignores CHAT_COMMAND_ABORT"


@pytest.fixture
def modem() -> Iterator[Peer]:
    """Open the host end of the line.

    :return: the line
    """
    peer = Peer(HOST_DEV)
    try:
        yield peer
    finally:
        peer.close()


def answers(modem: Peer, *dialog: bytes) -> None:
    """Play the modem.

    :param modem: the line
    :param dialog: alternately what to wait for and what to send
    """
    pos = 0
    for want, answer in zip(dialog[::2], dialog[1::2]):
        pos = modem.text(want, pos)
        if pos < 0:
            return
        modem.write(answer)


def sent(modem: Peer) -> bytes:
    """Return what the node sent.

    :param modem: the line
    :return: octets
    """
    with modem.lock:
        return bytes(modem.wire)


def test_chat_dialog(modem: Peer) -> None:
    """Each string is sent after the expected one arrived.

    "A script consists of one or more "expect-send" pairs of strings,
    separated by spaces".  "A carriage return is normally sent following
    the reply string."

    :param modem: the line
    """
    ok, _, out = run_chat(
        '"" ATZ OK ATD*99# CONNECT ""',
        lambda _: answers(
            modem,
            b"ATZ\r",
            b"ATZ\r\r\nOK\r\n",
            b"ATD*99#\r",
            b"\r\nCONNECT 115200\r\n",
        ),
    )
    assert ok, out
    assert modem.text(b"ATD*99#\r", 0, 2) >= 0
    assert sent(modem).split() == [b"ATZ", b"ATD*99#"]


def test_chat_timeout(modem: Peer) -> None:
    """Without the expected string the script fails and sends no more.

    "If the string is not received within the time limit then the reply
    string is not sent."  "A failed script will cause the chat program to
    terminate with a non-zero error code."

    :param modem: the line
    """
    ok, seconds, out = run_chat(
        '"" ATZ OK ATD',
        lambda _: answers(modem, b"ATZ\r", b"ERROR\r\n"),
        "-t 3",
    )
    assert not ok, out
    assert seconds >= 3
    assert sent(modem).split() == [b"ATZ"], sent(modem)


def test_chat_timeout_keyword(modem: Peer) -> None:
    """TIMEOUT replaces the default time limit.

    "Sets the timeout in seconds to the value of the following word."

    :param modem: the line
    """
    ok, seconds, out = run_chat(
        'TIMEOUT 2 "" ATZ OK ATD',
        lambda _: answers(modem, b"ATZ\r", b""),
        "-t 30",
    )
    assert not ok, out
    assert 2 <= seconds < 20


@bug(TIMEOUT_BUG)
def test_chat_timeout_zero(modem: Peer) -> None:
    """TIMEOUT 0 stands for the default time limit.

    "A value of 0 resets the timeout to the default (45 seconds)."  "If
    the string is not received within the time limit then the reply string
    is not sent."

    :param modem: the line
    """
    early = []

    def late(_: Event) -> None:
        pos = modem.text(b"ATZ\r")
        early.append(modem.text(b"ATD\r", max(pos, 0), 3) >= 0)
        modem.write(b"\r\nOK\r\n")

    ok, _, out = run_chat('TIMEOUT 0 "" ATZ OK ATD', late)
    if early == [True]:
        raise KnownBugError("reply sent without the expected string")
    assert ok, out
    assert modem.text(b"ATD\r", 0, 2) >= 0


@pytest.mark.parametrize(
    "answer",
    [
        b"\r\nCONNECT\r\n",
        b"xxCONNECTxx",
        pytest.param(b"CONCONNECT\r\n", marks=bug(MATCH_BUG)),
    ],
    ids=["line", "inside", "prefix"],
)
def test_chat_match(modem: Peer, answer: bytes) -> None:
    """The expected string is found wherever it is in the input.

    "To help correct for characters which may be corrupted during the
    initial sequence, look for the string "ogin:" rather than "login:"."

    :param modem: the line
    :param answer: input that contains the expected string
    """
    ok, _, out = run_chat(
        '"" ATD CONNECT LOGIN',
        lambda _: answers(modem, b"ATD\r", answer),
        "-t 3",
    )
    if not ok and answer.startswith(b"CON"):
        raise KnownBugError(f"CONNECT not found in {answer!r}")
    assert ok, out
    assert modem.text(b"LOGIN\r", 0, 2) >= 0


@pytest.mark.parametrize(
    "text, middle",
    [
        (r'"" HELLO\c', False),
        pytest.param(r'"" HELLO\c OK BYE\c', True, marks=bug(NO_TERMIN_BUG)),
    ],
    ids=["last", "middle"],
)
def test_chat_no_terminator(modem: Peer, text: str, middle: bool) -> None:
    r"""\c suppresses the line terminator.

    "Suppresses the newline at the end of the reply string.  [...] For
    example, the sequence hello\c will simply send the characters h, e, l,
    l, o."

    :param modem: the line
    :param text: script
    :param middle: the first string is not the last one
    """
    ok, _, out = run_chat(
        text, lambda _: answers(modem, b"HELLO", b"\r\nOK\r\n")
    )
    assert ok, out
    want = b"HELLOBYE" if middle else b"HELLO"
    assert modem.text(want[-3:], 0, 2) >= 0
    if middle and sent(modem) == b"HELLO\r\nBYE":
        raise KnownBugError("line terminator sent")
    assert sent(modem) == want


def test_chat_quotes_and_escapes(modem: Peer) -> None:
    r"""Quoted spaces and escape sequences.

    "''  Expects or sends a null string.  [...] This sequence may either
    be a pair of apostrophe or quote characters."  "\r  Send or expect a
    carriage return."  "\n  Send a newline or linefeed character."
    "\\  Send or expect a backslash character."

    :param modem: the line
    """
    ok, _, out = run_chat(
        r'"" "HI TIM" "GO ON" a\\b\rc\nd OK\r\n ""',
        lambda _: answers(
            modem, b"HI TIM\r", b"GO ON\r\n", b"a\\b\rc\nd\r", b"OK\r\n"
        ),
    )
    assert ok, out
    assert modem.text(b"d\r\n\r", 0, 2) >= 0
    assert sent(modem).startswith(b"HI TIM\r\na\\b\rc\nd\r\n")


@pytest.mark.parametrize(
    "state", ["ON", pytest.param("OFF", marks=bug(ECHO_BUG))]
)
def test_chat_echo(modem: Peer, state: str) -> None:
    """ECHO turns the display of the modem's output on or off.

    "The "expect-send" pair ECHO ON enables echoing, and ECHO OFF disables
    it."

    :param modem: the line
    :param state: argument of ECHO
    """
    ok, _, out = run_chat(
        f'ECHO {state} "" ATZ OK ""',
        lambda _: answers(modem, b"ATZ\r", b"\r\nmodem7 OK\r\n"),
        "-t 5" if state == "ON" else "-t 5 -e",
    )
    assert ok, out
    if state == "OFF" and "modem7" in out:
        raise KnownBugError("ECHO OFF turned echoing on")
    assert ("modem7" in out) == (state == "ON"), out


def test_chat_say(modem: Peer) -> None:
    """SAY prints its string on the terminal, not to the modem.

    "The SAY directive allows the script to send strings to the user at
    the terminal via standard error."

    :param modem: the line
    """
    ok, _, out = run_chat(
        'SAY "Dialling now" "" ATZ', lambda _: answers(modem, b"ATZ\r", b"")
    )
    assert ok, out
    assert "Dialling now" in out
    assert modem.text(b"ATZ\r", 0, 2) >= 0
    assert sent(modem).split() == [b"ATZ"], sent(modem)


@bug(ABORT_BUG)
def test_chat_abort(modem: Peer) -> None:
    """An ABORT string ends the script at once.

    "The script will then fail because it found a match to the abort
    string."

    :param modem: the line
    """
    ok, seconds, out = run_chat(
        'ABORT BUSY "" ATD CONNECT ""',
        lambda _: answers(modem, b"ATD\r", b"\r\nBUSY\r\n"),
        "-t 15",
    )
    assert not ok, out
    if seconds >= 15:
        raise KnownBugError("script went on after BUSY")
