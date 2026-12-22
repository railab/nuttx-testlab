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

"""MQTT: NuttX clients against a mosquitto broker on the host.

Paho MQTT C (netutils/paho_mqtt): ``mqtt_pub`` publishes one message and
exits; ``mqtt_sub`` runs in the background until SIGINT and, with
``-v``, prints ``<len> <topic>`` + TAB + payload per message.

MQTT-C (netutils/mqttc, examples/mqttc): ``mqttc_pub`` publishes ``-n``
messages 5 s apart; ``mqttc_sub`` prints ``Received: <payload>``,
reconnects and resubscribes after a lost connection, and exits on
``q`` from the console.

The broker log shows the flags of every PUBLISH it receives, e.g.
``Received PUBLISH from n0p (d0, q1, r0, m1, 'tl/q1', ... (5 bytes))``.
"""

import re
import subprocess
import time
from types import TracebackType
from typing import Any, Iterator, List, Optional, Tuple, Type

import pytest
from _host_services import MosquittoBroker
from _net_common import HOST_IP

pytestmark = [pytest.mark.dep_config("CONFIG_NET_TCP")]


EXIT_SIGTERM_BUG = (
    "sched/group/group_killchildren.c:232: group_kill_children(): with "
    "GROUP_KILL_CHILDREN_TIMEOUT_MS < 0 exit() sends SIGTERM to the other "
    "threads and waits forever for them; mqtt_pub handles SIGTERM, so "
    "they never exit"
)

HOST_SUB = "tl-hsub"
HOST_PUB = "tl-hpub"
TIMEOUT = 20


def _core(node: int) -> Any:
    """Return the NTFC core handler of a node.

    :param node: product index
    :return: ``ProductCore`` for the product's core 0
    """
    return pytest.products[node].core(0)


def _run(node: int, cmd: str, timeout: int = 30) -> str:
    """Run a foreground command on a node until the prompt returns.

    :param node: product index
    :param cmd: NSH command line
    :param timeout: seconds to wait for the prompt
    :return: command output
    """
    ret = _core(node).sendCommandReadUntilPattern(
        cmd, pattern=r"nsh> ", timeout=timeout
    )
    return str(ret.output)


def _published(client: str, topic: str, qos: int, retain: bool) -> str:
    """Return the broker log pattern of a received PUBLISH.

    :param client: client id
    :param topic: topic name
    :param qos: QoS level
    :param retain: retain flag
    :return: regex
    """
    return (
        rf"Received PUBLISH from {client} \(d0, q{qos}, r{int(retain)}, "
        rf"m\d+, '{re.escape(topic)}'"
    )


@pytest.fixture(scope="module")
def broker() -> Iterator[MosquittoBroker]:
    """Run mosquitto on the host bridge for this module."""
    with MosquittoBroker(HOST_IP) as mosquitto:
        yield mosquitto


class HostSub:
    """``mosquitto_sub`` on the host printing ``<qos> <retain> <payload>``.

    :param broker: broker fixture
    :param topic: topic filter
    :param count: messages to wait for
    """

    def __init__(
        self, broker: MosquittoBroker, topic: str, count: int
    ) -> None:
        """Subscribe at QoS 2 and wait for the SUBACK.

        :param broker: broker fixture
        :param topic: topic filter
        :param count: messages to wait for
        """
        mark = broker.mark()
        self.proc = subprocess.Popen(  # noqa: S603
            [  # noqa: S607
                "mosquitto_sub",
                *("-h", HOST_IP, "-i", HOST_SUB, "-t", topic, "-q", "2"),
                *("-C", str(count), "-W", str(TIMEOUT), "-F", "%q %r %p"),
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert broker.wait(rf"Sending SUBACK to {HOST_SUB}$", mark)

    def messages(self) -> List[str]:
        """Wait for the subscriber to exit.

        :return: received messages, one ``<qos> <retain> <payload>`` each
        """
        out, _ = self.proc.communicate(timeout=TIMEOUT + 10)
        return out.splitlines()

    def __enter__(self) -> "HostSub":
        """Return the subscriber.

        :return: this subscriber
        """
        return self

    def __exit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        """Kill the subscriber if it is still running.

        :param exc_type: exception type, if any
        :param exc: exception, if any
        :param tb: traceback, if any
        """
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


def _host_pub(topic: str, msg: str, qos: int, retain: bool = False) -> None:
    """Publish one message from the host.

    :param topic: topic name
    :param msg: payload, empty for a zero-length message
    :param qos: QoS level
    :param retain: set the retain flag
    """
    payload = ["-m", msg] if msg else ["-n"]
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "mosquitto_pub",
            *("-h", HOST_IP, "-i", HOST_PUB, "-t", topic, "-q", str(qos)),
            *payload,
            *(["-r"] if retain else []),
        ],
        check=True,
        timeout=TIMEOUT,
    )


