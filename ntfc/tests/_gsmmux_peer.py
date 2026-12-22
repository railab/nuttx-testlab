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

"""Host side of a 3GPP TS 27.010 basic option multiplexer.

The host is the initiator, the node the responder (clause 5.2.1.2).
Frames: ``F9 address control length [length] information FCS F9``
(clause 5.2.6); control channel messages: ``type length values``
(clause 5.4.6.1).
"""

import threading
import time
from typing import List, NamedTuple, Optional, Tuple

import serial

FLAG = 0xF9

# Control field with the P/F bit clear (table 2)

SABM = 0x2F
UA = 0x63
DM = 0x0F
DISC = 0x43
UIH = 0xEF
UI = 0x03
PF = 0x10

# Message type octets with EA set and C/R clear (clause 5.4.6.3)

PN = 0x81
PSC = 0x41
CLD = 0xC1
TEST = 0x21
FCON = 0xA1
FCOFF = 0x61
MSC = 0xE1
NSC = 0x11
RPN = 0x91
RLS = 0x51
SNC = 0xD1
MSG_CR = 0x02

#: V.24 signals octet of MSC: EA, RTC, RTR, DV (figure 10)
V24_READY = 0x8D

#: FC bit of the V.24 signals octet
V24_FC = 0x02


def _crc(data: bytes) -> int:
    """Return the CRC register after ``data``, preset to all ones.

    Generator x8 + x2 + x + 1, least significant bit first.

    :param data: protected octets
    :return: register value
    """
    reg = 0xFF
    for byte in data:
        reg ^= byte
        for _ in range(8):
            reg = (reg >> 1) ^ (0xE0 if reg & 1 else 0)
    return reg


def fcs(data: bytes) -> int:
    """Return the FCS of ``data``: the ones complement of the CRC.

    :param data: protected octets
    :return: FCS octet
    """
    return 0xFF - _crc(data)


# Clause 5.2.1.6: the receiver's remainder over data and FCS is 1111 0011,
# 0xCF with the first transmitted bit in bit 0.

assert _crc(b"\x03\x3f\x01" + bytes([fcs(b"\x03\x3f\x01")])) == 0xCF


def address(dlci: int, cr: int, ea: int = 1) -> int:
    """Return an address octet.

    :param dlci: data link connection identifier
    :param cr: command/response bit
    :param ea: extension bit
    :return: octet
    """
    return dlci << 2 | cr << 1 | ea


def frame(
    dlci: int,
    ctrl: int,
    info: bytes = b"",
    *,
    cr: int = 1,
    long_length: bool = False,
    ea: int = 1,
    fcs_info: Optional[bool] = None,
    fcs_error: int = 0,
) -> bytes:
    """Encode one basic option frame with both flags.

    :param dlci: DLCI
    :param ctrl: control field including the P/F bit
    :param info: information field
    :param cr: C/R bit of the address field
    :param long_length: use the two-octet length indicator
    :param ea: EA bit of the address octet
    :param fcs_info: include the information field in the FCS; default:
        for every frame but UIH (clause 5.2.1.6)
    :param fcs_error: value XORed into the FCS
    :return: frame octets
    """
    size = len(info)
    if long_length or size > 127:
        length = bytes([(size << 1) & 0xFE, size >> 7])
    else:
        length = bytes([size << 1 | 1])
    head = bytes([address(dlci, cr, ea), ctrl]) + length
    if fcs_info is None:
        fcs_info = ctrl & ~PF != UIH
    check = fcs(head + info if fcs_info else head) ^ fcs_error
    return bytes([FLAG]) + head + info + bytes([check, FLAG])


def message(mtype: int, value: bytes = b"", command: bool = True) -> bytes:
    """Encode one control channel message.

    :param mtype: type octet with C/R clear
    :param value: value octets
    :param command: set the C/R bit
    :return: message octets
    """
    cr = MSG_CR if command else 0
    return bytes([mtype | cr, len(value) << 1 | 1]) + value


def msc_value(dlci: int, signals: int = V24_READY) -> bytes:
    """Return the value octets of an MSC message.

    :param dlci: DLCI the signals belong to
    :param signals: V.24 signals octet
    :return: DLCI octet and signals octet
    """
    return bytes([address(dlci, 1), signals])


class Frame(NamedTuple):
    """One received frame."""

    dlci: int
    cr: int
    ctrl: int
    pf: int
    info: bytes
    fcs_ok: bool
    closed: bool


