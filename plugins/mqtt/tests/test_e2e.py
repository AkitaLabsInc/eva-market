"""End-to-end: a real MQTT wire, the real session pump, the real router, one stubbed sink.

Everything below the router is production code — FakeBroker speaks the wire protocol on a
loopback socket, ``MqttSession`` parses it, the adapter connects, supervises and routes.
Only ``_deliver`` is replaced, because the far side of a delivery is another platform,
not this plugin.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest import mock

import eva_mqtt_plugin as mqtt_plugin
from conftest import new_adapter

from test_mqtt_client import FakeBroker


def envelope(topic: str) -> bytes:
    return json.dumps(
        {
            "source": "e2e",
            "event_id": f"e2e-{topic}",
            "occurred_at": "2026-10-26T13:00:00-04:00",
            "topic": topic,
            "summary": f"{topic} happened",
            "value": 42,
        }
    ).encode("utf-8")


async def _noop(_message):
    return None


async def _report_failure(reason, *, retryable):
    return None


class WireEndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.broker = FakeBroker(protocol=5)
        await self.broker.__aenter__()
        self.tasks: list[asyncio.Task] = []

    async def asyncTearDown(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.broker.__aexit__(None, None, None)

    def make_adapter(self, topics: dict, default: dict | None = None):
        adapter = new_adapter(
            mqtt_plugin,
            settings={
                "url": f"tcp://127.0.0.1:{self.broker.port}",
                "username": "e2e",
                "protocol": "auto",
                "topics": topics,
                "default": default or {"mode": "drop"},
            },
            secrets={"EVA_MQTT_PASSWORD": "e2e"},
        )
        self.addCleanup(adapter._fake_services.dispose)
        adapter.delivered = []

        async def deliver(text, target):
            adapter.delivered.append((text, target))
            return mock.Mock(success=True, error=None)

        adapter._deliver = deliver  # the only stub: the platform on the far side
        return adapter

    async def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.05)
        return False

    async def test_event_travels_from_broker_to_deliver(self) -> None:
        adapter = self.make_adapter(
            {"test.": {"mode": "deliver", "deliver": "mqtt", "chat_id": "chat-e2e"}}
        )
        self.assertTrue(await adapter.connect(_noop, report_failure=_report_failure))
        self.addAsyncCleanup(adapter.disconnect)

        await self.broker.publish("events/test.hello", envelope("test.hello"), qos=1, pid=7)

        self.assertTrue(
            await self.wait_for(lambda: bool(adapter.delivered)),
            "the event never reached deliver within 5s",
        )
        text, target = adapter.delivered[0]
        self.assertIn("test.hello", text)
        self.assertIn("test.hello happened", text)
        self.assertEqual(target["chat_id"], "chat-e2e")

    async def test_unmatched_topic_is_dropped(self) -> None:
        adapter = self.make_adapter({"test.": {"mode": "deliver", "deliver": "mqtt"}})
        self.assertTrue(await adapter.connect(_noop, report_failure=_report_failure))
        self.addAsyncCleanup(adapter.disconnect)

        await self.broker.publish("events/other.thing", envelope("other.thing"), qos=1, pid=8)
        await asyncio.sleep(0.5)

        self.assertEqual(adapter.delivered, [], "an unmatched topic must never be delivered")
        self.assertEqual(adapter._counts["drop"], 1)

    async def test_agent_turn_reaches_dispatch_with_inbound_envelope(self) -> None:
        adapter = self.make_adapter({"alerts.": {"mode": "agent"}})
        messages = []

        async def dispatch(message):
            messages.append(message)

        self.assertTrue(await adapter.connect(dispatch, report_failure=_report_failure))
        self.addAsyncCleanup(adapter.disconnect)
        await self.broker.publish("events/alerts.room", envelope("alerts.room"), qos=1, pid=9)

        self.assertTrue(
            await self.wait_for(lambda: bool(messages)),
            "the agent-mode event never reached dispatch within 5s",
        )
        inbound = messages[0]
        self.assertEqual(inbound.chat_id, "alerts.")
        self.assertEqual(inbound.user_id, "mqtt")
        self.assertFalse(inbound.allow_gateway_control)
        self.assertIn("alerts.room happened", inbound.text)
        self.assertEqual(inbound.message_id, "e2e-alerts.room")

    async def test_a_dropped_session_reconnects_instead_of_ending_the_supervisor(self) -> None:
        """A broker restart must cost a reconnect, not the consumer's life."""
        adapter = self.make_adapter(
            {"test.": {"mode": "deliver", "deliver": "mqtt", "chat_id": "chat-e2e"}}
        )
        self.assertTrue(await adapter.connect(_noop, report_failure=_report_failure))
        self.addAsyncCleanup(adapter.disconnect)
        first_session = adapter._session
        self.assertIsNotNone(first_session)

        with mock.patch("eva_mqtt_plugin.adapter.RECONNECT_BACKOFF", (0.05,)):
            await self.broker.disconnect()
            reconnected = await self.wait_for(
                lambda: (adapter._session is not None
                         and adapter._session is not first_session
                         and adapter._session._closed is False),
                timeout=6.0,
            )

        self.assertTrue(
            reconnected, "the supervisor exited on its first drop instead of reconnecting")

        await self.broker.publish("events/test.after", envelope("test.after"), qos=1, pid=10)
        self.assertTrue(
            await self.wait_for(lambda: bool(adapter.delivered)),
            "nothing was routed after the reconnect — the consumer came back deaf",
        )


if __name__ == "__main__":
    unittest.main()
