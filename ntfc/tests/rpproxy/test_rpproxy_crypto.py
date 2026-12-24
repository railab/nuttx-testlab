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

"""RPMsg crypto proxy tests.

Node 1 has no software algorithms and sends its ``/dev/crypto`` requests
(``cryptotl -r``, a session on a ``CRYPTOCAP_F_REMOTE`` driver) to node
0, which runs them in its software driver.

The known answers are the CBC (F.2) example vectors of NIST SP 800-38A,
the SHA-256 "abc" example of FIPS 180-2 (B.1) and HMAC-SHA-256 test case
2 of RFC 4231.
"""

import re
from typing import List

import pytest
from _rpmsg_common import run

VERDICT_RE = r"cryptotl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"

PLAIN = (
    "6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51"
    "30c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710"
)
CIPHERS = {
    "cbc128": (
        "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2"
        "73bed6b8e3c1743b7116e69e222295163ff1caa1681fac09120eca307586e1a7"
    ),
    "cbc192": (
        "4f021db243bc633d7178183a9fa071e8b4d9ada9ad7dedf4e5e738763f69145a"
        "571b242012fb7ae07fa9baac3df102e008b0e27988598881d920a9e64f5615cd"
    ),
    "cbc256": (
        "f58c4c04d6e5f1ba779eabfb5f7bfbd69cfc4e967edb808d679f777bc6702c7d"
        "39f23369a9d9bacfa530e26304231461b2eb05e2c39be9fcda6c19078c6a9d1b"
    ),
}
PARTIAL_BLOCK_BUG = (
    "crypto/cryptosoft.c: swcr_encdec() encrypts a trailing partial CBC "
    "block (buflen = MIN(i, blocksize)) and reports success; the server "
    "of the proxy runs this driver"
)

SHA256_ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
HMAC256_TC2 = (
    "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
)


def _cryptotl(args: str) -> str:
    """Run ``cryptotl -r`` on node 1.

    :param args: arguments
    :return: output up to the prompt
    """
    out = run(1, f"cryptotl -r {args}", timeout=60)
    found = re.search(VERDICT_RE, out)
    assert found and found.group(1) == "PASS", out
    return out


def _values(out: str, key: str) -> List[str]:
    """Return the values printed as ``cryptotl: <key>=``.

    :param out: command output
    :param key: value name
    :return: values in order
    """
    return re.findall(rf"cryptotl: {key}=([0-9a-z-]*)", out)


@pytest.mark.parametrize("name", CIPHERS)
def test_rpproxy_crypto_cbc(proxies: None, name: str) -> None:
    """Encrypt and decrypt the example blocks on the other core.

    SP 800-38A appendix F.2.
    """
    assert _values(_cryptotl(f"kat {name} enc"), "out") == [CIPHERS[name]]
    assert _values(_cryptotl(f"kat {name} dec"), "out") == [PLAIN]


def test_rpproxy_crypto_cbc_chaining(proxies: None) -> None:
    """Pass the vector one block per request, the IV only in the first.

    ``cryptodev.h``: with ``COP_FLAG_UPDATE`` "only the iv initialized
    for the first time will be used, and the subsequent iv will be saved
    in the driver"; SP 800-38A 6.2.
    """
    out = _cryptotl("kat cbc128 enc 16")
    assert _values(out, "out") == [CIPHERS["cbc128"]]
    out = _cryptotl("kat cbc128 dec 16")
    assert _values(out, "out") == [PLAIN]


def test_rpproxy_crypto_interleaved_sessions(proxies: None) -> None:
    """Keep three remote sessions open and use them in turn.

    SP 800-38A F.2.1, F.2.3 and F.2.5: each stream continues with its own
    key and chaining value.
    """
    out = _cryptotl("interleave")
    for name in CIPHERS:
        assert _values(out, name) == [CIPHERS[name]], out


def test_rpproxy_crypto_session_churn(proxies: None) -> None:
    """Create and free more sessions than the client has slots for.

    ``drivers/crypto/Kconfig``, CRYPTO_RPMSG_SESSIONS_NUM (8 slots): "Set
    this to the maximum number of concurrent crypto sessions"; freed
    sessions give their slot back (Linux: freeing a transform releases
    its resources).
    """
    out = _cryptotl("sessions 100")
    assert _values(out, "out") == [CIPHERS["cbc128"]], out


def test_rpproxy_crypto_parallel(proxies: None) -> None:
    """Four threads with their own key use the remote driver at once.

    SP 800-38A F.2 and F.5: every thread gets the answer of its own
    request.
    """
    out = _cryptotl("threads 50")
    assert _values(out, "errors") == ["0"], out
    for name in CIPHERS:
        assert _values(out, name) == [CIPHERS[name]], out


@pytest.mark.parametrize("size", [1024, 4096, 65536])
def test_rpproxy_crypto_large(proxies: None, size: int) -> None:
    """Encrypt a buffer larger than an rpmsg buffer.

    ``/dev/crypto`` puts no rpmsg limit on a request (Linux crypto API);
    SP 800-38A 6.2: one request and 1 KiB requests give the same
    ciphertext, which starts as F.2.1 does.
    """
    out = _cryptotl(f"big {size}")
    assert _values(out, "chain") == ["same"], out
    assert _values(out, "roundtrip") == ["same"], out
    assert _values(out, "out") == [CIPHERS["cbc128"]], out


@pytest.mark.parametrize(
    "name, want", [("sha256", SHA256_ABC), ("hmac256", HMAC256_TC2)]
)
def test_rpproxy_crypto_digest(proxies: None, name: str, want: str) -> None:
    """Hash on the other core, the data fed in two requests.

    FIPS 180-2 B.1; RFC 4231 4.3.
    """
    out = _cryptotl(f"hash {name}")
    assert _values(out, "out") == [want], out


def test_rpproxy_crypto_one_session_both_ways(proxies: None) -> None:
    """Encrypt and decrypt in the same remote session.

    ``cryptodev.h``: ``crypt_op.op`` is ``COP_ENCRYPT`` or
    ``COP_DECRYPT`` for each request. SP 800-38A F.2.1, F.2.2.
    """
    out = _cryptotl("bothways")
    assert _values(out, "enc") == [CIPHERS["cbc128"]], out
    assert _values(out, "out") == [PLAIN], out


def test_rpproxy_crypto_invalid_request(proxies: None) -> None:
    """Refuse a 120 bit key, then keep working.

    FIPS 197 keys are 128, 192 or 256 bits. SP 800-38A F.2.1.
    """
    out = _cryptotl("bad")
    assert int(_values(out, "key15")[0]) < 0, out
    assert _values(out, "out") == [CIPHERS["cbc128"]], out


@pytest.mark.xfail(strict=True, reason=PARTIAL_BLOCK_BUG)
def test_rpproxy_crypto_partial_block(proxies: None) -> None:
    """Encrypt 15 bytes with AES-CBC.

    SP 800-38A 5.2: "For the ECB and CBC modes, the total number of bits
    in the plaintext must be a multiple of the block size".
    """
    out = _cryptotl("bad")
    assert int(_values(out, "len15")[0]) < 0, out
