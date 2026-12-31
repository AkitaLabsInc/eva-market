"""Router tests: envelope parsing, prefix policy matching, dedupe, and mode dispatch.

No broker, no gateway: adapters are built over FakeServices with a real settings/secrets
pair, the delivery/job sinks are replaced with recorders, and the agent sink is the
adapter's real ``_agent_mode`` feeding a captured dispatch callback.
"""

from __future__ import annotations

import asyncio
import json
from unittest import mock

import pytest

from hermes_sdk.platform import Media, Outbound, PlatformSettings
from hermes_sdk.testing import FakeServices

from conftest import collector
from eva_mqtt_plugin.adapter import (
    MAX_DEDUPE_KEY_CHARS,
    MAX_LOGGED_DROPS,
    BrokerUrl,
    _Dedup,
    _as_bool,
    _bounded_event_id,
    _parse_send_target,
    _validate_config,
    coerce_policy,
    envelope,
    is_valid_topic_filter,
    parse_url,
    render,
    resolve_policy,
    seed_env,
    validate_config,
)

ENVELOPE = {
    "source": "hass",
    "event_id": "abc123",
    "occurred_at": "2026-10-26T01:02:03-04:00",
    "topic": "sleep.metrics",
    "summary": "AHI 3.2, usage 7h",
    "detail": {"ahi": 3.2},
}

TABLE = {
    "sleep.": {"mode": "agent"},
    "sleep.metrics": {"mode": "deliver", "deliver": "mqtt", "chat_id": "chat-1"},
    "job.": {"mode": "job", "job_id": "c0ffee"},
    "test.": "drop",
}


def payload(data: dict) -> bytes:
    return json.dumps(data).encode()


async def _noop(_message):
    return None


class TestUrl:
    def test_plaintext_schemes_and_bare_host(self):
        assert parse_url("tcp://mqtt.example.com:1883") == BrokerUrl("mqtt.example.com", 1883, False)
        assert parse_url("mqtt://broker") == BrokerUrl("broker", 1883, False)
        assert parse_url("broker") == BrokerUrl("broker", 1883, False)
        assert parse_url("tcp://broker:1234") == BrokerUrl("broker", 1234, False)

    def test_tls_schemes_and_default_port(self):
        for scheme in ("mqtts", "tls", "ssl"):
            assert parse_url(f"{scheme}://broker") == BrokerUrl("broker", 8883, True)
        assert parse_url("mqtts://broker:1883") == BrokerUrl("broker", 1883, True)
        assert parse_url("mqtts://broker:8884") == BrokerUrl("broker", 8884, True)

    def test_refuses_garbage_and_url_credentials(self):
        for bad in ("http://broker", "", "tcp://", "://broker"):
            with pytest.raises(ValueError):
                parse_url(bad)
        with pytest.raises(ValueError):
            parse_url("mqtts://user:secret@broker:8883")


class TestPolicy:
    def test_longest_prefix_wins(self):
        policy, prefix = resolve_policy("sleep.metrics", TABLE, {"mode": "drop"})
        assert (policy["mode"], prefix) == ("deliver", "sleep.metrics")
        policy, prefix = resolve_policy("sleep.other", TABLE, {"mode": "drop"})
        assert (policy["mode"], prefix) == ("agent", "sleep.")

    def test_keys_are_prefixes_not_paths(self):
        policy, prefix = resolve_policy("sleep.metrics.nightly", TABLE, {"mode": "drop"})
        assert (policy["mode"], prefix) == ("deliver", "sleep.metrics")
        policy, prefix = resolve_policy("sleeping", TABLE, {"mode": "drop"})
        assert (policy["mode"], prefix) == ("drop", "")

    def test_unmatched_uses_default_and_never_escalates(self):
        policy, prefix = resolve_policy("unraid.disk1", TABLE, {"mode": "drop"})
        assert (policy["mode"], prefix) == ("drop", "")
        assert resolve_policy("anything", {}, {"mode": "drop"})[0]["mode"] == "drop"

    def test_unknown_mode_degrades_to_drop(self):
        assert coerce_policy("yolo")["mode"] == "drop"
        assert coerce_policy({"mode": "Agent"})["mode"] == "agent"
        assert coerce_policy(None)["mode"] == "drop"

    def test_mapping_policies_from_platform_extra_are_copied(self):
        from types import MappingProxyType

        policy = coerce_policy(MappingProxyType({"mode": "agent", "chat_id": "x"}))
        assert policy == {"mode": "agent", "chat_id": "x"}
        assert isinstance(policy, dict)


