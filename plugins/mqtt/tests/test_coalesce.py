"""Burst-coalescing tests for the MQTT platform adapter.

No broker, no gateway: ``_handle()`` is driven directly over FakeServices. The agent
sink is the real ``_agent_mode`` path with ``_dispatch`` replaced by a recorder, the job
sink is ``_run_job`` replaced by a recorder, and the deliver sink is ``_deliver``
replaced by a recorder — so each assertion is on what the adapter actually dispatches.

No fixed sleeps: a flush is awaited through a polling helper with a deadline. The window
under test is 0.05 s; a 60 s window is used when the test wants a pending bucket that
must not flush on its own.
"""

from __future__ import annotations

import asyncio
import json
from unittest import mock

WINDOW = 0.05
LONG_WINDOW = 60
LOGGER = "eva_mqtt_plugin.adapter"


def payload(topic: str, marker: str, event_id: str = "") -> bytes:
    """One bus event whose summary carries a unique marker the rendered batch can be
    checked against (agent rendering includes the payload JSON; job/deliver rendering
    includes the summary verbatim)."""
    data = {
        "topic": topic,
        "source": "hass",
        "summary": marker,
        "occurred_at": "2026-10-26T01:02:03-04:00",
    }
    if event_id:
        data["event_id"] = event_id
    return json.dumps(data).encode()


def make(make_adapter, topics, **extra):
    """Build an adapter and record what each sink receives."""
    adapter = make_adapter(settings={"topics": topics, **extra})
    adapter.events = []
    adapter.deliveries = []
    adapter.job_calls = []

    async def record_event(event):
        adapter.events.append(event)

    async def record_delivery(text, target):
        adapter.deliveries.append((text, target))
        return mock.Mock(success=True, error=None)

    async def record_job(job_id, context):
        adapter.job_calls.append((job_id, context))
        return {"claimed": True, "success": True, "error": None}

    adapter._dispatch = record_event
    adapter._deliver = record_delivery
    adapter._run_job = record_job
    return adapter