class Peer:
    """The initiator end of the line; a thread drains the port."""

    def __init__(self, device: str) -> None:
        """Open the port.

        :param device: host serial device
        """
        self.port = serial.Serial(device, 115200, timeout=0.3)
        while self.port.read(4096):
            pass
        self.port.timeout = 0.05
        self.buf = bytearray()
        self.lock = threading.Condition()
        self.stop = threading.Event()
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()

    def _drain(self) -> None:
        """Move everything the port receives into the buffer."""
        while not self.stop.is_set():
            data = self.port.read(max(1, self.port.in_waiting))
            if data:
                with self.lock:
                    self.buf += data
                    self.lock.notify_all()

    def close(self) -> None:
        """Stop the reader and close the port."""
        self.stop.set()
        self.reader.join()
        self.port.close()

    def write(self, data: bytes) -> None:
        """Send raw octets.

        :param data: octets
        """
        self.port.write(data)
        self.port.flush()

    def send(
        self, dlci: int, ctrl: int, info: bytes = b"", **kwargs: int
    ) -> None:
        """Send one frame, see :func:`frame`.

        :param dlci: DLCI
        :param ctrl: control field
        :param info: information field
        """
        self.write(frame(dlci, ctrl, info, **kwargs))

    def _parse(self) -> Tuple[Optional[Frame], int]:
        """Parse the first frame of the buffer.

        :return: (frame or None, octets used)
        """
        buf = self.buf
        pos = 0
        while pos < len(buf) and buf[pos] == FLAG:
            pos += 1
        if len(buf) < pos + 3:
            return None, 0
        head = 3 if buf[pos + 2] & 1 else 4
        if len(buf) < pos + head:
            return None, 0
        size = buf[pos + 2] >> 1
        if head == 4:
            size |= buf[pos + 3] << 7
        end = pos + head + size
        if len(buf) < end + 2:
            return None, 0
        addr, ctrl = buf[pos], buf[pos + 1]
        info = bytes(buf[pos + head : end])
        covered = bytes(buf[pos : pos + head])
        if ctrl & ~PF != UIH:
            covered += info
        got = Frame(
            addr >> 2,
            (addr >> 1) & 1,
            ctrl & ~PF,
            (ctrl & PF) >> 4,
            info,
            buf[end] == fcs(covered),
            buf[end + 1] == FLAG,
        )
        return got, end + 2

    def recv(self, timeout: float = 2.0) -> Optional[Frame]:
        """Return the next frame.

        :param timeout: seconds to wait
        :return: frame, None on timeout
        """
        end = time.monotonic() + timeout
        with self.lock:
            while True:
                got, used = self._parse()
                if got:
                    del self.buf[:used]
                    assert got.fcs_ok and got.closed, f"bad frame {got}"
                    return got
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.lock.wait(left)

    def collect(self, seconds: float = 1.0) -> List[Frame]:
        """Return all frames that arrive within ``seconds``.

        :param seconds: time to listen
        :return: frames
        """
        end = time.monotonic() + seconds
        frames = []
        while time.monotonic() < end:
            got = self.recv(max(0.0, end - time.monotonic()))
            if got:
                frames.append(got)
        return frames

    def response(self, dlci: int, timeout: float = 2.0) -> Optional[Frame]:
        """Return the next SABM, UA, DM or DISC frame of a DLC.

        :param dlci: DLCI
        :param timeout: seconds to wait
        :return: frame, None on timeout
        """
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = self.recv(end - time.monotonic())
            if got and got.dlci == dlci and got.ctrl not in (UI, UIH):
                return got
        return None

    def command(self, mtype: int, value: bytes = b"") -> None:
        """Send a control channel command in a UIH frame on DLCI 0.

        :param mtype: type octet with C/R clear
        :param value: value octets
        """
        self.send(0, UIH, message(mtype, value))

    def messages(self, seconds: float = 1.0) -> List[Tuple[int, bytes]]:
        """Return the control channel messages that arrive.

        :param seconds: time to listen
        :return: (type octet, value octets) of each message
        """
        found = []
        for got in self.collect(seconds):
            if got.dlci != 0 or got.ctrl not in (UI, UIH):
                continue
            data = got.info
            while len(data) >= 2:
                size = data[1] >> 1
                found.append((data[0], data[2 : 2 + size]))
                data = data[2 + size :]
        return found

    def establish(self, dlci: int) -> None:
        """Establish a DLC; send its MSC if it is a data DLC.

        :param dlci: DLCI
        """
        self.send(dlci, SABM | PF)
        got = self.response(dlci)
        assert got and got.ctrl == UA, f"no UA on DLCI {dlci}: {got}"
        if dlci:
            self.command(MSC, msc_value(dlci))
            self.messages(0.3)

    def data(self, dlci: int, seconds: float = 1.0) -> bytes:
        """Return the information of the UIH frames of a DLC.

        :param dlci: DLCI
        :param seconds: time to listen
        :return: concatenated information fields
        """
        return b"".join(
            f.info for f in self.collect(seconds) if f.dlci == dlci
        )
