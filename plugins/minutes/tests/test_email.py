"""Offline tests for minutes_email (fake smtplib, no sockets)."""

from __future__ import annotations

import json
import smtplib

import pytest
from conftest import DEEPL_KEY, SMTP_PASSWORD

from hermes_sdk import ToolError


def _settings(smtp_settings, **overrides):
    values = dict(smtp_settings)
    values.update(overrides)
    return values


def test_email_success_starttls_attachments_and_envelope(make_host, fake_smtp, built_minutes, smtp_settings):
    password = "very-secret-smtp-pw"
    host = make_host(
        settings=_settings(smtp_settings),
        secrets={SMTP_PASSWORD: password, DEEPL_KEY: "deepl-secret-key"},
    )
    with host:
        result = host.call_tool(
            "minutes_email",
            {
                "minutes": built_minutes,
                "to": ["bob@example.com", "priya@example.com"],
                "cc": "carol@example.com",
                "bcc": ["audit@example.com"],
            },
        )
    assert isinstance(result, dict) and result["sent"] is True
    assert result["subject"] == "Minutes: Q1 Launch Sync"
    assert result["from"] == "minutes@example.com"
    assert result["to"] == ["bob@example.com", "priya@example.com"]
    assert result["cc"] == ["carol@example.com"]
    assert result["bcc"] == ["audit@example.com"]
    assert result["recipient_count"] == 4
    assert result["smtp"] == {
        "host": "smtp.example.com", "port": 587, "security": "starttls",
        "authenticated": True, "timeout_seconds": 30.0,
    }
    assert [item["filename"] for item in result["attachments"]] == [
        "minutes-q1-launch-sync.md", "minutes-q1-launch-sync.pdf",
    ]
    assert [item["content_type"] for item in result["attachments"]] == ["text/markdown", "application/pdf"]
    assert result["attachments"][0]["size_bytes"] > 100
    assert result["attachments"][1]["size_bytes"] > 500
    assert result["message_id"].startswith("<") and result["message_id"].endswith("@example.com>")
    # The password never appears in the result.
    assert password not in json.dumps(result)
    assert "deepl-secret-key" not in json.dumps(result)

    assert len(fake_smtp.instances) == 1
    client = fake_smtp.instances[0]
    assert client.host == "smtp.example.com" and client.port == 587
    assert client.is_ssl is False
    assert "starttls" in [call[0] if isinstance(call, tuple) else call for call in client.calls]
    assert ("login", "evabot", password) in client.calls
    assert ("send", "minutes@example.com", ["bob@example.com", "priya@example.com", "carol@example.com", "audit@example.com"]) in client.calls
    assert client.calls[-1] == "quit"

    message = client.sent[0]
    assert message["Subject"] == "Minutes: Q1 Launch Sync"
    assert message["To"] == "bob@example.com, priya@example.com"
    assert message["Cc"] == "carol@example.com"
    assert message["Bcc"] is None
    body = message.get_body(preferencelist=("plain",)).get_content()
    assert "Please find the minutes for Q1 Launch Sync (2027-01-15 14:00–15:00 UTC) attached." in body
    assert "The team confirmed the May 1 launch date" in body
    parts = list(message.iter_attachments())
    assert [part.get_filename() for part in parts] == ["minutes-q1-launch-sync.md", "minutes-q1-launch-sync.pdf"]
    md_part = parts[0].get_content()
    assert md_part.startswith("# Q1 Launch Sync") and "| A1 |" in md_part
    pdf_bytes = parts[1].get_payload(decode=True)
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert b"Q1 Launch Sync" in pdf_bytes