def _start_bg(node: int, cmd: str, pattern: str) -> Tuple[int, str]:
    """Start a command in the background and read until a pattern.

    :param node: product index
    :param cmd: NSH command line, without ``&``
    :param pattern: output pattern to wait for
    :return: PID of the task and the output read
    """
    out = str(
        _core(node)
        .sendCommandReadUntilPattern(
            f"{cmd} &", pattern=pattern, timeout=TIMEOUT
        )
        .output
    )
    found = re.search(rf"{cmd.split()[0]} \[(\d+):", out)
    assert found, out
    return int(found.group(1)), out


def _wait_exit(node: int, pid: int, timeout: float = 15) -> bool:
    """Wait for a task to exit; kill it if it does not.

    :param node: product index
    :param pid: task PID
    :param timeout: seconds to wait
    :return: True when the task exited on its own
    """
    core = _core(node)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if core.sendCommand(f"kill -0 {pid}", "no such task", timeout=2) == 0:
            return True
        time.sleep(0.5)
    core.sendCommand(f"kill -9 {pid}", timeout=5)
    return False


def _paho_pub(
    node: int,
    topic: str,
    msg: str,
    qos: int,
    retain: bool = False,
    extra: str = "",
) -> str:
    """Publish one message with ``mqtt_pub`` on a node.

    Runs in the background: after a failed connect ``mqtt_pub`` waits
    forever.

    :param node: product index
    :param topic: topic name
    :param msg: payload (no spaces)
    :param qos: QoS level
    :param retain: set the retain flag
    :param extra: further ``mqtt_pub`` options
    :return: command output
    """
    flags = " -r" if retain else ""
    if extra:
        flags += f" {extra}"
    pid, out = _start_bg(
        node,
        f"mqtt_pub -h {HOST_IP} -i n{node}p -t {topic} -q {qos}{flags} "
        f"-v -m {msg}",
        r"Publish succeeded|failed",
    )
    exited = _wait_exit(node, pid)
    assert "Publish succeeded" in out, out
    assert exited, "mqtt_pub did not exit"
    return out


def _paho_sub_start(
    broker: MosquittoBroker,
    node: int,
    topic: str,
    qos: int,
    expect: str = "",
) -> int:
    """Start ``mqtt_sub`` in the background and wait for its SUBACK.

    :param broker: broker fixture
    :param node: product index
    :param topic: topic filter
    :param qos: maximum QoS
    :param expect: payload of a retained message expected on subscribe
    :return: PID of the subscriber task
    """
    mark = broker.mark()
    pattern = _paho_msg_re(topic, expect) if expect else r"mqtt_sub \[\d+:"
    pid, out = _start_bg(
        node,
        f"mqtt_sub -h {HOST_IP} -i n{node}s -t {topic} -q {qos} -v",
        pattern,
    )
    assert broker.wait(rf"Sending SUBACK to n{node}s$", mark), out
    assert re.search(pattern, out), out
    return pid


def _paho_sub_stop(broker: MosquittoBroker, node: int, pid: int) -> bool:
    """Stop ``mqtt_sub`` with SIGINT.

    :param broker: broker fixture
    :param node: product index
    :param pid: PID of the subscriber task
    :return: True when the subscriber sent DISCONNECT and exited
    """
    mark = broker.mark()
    _core(node).sendCommand(f"kill -2 {pid}", timeout=10)
    sent = broker.wait(rf"Received DISCONNECT from n{node}s$", mark)
    return _wait_exit(node, pid) and bool(sent)


def _paho_msg_re(topic: str, msg: str) -> str:
    """Return the ``mqtt_sub -v`` output pattern of a message.

    :param topic: topic name
    :param msg: payload
    :return: regex
    """
    return rf"{len(msg)} {re.escape(topic)}\t{re.escape(msg)}"


