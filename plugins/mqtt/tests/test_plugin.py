"""SDK wiring: the platform declaration, settings/secrets resolution and standalone send."""

from __future__ import annotations

import asyncio

from hermes_sdk.platform import Outbound, PlatformSettings
from hermes_sdk.testing import FakeServices, TestHost

from conftest import DEFAULT_SECRETS, DEFAULT_SETTINGS, new_adapter


class TestPlatformDeclaration:
    def _platform(self, mqtt_plugin):
        platforms = mqtt_plugin.plugin.platforms
        assert len(platforms) == 1
        return platforms[0]

    def test_name_label_kind(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        assert (platform.name, platform.label) == ("mqtt", "MQTT")
        assert platform.required_env == ("EVA_MQTT_URL", "EVA_MQTT_PASSWORD")
        assert platform.home_channel_env == "EVA_MQTT_HOME_CHANNEL"
        assert platform.shared_env_prefixes == ("EVA_MQTT_", "MQTT_")
        assert platform.allowed_users_env == "EVA_MQTT_ALLOWED_USERS"
        assert platform.allowlist_suppresses_pairing is True
        assert platform.traits.max_message_length == 262_144
        assert platform.traits.splits_long_messages is True
        assert platform.traits.supports_message_editing is False
        assert platform.traits.emoji == "📡"
        assert platform.traits.pii_safe is True
        assert "MQTT event bus" in platform.traits.platform_hint

    def test_available_is_true_stdlib_only(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        fake = FakeServices()
        try:
            assert platform.available(fake.to_services()) is True
        finally:
            fake.dispose()

    def test_configured_reads_settings_secrets_and_token(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        fake = FakeServices(
            settings={"url": "tcp://broker:1883"}, secrets={"EVA_MQTT_PASSWORD": "pw"})
        try:
            services = fake.to_services()
            assert platform.configured(services, PlatformSettings()) is True
            assert platform.configured(services, PlatformSettings(token="cfg-pw")) is True
        finally:
            fake.dispose()
        fake = FakeServices()
        try:
            services = fake.to_services()
            assert platform.configured(services, PlatformSettings()) is False
            # platform settings (token + extra url) alone are enough
            assert platform.configured(
                services,
                PlatformSettings(token="cfg-pw", extra={"url": "tcp://broker:1883"}),
            ) is True
        finally:
            fake.dispose()

    def test_configured_accepts_legacy_env_names(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        fake = FakeServices(secrets={
            "MQTT_HERMES_URL": "tcp://broker:1883",
            "MQTT_HERMES_PASSWORD": "pw",
        })
        try:
            services = fake.to_services()
            assert platform.configured(services, PlatformSettings()) is True
        finally:
            fake.dispose()

    def test_seed_reads_environment(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        fake = FakeServices(secrets={
            "EVA_MQTT_URL": "mqtts://broker:8883",
            "EVA_MQTT_USER": "eva-user",
            "MQTT_SUBSCRIBE": "house/#",
            "EVA_MQTT_PROTOCOL": "5",
            "MQTT_PUBLISH_TOPIC": "eva/replies",
            "EVA_MQTT_TLS_CA_FILE": "/etc/eva/ca.pem",
        })
        try:
            seeded = platform.seed(fake.to_services())
            assert seeded["url"] == "mqtts://broker:8883"
            assert seeded["username"] == "eva-user"
            assert seeded["subscribe"] == "house/#"
            assert seeded["protocol"] == "5"
            assert seeded["publish_topic"] == "eva/replies"
            assert seeded["tls_ca_file"] == "/etc/eva/ca.pem"
            assert "password" not in seeded
        finally:
            fake.dispose()
        fake = FakeServices()
        try:
            assert platform.seed(fake.to_services()) == {}
        finally:
            fake.dispose()

    def test_parse_target_strips_the_target(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        assert platform.parse_target("  home-42  ") == ("home-42", None)
        assert platform.parse_target("   ") is None

    def test_standalone_and_dashboard_declared(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        assert platform.standalone_send is mqtt_plugin.standalone_send
        assert platform.dashboard is not None
        assert platform.dashboard.label == "MQTT"
        assert "EVA_MQTT_URL" in platform.dashboard.env_vars
        assert "EVA_MQTT_ALLOWED_USERS" in platform.dashboard.env_vars
        assert platform.dashboard.docs_url.endswith("/plugins/mqtt#readme")

    def test_create_builds_a_transport(self, mqtt_plugin):
        platform = self._platform(mqtt_plugin)
        fake = FakeServices(settings=DEFAULT_SETTINGS, secrets=DEFAULT_SECRETS)
        try:
            adapter = platform.create(fake.to_services(), PlatformSettings())
            assert isinstance(adapter, mqtt_plugin.MqttAdapter)
            assert adapter._host == "broker"
            assert adapter._port == 1883
            assert adapter._tls is False
            assert adapter._password == "secret"
        finally:
            fake.dispose()

    def test_loads_under_testhost(self, mqtt_plugin):
        host = TestHost(
            mqtt_plugin.plugin,
            services=FakeServices(settings=DEFAULT_SETTINGS, secrets=DEFAULT_SECRETS),
            plugin_id="mqtt",
        )
        with host:
            assert host.plugin_id == "mqtt"


class TestConfigResolution:
    def test_plugin_settings_drive_config(self, mqtt_plugin):
        fake = FakeServices(settings={
            "url": "mqtts://broker:8883",
            "username": "eva-user",
            "subscribe": "house/#",
            "protocol": "5",
            "publish_topic": "eva/replies",
            "accept_retained": True,
            "max_concurrent": "2",
            "max_packet_bytes": 1024,
            "max_render_chars": 200,
            "tls_ca_file": "/ca.pem",
            "tls_server_name": "mqtt.internal",
            "tls_insecure": False,
        }, secrets={"EVA_MQTT_PASSWORD": "pw"})
        try:
            adapter = mqtt_plugin.MqttAdapter(fake.to_services(), PlatformSettings())
            assert adapter._host == "broker" and adapter._port == 8883 and adapter._tls is True
            assert adapter._username == "eva-user"
            assert adapter._subscribe == "house/#"
            assert adapter._protocol == "5"
            assert adapter._publish_topic == "eva/replies"
            assert adapter._accept_retained is True
            assert adapter._concurrency == 2
            assert adapter._max_packet_bytes == 1024
            assert adapter._max_render_chars == 200
            assert adapter._tls_ca_file == "/ca.pem"
            assert adapter._tls_server_name == "mqtt.internal"
        finally:
            fake.dispose()

    def test_platform_extra_wins_over_plugin_settings(self, mqtt_plugin):
        fake = FakeServices(
            settings={"url": "tcp://settings-broker:1883", "username": "from-settings"},
            secrets={"EVA_MQTT_PASSWORD": "pw"},
        )
        try:
            adapter = mqtt_plugin.MqttAdapter(fake.to_services(), PlatformSettings(extra={
                "url": "mqtts://extra-broker:8883", "username": "from-extra"}))
            assert adapter._host == "extra-broker" and adapter._tls is True
            assert adapter._username == "from-extra"
        finally:
            fake.dispose()

    def test_environment_is_the_last_fallback(self, mqtt_plugin):
        fake = FakeServices(secrets={
            "EVA_MQTT_URL": "tcp://env-broker:1884",
            "EVA_MQTT_USER": "env-user",
            "EVA_MQTT_PASSWORD": "env-pw",
            "MQTT_SUBSCRIBE": "env/#",
            "EVA_MQTT_PROTOCOL": "3.1.1",
            "MQTT_PUBLISH_TOPIC": "env/out",
        })
        try:
            adapter = mqtt_plugin.MqttAdapter(fake.to_services(), PlatformSettings())
            assert adapter._host == "env-broker" and adapter._port == 1884
            assert adapter._username == "env-user"
            assert adapter._password == "env-pw"
            assert adapter._subscribe == "env/#"
            assert adapter._protocol == "3.1.1"
            assert adapter._publish_topic == "env/out"
        finally:
            fake.dispose()

    def test_defaults(self, mqtt_plugin):
        adapter = new_adapter(mqtt_plugin, settings={"url": "tcp://broker"}, secrets={}, base=False)
        try:
            assert adapter._username == "eva"
            assert adapter._subscribe == "events/#"
            assert adapter._protocol == "auto"
            assert adapter._publish_topic == "eva/out"
            assert adapter._tls is False
            assert adapter._client_id.startswith("eva-")
        finally:
            adapter._fake_services.dispose()


class TestStandaloneSend:
    def test_requires_url_and_password(self, mqtt_plugin):
        fake = FakeServices()
        try:
            receipt = asyncio.run(mqtt_plugin.standalone_send(
                fake.to_services(), Outbound("home", "hi"), PlatformSettings()))
        finally:
            fake.dispose()
        assert receipt.success is False
        assert "broker url is not configured" in (receipt.error or "")

        fake = FakeServices(settings={"url": "tcp://broker:1883"})
        try:
            receipt = asyncio.run(mqtt_plugin.standalone_send(
                fake.to_services(), Outbound("home", "hi"), PlatformSettings()))
        finally:
            fake.dispose()
        assert receipt.success is False
        assert "EVA_MQTT_PASSWORD" in (receipt.error or "")

    def test_refuses_media_payload(self, mqtt_plugin):
        from hermes_sdk.platform import Media

        fake = FakeServices(
            settings={"url": "tcp://broker:1883"}, secrets={"EVA_MQTT_PASSWORD": "pw"})
        try:
            receipt = asyncio.run(mqtt_plugin.standalone_send(
                fake.to_services(),
                Outbound("home", "caption", payload=Media("image", "/tmp/x.png")),
                PlatformSettings(),
            ))
        finally:
            fake.dispose()
        assert receipt.success is False
        assert "text only" in (receipt.error or "")

    def test_publishes_envelope_over_loopback_broker(self, mqtt_plugin):
        from test_mqtt_client import FakeBroker
        import json

        async def exercise():
            async with FakeBroker(protocol=4) as broker:
                fake = FakeServices(settings={
                    "url": f"tcp://127.0.0.1:{broker.port}",
                    "username": "eva",
                    "publish_topic": "eva/out",
                }, secrets={"EVA_MQTT_PASSWORD": "pw"})
                try:
                    receipt = await mqtt_plugin.standalone_send(
                        fake.to_services(),
                        Outbound("home-42", "hello from cron", reply_to="msg-7"),
                        PlatformSettings(),
                    )
                finally:
                    fake.dispose()
                assert receipt.success is True, receipt.error
                assert receipt.message_id.startswith("eva/out:")
                assert 3 in broker.types(), "no PUBLISH reached the broker"
                body = broker.body_of(3)
                topic_len = int.from_bytes(body[:2], "big")
                payload = body[2 + topic_len + 2 + 1:]  # v3.1.1: topic + pid + payload
                envelope = json.loads(payload.decode())
                assert envelope["topic"] == "eva/out"
                assert envelope["reply_to"] == "home-42"
                assert envelope["in_reply_to"] == "msg-7"
                assert envelope["source"] == "eva"
                assert envelope["text"] == "hello from cron"

        asyncio.run(exercise())
