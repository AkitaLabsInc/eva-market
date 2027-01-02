"""``eva atlas ...`` — command-line interface for the holographic memory map."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import atlas_service as svc
from .atlas_core import AtlasError


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", status=1)


def register(plugin) -> None:
    @plugin.cli_command("atlas", "Memory Atlas — holographic mind-map over your library and Eva Echo archive")
    def atlas_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva atlas ingest [--root PATH ...] | search <query> | node <ref> | map | stats | precache\n"
            "     eva atlas path <start> <end> | export | viz | merge | conflicts\n"
            "Settings: plugins.entries.memory-atlas.settings (roots, chunk_chars, max_file_mb, include_archive)"
        )

    @plugin.cli_command(
        "atlas ingest",
        "Extract text from library files, link entities/tokens, lay out clusters, precache",
        arguments=(
            CliArgument("--root", "Extra file or directory root (repeat or use commas)", repeat=True),
            CliArgument("--no-archive", "Skip importing Eva Echo archive notes", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_ingest(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        roots: list[str] = []
        supplied = args.get("root") or ()
        for item in (supplied,) if isinstance(supplied, str) else supplied:
            roots.extend(p.strip() for p in str(item).split(",") if p.strip())
        try:
            row = svc.ingest(ctx.services, roots=roots or None,
                             include_archive=False if args.get("no_archive") else None)
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        st = row.get("stats") or {}
        lines = [
            f"✓ Atlas built: {st.get('nodes', 0)} nodes ({st.get('files', 0)} files, {st.get('notes', 0)} notes, "
            f"{st.get('entities', 0)} entities), {st.get('edges', 0)} edges, {st.get('clusters', 0)} clusters",
        ]
        if row.get("needs_ocr"):
            lines.append(f"  needs OCR (no text extracted): {len(row['needs_ocr'])} file(s)")
        if row.get("errors"):
            lines.append(f"  errors: {len(row['errors'])} (see --json)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "atlas search",
        "Multichannel recall: FTS + vector + entity + graph-walk + recency, fused",
        arguments=(
            CliArgument("query", "What to recall"),
            CliArgument("--limit", "Maximum results", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_search(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.search(ctx.services, str(args.get("query") or ""), limit=int(args.get("limit") or 10))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if not row["results"]:
            return CliResult("Nothing in the atlas matches — try `eva atlas ingest` first, or different words.")
        lines = [f"Atlas recall for {row['query']!r} ({', '.join(f'{k}: {v}' for k, v in row['channels'].items())})"]
        for hit in row["results"]:
            lines.append(f"  [{hit['kind']}] {hit['title']} — via {', '.join(hit['channels'])}")
            if hit["snippet"]:
                lines.append(f"      {hit['snippet'][:160]}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "atlas node",
        "Show one node, its position and its neighbours",
        arguments=(
            CliArgument("ref", "Node ID, file path, exact title, alias or unique title prefix"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_node(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.node(ctx.services, str(args.get("ref") or ""))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [
            f"[{row['kind']}] {row['title']}",
            f"  cluster {row['cluster']} @ ({row['position'][0]}, {row['position'][1]}, {row['position'][2]})",
        ]
        if row["body_excerpt"]:
            lines.append(f"  {row['body_excerpt'][:240]}")
        if row["aliases"]:
            lines.append("  aliases: " + ", ".join(row["aliases"]))
        direct = set()
        for key in ("outgoing", "backlinks", "unresolved"):
            if row[key]:
                lines.append(f"  {key}:")
            for link in row[key][:20]:
                if key == "unresolved":
                    lines.append(f"    - {link['target']} ({link['reason']}, line {link['line']})")
                else:
                    direct.add(link["id"])
                    first = link["references"][0]
                    anchor = f"#{first['heading']}" if first["heading"] else ""
                    label = f" · {first['display']}" if first["display"] else ""
                    source = link["source_path"] if key == "backlinks" else row["source_path"]
                    target = f"{first['target']}{anchor}"
                    lines.append(f"    - {link['title']}{label} ({source}, line {first['line']} → {target})")
        neighbours = [edge for edge in row["neighbours"] if edge["id"] not in direct]
        if neighbours:
            lines.append("  neighbours:")
            for edge in neighbours[:12]:
                lines.append(f"    - {edge.get('title', edge['id'])} ({edge['weight']:.2f})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "atlas map",
        "Export holographic map points (id, kind, title, x/y/z, cluster)",
        arguments=(
            CliArgument("--limit", "Maximum points", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_map(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.map_points(ctx.services, limit=int(args.get("limit") or 2000))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        lines = [f"Atlas map: {len(row['points'])} points, {len(row['clusters'])} clusters"]
        for cluster in row["clusters"][:10]:
            lines.append(f"  cluster {cluster['cluster']} ({cluster['size']}): {'; '.join(cluster['sample'][:3])}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "atlas stats",
        "Atlas size, clusters and cache state",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def atlas_stats(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.stats(ctx.services)
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        st = row["stats"]
        return CliResult(
            f"Atlas: {st['nodes']} nodes ({st['files']} files, {st['chunks']} chunks, {st['notes']} notes, "
            f"{st['entities']} entities), {st['edges']} edges, {st['clusters']} clusters, {st['cache_entries']} cache entries\n"
            f"  Markdown links: {st['resolved_links']} resolved, {st['unresolved_links']} unresolved"
            f" · Note aliases: {st['note_aliases']}\n"
            f"  db: {row['db']}"
        )

    @plugin.cli_command(
        "atlas precache",
        "Precompute per-node context packs for fast recall",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def atlas_precache(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.precache(ctx.services)
        except AtlasError as exc:
            return _fail(exc)
        full = {"precached": row["packed"]}
        if args.get("json"):
            return CliResult(_json(full))
        return CliResult(f"✓ Precached context packs for {row['packed']} nodes")

    @plugin.cli_command(
        "atlas path",
        "Shortest path between two nodes (how are they connected?)",
        arguments=(
            CliArgument("start", "Start node id, title or alias"),
            CliArgument("end", "End node id, title or alias"),
            CliArgument("--depth", "Maximum hops", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_path(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.path(ctx.services, str(args.get("start") or ""), str(args.get("end") or ""),
                           max_depth=int(args.get("depth") or 6))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        titles = [n["title"] for n in row["path"]]
        return CliResult(" → ".join(titles) + f"  ({row['length']} hops)")

    @plugin.cli_command(
        "atlas export",
        "Write the atlas as a folder of markdown notes with wikilinks (Obsidian-style vault)",
        arguments=(
            CliArgument("--out", "Output directory (default <profile>/atlas-vault)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_export(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.export_obsidian(ctx.services, str(args.get("out") or ""))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Exported {row['exported']} notes to {row['dir']}")

    @plugin.cli_command(
        "atlas viz",
        "Write a self-contained interactive HTML map of the atlas (drag to rotate, wheel to zoom)",
        arguments=(
            CliArgument("--out", "Output HTML path (default <profile>/atlas-map.html)"),
            CliArgument("--limit", "Maximum nodes to draw", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def atlas_viz(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.viz(ctx.services, str(args.get("out") or ""), int(args.get("limit") or 2000))
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        return CliResult(f"✓ Wrote {row['path']} ({row['points']} nodes, {row['clusters']} clusters)")


    @plugin.cli_command(
        "atlas merge",
        "Merge entity nodes that differ only by case, punctuation or pluralisation",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def atlas_merge(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.merge_entities(ctx.services)
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        if not row["merged"]:
            return CliResult("Nothing to merge — entity names are already canonical.")
        lines = [f"✓ Merged {row['merged']} entity node(s)"]
        for group in row["groups"]:
            lines.append(f"  {group['canonical']} ← {', '.join(group['merged_titles'])}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "atlas conflicts",
        "Show versioned fact slots whose successive versions differ materially",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def atlas_conflicts(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            row = svc.conflicts(ctx.services)
        except AtlasError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(row))
        items = row["conflicts"]
        if not items:
            return CliResult("No conflicts: every versioned fact slot only changed in small ways.")
        lines = [f"{len(items)} slot conflict(s):"]
        for item in items:
            lines.append(f"  {item['slot']}: {item['older']['title']} → {item['newer']['title']}")
        return CliResult("\n".join(lines))