def _received(node: int, regex: str) -> bool:
    """Wait for a background subscriber on a node to print a message.

    :param node: product index
    :param regex: message pattern
    :return: True when the message was printed
    """
    ret = _core(node).readUntilPattern(regex, timeout=TIMEOUT)
    return re.search(regex, ret.output) is not None


@pytest.mark.cmd_check("mqtt_pub_main")
@pytest.mark.parametrize("qos", [0, 1, 2])
def test_mqtt_pub(broker: MosquittoBroker, qos: int) -> None:
    """``mqtt_pub`` delivers one message at the given QoS to the host.

    :param broker: broker fixture
    :param qos: QoS level
    """
    topic, msg = f"tl/q{qos}", f"paho-qos{qos}-payload"
    with HostSub(broker, topic, 1) as sub:
        mark = broker.mark()
        _paho_pub(0, topic, msg, qos)
        assert sub.messages() == [f"{qos} 0 {msg}"]
    assert broker.wait(_published("n0p", topic, qos, False), mark)


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_pub_retained(broker: MosquittoBroker) -> None:
    """A retained ``mqtt_pub`` message reaches a later host subscriber.

    :param broker: broker fixture
    """
    topic, msg = "tl/ret", "paho-retained"
    mark = broker.mark()
    _paho_pub(0, topic, msg, 1, retain=True)
    try:
        assert broker.wait(_published("n0p", topic, 1, True), mark)
        with HostSub(broker, topic, 1) as sub:
            assert sub.messages() == [f"1 1 {msg}"]
    finally:
        _host_pub(topic, "", 1, retain=True)


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_pub_not_retained(broker: MosquittoBroker) -> None:
    """``mqtt_pub`` without ``-r`` after a ``-r`` run does not retain.

    :param broker: broker fixture
    """
    topic = "tl/noret"
    _paho_pub(0, topic, "first", 1, retain=True)
    mark = broker.mark()
    _paho_pub(0, topic, "second", 1)
    try:
        found = broker.wait(_published("n0p", topic, 1, False), mark, 5)
        assert found, broker.text(mark)
    finally:
        _host_pub(topic, "", 1, retain=True)


@pytest.mark.cmd_check("mqtt_sub_main")
def test_mqtt_sub(broker: MosquittoBroker) -> None:
    """``mqtt_sub`` prints a retained message, then live QoS 0/1/2 ones.

    :param broker: broker fixture
    """
    topic = "tl/sub"
    _host_pub(topic, "host-retained", 1, retain=True)
    pid = _paho_sub_start(broker, 0, topic, 2, expect="host-retained")
    try:
        for qos in (0, 1, 2):
            msg = f"host-qos{qos}"
            _host_pub(topic, msg, qos)
            assert _received(0, _paho_msg_re(topic, msg)), msg
    finally:
        stopped = _paho_sub_stop(broker, 0, pid)
        _host_pub(topic, "", 1, retain=True)
    assert stopped


@pytest.mark.cmd_check("mqtt_pub_main")
@pytest.mark.cmd_check("mqtt_sub_main")
def test_mqtt_node_to_node(broker: MosquittoBroker) -> None:
    """node0 ``mqtt_pub`` messages reach node1 ``mqtt_sub`` via the host.

    :param broker: broker fixture
    """
    topic = "tl/n2n"
    pid = _paho_sub_start(broker, 1, topic, 2)
    try:
        for qos in (0, 1, 2):
            msg = f"node0-qos{qos}"
            _paho_pub(0, topic, msg, qos)
            assert _received(1, _paho_msg_re(topic, msg)), msg
    finally:
        stopped = _paho_sub_stop(broker, 1, pid)
    assert stopped


