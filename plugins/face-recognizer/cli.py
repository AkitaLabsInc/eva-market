"""CLI for ``eva faces status|people|enroll|match|sightings``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import FaceError, FaceStore, iso

ROOT_HELP = (
    "Usage: eva faces status [--json]\n"
    "       eva faces people [list|forget --person-id N] [--json]\n"
    "       eva faces enroll --name NAME --embedding JSON [--embedding JSON]... --consent [--consent-ref REF]\n"
    "       eva faces match --embedding JSON [--camera C] [--threshold F] [--json]\n"
    "       eva faces sightings [--camera C] [--person-id N] [--unknown] [--limit N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _parse_embedding(raw: Any) -> list[float]:
    value = json.loads(str(raw))
    if not isinstance(value, list):
        raise ValueError("embedding must be a JSON list of numbers")
    return value


def register(plugin) -> None:
    @plugin.cli_command("faces", "Face Recognizer — consent-first known people and sightings")
    def faces_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command("faces status", "Counts and threshold",
                        arguments=(CliArgument("--json", "Machine-readable output", flag=True),))
    def faces_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result = FaceStore(ctx.services).status()
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"Faces: people {result['people']} · samples {result['samples']} · "
                         f"sightings {result['sightings']} (unknown {result['unknown_sightings']}) · "
                         f"threshold {result['threshold']}")

    @plugin.cli_command(
        "faces people", "List or forget people",
        arguments=(
            CliArgument("action", "list|forget", default="list"),
            CliArgument("--person-id", "Person id", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def faces_people_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = FaceStore(ctx.services).people(
                action=str(args.get("action") or "list"),
                person_id=int(args["person_id"]) if args.get("person_id") is not None else None)
        except FaceError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if args.get("action") == "forget":
            return CliResult(f"✓ forgot person {result['forgotten']}")
        rows = result.get("people") or []
        if not rows:
            return CliResult("No enrolled people.")
        return CliResult("\n".join(f"  #{p['id']} {p['name']} ({p['samples']} sample(s))" for p in rows))

    @plugin.cli_command(
        "faces enroll", "Enroll a consented person",
        arguments=(
            CliArgument("--name", "Display name"),
            CliArgument("--embedding", "Embedding JSON list (repeat for multiple samples)", repeat=True),
            CliArgument("--consent", "Person consented (required)", flag=True),
            CliArgument("--consent-ref", "Consent reference", default=""),
            CliArgument("--notes", "Notes", default=""),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def faces_enroll_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        raw = args.get("embedding")
        items = [raw] if isinstance(raw, str) else list(raw or [])
        try:
            embeddings = [_parse_embedding(item) for item in items]
        except (ValueError, json.JSONDecodeError) as exc:
            return CliResult(f"✗ --embedding must be a JSON list of numbers ({exc})", 1)
        try:
            result = FaceStore(ctx.services).enroll(
                name=str(args.get("name") or ""), embeddings=embeddings,
                consent=bool(args.get("consent")), consent_ref=str(args.get("consent_ref") or ""),
                notes=str(args.get("notes") or ""))
        except FaceError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(f"✓ enrolled {result['person']['name']} (#{result['person']['id']}, "
                         f"{result['samples']} sample(s))")

    @plugin.cli_command(
        "faces match", "Match an embedding",
        arguments=(
            CliArgument("--embedding", "Embedding JSON list"),
            CliArgument("--camera", "Camera id", default=""),
            CliArgument("--threshold", "Threshold override", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def faces_match_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            embedding = _parse_embedding(args.get("embedding"))
        except (ValueError, json.JSONDecodeError):
            return CliResult("✗ --embedding must be a JSON list of numbers", 1)
        try:
            result = FaceStore(ctx.services).match(
                embedding=embedding, camera=str(args.get("camera") or ""), threshold=args.get("threshold"))
        except FaceError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result["matched"]:
            return CliResult(f"✓ matched {result['person']['name']} ({result['similarity']})")
        return CliResult(f"unknown visitor ({result['similarity']}) — recorded anonymously")

    @plugin.cli_command(
        "faces sightings", "List sightings",
        arguments=(
            CliArgument("--camera", "Camera filter"),
            CliArgument("--person-id", "Known person filter", kind=int),
            CliArgument("--unknown", "Only unknown sightings", flag=True),
            CliArgument("--limit", "Max rows", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def faces_sightings_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        known = False if args.get("unknown") else None
        try:
            rows = FaceStore(ctx.services).sightings(
                camera=args.get("camera"),
                person_id=int(args["person_id"]) if args.get("person_id") is not None else None,
                known=known, limit=int(args["limit"]) if args.get("limit") is not None else 50)
        except FaceError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json({"count": len(rows), "sightings": rows}))
        if not rows:
            return CliResult("No sightings.")
        return CliResult("\n".join(
            f"  #{s['id']} {iso(s['at'])} {s['camera'] or '—'} "
            f"{s.get('person_name') or 'unknown visitor'} ({s['confidence']})" for s in rows))