def test_email_ssl_mode_without_auth(make_host, fake_smtp, built_minutes, smtp_settings):
    settings = _settings(smtp_settings, smtp_user="", smtp_use_ssl=True, smtp_use_tls=True, smtp_port=465)
    host = make_host(settings=settings)
    with host:
        result = host.call_tool(
            "minutes_email",
            {
                "minutes": built_minutes, "to": "bob@example.com",
                "subject": "Launch minutes", "body": "Custom body text.",
            },
        )
    assert isinstance(result, dict) and result["sent"] is True
    assert result["subject"] == "Launch minutes"
    assert result["smtp"]["security"] == "ssl" and result["smtp"]["authenticated"] is False
    client = fake_smtp.instances[0]
    assert client.is_ssl is True and client.port == 465
    assert not any(isinstance(call, tuple) and call[0] == "login" for call in client.calls)
    assert not any(call == "starttls" or (isinstance(call, tuple) and call[0] == "starttls") for call in client.calls)
    message = client.sent[0]
    assert message.get_body(preferencelist=("plain",)).get_content() == "Custom body text.\n"


def test_email_no_attachments_puts_markdown_in_body(make_host, fake_smtp, built_minutes, smtp_settings):
    host = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: "pw"})
    with host:
        result = host.call_tool(
            "minutes_email",
            {
                "minutes": built_minutes, "to": ["bob@example.com"],
                "attach_markdown": False, "attach_pdf": False,
            },
        )
    assert result["attachments"] == []
    message = fake_smtp.instances[0].sent[0]
    assert list(message.iter_attachments()) == []
    body = message.get_body(preferencelist=("plain",)).get_content()
    assert "Please find the minutes for Q1 Launch Sync (2027-01-15 14:00–15:00 UTC) below." in body
    assert "# Q1 Launch Sync" in body
    assert "| A1 | Finalise launch checklist | Priya Nair | 2027-02-14 | open |" in body


def test_email_markdown_input(make_host, fake_smtp, smtp_settings):
    host = make_host(settings=_settings(smtp_settings, smtp_user=""), secrets={})
    with host:
        result = host.call_tool(
            "minutes_email",
            {"markdown": "# Quick Note\n\n- one\n- two\n", "to": "bob@example.com", "attach_pdf": False},
        )
    assert result["title"] == "Quick Note" and result["subject"] == "Minutes: Quick Note"
    assert [a["filename"] for a in result["attachments"]] == ["minutes-quick-note.md"]
    message = fake_smtp.instances[0].sent[0]
    assert "# Quick Note" in message.get_body(preferencelist=("plain",)).get_content()


def test_email_missing_configuration_errors_name_the_setting(make_host, built_minutes, smtp_settings):
    host = make_host(settings={}, secrets={})
    with host:
        no_host = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(no_host, ToolError)
    assert no_host.details["reason"] == "smtp_not_configured"
    assert "smtp_host" in no_host.message

    host2 = make_host(settings={"smtp_host": "smtp.example.com"})
    with host2:
        no_from = host2.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(no_from, ToolError) and no_from.details["reason"] == "smtp_not_configured"
    assert "smtp_from" in no_from.message

    host3 = make_host(settings=_settings(smtp_settings), secrets={})
    with host3:
        no_pw = host3.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(no_pw, ToolError) and no_pw.details["reason"] == "smtp_not_configured"
    assert SMTP_PASSWORD in no_pw.message

    host4 = make_host(settings=_settings(smtp_settings, smtp_from="not-an-email"), secrets={SMTP_PASSWORD: "pw"})
    with host4:
        bad_from = host4.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(bad_from, ToolError) and bad_from.details["reason"] == "smtp_not_configured"
    assert "smtp_from" in bad_from.message


def test_email_auth_failure_never_leaks_password(make_host, fake_smtp, built_minutes, smtp_settings):
    password = "hunter2-super-secret"
    fake_smtp.fail_auth = smtplib.SMTPAuthenticationError(535, b"5.7.8 authentication failed for hunter2-super-secret")
    host = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: password})
    with host:
        result = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "smtp_auth_failed"
    assert password not in result.message
    assert "[redacted]" in result.message or "EVA_MINUTES_SMTP_PASSWORD" in result.message
    assert "smtp.example.com:587" in result.message
    assert "hunter2-super-secret" not in result.message