def _host_sub_v5(topic: str) -> subprocess.CompletedProcess:
    """Read one message of a topic with an MQTT 5 host subscriber.

    :param topic: topic filter
    :return: finished ``mosquitto_sub``, output ``<payload> <properties>``
    """
    return subprocess.run(  # noqa: S603
        [  # noqa: S607
            "mosquitto_sub",
            *("-h", HOST_IP, "-i", HOST_SUB, "-t", topic, "-V", "mqttv5"),
            *("-C", "1", "-W", "3", "-F", "%p %P"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT,
    )


@pytest.mark.cmd_check("mqtt_pub_main")
@pytest.mark.parametrize("qos", [0, 1, 2])
def test_mqtt_v5_pub(broker: MosquittoBroker, qos: int) -> None:
    """``mqtt_pub -V 5`` connects with MQTT 5 and delivers one message.

    MQTT 5.0 3.1.2.2: "The value of the Protocol Version field for
    version 5.0 of the protocol is 5 (0x05)."  The broker logs it as
    ``p5``.

    :param broker: broker fixture
    :param qos: QoS level
    """
    topic, msg = f"tl/v5q{qos}", f"paho-v5-qos{qos}"
    with HostSub(broker, topic, 1) as sub:
        mark = broker.mark()
        _paho_pub(0, topic, msg, qos, extra="-V 5")
        assert sub.messages() == [f"{qos} 0 {msg}"]
    assert broker.wait(r"as n0p \(p5, ", mark), broker.text(mark)


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_v5_user_property(broker: MosquittoBroker) -> None:
    """A user property of ``mqtt_pub`` reaches the subscriber unaltered.

    MQTT 5.0: "The Server MUST send all User Properties unaltered in a
    PUBLISH packet when forwarding the Application Message to a Client
    [MQTT-3.3.2-17]."

    :param broker: broker fixture
    """
    topic = "tl/v5prop"
    _paho_pub(
        0,
        topic,
        "with-prop",
        1,
        retain=True,
        extra="-V 5 --user-property tl-name tl-value",
    )
    try:
        ret = _host_sub_v5(topic)
        assert ret.stdout.split() == ["with-prop", "tl-name:tl-value"]
    finally:
        _host_pub(topic, "", 1, retain=True)


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_v5_message_expiry(broker: MosquittoBroker) -> None:
    """A message published with ``--message-expiry`` expires.

    MQTT 5.0: "If the Message Expiry Interval has passed and the Server
    has not managed to start onward delivery to a matching subscriber,
    then it MUST delete the copy of the message for that subscriber
    [MQTT-3.3.2-5]."  A retained message read before the interval ends
    is delivered, one read after it is not.

    :param broker: broker fixture
    """
    topic = "tl/v5exp"
    _paho_pub(
        0,
        topic,
        "expires",
        1,
        retain=True,
        extra="-V 5 --message-expiry 5",
    )
    try:
        assert _host_sub_v5(topic).stdout.split() == ["expires"]
        time.sleep(6)
        assert _host_sub_v5(topic).stdout == ""
    finally:
        _host_pub(topic, "", 1, retain=True)


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_pub_clear_retained(broker: MosquittoBroker) -> None:
    """``mqtt_pub -r -n`` removes the retained message of a topic.

    MQTT 3.1.1: "A zero byte retained message MUST NOT be stored as a
    retained message on the Server [MQTT-3.3.1-11]."

    :param broker: broker fixture
    """
    topic = "tl/clear"
    _host_pub(topic, "stale", 1, retain=True)
    assert _host_sub_v5(topic).stdout.split() == ["stale"]
    pid, out = _start_bg(
        0,
        f"mqtt_pub -h {HOST_IP} -i n0p -t {topic} -q 1 -v -r -n",
        r"Publish succeeded|failed",
    )
    assert _wait_exit(0, pid), "mqtt_pub did not exit"
    assert "Publish succeeded" in out, out
    assert _host_sub_v5(topic).stdout == ""


@pytest.mark.cmd_check("mqtt_pub_main")
def test_mqtt_pub_will_discarded(broker: MosquittoBroker) -> None:
    """The will of ``mqtt_pub`` is sent in CONNECT and then discarded.

    MQTT 3.1.1: on DISCONNECT the Server "MUST discard any Will Message
    associated with the current connection without publishing it"
    [MQTT-3.14.4-3].

    :param broker: broker fixture
    """
    topic, will = "tl/willdata", "tl/will"
    options = f"--will-topic {will} --will-payload gone --will-qos 1"
    mark = broker.mark()
    with HostSub(broker, "tl/will/#", 1) as sub:
        _paho_pub(0, topic, "data", 1, extra=options)
        found = broker.wait(r"Will message specified \(4 bytes\)", mark)
        assert found, broker.text(mark)
        assert broker.wait(r"Received DISCONNECT from n0p$", mark)
        _host_pub(will, "end", 1)
        assert sub.messages() == ["1 0 end"]


@pytest.mark.cmd_check("mqtt_pub_main")
@pytest.mark.usefixtures("reboot_after_failure")
@pytest.mark.parametrize("password", ["tl-secret", "wrong"])
def test_mqtt_pub_password(password: str) -> None:
    """``mqtt_pub -u -P`` authenticates to a broker that requires it.

    MQTT 3.1.1 3.2.2.3: return code "0x00 Connection Accepted"; a
    refused client gets "0x04 Connection Refused, bad user name or
    password" or "0x05 Connection Refused, not authorized".

    :param password: password given to ``mqtt_pub``
    """
    good = password == "tl-secret"
    with MosquittoBroker(HOST_IP, 1884, ("tl-user", "tl-secret")) as broker:
        mark = broker.mark()
        pid, out = _start_bg(
            0,
            f"mqtt_pub -h {HOST_IP} -p 1884 -i n0p -t tl/auth -q 1 -v "
            f"-u tl-user -P {password} -m x",
            r"Publish succeeded|Connect failed",
        )
        if not good:
            _core(0).sendCommand(f"kill -2 {pid}", timeout=10)

        assert _wait_exit(0, pid), "mqtt_pub did not exit"
        assert ("Publish succeeded" in out) == good, out
        published = broker.wait(r"Received PUBLISH from n0p ", mark, 2)
        assert bool(published) == good, broker.text(mark)

    # A refused mqtt_pub stopped with SIGINT leaves its stop flag set in
    # the flat build, and the next mqtt_pub of the node does not publish.
    if not good:
        assert pytest.products[0].reboot(), "reboot failed"


@pytest.mark.dep_config("CONFIG_EXAMPLES_MQTTC")
@pytest.mark.parametrize("qos", [0, 1])
def test_mqttc_pub(broker: MosquittoBroker, qos: int) -> None:
    """``mqttc_pub -n 2`` delivers both messages at the given QoS.

    :param broker: broker fixture
    :param qos: QoS level
    """
    topic, msg = f"tl/c{qos}", f"mqttc-qos{qos}"
    cmd = f"mqttc_pub -h {HOST_IP} -t {topic} -q {qos} -n 2 -m {msg}"
    with HostSub(broker, topic, 2) as sub:
        out = _run(0, cmd)
        assert out.count("Success: Published to broker!") == 2, out
        assert sub.messages() == [f"{qos} 0 {msg}"] * 2


@pytest.mark.cmd_check("mqttc_sub_main")
def test_mqttc_sub_reconnect(broker: MosquittoBroker) -> None:
    """``mqttc_sub`` receives, resubscribes after a broker restart, quits.

    :param broker: broker fixture
    """
    topic = "tl/csub"
    mark = broker.mark()
    out = (
        _core(0)
        .sendCommandReadUntilPattern(
            f"mqttc_sub -h {HOST_IP} -t {topic} -q 1",
            pattern="Listening for",
            timeout=60,
        )
        .output
    )
    try:
        assert "Listening for" in out, out
        assert broker.wait(r"Sending SUBACK to auto-", mark)
        _host_pub(topic, "before-restart", 1)
        assert _received(0, r"Received: before-restart")
        broker.stop()
        mark = broker.mark()
        broker.start()
        assert broker.wait(r"Sending SUBACK to auto-", mark, 30)
        _host_pub(topic, "after-restart", 1)
        assert _received(0, r"Received: after-restart")
    finally:
        quit_ret = _core(0).sendCommand("q", timeout=15)
    assert quit_ret == 0


@pytest.mark.cmd_check("mqtt_pub_main")
@pytest.mark.usefixtures("reboot_after_failure")
def test_mqtt_no_broker(
    broker: MosquittoBroker, request: pytest.FixtureRequest
) -> None:
    """``mqtt_pub`` reports a refused connect and exits on SIGINT.

    It does not retry the connect and waits for a signal.

    :param broker: broker fixture
    :param request: pytest request, to mark the expected failure
    """
    wait = _core(0).conf.kv_check("CONFIG_GROUP_KILL_CHILDREN_TIMEOUT_MS")
    if wait and int(wait) < 0:
        request.applymarker(
            pytest.mark.xfail(strict=True, reason=EXIT_SIGTERM_BUG)
        )
    broker.stop()
    try:
        pid, out = _start_bg(
            0,
            f"mqtt_pub -h {HOST_IP} -i n0p -t tl/none -q 1 -v -m x",
            r"Connect failed",
        )
        assert "Connect failed" in out, out
        _core(0).sendCommand(f"kill -2 {pid}", timeout=10)
        assert _wait_exit(0, pid), "mqtt_pub did not exit on SIGINT"
    finally:
        broker.start()
