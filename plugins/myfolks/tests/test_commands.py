"""Plain-words commands over the encrypted store, plus SDK slash-context owner gating."""

from __future__ import annotations

import json

import pytest

from conftest import messaging_session, run_slash, make_services


@pytest.fixture
def run(vault, mod):
    commands = mod("commands")

    def go(text, answer=None, platform="desktop"):
        return commands.handle(
            text, platform=platform, vault=vault, ask=lambda _q, _c: answer
        )

    return go


def lines_of(vault, name):
    with vault.read() as connection:
        return [
            row[0]
            for row in connection.execute(
                "SELECT text FROM details JOIN cards ON cards.id=details.card_id "
                "WHERE cards.name=? AND details.closed_at IS NULL ORDER BY details.id",
                (name,),
            )
        ]


def live_names(vault):
    with vault.read() as connection:
        return sorted(row[0] for row in connection.execute("SELECT name FROM cards WHERE closed_at IS NULL"))


def test_save_and_lookup_exact_words(run):
    assert run("remember Priya   Likes  TEA, not coffee!") == "New card for Priya. Saved. Undo: /myfolks undo"
    card = run("priya")
    assert "Likes  TEA, not coffee!" in card
    assert card.splitlines()[0] == "Priya"
    assert "1 note · last saved today" in card
    reply = run("priya tea")
    assert "Likes  TEA, not coffee!" in reply
    assert reply.splitlines()[0] == "Priya"
    assert "today · Desktop" in reply


def test_verb_aliases_save_fix_forget_undo(run, vault):
    assert run("note Priya likes tea").startswith("New card for Priya. Saved.")
    assert run("remember Priya likes cake").startswith("Saved to Priya. Undo:")
    assert run("fix Priya").splitlines()[1] == "1. likes tea"
    assert run("fix Priya 1 likes green tea") == "Changed. Undo: /myfolks undo"
    assert set(lines_of(vault, "Priya")) == {"likes green tea", "likes cake"}
    deleted = run("forget Priya 2")
    assert deleted.startswith("Deleted line 2 from Priya. Undo:")
    assert lines_of(vault, "Priya") == ["likes cake"]
    assert run("undo").startswith("Undone: deleted a line on Priya.")
    assert set(lines_of(vault, "Priya")) == {"likes green tea", "likes cake"}


def test_get_and_list_verbs(run):
    run("save Priya is allergic to peanuts")
    run("save Biscuit birthday March 3")
    assert run("get Priya allergy").startswith("Priya\nis allergic to peanuts")
    listing = run("list")
    assert listing == "MyFolks: 2 saved.\nBiscuit\nPriya"


def test_undo_restores_previous_value(run):
    run("save Priya lives in Oslo")
    run("correct Priya 1 lives in Bergen")
    assert run("undo").startswith("Undone: corrected a line on Priya.")
    assert "lives in Oslo" in run("priya")
    assert run("undo").startswith("Undone: saved to Priya.")
    assert run("priya").startswith("No one called priya yet.")


def test_delete_person_keeps_history_and_undo_brings_back(run, vault):
    run("save Rositah lives in Oslo")
    assert run("delete Rositah") == "Deleted Rositah. Undo: /myfolks undo"
    assert live_names(vault) == []
    assert run("undo") == "Undone: deleted Rositah."
    assert live_names(vault) == ["Rositah"]


def test_link_and_follow(run):
    run("save Priya is allergic to peanuts")
    run("save Biscuit birthday March 3")
    assert run("link Priya dog Biscuit") == "Linked: Priya, dog, Biscuit."
    for question in ("priya dog birthday", "priya's dog birthday", "what is priya's dog's birthday"):
        assert run(question).startswith("Biscuit\nbirthday March 3"), question


def test_automatic_link_when_words_are_certain(run):
    run("save Mel likes tea")
    reply = run("save Mel's dog's name Ollie")
    assert "Saved to Mel." in reply and "Linked Ollie as Mel's dog." in reply
    assert run("mel dog").startswith("Ollie")


def test_history_lists_old_and_new_lines(run):
    run("save Priya lives in Oslo")
    run("correct Priya 1 lives in Bergen")
    history = run("history Priya")
    assert history.startswith("Priya: history")
    assert "lives in Oslo" in history and "replaced" in history
    assert "lives in Bergen" in history


def test_terminal_warning_shown_once(vault, mod):
    commands = mod("commands")
    warning = mod("messages").TERMINAL_WARNING
    first = commands.handle("save Priya likes tea", platform="cli", vault=vault)
    assert first.endswith(warning)
    assert warning not in commands.handle("save Priya likes cake", platform="cli", vault=vault)