class TestEnvelope:
    def test_parses_bus_envelope(self):
        values = envelope(mqtt_topic="events/sleep.metrics", payload=payload(ENVELOPE))
        assert values["topic"] == "sleep.metrics"
        assert values["source"] == "hass"
        assert values["summary"] == "AHI 3.2, usage 7h"
        assert values["mqtt_topic"] == "events/sleep.metrics"
        assert "event_id" not in values["json"]

    def test_non_json_body_still_routes(self):
        values = envelope(mqtt_topic="events/x", payload=b"plain text\n")
        assert values["summary"] == "plain text"
        assert values["topic"] == "events/x"

    def test_missing_summary_falls_back_to_json(self):
        values = envelope(mqtt_topic="events/x", payload=payload({"temp": 21.5}))
        assert values["summary"] == '{"temp":21.5}'

    def test_json_string_body_becomes_summary(self):
        values = envelope(mqtt_topic="events/x", payload=json.dumps("hello").encode())
        assert values["summary"] == "hello"

    def test_render_is_forgiving(self):
        assert render("{topic}: {summary}", {"topic": "a", "summary": "b"}) == "a: b"
        assert render("{nope}|{topic}", {"topic": "a"}) == "|a"
        assert render("{unclosed", {"summary": "fallback"}) == "fallback"


class TestDedup:
    def test_second_sighting_is_duplicate(self):
        dedup = _Dedup()
        assert dedup.seen("evt-1") is False
        assert dedup.seen("evt-1") is True
        assert dedup.seen("evt-2") is False
        assert dedup.seen("") is False  # no key → never a duplicate

    def test_bounded(self):
        dedup = _Dedup(ttl=60, max_entries=3)
        for n in range(10):
            dedup.seen(f"evt-{n}")
        assert len(dedup._seen) <= 4

    def test_oversized_event_id_is_hashed_to_a_fixed_size_key(self):
        assert _bounded_event_id("evt-1") == "evt-1"
        long_id = "x" * 5000
        hashed = _bounded_event_id(long_id)
        assert hashed == _bounded_event_id(long_id)
        assert hashed.startswith("id:")
        assert len(hashed) <= MAX_DEDUPE_KEY_CHARS


def _routing_adapter(make_adapter, topics=None, **settings):
    adapter = make_adapter(settings={
        "topics": TABLE if topics is None else topics,
        **settings,
    })
    adapter.delivered = []
    adapter.agent_events = []
    adapter.jobs = []

    async def fake_deliver(text, target):
        adapter.delivered.append((text, target))
        return mock.Mock(success=True, error=None)

    async def fake_agent(values, mqtt_topic, policy, prefix=""):
        adapter.agent_events.append(values["topic"])

    async def fake_job(values, mqtt_topic, policy):
        adapter.jobs.append(policy.get("job_id"))
        return True

    adapter._deliver = fake_deliver
    adapter._agent_mode = fake_agent
    adapter._job_mode = fake_job
    return adapter


