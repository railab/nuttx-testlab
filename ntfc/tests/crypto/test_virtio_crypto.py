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

"""virtio crypto device tests.

QEMU's built-in cryptodev backend offers the CIPHER and AKCIPHER
services.  ``cryptotl`` (``apps/cryptotl``) sends the requests through
``/dev/crypto``; QEMU's cryptodev counters (QMP ``query-stats``) show
which of them the device served.

The known answers are the CBC (F.2) and CTR (F.5) example vectors of
NIST SP 800-38A, the SHA-256 "abc" example of FIPS 180-2 (B.1) and
HMAC-SHA-256 test case 2 of RFC 4231.
"""

import re
from typing import Dict, Iterator, List

import pytest
from _qmp import Qmp

TIMEOUT = 60
VERDICT_RE = r"cryptotl: (PASS|FAIL)[^\r\n]*(?=[\r\n])"
BLOCK = 16

CBC128 = (
    "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2"
    "73bed6b8e3c1743b7116e69e222295163ff1caa1681fac09120eca307586e1a7"
)
CBC192 = (
    "4f021db243bc633d7178183a9fa071e8b4d9ada9ad7dedf4e5e738763f69145a"
    "571b242012fb7ae07fa9baac3df102e008b0e27988598881d920a9e64f5615cd"
)
CBC256 = (
    "f58c4c04d6e5f1ba779eabfb5f7bfbd69cfc4e967edb808d679f777bc6702c7d"
    "39f23369a9d9bacfa530e26304231461b2eb05e2c39be9fcda6c19078c6a9d1b"
)
CTR128 = (
    "874d6191b620e3261bef6864990db6ce9806f66b7970fdff8617187bb9fffdff"
    "5ae4df3edbd5d35e5b4f09020db03eab1e031dda2fbe03d1792170a0f3009cee"
)
CTR192 = (
    "1abc932417521ca24f2b0459fe7e6e0b090339ec0aa6faefd5ccc2c6f4ce8e94"
    "1e36b26bd1ebc670d1bd1d665620abf74f78a7f6d29809585a97daec58c6b050"
)
CTR256 = (
    "601ec313775789a5b7a7f504bbf3d228f443e3ca4d62b59aca84e990cacaf5c5"
    "2b0930daa23de94ce87017ba2d84988ddfc9c58db67aada613c2dd08457941a6"
)
PLAIN = (
    "6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51"
    "30c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710"
)
CIPHERS = {
    "cbc128": CBC128,
    "cbc192": CBC192,
    "cbc256": CBC256,
    "ctr128": CTR128,
    "ctr192": CTR192,
    "ctr256": CTR256,
}

MAX_SIZE_BUG = (
    "drivers/virtio/virtio-crypto.c: virtio_crypto_probe() reads the "
    "device's max_size and virtio_crypto_process_endec() never checks a "
    "request against it (VIRTIO 1.3: the driver 'MUST guarantee that the "
    "size of each crypto request's content is within the max_size'); a "
    "512 KiB request makes QEMU stop the device with 'virtio-crypto too "
    "big length' and the caller waits for ever"
)

DIRECTION_BUG = (
    "drivers/virtio/virtio-crypto.c: virtio_crypto_newsession() creates "
    "the device session with the direction of session_op.op, and the "
    "device applies that direction to every request, so a COP_DECRYPT "
    "request in an encrypt session encrypts and reports success"
)


@pytest.fixture(scope="module")
def qmp() -> Iterator[Qmp]:
    """Connect to the product's QMP server.

    :return: QMP client
    """
    args = str(pytest.product.core(0).conf.exec_args)
    found = re.search(r"-qmp\s+unix:([^,\s]+)", args)
    assert found, args
    client = Qmp(found.group(1))
    yield client
    client.close()


def _stats(qmp: Qmp) -> Dict[str, int]:
    """Return the counters of the cryptodev backend.

    :param qmp: QMP client
    :return: counter values by name
    """
    ret = qmp.cmd("query-stats", target="cryptodev")
    assert ret, "no cryptodev statistics"
    return {stat["name"]: stat["value"] for stat in ret[0]["stats"]}


