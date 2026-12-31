"""Tests for ``eva tabella install``: reporting, OS matrix and consent."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from conftest import load_plugin, make_host


def _cli_mod():
    load_plugin()
    return sys.modules["eva_tabella_plugin.cli"]


# ── OS package-manager matrix ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "platform,family,expected",
    [
        (
            "netbsd10",
            "netbsd",
            [["pkgin", "install", "-y", "pandoc", "tesseract", "texlive-collection-latex"]],
        ),
        (
            "freebsd14",
            "freebsd",
            [["pkg", "install", "-y", "pandoc", "tesseract", "texlive-full"]],
        ),
        (
            "linux",
            "linux",
            [["apt-get", "install", "-y", "pandoc", "tesseract-ocr", "texlive-xetex"]],
        ),
        (
            "darwin",
            "darwin",
            [["brew", "install", "pandoc", "tesseract"], ["brew", "install", "--cask", "basictex"]],
        ),
    ],
)
def test_install_commands_per_os(platform, family, expected, monkeypatch):
    cli = _cli_mod()
    monkeypatch.setattr(cli.sys, "platform", platform)
    monkeypatch.setattr(cli, "_root_prefix", lambda needs_root: [])
    assert cli._os_family() == family
    assert cli._install_commands(family, ["pandoc", "tesseract", "latex"]) == expected


def test_only_missing_tools_are_named_in_the_commands(monkeypatch):
    cli = _cli_mod()
    monkeypatch.setattr(cli, "_root_prefix", lambda needs_root: [])
    assert cli._install_commands("netbsd", ["tesseract"]) == [
        ["pkgin", "install", "-y", "tesseract"]
    ]
    assert cli._install_commands("darwin", ["latex"]) == [
        ["brew", "install", "--cask", "basictex"]
    ]
    assert cli._install_commands("unknown-os", ["pandoc"]) == []


def test_netbsd_root_prefix_uses_sudo_when_available(monkeypatch):
    cli = _cli_mod()
    monkeypatch.setattr(cli.sys, "platform", "netbsd10")

    import os as real_os

    monkeypatch.setattr(real_os, "geteuid", lambda: 1000)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/pkg/bin/sudo" if name == "sudo" else None)
    assert cli._root_prefix(True) == ["sudo"]
    assert cli._root_prefix(False) == []


# ── CLI command behaviour ─────────────────────────────────────────────────────


def _install_test_env(cli, monkeypatch, *, start_present=False):
    state = {"installed": start_present}
    calls = []

    def fake_which(name):
        if name == "sudo":
            return None
        if state["installed"] and name in ("pandoc", "tesseract", "xelatex"):
            return f"/usr/bin/{name}"
        return None

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        assert isinstance(cmd, list)
        state["installed"] = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli, "_os_family", lambda: "netbsd")
    monkeypatch.setattr(cli, "_root_prefix", lambda needs_root: [])
    monkeypatch.setattr(cli.shutil, "which", fake_which)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return state, calls


def test_install_reports_then_installs_with_yes(tmp_path, monkeypatch):
    cli = _cli_mod()
    state, calls = _install_test_env(cli, monkeypatch)
    _module, _services, host = make_host(tmp_path)
    with host:
        result = host.run_command("tabella install", ["--yes"])
    assert result.status == 0, result.text
    assert calls == [["pkgin", "install", "-y", "pandoc", "tesseract", "texlive-collection-latex"]]
    assert "pandoc" in result.text and "tesseract" in result.text and "latex" in result.text
    assert "MISSING" in result.text  # the report before installing
    assert "$ pkgin install -y pandoc tesseract texlive-collection-latex" in result.text
    assert "done." in result.text
    assert "python-docx" in result.text
    assert "eva pm repair" in result.text


def test_install_without_yes_noninteractive_skips(tmp_path, monkeypatch):
    cli = _cli_mod()
    _state, calls = _install_test_env(cli, monkeypatch)
    _module, _services, host = make_host(tmp_path)
    with host:
        result = host.run_command("tabella install", [])
    assert result.status == 1
    assert calls == []
    assert "--yes" in result.text
    assert "Not installing" in result.text


def test_install_prompts_and_respects_no_and_yes(monkeypatch):
    cli = _cli_mod()
    _state, calls = _install_test_env(cli, monkeypatch)

    class FakeUI:
        def __init__(self, answer):
            self.answer = answer
            self.prompts = []

        def confirm(self, prompt, *, default=False):
            self.prompts.append(prompt)
            return self.answer

    ctx_no = SimpleNamespace(ui=FakeUI(False), interactive=True, services=None)
    res = cli.cmd_install(ctx_no, {"yes": False})
    assert res.status == 1 and calls == []
    assert "pkgin install" in ctx_no.ui.prompts[0]
    assert "Skipped" in res.text

    ctx_yes = SimpleNamespace(ui=FakeUI(True), interactive=True, services=None)
    res = cli.cmd_install(ctx_yes, {"yes": False})
    assert res.status == 0, res.text
    assert calls == [["pkgin", "install", "-y", "pandoc", "tesseract", "texlive-collection-latex"]]
    assert len(ctx_yes.ui.prompts) == 1


def test_install_all_present_reports_ok_without_running_anything(tmp_path, monkeypatch):
    cli = _cli_mod()
    _state, calls = _install_test_env(cli, monkeypatch, start_present=True)
    _module, _services, host = make_host(tmp_path)
    with host:
        result = host.run_command("tabella install", [])
    assert result.status == 0, result.text
    assert calls == []
    assert "All external tools tabella uses are installed." in result.text