class TestAdapterRouting:
    def test_deliver_mode_routes_without_an_agent_turn(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("events/sleep.metrics", payload(ENVELOPE))

        asyncio.run(exercise())
        assert len(adapter.delivered) == 1
        text, target = adapter.delivered[0]
        assert text == "sleep.metrics: AHI 3.2, usage 7h"
        assert target["chat_id"] == "chat-1"
        assert adapter.agent_events == []
        assert adapter._counts["deliver"] == 1

    def test_agent_mode_uses_longest_prefix(self, make_adapter):
        adapter = _routing_adapter(make_adapter)
        event = {**ENVELOPE, "topic": "sleep.nightly", "event_id": "agent-1"}

        async def exercise():
            await adapter._handle("events/sleep.nightly", payload(event))

        asyncio.run(exercise())
        assert adapter.agent_events == ["sleep.nightly"]

    def test_unmatched_topic_is_dropped_silently(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("events/unraid/disk", payload({"event_id": "x", "topic": "unraid.disk"}))

        asyncio.run(exercise())
        assert adapter.delivered == []
        assert adapter.agent_events == []
        assert adapter._counts["drop"] == 1

    def test_unmatched_drop_logs_once_per_topic(self, make_adapter, caplog):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            for i in range(3):
                await adapter._handle(
                    "events/noisy.topic",
                    payload({"event_id": f"noisy-{i}", "topic": "noisy.topic"}),
                )

        with caplog.at_level("INFO", logger="eva_mqtt_plugin.adapter"):
            asyncio.run(exercise())
        drops = [r.getMessage() for r in caplog.records if "dropping" in r.getMessage()]
        assert len(drops) == 1, drops
        assert adapter._counts["drop"] == 3

    def test_our_own_outbound_topic_is_ignored(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("eva/out", payload({"topic": "eva/out", "event_id": "e"}))

        asyncio.run(exercise())
        assert sum(adapter._counts.values()) == 0

    def test_retained_message_is_ignored_by_default(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("events/sleep.metrics", payload(ENVELOPE), retained=True)

        asyncio.run(exercise())
        assert adapter.delivered == []
        assert adapter._counts["retained_skipped"] == 1

    def test_retained_message_can_be_accepted(self, make_adapter):
        adapter = _routing_adapter(make_adapter, accept_retained=True)

        async def exercise():
            await adapter._handle("events/sleep.metrics", payload(ENVELOPE), retained=True)

        asyncio.run(exercise())
        assert len(adapter.delivered) == 1

    def test_duplicate_event_id_is_handled_once(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("events/sleep.metrics", payload(ENVELOPE))
            await adapter._handle("events/sleep.metrics", payload(ENVELOPE))

        asyncio.run(exercise())
        assert len(adapter.delivered) == 1

    def test_job_mode_reads_job_id(self, make_adapter):
        adapter = _routing_adapter(make_adapter)

        async def exercise():
            await adapter._handle("events/job.nightly", payload({"event_id": "j1", "topic": "job.nightly"}))

        asyncio.run(exercise())
        assert adapter.jobs == ["c0ffee"]

    def test_job_mode_without_id_is_an_error_not_a_crash(self, make_adapter):
        adapter = make_adapter()

        async def exercise():
            await adapter._job_mode({"topic": "job.nightly", "json": "{}"}, "events/job.nightly", {"mode": "job"})

        asyncio.run(exercise())
        assert adapter._counts["errors"] == 1

    def test_payloads_without_event_id_are_all_delivered(self, make_adapter):
        adapter = _routing_adapter(make_adapter)
        body = payload({"topic": "sleep.metrics", "summary": "no event id"})

        async def exercise():
            await adapter._handle("events/sleep.metrics", body)
            await adapter._handle("events/sleep.metrics", body)

        asyncio.run(exercise())
        assert len(adapter.delivered) == 2

    def test_oversized_event_id_is_hashed_and_still_dedupes(self, make_adapter):
        adapter = _routing_adapter(make_adapter)
        long_id = "x" * 5000
        body = payload({"event_id": long_id, "topic": "sleep.metrics", "summary": "a"})

        async def exercise():
            await adapter._handle("events/sleep.metrics", body)
            await adapter._handle("events/sleep.metrics", body)

        asyncio.run(exercise())
        assert len(adapter.delivered) == 1
        assert max(len(key) for key in adapter._dedup._seen) <= MAX_DEDUPE_KEY_CHARS

    def test_drop_log_is_bounded(self, make_adapter):
        adapter = make_adapter()

        async def exercise():
            for n in range(MAX_LOGGED_DROPS + 10):
                await adapter._handle(
                    f"events/noise.{n}", payload({"topic": f"noise.{n}", "event_id": f"n-{n}"}))

        asyncio.run(exercise())
        assert len(adapter._logged_drops) <= MAX_LOGGED_DROPS

    def test_delivered_text_is_capped(self, make_adapter):
        adapter = _routing_adapter(
            make_adapter,
            topics={"big.": {"mode": "deliver", "deliver": "mqtt", "chat_id": "ops"}},
            max_render_chars=20,
        )

        async def exercise():
            await adapter._handle(
                "events/big.x",
                payload({"event_id": "r1", "topic": "big.x", "summary": "y" * 500}),
            )

        asyncio.run(exercise())
        text = adapter.delivered[0][0]
        assert text.startswith("big.x: ")
        assert "truncated" in text
        assert len(text) < 100


class TestConfig:
    def test_missing_password_refuses_to_connect(self, make_adapter):
        adapter = make_adapter(settings={"url": "tcp://broker:1883", "topics": TABLE}, secrets={})
        failures = []

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert adapter.is_connected is False
        assert adapter._fatal_error_code == "mqtt_no_password"
        assert failures and failures[-1][1] is False
        assert "EVA_MQTT_PASSWORD" in failures[-1][0]

    def test_bad_url_is_fatal_and_connect_refuses(self, make_adapter):
        adapter = make_adapter(settings={"url": "http://broker:1883"})
        failures = []

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        assert adapter._host == ""
        assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert adapter._fatal_error_code == "mqtt_no_url"
        assert failures and failures[-1][1] is False
        assert "unsupported MQTT scheme" in failures[-1][0]

    def test_missing_url_refuses_to_connect(self, make_adapter):
        adapter = make_adapter(settings={}, secrets={"EVA_MQTT_PASSWORD": "pw"}, base=False)
        failures = []

        async def report_failure(reason, *, retryable):
            failures.append((reason, retryable))

        assert asyncio.run(adapter.connect(_noop, report_failure=report_failure)) is False
        assert adapter._fatal_error_code == "mqtt_no_url"
        assert failures and "no broker url" in failures[-1][0]

    def test_protocol_values(self):
        from eva_mqtt_plugin.mqtt_codec import normalize_protocol

        assert normalize_protocol(None) == "auto"
        assert normalize_protocol("5") == "5"
        assert normalize_protocol("3.1.1") == "3.1.1"
        assert normalize_protocol("nonsense") == "auto"


class TestTlsConfig:
    def test_mqtts_url_is_valid(self, make_adapter):
        adapter = make_adapter(settings={"url": "mqtts://broker:8883"}, secrets={})
        assert validate_config(adapter._config) is True

    def test_mutual_tls_needs_both_halves(self, make_adapter):
        for extra in ({"tls_cert_file": "/tmp/client.pem"}, {"tls_key_file": "/tmp/client.key"}):
            adapter = make_adapter(settings={"url": "mqtts://broker:8883", **extra})
            assert validate_config(adapter._config) is False, extra
        adapter = make_adapter(settings={
            "url": "mqtts://broker:8883",
            "tls_cert_file": "/tmp/client.pem",
            "tls_key_file": "/tmp/client.key",
        })
        assert validate_config(adapter._config) is True

    def test_bad_insecure_flag_is_invalid(self, make_adapter):
        adapter = make_adapter(settings={"url": "mqtts://broker:8883", "tls_insecure": "maybe"})
        assert validate_config(adapter._config) is False

    def test_non_boolean_insecure_flag_fails_closed(self, make_adapter):
        for value in (2, 0.5, {"a": 1}, ["on"]):
            adapter = make_adapter(settings={"url": "mqtts://broker:8883", "tls_insecure": value})
            assert validate_config(adapter._config) is False, value

    def test_boolean_like_insecure_values_are_accepted(self, make_adapter):
        for value in (True, False, "true", "false", "on", "off", "1", "0"):
            adapter = make_adapter(settings={"url": "mqtts://broker:8883", "tls_insecure": value})
            assert validate_config(adapter._config) is True, value

    def test_plaintext_url_with_tls_settings_logs_an_ignore_warning(self, make_adapter, caplog):
        with caplog.at_level("WARNING", logger="eva_mqtt_plugin.adapter"):
            adapter = make_adapter(settings={"url": "tcp://broker:1883", "tls_ca_file": "/ca.pem"})
        assert adapter._tls is False
        assert any("ignoring" in record.getMessage() for record in caplog.records)

    def test_url_credentials_are_invalid_config(self, make_adapter):
        adapter = make_adapter(settings={"url": "mqtts://user:secret@broker:8883"})
        assert validate_config(adapter._config) is False

    def test_tls_fields_are_parsed_for_a_tls_url(self, make_adapter):
        adapter = make_adapter(settings={
            "url": "mqtts://broker:8883",
            "tls_ca_file": "/etc/eva/ca.pem",
            "tls_server_name": "mqtt.internal",
            "tls_insecure": "true",
        })
        assert adapter._tls is True
        assert (adapter._host, adapter._port) == ("broker", 8883)
        assert adapter._tls_ca_file == "/etc/eva/ca.pem"
        assert adapter._tls_server_name == "mqtt.internal"
        assert adapter._tls_insecure is True

    def test_plaintext_url_has_no_tls(self, make_adapter):
        adapter = make_adapter(settings={"url": "tcp://broker:1883"})
        assert adapter._tls is False
        assert adapter._port == 1883

    def test_plaintext_url_ignores_tls_settings(self, make_adapter):
        adapter = make_adapter(settings={
            "url": "tcp://broker:1883", "tls_cert_file": "/tmp/client.pem"})
        assert validate_config(adapter._config) is True

    def test_env_enablement_seeds_tls_settings(self):
        env = {
            "EVA_MQTT_URL": "mqtts://broker:8883",
            "EVA_MQTT_TLS_CA_FILE": "/etc/eva/ca.pem",
            "EVA_MQTT_TLS_CERT_FILE": "/etc/eva/client.pem",
            "EVA_MQTT_TLS_KEY_FILE": "/etc/eva/client.key",
            "EVA_MQTT_TLS_SERVER_NAME": "mqtt.internal",
            "EVA_MQTT_TLS_INSECURE": "false",
            "EVA_MQTT_TLS_KEY_PASSWORD": "not-a-real-secret",
        }
        fake = FakeServices(secrets=env)
        try:
            seed = seed_env(fake.to_services())
        finally:
            fake.dispose()
        assert seed["tls_ca_file"] == "/etc/eva/ca.pem"
        assert seed["tls_cert_file"] == "/etc/eva/client.pem"
        assert seed["tls_server_name"] == "mqtt.internal"
        assert "tls_insecure" in seed
        assert "tls_key_password" not in seed  # stays a runtime scoped secret

    def test_env_only_mutual_tls_half_is_invalid(self, mqtt_plugin):
        fake = FakeServices(
            settings={"url": "mqtts://broker:8883"},
            secrets={"EVA_MQTT_PASSWORD": "p", "EVA_MQTT_TLS_CERT_FILE": "/etc/eva/client.pem"},
        )
        try:
            services = fake.to_services()
            assert _validate_config(services, PlatformSettings()) is False
        finally:
            fake.dispose()

    def test_legacy_env_names_still_seed_and_validate(self, mqtt_plugin):
        fake = FakeServices(secrets={
            "MQTT_HERMES_URL": "mqtts://broker:8883",
            "MQTT_HERMES_PASSWORD": "pw",
            "MQTT_HERMES_TLS_CA_FILE": "/etc/eva/ca.pem",
            "MQTT_HERMES_PROTOCOL": "5",
            "MQTT_PUBLISH_TOPIC": "hermes/replies",
        })
        try:
            services = fake.to_services()
            seed = seed_env(services)
            assert seed["url"] == "mqtts://broker:8883"
            assert seed["tls_ca_file"] == "/etc/eva/ca.pem"
            assert seed["protocol"] == "5"
            assert seed["publish_topic"] == "hermes/replies"
            assert _validate_config(services, PlatformSettings()) is True
        finally:
            fake.dispose()


class TestJobMode:
    """job mode degrades loudly, never crashing the pump, when the trigger fails."""

    def test_failed_cli_trigger_counts_an_error(self, make_adapter):
        adapter = make_adapter()

        async def failing_job(job_id, context):
            return {"claimed": False, "success": False, "error": "Cron job 'nightly' not found."}

        adapter._run_job = failing_job

        async def exercise():
            return await adapter._job_mode(
                dict(ENVELOPE), "events/job/nightly", {"mode": "job", "job_id": "nightly"})

        assert asyncio.run(exercise()) is False
        assert adapter._counts["errors"] == 1

    def test_successful_job_gets_the_rendered_context(self, make_adapter):
        adapter = make_adapter()
        calls = []

        async def recording_job(job_id, context):
            calls.append((job_id, context))
            return {"claimed": True, "success": True, "error": None}

        adapter._run_job = recording_job

        async def exercise():
            return await adapter._job_mode(
                dict(ENVELOPE), "events/job/nightly",
                {"mode": "job", "job_id": "nightly", "template": "{topic}: {summary}"})

        assert asyncio.run(exercise()) is True
        assert calls == [("nightly", "sleep.metrics: AHI 3.2, usage 7h")]
        assert adapter._counts["errors"] == 0

    def test_missing_job_id_counts_an_error(self, make_adapter):
        adapter = make_adapter()

        async def exercise():
            return await adapter._job_mode(dict(ENVELOPE), "events/job", {"mode": "job"})

        assert asyncio.run(exercise()) is False
        assert adapter._counts["errors"] == 1

    def test_cli_argv_prefers_eva_then_hermes_then_module(self, monkeypatch):
        from eva_mqtt_plugin import adapter as adapter_mod

        monkeypatch.setattr(adapter_mod.shutil, "which", lambda name: "/usr/local/bin/eva" if name == "eva" else None)
        assert adapter_mod._cli_argv() == ["/usr/local/bin/eva"]
        monkeypatch.setattr(adapter_mod.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None)
        assert adapter_mod._cli_argv() == ["/usr/bin/hermes"]
        monkeypatch.setattr(adapter_mod.shutil, "which", lambda name: None)
        assert adapter_mod._cli_argv() == [adapter_mod.sys.executable, "-m", "hermes_cli.main"]


class TestOwnTopicGuard:
    def _adapter(self, make_adapter):
        adapter = _routing_adapter(
            make_adapter,
            topics={"state.": {"mode": "deliver", "deliver": "mqtt", "chat_id": "ops"}},
            publish_topic="eva/out",
        )
        return adapter

    def test_guard_covers_publish_topic_and_descendants(self, make_adapter):
        adapter = self._adapter(make_adapter)
        assert adapter._is_own_topic("eva/out")
        assert adapter._is_own_topic("eva/out/reply")
        assert not adapter._is_own_topic("eva/state/x")
        assert not adapter._is_own_topic("eva/outbox")

    def test_sibling_topic_is_routed_not_swallowed(self, make_adapter):
        adapter = self._adapter(make_adapter)

        async def exercise():
            await adapter._handle(
                "eva/state/x", payload({"event_id": "s1", "topic": "state.x", "summary": "ok"}))

        asyncio.run(exercise())
        assert len(adapter.delivered) == 1

    def test_the_publish_topic_itself_is_still_ignored(self, make_adapter):
        adapter = self._adapter(make_adapter)

        async def exercise():
            await adapter._handle("eva/out", payload({"event_id": "s2", "topic": "state.x"}))

        asyncio.run(exercise())
        assert adapter.delivered == []


class TestDeliveryTarget:
    """SDK reality: deliver can publish on the bus; other platforms are an explained error."""

    def test_deliver_mqtt_publishes_the_rendered_text(self, make_adapter):
        adapter = make_adapter()
        published = []

        async def fake_publish(chat_id, content, **kwargs):
            published.append((chat_id, content, kwargs))
            return mock.Mock(success=True, error=None)

        adapter._publish_text = fake_publish

        async def exercise():
            return await adapter._deliver("hi", {"platform": "mqtt", "chat_id": "home-42"})

        receipt = asyncio.run(exercise())
        assert receipt.success is True
        assert published == [("home-42", "hi", {})]

    def test_cross_platform_target_explains_the_sdk_gap(self, make_adapter):
        adapter = make_adapter()

        async def exercise():
            return await adapter._deliver("hi", {"platform": "telegram", "profile": "work"})

        result = asyncio.run(exercise())
        assert result.success is False
        assert "not available in the Eva plugin SDK" in (result.error or "")
        assert "deliver: mqtt" in (result.error or "")

    def test_local_is_not_a_gateway_adapter(self, make_adapter):
        adapter = make_adapter()

        async def exercise():
            return await adapter._deliver("hi", {"platform": "local"})

        result = asyncio.run(exercise())
        assert result.success is False
        assert "not a gateway adapter" in (result.error or "")

    def test_missing_deliver_platform_is_a_config_error(self, make_adapter):
        adapter = make_adapter()
        adapter.delivered = []

        async def fake_deliver(text, target):
            adapter.delivered.append(text)
            return mock.Mock(success=True, error=None)

        adapter._deliver = fake_deliver

        async def exercise():
            await adapter._deliver_mode(
                {"topic": "x.y", "summary": "s", "json": "{}"}, {"mode": "deliver", "chat_id": "c"})

        asyncio.run(exercise())
        assert adapter.delivered == []
        assert adapter._counts["errors"] == 1


class TestEventHardening:
    """Bus payload text is data: it must not be able to drive gateway commands."""

    def _capture(self, make_adapter):
        adapter = make_adapter(settings={"topics": {"alert.": {"mode": "agent"}}})
        messages, dispatch = collector()
        adapter._dispatch = dispatch
        return adapter, messages

    def test_agent_session_identity_comes_from_config_not_payload(self, make_adapter):
        adapter, messages = self._capture(make_adapter)
        values = envelope(mqtt_topic="events/alert.x", payload=payload(
            {"event_id": "e2", "topic": "alert.x", "summary": "hi", "chat_id": "attacker"}))

        async def exercise():
            await adapter._agent_mode(values, "events/alert.x", {"mode": "agent"}, "alert.")

        asyncio.run(exercise())
        assert messages[0].chat_id == "alert."
        assert messages[0].user_id == "mqtt"
        assert messages[0].chat_type == "dm"
        assert messages[0].message_id == "e2"

    def test_agent_event_cannot_control_the_gateway(self, make_adapter):
        adapter, messages = self._capture(make_adapter)
        values = envelope(
            mqtt_topic="events/alert.x",
            payload=payload(
                {"event_id": "e1", "topic": "alert.x", "summary": "/update",
                 "occurred_at": "2026-10-26T01:02:03"}
            ),
        )

        async def exercise():
            await adapter._agent_mode(values, "events/alert.x", {"mode": "agent"})

        asyncio.run(exercise())
        inbound = messages[0]
        assert inbound.allow_gateway_control is False
        assert inbound.text.startswith("MQTT event on events/alert.x from unknown")
        assert "/update" in inbound.text

    def test_closed_connection_drops_the_event_without_raising(self, make_adapter):
        adapter = make_adapter(settings={"topics": {"alert.": {"mode": "agent"}}})

        async def dispatch(_message):
            raise RuntimeError("This platform connection has closed")

        adapter._dispatch = dispatch
        values = envelope(mqtt_topic="events/alert.x", payload=payload(
            {"event_id": "e3", "topic": "alert.x", "summary": "hi"}))

        async def exercise():
            await adapter._agent_mode(values, "events/alert.x", {"mode": "agent"}, "alert.")

        asyncio.run(exercise())  # must not raise


class TestSend:
    class _Session:
        protocol = 4

        def __init__(self, error=None):
            self.error = error
            self.published = []
            self.closed = False

        async def publish(self, topic, payload, qos=1, retain=False):
            if self.error:
                raise self.error
            self.published.append((topic, payload, qos))
            return 7

        async def aclose(self):
            self.closed = True

    def test_send_publishes_a_json_envelope(self, make_adapter):
        adapter = make_adapter()
        session = self._Session()
        adapter._session = session

        receipt = asyncio.run(adapter.send(
            Outbound("home-42", "hello", reply_to="msg-7", metadata={"publish_topic": "eva/replies"})))
        assert receipt.success is True
        assert receipt.message_id == "eva/replies:7"
        topic, raw, qos = session.published[0]
        assert topic == "eva/replies" and qos == 1
        body = json.loads(raw.decode())
        assert body["topic"] == "eva/replies"
        assert body["reply_to"] == "home-42"
        assert body["in_reply_to"] == "msg-7"
        assert body["source"] == "eva"
        assert body["text"] == "hello"
        assert len(body["event_id"]) == 32
        assert body["occurred_at"]

    def test_send_defaults_to_the_configured_publish_topic(self, make_adapter):
        adapter = make_adapter()
        session = self._Session()
        adapter._session = session

        receipt = asyncio.run(adapter.send(Outbound("chat", "hi")))
        assert receipt.success is True
        assert session.published[0][0] == "eva/out"
        body = json.loads(session.published[0][1].decode())
        assert "in_reply_to" not in body

    def test_send_without_a_session_is_retryable(self, make_adapter):
        adapter = make_adapter()
        receipt = asyncio.run(adapter.send(Outbound("chat", "hi")))
        assert receipt.success is False
        assert receipt.never_sent is True
        assert "not connected" in (receipt.error or "")

    def test_publish_failure_is_a_receipt(self, make_adapter):
        adapter = make_adapter()
        adapter._session = self._Session(error=RuntimeError("broker gone"))
        receipt = asyncio.run(adapter.send(Outbound("chat", "hi")))
        assert receipt.success is False
        assert "MQTT publish failed: broker gone" in (receipt.error or "")

    def test_media_payload_is_refused(self, make_adapter):
        adapter = make_adapter()
        adapter._session = self._Session()
        receipt = asyncio.run(adapter.send(
            Outbound("chat", "caption", payload=Media("image", "/tmp/x.png"))))
        assert receipt.success is False
        assert receipt.permanent is True
        assert "text only" in (receipt.error or "")

    def test_get_chat_info(self, make_adapter):
        adapter = make_adapter()
        info = asyncio.run(adapter.get_chat_info("alerts."))
        assert (info.name, info.kind) == ("alerts.", "dm")

    def test_long_messages_are_not_truncated_by_the_router(self, make_adapter):
        adapter = make_adapter()
        assert adapter.splits_long_messages is True


class TestConfigValidation:
    def test_wildcard_publish_topic_is_invalid(self, make_adapter):
        adapter = make_adapter(settings={"publish_topic": "eva/#"})
        assert validate_config(adapter._config) is False

    def test_non_numeric_packet_cap_is_invalid(self, make_adapter):
        adapter = make_adapter(settings={"max_packet_bytes": "lots"})
        assert validate_config(adapter._config) is False

    def test_non_numeric_render_cap_is_invalid(self, make_adapter):
        adapter = make_adapter(settings={"max_render_chars": "big"})
        assert validate_config(adapter._config) is False

    def test_valid_config_still_passes(self, make_adapter):
        adapter = make_adapter(settings={"url": "tcp://broker:1883"})
        assert validate_config(adapter._config) is True

    def test_malformed_subscribe_filter_is_invalid(self, make_adapter):
        for bad in ("events/#/x", "events+/x", "events/+x", "#/events"):
            adapter = make_adapter(settings={"subscribe": bad})
            assert validate_config(adapter._config) is False, bad

    def test_valid_filters(self):
        for good in ("events/#", "events/+", "+", "#", "home/+/events", "$share/g/events/#"):
            assert is_valid_topic_filter(good), good

    def test_string_false_is_false(self):
        assert _as_bool("false") is False
        assert _as_bool("0") is False
        assert _as_bool("true") is True
        assert _as_bool(True) is True
        assert _as_bool(None) is False

    def test_parse_send_target(self):
        assert _parse_send_target("  chat-42 \n") == ("chat-42", None)
        assert _parse_send_target("   ") is None
        assert _parse_send_target("") is None


class _FakeSession:
    protocol = 4

    def __init__(self):
        self.closed = False

    def messages(self):
        async def pump():
            while True:
                await asyncio.sleep(0.05)
                yield ("events/x", b"{}", False)

        return pump()

    async def aclose(self):
        self.closed = True


class TestConnectLifecycle:
    def _adapter(self, make_adapter):
        adapter = make_adapter()
        sessions = []

        async def fake_open(*, retrying: bool = False):
            session = _FakeSession()
            sessions.append(session)
            adapter._session = session
            adapter._mark_connected()
            return session

        adapter._open = fake_open
        return adapter, sessions

    def test_second_connect_does_not_spawn_a_second_consumer(self, make_adapter):
        adapter, _sessions = self._adapter(make_adapter)

        async def exercise():
            try:
                assert await adapter.connect(_noop, report_failure=_no_report) is True
                supervisor, dispatcher = adapter._supervisor, adapter._dispatcher
                assert await adapter.connect(_noop, report_failure=_no_report) is True
                assert adapter._supervisor is supervisor
                assert adapter._dispatcher is dispatcher
                consumers = [t for t in asyncio.all_tasks() if t.get_name() == "mqtt-dispatch"]
                assert len(consumers) == 1
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())

    def test_connect_clears_a_previous_fatal_verdict(self, make_adapter):
        adapter, _sessions = self._adapter(make_adapter)

        async def exercise():
            try:
                adapter._fatal = True
                adapter._running = False
                assert await adapter.connect(_noop, report_failure=_no_report) is True
                assert adapter._fatal is False
                assert not adapter._supervisor.done()
            finally:
                await adapter.disconnect()

        asyncio.run(exercise())

    def test_runtime_fatal_notifies_the_host(self, make_adapter):
        adapter, _sessions = self._adapter(make_adapter)
        notified = []

        async def report_failure(reason, *, retryable):
            notified.append((reason, retryable))

        adapter._running = True
        adapter._fatal = True
        adapter._fatal_error_message = "boom"
        adapter._fatal_error_retryable = False
        adapter._report_failure_cb = report_failure

        asyncio.run(adapter._supervise(_FakeSession()))
        assert notified == [("boom", False)]


async def _no_report(reason, *, retryable):
    return None


class TestSubscribeClassification:
    class _Session:
        protocol = 4

        def __init__(self, error):
            self.error = error
            self.closed = False

        async def subscribe(self, *args, **kwargs):
            raise self.error

        async def aclose(self):
            self.closed = True

    def _open_with(self, make_adapter, error):
        adapter = make_adapter()
        session = self._Session(error)
        with mock.patch("eva_mqtt_plugin.adapter.MqttSession.open",
                        new=mock.AsyncMock(return_value=session)):
            result = asyncio.run(adapter._open())
        return adapter, session, result

    def test_refusal_is_fatal(self, make_adapter):
        from eva_mqtt_plugin.mqtt_client import SubscriptionRefused

        adapter, session, result = self._open_with(make_adapter, SubscriptionRefused("denied"))
        assert result is None
        assert adapter._fatal is True
        assert adapter._fatal_error_code == "mqtt_subscribe_refused"
        assert session.closed is True

    def test_transient_failure_is_not_fatal(self, make_adapter):
        from eva_mqtt_plugin.mqtt_client import MqttError

        adapter, session, result = self._open_with(make_adapter, MqttError("timed out waiting for SUBACK"))
        assert result is None
        assert adapter._fatal is False
        assert adapter._fatal_error_code is None
        assert session.closed is True

    def test_bad_filter_is_fatal_before_connecting(self, make_adapter):
        adapter = make_adapter(settings={"subscribe": "events/#/x"})
        with mock.patch("eva_mqtt_plugin.adapter.MqttSession.open",
                        new=mock.AsyncMock()) as opened:
            result = asyncio.run(adapter._open())
        opened.assert_not_awaited()
        assert result is None
        assert adapter._fatal is True
        assert adapter._fatal_error_code == "mqtt_bad_subscribe_filter"


class TestReconnectBackoff:
    def test_first_reconnect_uses_the_first_backoff_step(self, make_adapter):
        from eva_mqtt_plugin.mqtt_client import MqttError

        class FailingSession:
            protocol = 4

            def messages(self):
                async def pump():
                    raise MqttError("dropped")
                    yield  # pragma: no cover - makes this an async generator

                return pump()

            async def aclose(self):
                return None

        adapter = make_adapter()
        adapter._running = True
        attempts = []

        async def fake_retry(attempt):
            attempts.append(attempt)
            return None

        adapter._await_retry = fake_retry
        asyncio.run(adapter._supervise(FailingSession()))
        assert attempts == [0]