def _served(before: Dict[str, int], after: Dict[str, int]) -> Dict[str, int]:
    """Return how far the symmetric counters moved.

    :param before: counters before
    :param after: counters after
    :return: deltas by name
    """
    return {
        name: after[name] - before[name]
        for name in after
        if name.startswith("sym-")
    }


def _cryptotl(args: str) -> str:
    """Run ``cryptotl`` on the node.

    :param args: arguments
    :return: output up to the verdict line
    """
    ret = pytest.product.core(0).sendCommandReadUntilPattern(
        f"cryptotl {args}", pattern=VERDICT_RE, timeout=TIMEOUT
    )
    return str(ret.output)


def _passed(out: str) -> None:
    """Check the verdict line.

    :param out: command output
    """
    found = re.search(VERDICT_RE, out)
    assert found and found.group(1) == "PASS", out


def _values(out: str, key: str) -> List[str]:
    """Return the values printed as ``cryptotl: <key>=``.

    :param out: command output
    :param key: value name
    :return: values in order
    """
    return re.findall(rf"cryptotl: {key}=([0-9a-z-]*)", out)


@pytest.mark.parametrize("name", CIPHERS)
def test_virtio_crypto_encrypt(qmp: Qmp, name: str) -> None:
    """Encrypt the four example blocks on the device.

    SP 800-38A appendix F: "F.2 CBC Example Vectors", "F.5 CTR Example
    Vectors".  VIRTIO 1.3, crypto device: the CIPHER service's
    AES_CBC and AES_CTR algorithms.
    """
    before = _stats(qmp)
    out = _cryptotl(f"kat {name} enc")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "out") == [CIPHERS[name]], out
    assert served["sym-encrypt-bytes"] == 4 * BLOCK, served


@pytest.mark.parametrize("name", CIPHERS)
def test_virtio_crypto_decrypt(qmp: Qmp, name: str) -> None:
    """Decrypt the example ciphertext on the device.

    SP 800-38A appendix F, the ``Decrypt`` examples of F.2 and F.5.
    """
    before = _stats(qmp)
    out = _cryptotl(f"kat {name} dec")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "out") == [PLAIN], out
    assert served["sym-decrypt-bytes"] == 4 * BLOCK, served


@pytest.mark.parametrize(
    "name, direction, want",
    [
        ("cbc128", "enc", CBC128),
        ("cbc128", "dec", PLAIN),
        ("cbc256", "enc", CBC256),
        ("cbc256", "dec", PLAIN),
    ],
)
def test_virtio_crypto_cbc_chaining(
    qmp: Qmp, name: str, direction: str, want: str
) -> None:
    """Pass the vector one block per request, the IV only in the first.

    ``cryptodev.h``: with ``COP_FLAG_UPDATE`` "only the iv initialized
    for the first time will be used, and the subsequent iv will be saved
    in the driver"; SP 800-38A 6.2 chains each block to the ciphertext of
    the one before it.
    """
    before = _stats(qmp)
    out = _cryptotl(f"kat {name} {direction} {BLOCK}")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "out") == [want], out
    op = "encrypt" if direction == "enc" else "decrypt"
    assert served[f"sym-{op}-ops"] >= 4, served


@pytest.mark.parametrize("direction", ["enc", "dec"])
def test_virtio_crypto_in_place(direction: str) -> None:
    """Use one buffer as source and destination.

    SP 800-38A F.2.1 and F.2.2; Linux crypto API requests allow the same
    scatterlist as source and destination.
    """
    out = _cryptotl(f"kat cbc128 {direction} inplace")
    _passed(out)
    assert _values(out, "out") == [CBC128 if direction == "enc" else PLAIN]


def test_virtio_crypto_interleaved_sessions() -> None:
    """Keep three sessions open and use them block by block in turn.

    SP 800-38A F.2.1, F.2.3 and F.2.5.  VIRTIO 1.3, session mode: the
    session keeps the algorithm and key, so each stream continues with
    its own key and chaining value.
    """
    out = _cryptotl("interleave")
    _passed(out)
    for name in ("cbc128", "cbc192", "cbc256"):
        assert _values(out, name) == [CIPHERS[name]], out


