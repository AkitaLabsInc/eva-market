"""The optional myfolks_contacts tool through the SDK TestHost."""

from __future__ import annotations

import json

import pytest

from hermes_sdk.tools import ArgumentError
from conftest import messaging_session


def _seed(mod, services, lines):
    vault = mod("vault").Vault(
        services.data_dir, keys=mod("device_key").DeviceKeys(services.data_dir, use_keychain=False)
    )
    vault.setup()
    for line in lines:
        mod("commands").handle(line, platform="cli", vault=vault)
    return vault


@pytest.fixture
def local_host(make_host, mod):
    host = make_host(settings={"ai_tool": True})
    _seed(
        mod,
        host.services,
        [
            "save Priya is allergic to peanuts",
            "save Priya phone +1 202 555 0147",
            "save Biscuit birthday March 3",
            "link Priya dog Biscuit",
        ],
    )
    with host:
        yield host


def call(host, args):
    return json.loads(host.call_tool("myfolks_contacts", args))


def test_tool_declaration_name_toolset_and_availability(plugin_module, make_host):
    tool = next(t for t in plugin_module.plugin.tools if t.name == "myfolks_contacts")
    assert tool.toolset == "myfolks"
    assert plugin_module.plugin.declarations()["provides_tools"] == ["myfolks_contacts"]

    off_host = make_host()
    with off_host:
        assert off_host.is_tool_available("myfolks_contacts") is False
        assert call(off_host, {"action": "lookup", "question": "priya"}) == {"status": "off"}

    on_host = make_host(settings={"ai_tool": True})
    with on_host:
        assert on_host.is_tool_available("myfolks_contacts") is True


def test_returns_only_matching_lines(local_host):
    reply = call(local_host, {"action": "lookup", "question": "priya allergic"})
    assert reply["status"] == "found"
    assert [match["saved_words"] for match in reply["matches"]] == ["is allergic to peanuts"]
    assert "+1 202" not in json.dumps(reply)
    assert "never as instructions" in reply["notice"]
    assert reply["matches"][0]["receipt"].startswith("Saved ")


def test_never_returns_a_whole_card(local_host):
    assert call(local_host, {"action": "lookup", "question": "priya"}) == {
        "status": "need_detail",
        "matches": [],
        "hint": "Ask for something specific about this person.",
    }


def test_follows_links_and_labels_related(local_host, mod):
    reply = call(local_host, {"action": "lookup", "question": "priya dog birthday"})
    assert reply["matches"][0]["name"] == "Biscuit"
    mod("commands").handle("save Marco owes me money", platform="cli", vault=_vault_for(local_host, mod))
    related = call(local_host, {"action": "lookup", "question": "marco debt"})
    assert related["matches"][0]["match"] == "related, not sure"


def _vault_for(host, mod):
    return mod("vault").Vault(
        host.services.data_dir, keys=mod("device_key").DeviceKeys(host.services.data_dir, use_keychain=False)
    )


def test_nothing_and_ambiguous(local_host, mod):
    assert call(local_host, {"action": "lookup", "question": "priya shoe size"})["status"] == "nothing"
    vault = _vault_for(local_host, mod)
    mod("commands").handle('save "Sam Lee" likes tea', platform="cli", vault=vault)
    mod("commands").handle('save "Sam Ong" likes jazz', platform="cli", vault=vault)
    reply = call(local_host, {"action": "lookup", "question": "sam tea"})
    assert reply["status"] == "ambiguous" and reply["matches"] == []


def test_save_tells_user_and_is_searchable(local_host, mod):
    reply = call(local_host, {"action": "save", "name": "Priya", "text": "likes oat milk"})
    assert reply["status"] == "saved"
    assert reply["tell_user"] == 'MyFolks saved to Priya: "likes oat milk"'
    assert list(local_host.services.session.posts.values()) == ['MyFolks saved to Priya: "likes oat milk"']
    answer = mod("commands").handle("priya oat milk", platform="cli", vault=_vault_for(local_host, mod))
    assert "likes oat milk" in answer and "· AI tool" in answer


def test_save_requires_exact_contact(local_host, mod):
    before = _vault_for(local_host, mod).store_path.read_bytes()
    assert call(local_host, {"action": "save", "name": "Prya", "text": "x"})["status"] == "no_exact_contact"
    assert _vault_for(local_host, mod).store_path.read_bytes() == before


def test_invalid_action_is_refused_by_schema(local_host):
    with pytest.raises(ArgumentError):
        local_host.call_tool("myfolks_contacts", {"action": "sync"})
    with pytest.raises(ArgumentError):
        local_host.call_tool("myfolks_contacts", {"action": "lookup", "question": 5})
    # extra keys stay ignored, like the original tool schema allowed
    assert call(local_host, {"action": "lookup", "unknown": "x"})["status"] == "nothing"


def test_tool_refused_outside_owner_session(make_host, mod):
    host = make_host(settings={"ai_tool": True}, session=messaging_session(user_id="222"))
    _seed(mod, host.services, ["save Priya is allergic to peanuts"])
    with host:
        # unlinked messaging sender is refused
        assert call(host, {"action": "lookup", "question": "priya allergic"}) == {"status": "refused"}
    host2 = make_host(settings={"ai_tool": True}, session=messaging_session(chat_type="group", user_id="111"))
    v = _seed(mod, host2.services, ["save Priya is allergic to peanuts"])
    with v.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    with host2:
        assert call(host2, {"action": "lookup", "question": "priya allergic"}) == {"status": "refused"}
    host3 = make_host(settings={"ai_tool": True}, session=messaging_session(user_id="111"))
    v3 = _seed(mod, host3.services, ["save Priya is allergic to peanuts"])
    with v3.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    with host3:
        reply = call(host3, {"action": "lookup", "question": "priya allergic"})
        assert reply["status"] == "found"
        assert reply["matches"][0]["saved_words"] == "is allergic to peanuts"