def test_shared_people_read_and_add(vault, mod):
    man = mod("owner").Sender
    owner_src = man(user_id="111", chat_type="dm")
    reader = man(user_id="222", chat_type="dm")
    adder = man(user_id="333", chat_type="dm")
    with vault.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    mod("commands").handle("save Priya likes tea", platform="cli", vault=vault)

    def send(text, source, shared):
        return mod("commands").handle(text, platform="telegram", source=source, vault=vault, shared=shared)

    assert "likes tea" in send("priya tea", reader, "telegram:222:read")
    assert send("forget Priya", reader, "telegram:222:read") == "MyFolks isn't available here."
    assert send("save Priya likes cake", reader, "telegram:222:read") == "MyFolks isn't available here."
    assert send("list", reader, "telegram:222:read") == "MyFolks isn't available here."
    assert send("get Priya tea", reader, "telegram:222:read").startswith("Priya")
    assert send("save Priya likes cake", adder, "telegram:333:add").startswith("Saved to Priya.")
    assert send("priya cake", adder, "telegram:333:add").startswith("Priya")
    assert send("undo", adder, "telegram:333:add") == "MyFolks isn't available here."
    # group chats are refused even for shared users
    assert send("priya tea", man(user_id="222", chat_type="group"), "telegram:222:read") == "MyFolks isn't available here."
    # an unpaired sender is refused
    assert send("priya tea", man(user_id="999", chat_type="dm"), "telegram:222:read") == "MyFolks isn't available here."
    # owner has full access
    assert "likes tea" in send("priya tea", owner_src, "telegram:222:read")


def test_owner_people_setting_and_pairing(vault, mod):
    man = mod("owner").Sender
    with vault.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    mod("commands").handle("save Priya likes tea", platform="cli", vault=vault)
    with vault.write() as connection:
        code = mod("owner").new_pairing_code(connection)
    assert mod("commands").handle("pair WRONGCOD", platform="telegram", source=man(user_id="222", chat_type="dm"), vault=vault) == "MyFolks isn't available here."
    assert mod("commands").handle(f"pair {code}", platform="telegram", source=man(user_id="222", chat_type="dm"), vault=vault) == "Linked. This chat is now yours."
    assert "likes tea" in mod("commands").handle("priya tea", platform="telegram", source=man(user_id="222", chat_type="dm"), vault=vault)
    # owner_people is an explicit alternative to pairing
    assert "likes tea" in mod("commands").handle("priya tea", platform="telegram", source=man(user_id="333", chat_type="dm"), vault=vault, owners="telegram:333")
    assert mod("commands").handle("priya tea", platform="telegram", source=man(user_id="444", chat_type="dm"), vault=vault, owners="telegram:333") == "MyFolks isn't available here."


def test_group_chat_refused_for_owner_via_sdk_context(tmp_path, mod, plugin_module):
    services = make_services(tmp_path, session=messaging_session(chat_type="group"))
    v = mod("vault").Vault(services.data_dir, keys=mod("device_key").DeviceKeys(services.data_dir, use_keychain=False))
    v.setup()
    mod("commands").handle("save Priya likes tea", platform="cli", vault=v)
    assert run_slash(plugin_module, services, "priya tea") == "MyFolks isn't available here."
    services.dispose()


def test_sdk_slash_owner_private_chat_and_shared_setting(tmp_path, mod, plugin_module):
    services = make_services(
        tmp_path,
        session=messaging_session(user_id="111"),
        settings={"shared_people": "telegram:222:read"},
    )
    v = mod("vault").Vault(services.data_dir, keys=mod("device_key").DeviceKeys(services.data_dir, use_keychain=False))
    v.setup()
    with v.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    mod("commands").handle("save Priya is allergic to peanuts", platform="cli", vault=v)
    reply = run_slash(plugin_module, services, "priya allergy")
    assert reply == "Priya\n**is allergic to peanuts**\ntoday · terminal"
    shared = run_slash(plugin_module, services, "contact", command="contacts")
    assert shared.startswith("No one called contact yet.")
    services.dispose()

    # shared reader in a private chat
    services2 = make_services(
        tmp_path,
        session=messaging_session(user_id="222"),
        settings={"shared_people": "telegram:222:read"},
    )
    v2 = mod("vault").Vault(services2.data_dir, keys=mod("device_key").DeviceKeys(services2.data_dir, use_keychain=False))
    v2.setup()
    with v2.write() as connection:
        connection.execute("INSERT INTO owners(platform,user_id,created_at) VALUES('telegram','111','2026-01-01')")
    mod("commands").handle("save Priya is allergic to peanuts", platform="cli", vault=v2)
    assert "is allergic to peanuts" in run_slash(plugin_module, services2, "priya allergy")
    assert run_slash(plugin_module, services2, "forget Priya") == "MyFolks isn't available here."
    services2.dispose()


def test_first_use_no_store_says_setup(vault, mod):
    fresh = mod("vault").Vault(vault.directory / "fresh", keys=mod("device_key").DeviceKeys(vault.directory / "fresh", use_keychain=False))
    assert mod("commands").handle("priya", platform="cli", vault=fresh) == mod("messages").NOT_SET_UP