async def wait_for(predicate, *, message: str, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(message)


async def wait_for_events(adapter, count: int) -> None:
    await wait_for(
        lambda: len(adapter.events) >= count,
        message=f"expected at least {count} agent action(s), got {len(adapter.events)}",
    )


async def send(adapter, topic: str, marker: str, event_id: str = "", retained: bool = False):
    await adapter._handle(f"events/{topic}", payload(topic, marker, event_id), retained)


class TestMandatoryCoalesce:
    # 1. 5 messages under one prefix with coalesce 0.05 -> exactly 1 agent turn, all 5.
    def test_burst_under_one_prefix_becomes_one_agent_turn(self, make_adapter, caplog):
        adapter = make(make_adapter, {"cloud.": {"mode": "agent", "coalesce": WINDOW}})

        async def exercise():
            try:
                for i in range(5):
                    await send(adapter, f"cloud.{i}", f"E{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        with caplog.at_level("INFO", logger=LOGGER):
            asyncio.run(exercise())
        assert len(adapter.events) == 1
        event = adapter.events[0]
        assert event.message_id == "evt-0"
        assert event.allow_gateway_control is False
        text = event.text
        assert text.startswith("5 events on cloud. in 0.05s\n"), text[:120]
        for i in range(5):
            assert f"E{i}" in text
        positions = [text.index(f"E{i}") for i in range(5)]
        assert positions == sorted(positions)
        assert adapter._counts["agent"] == 1
        assert adapter._counts["coalesced_messages"] == 5
        flushes = [r.getMessage() for r in caplog.records
                   if "coalesced" in r.getMessage() and "messages on" in r.getMessage()]
        assert len(flushes) == 1, flushes
        assert "5 messages on cloud." in flushes[0]
        assert "→ agent" in flushes[0]

    # 2. 1 message, window elapses -> 1 action.
    def test_single_message_flushes_when_the_window_elapses(self, make_adapter):
        adapter = make(make_adapter, {"cloud.": {"mode": "agent", "coalesce": WINDOW}})

        async def exercise():
            try:
                await send(adapter, "cloud.a", "SOLO", "evt-solo")
                assert adapter.events == []
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 1
        text = adapter.events[0].text
        assert text.startswith("1 events on cloud. in 0.05s\n"), text[:120]
        assert "SOLO" in text
        assert adapter._counts["agent"] == 1

    # 3. coalesce_max 3, 7 messages -> batches of 3, 3, 1.
    def test_coalesce_max_splits_burst_into_full_batches(self, make_adapter):
        adapter = make(make_adapter, {
            "cloud.": {"mode": "agent", "coalesce": LONG_WINDOW, "coalesce_max": 3},
        })

        async def exercise():
            for i in range(6):
                await send(adapter, f"cloud.{i}", f"E{i}", f"evt-{i}")
            await wait_for_events(adapter, 2)
            assert len(adapter.events) == 2
            first, second = adapter.events[0].text, adapter.events[1].text
            assert first.startswith("3 events on cloud. in 60s\n"), first[:120]
            assert second.startswith("3 events on cloud. in 60s\n"), second[:120]
            for i in (0, 1, 2):
                assert f"E{i}" in first
            for i in (3, 4, 5):
                assert f"E{i}" in second
            assert "E3" not in first
            assert "E2" not in second
            await send(adapter, "cloud.6", "E6", "evt-6")
            assert len(adapter.events) == 2
            await adapter.disconnect()
            assert len(adapter.events) == 3
            tail = adapter.events[2].text
            assert tail.startswith("1 events on cloud. in 60s\n"), tail[:120]
            assert "E6" in tail
            assert adapter._counts["coalesced_messages"] == 7
            assert adapter._counts["agent"] == 3

        asyncio.run(exercise())

    # 4. Two prefixes with different windows -> separate actions, no mixing.
    def test_prefixes_flush_separately_without_mixing(self, make_adapter):
        adapter = make(make_adapter, {
            "fast.": {"mode": "agent", "coalesce": WINDOW},
            "slow.": {"mode": "agent", "coalesce": LONG_WINDOW},
        })

        async def exercise():
            await send(adapter, "fast.a", "F0", "evt-f0")
            await send(adapter, "fast.b", "F1", "evt-f1")
            await send(adapter, "slow.a", "S0", "evt-s0")
            await send(adapter, "slow.b", "S1", "evt-s1")
            await wait_for_events(adapter, 1)
            assert len(adapter.events) == 1
            fast_text = adapter.events[0].text
            assert fast_text.startswith("2 events on fast. in 0.05s\n"), fast_text[:120]
            assert "F0" in fast_text and "F1" in fast_text
            assert "S0" not in fast_text and "S1" not in fast_text
            assert adapter._counts["coalesced_messages"] == 4
            await adapter.disconnect()
            assert len(adapter.events) == 2
            slow_text = adapter.events[1].text
            assert slow_text.startswith("2 events on slow. in 60s\n"), slow_text[:120]
            assert "S0" in slow_text and "S1" in slow_text
            assert "F0" not in slow_text
            assert adapter._counts["agent"] == 2

        asyncio.run(exercise())

    # 5. Duplicate event_id + distinct events -> 1 batch of 3.
    def test_duplicate_event_does_not_enter_the_batch(self, make_adapter):
        adapter = make(make_adapter, {"cloud.": {"mode": "agent", "coalesce": WINDOW}})

        async def exercise():
            try:
                await send(adapter, "cloud.a", "EVENT-A", "evt-a")
                await send(adapter, "cloud.a", "EVENT-A", "evt-a")
                await send(adapter, "cloud.b", "EVENT-B", "evt-b")
                await send(adapter, "cloud.c", "EVENT-C", "evt-c")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 1
        text = adapter.events[0].text
        assert text.startswith("3 events on cloud. in 0.05s\n"), text[:120]
        for marker in ("EVENT-A", "EVENT-B", "EVENT-C"):
            assert marker in text
        assert adapter._counts["coalesced_messages"] == 3

    # 6. disconnect() with a pending batch -> flushed before the adapter reports disconnected.
    def test_disconnect_flushes_pending_batch_before_reporting_disconnected(self, make_adapter, caplog):
        adapter = make(make_adapter, {"cloud.": {"mode": "agent", "coalesce": LONG_WINDOW}})

        async def exercise():
            for i in range(3):
                await send(adapter, f"cloud.{i}", f"E{i}", f"evt-{i}")
            assert adapter.events == []
            await adapter.disconnect()

        with caplog.at_level("INFO", logger=LOGGER):
            asyncio.run(exercise())
        assert len(adapter.events) == 1
        text = adapter.events[0].text
        assert text.startswith("3 events on cloud. in 60s\n"), text[:120]
        for i in range(3):
            assert f"E{i}" in text
        messages = [r.getMessage() for r in caplog.records]
        flush_at = next(
            (i for i, m in enumerate(messages) if "coalesced 3 messages on cloud." in m), None)
        down_at = next(
            (i for i, m in enumerate(messages) if "disconnected (modes seen" in m), None)
        assert flush_at is not None, messages
        assert down_at is not None, messages
        assert flush_at < down_at
        assert "coalesced_messages" in messages[down_at]

    # 7. After disconnect(), no coalescing tasks remain.
    def test_disconnect_leaves_no_background_tasks(self, make_adapter):
        adapter = make(make_adapter, {
            "burst.": {"mode": "agent", "coalesce": WINDOW},
            "hold.": {"mode": "agent", "coalesce": LONG_WINDOW},
        })

        async def exercise():
            await send(adapter, "burst.a", "BURST", "evt-burst")
            await wait_for_events(adapter, 1)
            await send(adapter, "hold.a", "HOLD", "evt-hold")
            await adapter.disconnect()
            assert len(adapter.events) == 2
            await wait_for(
                lambda: not adapter._background_tasks,
                message=f"coalescing task outlived disconnect(): {adapter._background_tasks!r}",
            )
            assert adapter._background_tasks == set()

        asyncio.run(exercise())

    # 8. job mode: the batch string is handed to the job runner.
    def test_job_mode_receives_batch_as_extra_prompt(self, make_adapter):
        adapter = make(make_adapter, {
            "cloud.": {"mode": "job", "job_id": "c0ffee", "coalesce": WINDOW},
        })

        async def exercise():
            try:
                for i in range(3):
                    await send(adapter, f"cloud.{i}", f"JOB{i}", f"job-{i}")
                await wait_for(
                    lambda: len(adapter.job_calls) >= 1 and adapter._counts["job"] >= 1,
                    message="job batch did not fire",
                )
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.job_calls) == 1
        job_id, context = adapter.job_calls[0]
        assert job_id == "c0ffee"
        assert isinstance(context, str)
        assert context.startswith("3 events on cloud. in 0.05s\n"), context[:120]
        for i in range(3):
            assert f"JOB{i}" in context
        assert adapter._counts["coalesced_messages"] == 3
        assert adapter._counts["job"] == 1

    # 9. Batch bigger than max_render_chars -> truncated with the note, still one action.
    def test_oversized_batch_is_truncated_with_a_note_and_still_dispatched(self, make_adapter):
        adapter = make(
            make_adapter, {"big.": {"mode": "agent", "coalesce": WINDOW}}, max_render_chars=400)

        async def exercise():
            try:
                for i in range(8):
                    await send(adapter, f"big.{i}", f"M{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 1
        text = adapter.events[0].text
        shown = [i for i in range(8) if f"M{i}" in text]
        assert len(shown) < 8
        assert "truncated:" in text
        assert "more events not shown" in text
        assert f"truncated: {8 - len(shown)} more events not shown" in text
        assert len(text) <= 400 + 100
        assert adapter._counts["agent"] == 1

    # 10. coalesce absent -> per-message behaviour.
    def test_coalesce_absent_keeps_per_message_behaviour(self, make_adapter):
        adapter = make(make_adapter, {"plain.": {"mode": "agent"}})
        assert "coalesced_messages" in adapter._counts

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"plain.{i}", f"E{i}", f"evt-{i}")
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 2
        for i, event in enumerate(adapter.events):
            assert event.message_id == f"evt-{i}"
            assert event.text.startswith(f"MQTT event on events/plain.{i} from hass"), event.text[:120]
            assert "events on" not in event.text.split("\n")[0]
        assert adapter._counts["agent"] == 2
        assert adapter._counts["coalesced_messages"] == 0


class TestCoalesceConfig:
    def test_explicit_zero_coalesce_is_off(self, make_adapter):
        adapter = make(make_adapter, {"plain.": {"mode": "agent", "coalesce": 0}})

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"plain.{i}", f"E{i}", f"evt-{i}")
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 2
        assert "events on" not in adapter.events[0].text
        assert adapter._counts["coalesced_messages"] == 0

    def test_non_numeric_coalesce_is_clamped_with_one_warning_and_no_crash(self, make_adapter, caplog):
        with caplog.at_level("WARNING", logger=LOGGER):
            adapter = make(make_adapter, {"bad.": {"mode": "agent", "coalesce": "not-a-number"}})
        warnings = [r.getMessage() for r in caplog.records if "coalesce" in r.getMessage().lower()]
        assert len(warnings) == 1, warnings
        assert adapter._counts["coalesced_messages"] == 0
        asyncio.run(adapter.disconnect())

    def test_out_of_range_window_is_clamped_to_3600s(self, make_adapter, caplog):
        with caplog.at_level("WARNING", logger=LOGGER):
            adapter = make(make_adapter, {"big.": {
                "mode": "agent", "coalesce": 99_999, "coalesce_max": 2}})
        warnings = [r.getMessage() for r in caplog.records if "coalesce" in r.getMessage().lower()]
        assert len(warnings) == 1, warnings

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"big.{i}", f"E{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert adapter.events[0].text.startswith("2 events on big. in 3600s\n")

    def test_below_minimum_coalesce_max_is_clamped_to_two(self, make_adapter, caplog):
        with caplog.at_level("WARNING", logger=LOGGER):
            adapter = make(make_adapter, {"big.": {
                "mode": "agent", "coalesce": LONG_WINDOW, "coalesce_max": -5}})
        warnings = [r.getMessage() for r in caplog.records if "coalesce" in r.getMessage().lower()]
        assert len(warnings) == 1, warnings

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"big.{i}", f"E{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert adapter.events[0].text.startswith("2 events on big. in 60s\n")

    def test_default_policy_batches_under_the_default_label(self, make_adapter):
        adapter = make(make_adapter, {}, default={"mode": "agent", "coalesce": WINDOW})

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"unmatched.{i}", f"E{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 1
        assert adapter.events[0].text.startswith("2 events on default in 0.05s\n")