def test_virtio_crypto_session_churn(qmp: Qmp) -> None:
    """Create, use and destroy 600 sessions in turn.

    VIRTIO 1.3, session operation: a destroyed session is released by the
    device ("destroy session"); QEMU's backend holds 256 sessions at
    most, so a session that is not destroyed makes a later create fail
    ("VIRTIO_CRYPTO_NOSPC: no free session ID").
    """
    before = _stats(qmp)
    out = _cryptotl("sessions 600")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "out") == [CBC128], out
    assert served["sym-encrypt-ops"] == 600, served


def test_virtio_crypto_parallel(qmp: Qmp) -> None:
    """Four threads with their own key and mode use the device at once.

    SP 800-38A F.2.1, F.2.3, F.2.5 and F.5.1: every thread gets the
    answer of its own request.
    """
    before = _stats(qmp)
    out = _cryptotl("threads 100")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "errors") == ["0"], out
    for name in ("cbc128", "cbc192", "cbc256", "ctr128"):
        assert _values(out, name) == [CIPHERS[name]], out
    assert served["sym-encrypt-ops"] == 400, served


@pytest.mark.xfail(strict=True, reason=DIRECTION_BUG)
def test_virtio_crypto_one_session_both_ways(qmp: Qmp) -> None:
    """Encrypt and decrypt in the same session.

    ``cryptodev.h``: ``crypt_op.op`` is ``COP_ENCRYPT`` or
    ``COP_DECRYPT`` for each request; in Linux ``/dev/crypto`` a session
    holds algorithm and key and serves both.  SP 800-38A F.2.1, F.2.2.
    """
    before = _stats(qmp)
    out = _cryptotl("bothways")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert served["sym-encrypt-bytes"] + served["sym-decrypt-bytes"] == 128
    assert _values(out, "enc") == [CBC128], out
    assert _values(out, "out") == [PLAIN], out


@pytest.mark.parametrize(
    "size",
    [
        4096,
        65536,
        pytest.param(524288, marks=pytest.mark.skip(reason=MAX_SIZE_BUG)),
    ],
)
def test_virtio_crypto_large(qmp: Qmp, size: int) -> None:
    """Encrypt a large buffer in one request and in 1 KiB requests.

    SP 800-38A 6.2: CBC chains the blocks whatever the request size, so
    both give the same ciphertext, which starts as F.2.1 does and
    decrypts to the plaintext.
    """
    before = _stats(qmp)
    out = _cryptotl(f"big {size}")
    served = _served(before, _stats(qmp))
    _passed(out)
    assert _values(out, "chain") == ["same"], out
    assert _values(out, "roundtrip") == ["same"], out
    assert _values(out, "out") == [CBC128], out
    assert served["sym-encrypt-bytes"] == 2 * size, served
    assert served["sym-decrypt-bytes"] == size, served


def test_virtio_crypto_invalid_request() -> None:
    """Refuse a 120 bit key and a partial block, then keep working.

    FIPS 197 keys are 128, 192 or 256 bits.  SP 800-38A 5.2: "For the
    ECB and CBC modes, the total number of bits in the plaintext must be
    a multiple of the block size".
    """
    out = _cryptotl("bad")
    _passed(out)
    assert int(_values(out, "key15")[0]) < 0, out
    assert int(_values(out, "len15")[0]) < 0, out
    assert _values(out, "out") == [CBC128], out


@pytest.mark.parametrize("name", ["sha256", "hmac256"])
def test_virtio_crypto_unoffered_service(name: str) -> None:
    """Ask for a digest the device does not offer, then encrypt.

    VIRTIO 1.3: "The driver MUST read crypto_services field to discover
    which services the device is able to offer."  QEMU's backend offers
    CIPHER and AKCIPHER, and no other driver is configured, so the
    request fails; the device keeps serving.  SP 800-38A F.2.1.
    """
    out = _cryptotl(f"hash {name}")
    found = re.search(VERDICT_RE, out)
    assert found and found.group(1) == "FAIL", out
    out = _cryptotl("kat cbc128 enc")
    _passed(out)
    assert _values(out, "out") == [CBC128], out