def test_email_connect_failure_and_refused_recipients(make_host, fake_smtp, built_minutes, smtp_settings):
    fake_smtp.fail_connect = OSError("Connection refused")
    host = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: "pw"})
    with host:
        failed = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(failed, ToolError) and failed.details["reason"] == "smtp_failed"
    assert "smtp.example.com:587" in failed.message and "Connection refused" in failed.message

    fake_smtp.fail_connect = None
    fake_smtp.refused = {"bob@example.com": (550, b"no such user")}
    host2 = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: "pw"})
    with host2:
        refused = host2.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(refused, ToolError) and refused.details["reason"] == "smtp_failed"
    assert "bob@example.com" in refused.message


def test_email_starttls_not_supported_error(make_host, fake_smtp, built_minutes, smtp_settings):
    fake_smtp.fail_starttls = smtplib.SMTPNotSupportedError("STARTTLS not supported")
    host = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: "pw"})
    with host:
        result = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(result, ToolError) and result.details["reason"] == "smtp_failed"
    assert "STARTTLS" in result.message and "smtp_use_ssl" in result.message


def test_email_recipient_validation_and_subject_injection(make_host, built_minutes, smtp_settings):
    host = make_host(settings=_settings(smtp_settings), secrets={SMTP_PASSWORD: "pw"})
    with host:
        bad_to = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "not-an-email"})
        injected = host.call_tool(
            "minutes_email", {"minutes": built_minutes, "to": "bob@example.com\nBcc: evil@example.com"}
        )
        no_to = host.call_tool("minutes_email", {"minutes": built_minutes, "to": []})
        bad_cc = host.call_tool(
            "minutes_email", {"minutes": built_minutes, "to": "bob@example.com", "cc": ["bad@@example.com"]}
        )
        bad_subject = host.call_tool(
            "minutes_email",
            {"minutes": built_minutes, "to": "bob@example.com", "subject": "Hello\nBcc: evil@example.com"},
        )
        both = host.call_tool(
            "minutes_email", {"minutes": built_minutes, "markdown": "# x", "to": "bob@example.com"}
        )
    for result in (bad_to, injected, no_to, bad_cc, bad_subject, both):
        assert isinstance(result, ToolError) and result.details["reason"] in {"invalid_arguments", "smtp_failed"}
    assert bad_to.details["reason"] == "invalid_arguments"
    assert injected.details["reason"] == "invalid_arguments"
    assert no_to.details["reason"] == "invalid_arguments"
    assert bad_cc.details["reason"] == "invalid_arguments"
    assert bad_subject.details["reason"] == "invalid_arguments"
    assert both.details["reason"] == "invalid_arguments"


def test_email_env_fallback_for_smtp_settings(make_host, fake_smtp, monkeypatch, built_minutes):
    monkeypatch.setenv("EVA_MINUTES_SMTP_HOST", "smtp.env.example")
    monkeypatch.setenv("EVA_MINUTES_SMTP_PORT", "2525")
    monkeypatch.setenv("EVA_MINUTES_SMTP_USER", "envbot")
    monkeypatch.setenv("EVA_MINUTES_SMTP_FROM", "env@example.com")
    host = make_host(settings={"smtp_use_tls": False}, secrets={SMTP_PASSWORD: "env-pw"})
    with host:
        result = host.call_tool("minutes_email", {"minutes": built_minutes, "to": "bob@example.com"})
    assert isinstance(result, dict) and result["sent"] is True
    assert result["smtp"] == {
        "host": "smtp.env.example", "port": 2525, "security": "none",
        "authenticated": True, "timeout_seconds": 30.0,
    }
    client = fake_smtp.instances[0]
    assert client.host == "smtp.env.example" and client.port == 2525
    assert ("login", "envbot", "env-pw") in client.calls
    assert not any(isinstance(call, tuple) and call[0] == "starttls" for call in client.calls)