class TestCoalesceScope:
    """Only agent/job coalesce; deliver/drop keep their per-message behaviour."""

    def test_deliver_never_coalesces(self, make_adapter):
        adapter = make(make_adapter, {"notify.": {
            "mode": "deliver", "deliver": "mqtt", "chat_id": "ops", "coalesce": WINDOW}})

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"notify.{i}", f"E{i}", f"evt-{i}")
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.deliveries) == 2
        for i, (text, _target) in enumerate(adapter.deliveries):
            assert text == f"notify.{i}: E{i}"
        assert adapter._counts["deliver"] == 2
        assert adapter._counts["coalesced_messages"] == 0

    def test_drop_never_coalesces(self, make_adapter):
        adapter = make(make_adapter, {"noise.": {"mode": "drop", "coalesce": WINDOW}})

        async def exercise():
            try:
                for i in range(2):
                    await send(adapter, f"noise.{i}", f"E{i}", f"evt-{i}")
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert adapter._counts["drop"] == 2
        assert adapter._counts["coalesced_messages"] == 0
        assert adapter.events == []


class TestCoalesceBuffer:
    def test_accepted_retained_message_joins_the_bucket(self, make_adapter):
        adapter = make(
            make_adapter, {"ret.": {"mode": "agent", "coalesce": WINDOW}}, accept_retained=True)

        async def exercise():
            try:
                await send(adapter, "ret.a", "LIVE", "evt-live")
                await send(adapter, "ret.b", "RETAINED", "evt-ret", retained=True)
                await wait_for_events(adapter, 1)
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())
        assert len(adapter.events) == 1
        text = adapter.events[0].text
        assert text.startswith("2 events on ret. in 0.05s\n"), text[:120]
        assert "LIVE" in text and "RETAINED" in text
        assert adapter._counts["coalesced_messages"] == 2

    def test_bucket_limit_flushes_the_oldest_bucket(self, make_adapter, caplog):
        count = 257  # MAX_COALESCE_BUCKETS is 256: one bucket creation overflows
        topics = {f"p{i}.": {"mode": "agent", "coalesce": LONG_WINDOW} for i in range(count)}
        adapter = make(make_adapter, topics)
        live_buckets = []

        async def exercise():
            try:
                for i in range(count):
                    await send(adapter, f"p{i}.x", f"BOUND{i}", f"evt-{i}")
                await wait_for_events(adapter, 1)
                live_buckets.append(len(adapter._coalesce_buckets))
            finally:
                await adapter.disconnect()

        with caplog.at_level("WARNING", logger=LOGGER):
            asyncio.run(exercise())
        assert len(adapter.events) >= 1
        text = adapter.events[0].text
        assert text.startswith("1 events on p0. in 60s\n"), text[:120]
        assert "BOUND0" in text
        assert adapter._counts["coalesced_messages"] == count
        assert live_buckets == [256]
        warnings = [r.getMessage() for r in caplog.records
                    if "bucket" in r.getMessage().lower() or "coalesce" in r.getMessage().lower()]
        assert len(warnings) == 1, warnings
