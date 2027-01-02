"""CLI handlers for ``eva reticulum status|send|messages|identities|announce|sim|listen``."""
from __future__ import annotations

import json
import time
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RnsError, RnsService, TransportError, iso, library_available

ROOT_HELP = (
    "Usage: eva reticulum status [--json]\n"
    "       eva reticulum announce [--json]\n"
    "       eva reticulum send --to DEST --body TEXT [--title T] [--kind K] [--priority P]\n"
    "       eva reticulum messages [--direction in|out] [--kind K] [--limit N] [--json]\n"
    "       eva reticulum identities [list|add|remove] [--hash HEX] [--name NAME] [--trusted]\n"
    "       eva reticulum sim inject --from HASH --body TEXT [--title T] [--json]\n"
    "       eva reticulum listen --seconds N [--json]\n"
    "\n"
    "Transport is 'sim' by default; 'rns' uses the optional Reticulum + LXMF packages."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _listen(service: RnsService, seconds: float) -> dict[str, Any]:
    if not library_available():
        raise TransportError("optional 'rns' and 'lxmf' Python packages are not installed")
    if getattr(service.transport, "name", "sim") != "rns":
        raise RnsError("listen needs transport=rns", reason="not_rns")
    _retic, router = service.transport.connect()
    received: list[dict[str, Any]] = []

    def _on_message(message: Any) -> None:
        try:
            content = getattr(message, "content", b"")
            if isinstance(content, (bytes, bytearray)):
                content = content.decode("utf-8", errors="replace")
            title = getattr(message, "title", b"")
            if isinstance(title, (bytes, bytearray)):
                title = title.decode("utf-8", errors="replace")
            source = getattr(message, "source_hash", b"")
            if isinstance(source, (bytes, bytearray)):
                source = source.hex()
            uid = getattr(message, "hash", None)
            if isinstance(uid, (bytes, bytearray)):
                uid = uid.hex()
            received.append(service.ingest_incoming({
                "uid": uid or "", "from": str(source), "body": str(content), "title": str(title)}))
        except Exception:
            pass

    try:
        router.register_delivery_callback(_on_message)
    except Exception:
        pass
    try:
        deadline = time.time() + max(1.0, float(seconds))
        while time.time() < deadline:
            time.sleep(0.25)
    finally:
        service.transport.close()
    return {"ok": True, "seconds": seconds, "received": len(received), "messages": received}


def register(plugin) -> None:
    @plugin.cli_command("reticulum", "Reticulum — LXMF messaging and identities")
    def rns_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("reticulum status", "Transport, identity and message counts",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def rns_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RnsService(ctx.services).status()
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Reticulum: transport {result['transport']} "
            f"({'available' if result['transport_available'] else 'unavailable'}) · "
            f"identity {result['identity_name']} ({result['identity'][:12]}…) · "
            f"messages in {result['messages'].get('in', 0)} / out {result['messages'].get('out', 0)} · "
            f"identities {result['identities']}")

    @plugin.cli_command("reticulum announce", "Announce the local identity",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def rns_announce_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RnsService(ctx.services).announce()
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ local identity {result['display_name']} {result['hash']} "
                         f"({'announced' if result['announced'] else 'stored; transport ' + result['transport']})")

    @plugin.cli_command(
        "reticulum send", "Send an LXMF message",
        arguments=(
            CliArgument("--to", "Destination hash or identity name"),
            CliArgument("--body", "Message body"),
            CliArgument("--title", "Title", default=""),
            CliArgument("--kind", "text|alert|status|cmd|swarm", default="text"),
            CliArgument("--priority", "emergency|high|normal|low", default="normal"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rns_send_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RnsService(ctx.services).send(
                destination=str(args.get("to") or ""), body=str(args.get("body") or ""),
                title=str(args.get("title") or ""), kind=str(args.get("kind") or "text"),
                priority=str(args.get("priority") or "normal"))
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        msg = result["message"]
        suffix = f" ({result['error']})" if result.get("error") else ""
        return CliResult(f"{'✓' if result.get('ok') else '✗'} #{msg['id']} → {msg['destination']} "
                         f"[{msg['status']}]{suffix}")

    @plugin.cli_command(
        "reticulum messages", "List messages",
        arguments=(
            CliArgument("--direction", "in|out"),
            CliArgument("--kind", "Kind filter"),
            CliArgument("--status", "Status filter"),
            CliArgument("--limit", "Max messages", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rns_messages_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            rows = RnsService(ctx.services).messages(
                direction=args.get("direction"), kind=args.get("kind"), status=args.get("status"),
                limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "messages": rows}))
        if not rows:
            return CliResult("No messages.")
        return CliResult("\n".join(
            f"  #{m['id']} {iso(m['at'])} {m['direction']} {m['sender'][:10]}→{m['destination'][:10]} "
            f"[{m['kind']}/{m['status']}]: {m['body'][:120]}" for m in rows))

    @plugin.cli_command(
        "reticulum identities", "List, add or remove identities",
        arguments=(
            CliArgument("action", "list|add|remove", default="list"),
            CliArgument("--hash", "Identity hash (add/remove)"),
            CliArgument("--name", "Display name (add)"),
            CliArgument("--trusted", "Mark trusted", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rns_identities_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RnsService(ctx.services).identities(
                action=str(args.get("action") or "list"), identity_hash=args.get("hash"),
                display_name=args.get("name"), trusted=bool(args.get("trusted")))
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        rows = result.get("identities") or []
        if not rows:
            return CliResult("No identities.")
        return CliResult("\n".join(
            f"  {i['hash']} {i['display_name'] or '?'}{' (local)' if i['local'] else ''}"
            f"{' ★' if i['trusted'] else ''}" for i in rows))

    @plugin.cli_command("reticulum sim", "Simulator helpers")
    def rns_sim_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult("Usage: eva reticulum sim inject --from HASH --body TEXT [--title T]")

    @plugin.cli_command(
        "reticulum sim inject", "Inject a simulated inbound message (sim transport only)",
        arguments=(
            CliArgument("--from", "Sender hash"),
            CliArgument("--body", "Message body", default=""),
            CliArgument("--title", "Title", default=""),
            CliArgument("--kind", "Kind", default="text"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rns_sim_inject(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RnsService(ctx.services).inject_sim(
                **{"from": str(args.get("from") or ""), "body": str(args.get("body") or ""),
                   "title": str(args.get("title") or ""), "kind": str(args.get("kind") or "text")})
        except RnsError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ injected message #{result['message']['id']}")

    @plugin.cli_command(
        "reticulum listen", "Listen for LXMF messages with transport=rns",
        arguments=(CliArgument("--seconds", "How long to listen", kind=float, default=30.0),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def rns_listen(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _listen(RnsService(ctx.services), float(args.get("seconds") or 30.0))
        except (RnsError, TransportError) as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ listened {result['seconds']}s · received {result['received']} message(s)")
