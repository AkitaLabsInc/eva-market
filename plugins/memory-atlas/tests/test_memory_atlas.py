"""Offline tests for the Memory Atlas plugin (tmp library + fake archive.db)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "memory-atlas"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


def _plugin():
    name = "eva_memory_atlas_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _sub(name: str):
    _plugin()
    return importlib.import_module(f"eva_memory_atlas_plugin.{name}")


def _docx_bytes(text: str) -> bytes:
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://x"><w:body>'
            f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buffer.getvalue()


def _pdf_bytes(text: str) -> bytes:
    stream = f"BT /F1 24 Tf ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _library(tmp_path: Path) -> Path:
    lib = tmp_path / "library"
    lib.mkdir()
    (lib / "atlas-plan.md").write_text(
        "---\ntags: memory, atlas\n---\n"
        "# Atlas Plan\nThe holographic memory atlas links [[Eva Echo]] notes for Akita Labs.\n"
        "Deduplication and precaching make recall fast for the operations handbook.\n"
        + ("Fractal graph traversal details for the atlas renderer. " * 40)
    )
    (lib / "echo-notes.txt").write_text(
        "Eva Echo stores versioned facts. The atlas precache warms graph neighbours.\n"
        "Operations handbook travellers read the atlas plan weekly.\n"
    )
    (lib / "handbook.html").write_text(
        "<html><body><h1>Operations Handbook</h1><p>Recall channels fuse keyword "
        "and graph neighbours for Akita Labs operators.</p></body></html>"
    )
    (lib / "field.docx").write_bytes(_docx_bytes("Field report: precache warmed the atlas graph for operators."))
    (lib / "scan.pdf").write_bytes(_pdf_bytes("Atlas pdf evidence"))
    (lib / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nnot-a-real-png")
    return lib


def _services(tmp_path, **overrides):
    settings = {"roots": [], "chunk_chars": 1200, "max_file_mb": 20, "include_archive": False}
    settings.update(overrides)
    return FakeServices(settings=settings, profile_home=tmp_path)


def test_extraction_formats(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)  # no tesseract
    lib = _library(tmp_path)
    text, status = core.extract_text(lib / "atlas-plan.md")
    assert status == "ok" and "holographic memory atlas" in text
    assert core.frontmatter_tags(text) == ["memory", "atlas"]
    text, _ = core.extract_text(lib / "handbook.html")
    assert "Operations Handbook" in text and "<html>" not in text
    text, _ = core.extract_text(lib / "field.docx")
    assert "precache warmed" in text
    text, _ = core.extract_text(lib / "scan.pdf")
    assert "Atlas pdf evidence" in text
    text, status = core.extract_text(lib / "photo.png")
    assert status == "needs_ocr" and text == ""


def test_ingest_tree_graph_dedupe_and_layout(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    row = core.ingest_tree(store, [lib])
    assert row["files_seen"] == 6 and row["ingested"] == 6
    assert row["needs_ocr"] and row["needs_ocr"][0].endswith("photo.png")
    stats = store.stats()
    assert stats["files"] == 6 and stats["entities"] >= 3 and stats["edges"] > 0
    # incremental + exact dedupe: unchanged files are skipped, node count stays the same
    again = core.ingest_tree(store, [lib])
    assert again["ingested"] == 0 and again["unchanged"] == 6
    assert store.stats()["files"] == 6
    # entity alias resolves
    echo = store.resolve("eva echo")
    assert echo and echo["kind"] == "entity"
    # clusters + coordinates exist
    node = store.resolve("atlas-plan")
    assert node and node["cluster"] >= 0
    assert (node["x"], node["y"], node["z"]) != (0, 0, 0)
    store.close()


def test_multichannel_search_and_cache(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    core.ingest_tree(store, [lib])
    hit = core.search(store, "precache graph neighbours")
    titles = " ".join(r["title"] for r in hit["results"])
    assert "echo" in titles.lower() or "atlas" in titles.lower()
    assert hit["channels"].get("fts", 0) >= 1
    # graph channel: atlas-plan shares entity Eva Echo with echo-notes
    node = store.resolve("atlas-plan")
    neighbour_titles = [n.get("title", "") for n in store.neighbours(node["id"])]
    assert any("Echo" in t or "echo" in t for t in neighbour_titles)
    # precache packs + query cache
    packed = core.precache(store)
    assert packed["packed"] >= 6
    cached = core.search(store, "precache graph neighbours")
    assert cached == hit
    store.close()


def test_archive_db_ingest(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    db = tmp_path / "memories" / "archive.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE entries(title TEXT, body TEXT, tags TEXT, sha TEXT, created_at REAL, last_used REAL, uses INT)")
    conn.execute("CREATE TABLE keywords(note TEXT, keyword TEXT, term TEXT)")
    conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?)",
                 ("Deploy note", "Deployed the atlas precache for Akita Labs operators.", "ops", "sha1", 1, 1, 0))
    conn.execute("INSERT INTO keywords VALUES (?,?,?)", ("Deploy note", "precache", "precache"))
    conn.commit(); conn.close()
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    row = core.ingest_archive_db(store, db)
    assert row["notes"] == 1
    node = store.resolve("deploy note")
    assert node and node["kind"] == "note"
    assert store.resolve("precache") is not None  # keyword became an alias via entity linking/tags
    store.close()


def test_service_cli_and_tools(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    services = _services(tmp_path, roots=[str(lib)])
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        ing = host.run_command("atlas ingest", {"json": True})
        payload = json.loads(ing.text)
        assert payload["stats"]["files"] == 6 and payload["stats"]["nodes"] >= 10
        found = host.run_command("atlas search", {"query": "precache graph", "json": True})
        assert json.loads(found.text)["results"]
        node_row = host.run_command("atlas node", {"ref": "atlas-plan", "json": True})
        assert json.loads(node_row.text)["kind"] == "file"
        tool = host.call_tool("atlas_stats", {})
        assert tool["stats"]["clusters"] >= 1
        precached = host.call_tool("atlas_precache", {})
        assert precached["packed"] >= 6
        assert host.call_tool("atlas_ingest", {})["unchanged"] == 6
        assert host.call_tool("atlas_search", {"query": "precache", "limit": 1})["results"][0]["id"]
        assert host.call_tool("atlas_node", {"ref": "atlas-plan"})["kind"] == "file"
        assert len(host.call_tool("atlas_map", {"limit": 2})["points"]) == 2
        assert host.call_tool("atlas_path", {"start": "atlas-plan", "end": "echo-notes"})["length"] > 0
        assert Path(host.call_tool("atlas_export", {})["index"]).exists()


def test_incremental_ingest_and_purge(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    first = core.ingest_tree(store, [lib])
    assert first["ingested"] == 6 and first["unchanged"] == 0
    second = core.ingest_tree(store, [lib])
    assert second["ingested"] == 0 and second["unchanged"] == 6
    # touch one file -> only that file is re-ingested
    target = lib / "echo-notes.txt"
    target.write_text(target.read_text() + "\nExtra line about atlas curation.\n")
    import os
    os.utime(target, (target.stat().st_atime, target.stat().st_mtime + 5))
    third = core.ingest_tree(store, [lib])
    assert third["ingested"] == 1 and third["unchanged"] == 5
    # remove a file -> purged
    (lib / "handbook.html").unlink()
    fourth = core.ingest_tree(store, [lib])
    assert fourth["purged"] >= 1
    assert store.resolve("handbook") is None
    store.close()


def test_chunk_spans_provenance(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    core.ingest_tree(store, [lib])
    row = store.conn.execute(
        "SELECT id,span_start,span_end,body FROM nodes WHERE kind='chunk' LIMIT 1").fetchone()
    assert row and row["span_end"] > row["span_start"]
    hit = core.search(store, "fractal graph traversal atlas renderer")
    spans = [r.get("span") for r in hit["results"] if r.get("span")]
    assert spans and spans[0][1] > spans[0][0]
    store.close()


def test_entity_hygiene_and_pagerank_and_path(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    # inject junk entity nodes
    junk_id = store.upsert_node(kind="entity", title="The This", source_id="entity:junk")
    store.commit()
    assert "The" not in core.extract_entities("The atlas Plan This Here")
    core.ingest_tree(store, [lib])
    cleaned = core.cleanup_entities(store)
    assert cleaned["removed"] >= 1
    assert store.node(junk_id) is None
    pr = core.compute_pagerank(store)
    assert pr["nodes"] > 0 and pr["top"]
    top = store.node(pr["top"][0]["id"])
    assert top["pagerank"] > 0
    path = core.find_path(store, "atlas-plan", "echo-notes")
    assert path["length"] >= 1 and path["path"][0]["title"] == "atlas-plan"
    store.close()


def test_vector_channel_and_obsidian_export(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    core.ingest_tree(store, [lib])
    built = core.ensure_vectors(store)
    assert built > 0
    hit = core.search(store, "precache warmed graph neighbours")
    assert hit["channels"].get("vector", 0) >= 1
    assert any("vector" in r["channels"] for r in hit["results"])
    out = tmp_path / "vault"
    exported = core.export_obsidian(store, out)
    assert exported["exported"] >= 4
    files = list(out.glob("*.md"))
    assert files and (out / "index.md").exists()
    assert any("[[Eva Echo]]" in f.read_text() for f in files)
    store.close()


def test_ingest_archive_facts(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    db = tmp_path / "memories" / "archive.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE entries(title TEXT, body TEXT, tags TEXT, sha TEXT, created_at REAL, last_used REAL, uses INT)")
    conn.execute("CREATE TABLE keywords(note TEXT, keyword TEXT, term TEXT)")
    conn.execute("CREATE TABLE facts(slot TEXT, version INT, note INT, title TEXT, body TEXT, tags TEXT, sha TEXT, trust REAL, origin TEXT, valid_from REAL, valid_to REAL, created_at REAL)")
    conn.execute("INSERT INTO facts VALUES ('deploy_channel', 1, 1, 'Deploy channel', 'We ship from staging.', 'ops', 'a', 0.6, 'user', 1700000000, 1701000000, 1700000000)")
    conn.execute("INSERT INTO facts VALUES ('deploy_channel', 2, 2, 'Deploy channel', 'We ship from main.', 'ops', 'b', 0.7, 'user', 1701000000, NULL, 1701000000)")
    conn.commit(); conn.close()
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    row = core.ingest_archive_facts(store, db)
    assert row["facts"] == 2
    first = store.resolve("Deploy channel (v1)")
    second = store.resolve("Deploy channel (v2)")
    assert first and second
    edges = [e for e in store.neighbours(first["id"]) if e["id"] == second["id"]]
    assert edges and any(edge["kind"] == "supersedes" for edge in edges[0]["edges"])
    store.close()


def test_map_html_export(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    core.ingest_tree(store, [lib])
    core.layout(store)
    out = tmp_path / "map.html"
    row = core.render_map_html(store, out)
    assert row["points"] >= 4 and row["clusters"] >= 1
    html = out.read_text()
    assert "Memory Atlas" in html and '"points"' in html and "canvas" in html
    assert "drag to rotate" in html
    store.close()


def test_viz_cli_and_service(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    monkeypatch.setattr(core.shutil, "which", lambda _b: None)
    lib = _library(tmp_path)
    services = _services(tmp_path, roots=[str(lib)])
    pkg = _plugin()
    host = TestHost(pkg.plugin, services=services, plugin_id=PLUGIN_ID)
    with host:
        host.run_command("atlas ingest", {"json": True})
        out = tmp_path / "vue.html"
        row = host.run_command("atlas viz", {"out": str(out), "json": True})
        payload = json.loads(row.text)
        assert payload["points"] >= 4 and out.is_file()


def test_pdf_hex_strings_line_breaks_and_cmap(monkeypatch):
    core = _sub("atlas_core")
    data = (b"%PDF-1.4\n1 0 obj <<>>\nstream\nBT /F1 12 Tf <48656C6C6F> Tj 0 -14 Td (World) Tj ET\nendstream\nendobj\n")
    text = core._pdf_streams_text(data)
    assert "Hello" in text and "World" in text and "\n" in text
    cmap_pdf = (
        b"%PDF-1.4\n1 0 obj <<>>\nstream\n"
        b"1 beginbfchar\n<0001> <0048>\n<0002> <0069>\nendbfchar\nendstream\n"
        b"2 0 obj <<>>\nstream\nBT <000100020001> Tj ET\nendstream\n"
    )
    assert "HiH" in core._pdf_streams_text(cmap_pdf)
    assert core._pdf_hex_decode("FEFF00480069", {}) == "Hi"
    assert core._pdf_unescape(r"\(hi\) \101") == "(hi) A"


def test_archive_fact_conflict_detection(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    db = tmp_path / "memories" / "archive.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE entries(title TEXT, body TEXT, tags TEXT, sha TEXT, created_at REAL, last_used REAL, uses INT)")
    conn.execute("CREATE TABLE keywords(note TEXT, keyword TEXT, term TEXT)")
    conn.execute("CREATE TABLE facts(slot TEXT, version INT, note INT, title TEXT, body TEXT, tags TEXT, sha TEXT, trust REAL, origin TEXT, valid_from REAL, valid_to REAL, created_at REAL)")
    conn.execute("INSERT INTO facts VALUES ('deploy_target', 1, 1, 'Deploy target', 'We deploy to the staging cluster in Montreal.', 'ops', 'a', 0.6, 'user', 1700000000, 1701000000, 1700000000)")
    conn.execute("INSERT INTO facts VALUES ('deploy_target', 2, 2, 'Deploy target', 'All production services now run on the Toronto bare metal.', 'ops', 'b', 0.7, 'user', 1701000000, NULL, 1701000000)")
    conn.commit(); conn.close()
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    row = core.ingest_archive_facts(store, db)
    assert row["facts"] == 2 and row["conflicts"] == 1
    conflicts = core.find_conflicts(store)
    assert len(conflicts) == 1 and conflicts[0]["slot"] == "deploy_target"
    assert "v1" in conflicts[0]["older"]["title"] and "v2" in conflicts[0]["newer"]["title"]
    v2 = store.resolve("Deploy target (v2)")
    assert v2["valid_from"] == 1701000000
    store.close()


def test_merge_entities_folds_variants(monkeypatch, tmp_path):
    core = _sub("atlas_core")
    store = core.AtlasStore(tmp_path / "memories" / "atlas.db")
    canonical = store.upsert_node(kind="entity", title="Atlas Plans", source_id="entity:a")
    variant = store.upsert_node(kind="entity", title="atlas plan", source_id="entity:b")
    note = store.upsert_node(kind="note", title="Note", body="x", source_id="n1")
    store.add_edge(note, canonical, "mentions", 0.6)
    store.add_edge(note, variant, "mentions", 0.7)
    store.add_alias("atlas plan", variant)
    store.commit()
    row = core.merge_entities(store)
    assert row["merged"] == 1 and row["groups"][0]["canonical"] == "Atlas Plans"
    assert store.node(variant) is None and store.node(canonical) is not None
    assert any(e["id"] == canonical for e in store.neighbours(note))
    assert store.resolve("atlas plan")["id"] == canonical
    store.close()


def test_ocr_fallback_reads_text_from_image(tmp_path, monkeypatch):
    import pytest

    core = _sub("atlas_core")
    which = core.shutil.which
    if not all(which(name) for name in ("pbmtext", "pnmtopng", "anytopnm")):
        pytest.skip("netpbm not installed")
    if which("gocr"):
        font = "fixed"
    elif which("ocrad") and which("pamenlarge"):
        font = "bdf"
    else:
        pytest.skip("install gocr or ocrad with pamenlarge")
    # Exercise the portable fallback even on hosts that already have Tesseract.
    monkeypatch.setattr(core.shutil, "which", lambda name: None if name == "tesseract" else which(name))
    bitmap = subprocess.check_output(["pbmtext", "-builtin", font, "-space", "4", "ATLAS OCR 2027"])
    if font == "bdf":
        bitmap = subprocess.check_output(["pamenlarge", "3"], input=bitmap)
    png = tmp_path / "sample.png"
    png.write_bytes(subprocess.check_output(["pnmtopng"], input=bitmap))
    text, status = core.extract_text(png)
    assert status == "ok"
    assert "ATLAS" in text.upper() and "2027" in text
    assert len(text.split()) >= 2


def test_cache_honors_limit_and_query_and_does_not_recall_noise(tmp_path):
    core = _sub("atlas_core")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        for index in range(4):
            core.ingest_text(store, title=f"Gate {index}", text=f"boarding pass {index}")
        assert len(core.search(store, "boarding", limit=1)["results"]) == 1
        assert len(core.search(store, "boarding", limit=3)["results"]) == 3
        assert core.search(store, "BOARDING", limit=3)["query"] == "BOARDING"
        for query in ("   ", "??", "the and"):
            assert core.search(store, query)["results"] == []


def test_incremental_replaces_all_evidence_and_handles_empty_roots(tmp_path):
    core = _sub("atlas_core")
    lib = tmp_path / "library"
    lib.mkdir()
    source = lib / "guide.md"
    source.write_text("[[Amber City]] " + "airport " * 500 + "retiredphrase")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_tree(store, [lib])
        assert core.search(store, "retiredphrase")["results"]
        source.write_text("new material")
        core.ingest_tree(store, [lib])
        assert not core.search(store, "retiredphrase")["results"]
        assert store.stats()["chunks"] == 0
        assert not store.resolve("Amber City")
        source.unlink()
        assert core.ingest_tree(store, [lib])["purged"] > 0
        assert store.stats()["files"] == 0


def test_index_uses_actual_entity_ids_and_rechecks_sha(tmp_path):
    import os

    core = _sub("atlas_core")
    lib = tmp_path / "library"
    lib.mkdir()
    source = lib / "guide.md"
    source.write_text("see [[Amber City]] in summer")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_tree(store, [lib])
        entity = store.resolve("amber city")
        assert entity["title"] == "Amber City"
        assert store.stats()["entities"] == 1
        assert store.neighbours(entity["id"])[0]["title"] == "guide"
        before = source.stat()
        source.write_text("see [[Amber City]] in winter")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert core.ingest_tree(store, [lib])["ingested"] == 1
        assert "winter" in store.resolve("guide")["body"]


def test_ocr_retry_and_scope_of_purge(tmp_path, monkeypatch):
    core = _sub("atlas_core")
    first, other = tmp_path / "first", tmp_path / "other"
    first.mkdir()
    other.mkdir()
    photo = first / "photo.png"
    photo.write_bytes(b"placeholder")
    book = other / "book.md"
    book.write_text("keep this book")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        monkeypatch.setattr(core, "_ocr_image", lambda path: ("", "needs_ocr"))
        assert core.ingest_tree(store, [first, other])["needs_ocr"] == [str(photo)]
        book.unlink()
        monkeypatch.setattr(core, "_ocr_image", lambda path: ("fruit basket", "ok"))
        core.ingest_tree(store, [first])
        assert store.resolve("photo")["body"] == "fruit basket"
        assert store.resolve("book")


def test_echo_rowids_aliases_independent_slots_and_closed_versions(tmp_path):
    core = _sub("atlas_core")
    svc = _sub("atlas_service")
    home = tmp_path / "Eva #1"
    db = home / "memories" / "archive.db"
    db.parent.mkdir(parents=True)
    services = _services(home, include_archive=True, roots=[str(home / "library")])
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("""
            CREATE TABLE entries(title TEXT,body TEXT,tags TEXT,sha TEXT);
            CREATE TABLE keywords(note INTEGER,keyword TEXT,term TEXT);
            CREATE TABLE slots(slot TEXT PRIMARY KEY,note INTEGER);
            CREATE TABLE facts(slot TEXT, version INT, note INT, title TEXT, body TEXT, tags TEXT,
                               sha TEXT, trust REAL, origin TEXT, valid_from INT, valid_to INT);
            INSERT INTO entries VALUES ('Launch', 'We fly Wednesday', 'travel', 'same');
            INSERT INTO entries VALUES ('Launch', 'We fly Wednesday', 'travel', 'same');
            INSERT INTO keywords VALUES (1,'itinerary','itinerary'), (1,'schedule','schedule');
            INSERT INTO slots VALUES ('north',1), ('south',2);
            INSERT INTO facts VALUES ('north',1,1,'Launch','We fly Wednesday','travel','same',0.9,'said',10,NULL);
            INSERT INTO facts VALUES ('south',1,2,'Launch','We fly Wednesday','travel','same',0.4,'said',10,NULL);
        """)
        svc.ingest(services)
        with closing(svc.open_store(services)) as store:
            assert store.stats()["notes"] == 2
            assert store.resolve("schedule") and store.resolve("itinerary")
            assert sorted(row[0] for row in store.conn.execute(
                "SELECT trust FROM nodes WHERE kind='note'")) == [0.4, 0.9]
        with closing(svc.open_store(services)) as store:
            core.ingest_archive_db(store, db)
            core.ingest_archive_facts(store, db)
            assert store.stats()["notes"] == 2
        conn.executescript("""
            DELETE FROM entries;
            DELETE FROM keywords;
            DELETE FROM slots;
            UPDATE facts SET valid_to=11;
        """)
        svc.ingest(services)
        assert not svc.search(services, "Wednesday")["results"]
        with closing(svc.open_store(services)) as store:
            assert store.stats()["notes"] == 2
            assert not store.resolve("itinerary")


def test_exact_spans_preserve_whitespace_and_search_page_provenance(tmp_path):
    core = _sub("atlas_core")
    body = "--- page 1 ---\n" + ("part one.  " * 45) + "\n\n\n\n--- page 2 ---\n" + "zodiac " * 75
    spans = core.chunk_text_spans(body, size=300)
    assert all(body[start:end] == chunk for chunk, start, end in spans)
    assert len(spans) < 12
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_text(store, title="slides", text=body, chunk_size=300)
        hit = next(r for r in core.search(store, "zodiac")["results"] if r["kind"] == "chunk")
        assert hit["page_end"] == 2
        assert "zodiac" in hit["snippet"]


def test_cli_keeps_complete_roots_and_supports_repetition(tmp_path, monkeypatch):
    svc = _sub("atlas_service")
    received = []
    monkeypatch.setattr(svc, "ingest", lambda services, **kw: received.append(kw) or {})
    with TestHost(_plugin().plugin, services=_services(tmp_path), plugin_id=PLUGIN_ID) as host:
        host.run_command("atlas ingest", ["--root", "/one path", "--root", "/two,/three", "--no-archive"])
    assert received == [{"roots": ["/one path", "/two", "/three"], "include_archive": False}]


def test_same_name_files_and_index_survive_vault_export(tmp_path):
    core = _sub("atlas_core")
    out = tmp_path / "vault"
    out.mkdir()
    original = out / "index.md"
    original.write_text("important index")
    for sub in ("north", "south"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "plan.md").write_text(f"route to {sub}")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_tree(store, [tmp_path])
        export = core.export_obsidian(store, out)
        assert original.read_text() == "important index"
        files = sorted(out.glob("*.md"))
        assert len(files) == export["exported"] + 2
        index = Path(export["index"]).read_text()
        assert all(f"[[{p.stem}]]" in index for p in files if "atlas_id:" in p.read_text())
        core.export_obsidian(store, out)
        assert files == sorted(out.glob("*.md"))


def test_spreadsheet_values_and_nested_document_text(tmp_path):
    core = _sub("atlas_core")
    cases = [
        ("book.xlsx", {
            "xl/sharedStrings.xml": "<sst><si><t>London</t></si><si><t>Paris</t></si></sst>",
            "xl/worksheets/sheet1.xml": '<worksheet><row><c t="s"><v>1</v></c><c><v>12500</v></c></row></worksheet>',
        }, ["Paris", "12500"]),
        ("file.odt", {"content.xml": "<doc><p>Review <span>Thursday</span> morning</p></doc>"},
         ["Thursday", "morning"]),
        ("novel.epub", {"text.xhtml": "<html><body><h1>Harbour</h1><p>Visit <b>Dover</b> first</p></body></html>"},
         ["Harbour", "Dover", "first"]),
    ]
    for filename, members, words in cases:
        path = tmp_path / filename
        with zipfile.ZipFile(path, "w") as archive:
            for name, xml in members.items():
                archive.writestr(name, xml)
        text, status = core.extract_text(path)
        assert status == "ok" and all(w in text for w in words), (filename, text)


def test_failed_replacement_keeps_previous_document_and_cache(tmp_path, monkeypatch):
    core = _sub("atlas_core")
    source = tmp_path / "guide.md"
    source.write_text("original itinerary")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_tree(store, [source])
        previous = core.search(store, "itinerary")
        assert previous["results"]
        source.write_text("replacement " * 200)

        def fail(*args):
            raise core.AtlasError("interrupted during graph update")

        monkeypatch.setattr(store, "add_edge", fail)
        assert core.ingest_tree(store, [source])["errors"]
        assert previous == core.search(store, "itinerary")
        assert store.resolve("guide")["body"] == "original itinerary"


def test_search_handles_short_labels_and_unicode_and_weights_each_channel_once(tmp_path):
    core = _sub("atlas_core")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_text(store, title="route", text="Q2 conference in 東京")
        for query in ("Q2", "東京", "conference"):
            hit = core.search(store, query)["results"][0]
            assert hit["title"] == "route" and "fts" in hit["channels"]
        assert hit["channels"] == ["fts", "vector", "recent"]
        assert hit["score"] == round((3 + 0.5 + 0.25) / 61, 6)


def test_default_scan_excludes_echo_working_files_even_after_upgrade(tmp_path):
    svc = _sub("atlas_service")
    core = _sub("atlas_core")
    mem = tmp_path / "memories"
    mem.mkdir()
    reports = ["atlas-eval.md", "archive-curator.md", "memory-eval.md", ".distill-state.json"]
    for name in [*reports, "travel.md"]:
        (mem / name).write_text("draftproposal" if name in reports else "itinerary")
    services = _services(tmp_path, roots=[str(mem)])
    with closing(svc.open_store(services)) as store:
        core.ingest_file(store, mem / reports[0])
        assert core.search(store, "draftproposal")["results"]
    assert svc.ingest(services)["stats"]["files"] == 1
    assert not svc.search(services, "draftproposal")["results"]
    assert svc.search(services, "itinerary")["results"]


def test_recency_does_not_promote_a_shared_question_word(tmp_path):
    core = _sub("atlas_core")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_text(store, title="Journal", text="Here is what the operations team decided.")
        assert not core.search(store, "What is the orbital velocity?")["results"]
        assert core.search(store, "What did the operations team decide?")["results"][0]["title"] == "Journal"


def test_report_name_is_reserved_only_in_the_profile_memory_folder(tmp_path):
    core = _sub("atlas_core")
    memories = tmp_path / "memories"
    notes = tmp_path / "notes"
    for folder in [memories, notes]:
        folder.mkdir()
    (memories / "atlas-eval.md").write_text("generatedexample")
    (notes / "atlas-eval.md").write_text("handwrittenexample")
    with closing(core.AtlasStore(memories / "atlas.db")) as store:
        core.ingest_tree(store, [memories, notes])
        assert not core.search(store, "generatedexample")["results"]
        assert core.search(store, "handwrittenexample")["results"][0]["source_path"] == str(notes / "atlas-eval.md")


def test_unrelated_vector_cannot_resurrect_a_removed_query(tmp_path):
    core = _sub("atlas_core")
    with closing(core.AtlasStore(tmp_path / "atlas.db")) as store:
        core.ingest_text(store, title="Orion (v2)", text="launch date June 15")
        # Regression from a real upgrade. This unrelated word shares a vector bucket.
        assert not core.search(store, "earlierterm")["results"]
        assert "vector" in core.search(store, "launch date")["results"][0]["channels"]


def test_note_links_backlinks_aliases_and_paths_survive_renames(tmp_path):
    svc = _sub("atlas_service")
    vault = tmp_path / "project"
    folder = vault / "Plan"
    folder.mkdir(parents=True)
    services = _services(tmp_path, roots=[str(vault)])
    agenda = folder / "New date.md"
    agenda.write_text("---\naliases:\n  - Launch window\n  - \"Q2\"\ntags:\n  - rollout\n  - approved\n---\n# Timing\nJune 4")
    minutes = vault / "Minutes.md"
    minutes.write_text("See [[Plan/New date#Timing|decision]] and [agenda](Plan/New%20date.md).\n"
                       "Ignore `[[example]]`.\n```md\n[[mock]]\n```\n[[Draft]]")
    assert not svc.ingest(services)["errors"]
    resolved = svc.node(services, "Launch window")
    assert resolved["id"] == svc.node(services, "Plan/New date.md")["id"]
    assert resolved["aliases"] == ["Launch window", "Q2"]
    assert {"approved", "rollout"} <= set(resolved["tags"].split())
    assert [hit["title"] for hit in resolved["backlinks"]] == ["Minutes"]
    stats = svc.stats(services)["stats"]
    assert (stats["note_aliases"], stats["resolved_links"], stats["unresolved_links"]) == (2, 2, 1)
    source = svc.node(services, "Minutes")
    assert [item["title"] for item in source["outgoing"]] == ["New date"]
    assert source["outgoing"][0]["references"][0]["heading"] == "Timing"
    assert [item["target"] for item in source["unresolved"]] == ["Draft"]
    assert svc.path(services, "Minutes", "Q2")["edges"] == ["links_to"]
    assert svc.search(services, "Launch window", limit=1)["results"][0]["id"] == resolved["id"]
    (vault / "Draft.md").write_text("placeholder")
    agenda.rename(folder / "Final.md")
    svc.ingest(services)
    assert svc.stats(services)["stats"]["unresolved_links"] == 2
    revised = svc.node(services, "Minutes")
    assert [item["title"] for item in revised["outgoing"]] == ["Draft"]
    assert {item["target"] for item in revised["unresolved"]} == {"Plan/New date", "Plan/New date.md"}
    assert not svc.node(services, "Final")["backlinks"]


def test_note_links_are_scoped_and_ambiguous_names_are_not_guessed(tmp_path):
    svc = _sub("atlas_service")
    left, right = tmp_path / "work", tmp_path / "home"
    for root in [left, right]:
        root.mkdir()
        (root / "Today.md").write_text("[[Plan]] and [[North/Plan]]")
        (root / "North").mkdir()
        (root / "North/Plan.md").write_text('---\naliases: ["Trip plan", "Summer, fall"]\n---\nready')
    (left / "South").mkdir()
    (left / "South/Plan.md").write_text("second")
    for name in [".obsidian", ".trash", ".git"]:
        (left / name).mkdir()
        (left / name / "cache.json").write_text("obsoleteworkspace")
    services = _services(tmp_path, roots=[str(left), str(right)])
    result = svc.ingest(services)
    assert result["stats"]["files"] == 5
    assert not svc.search(services, "obsoleteworkspace")["results"]
    assert not svc.ingest(services)["ingested"]
    work = svc.node(services, str(left / "Today.md"))
    assert [row["source_path"] for row in work["outgoing"]] == [str(left / "North/Plan.md")]
    assert work["unresolved"][0]["reason"] == "ambiguous"
    assert not svc.node(services, str(right / "Today.md"))["unresolved"]
    assert svc.node(services, str(left / "North/Plan.md"))["aliases"] == ["Trip plan", "Summer, fall"]


def test_export_keeps_aliases_and_explicit_links_point_to_exported_names(tmp_path):
    svc = _sub("atlas_service")
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Minutes.md").write_text("[[Release#Approval|ship it]]\n")
    (vault / "Release.md").write_text("---\naliases: ['X', 'May, June', 'Départ']\n---\n# Approval\nReady")
    services = _services(tmp_path, roots=[str(vault)])
    svc.ingest(services)
    direct = svc.node(services, "DE\u0301PART")
    assert direct["aliases"] == ["X", "May, June", "Départ"]
    assert svc.search(services, "X", limit=1)["results"][0]["id"] == direct["id"]
    out = tmp_path / "export"
    out.mkdir()
    (out / "Release.md").write_text("user-owned")
    svc.export_obsidian(services, str(out))
    assert (out / "Release.md").read_text() == "user-owned"
    generated = next(item for item in out.glob("Release*.md") if item.stem != "Release")
    assert _sub("atlas_notes").properties(generated.read_text())[1] == direct["aliases"]
    assert f"## Outgoing\n- [[{generated.stem}]]" in (out / "Minutes.md").read_text()
    assert "[[Minutes]]" not in generated.read_text()


def test_nested_vaults_and_upgrades_keep_only_in_scope_references(tmp_path):
    svc, core = _sub("atlas_service"), _sub("atlas_core")
    parent = tmp_path / "notes"
    for directory in ["work", "personal"]:
        vault = parent / directory
        (vault / ".obsidian").mkdir(parents=True)
        (vault / "Plan.md").write_text("---\naliases: [Launch]\n---\nReady")
        (vault / "Today.md").write_text("[[Launch]]")
    old = parent / "work/.obsidian/README.md"
    old.write_text("obsoleteworkspace")
    services = _services(tmp_path, roots=[str(parent)])
    with closing(svc.open_store(services)) as store:
        core.ingest_file(store, old)
    report = svc.ingest(services)
    assert report["stats"]["files"] == 4
    assert not svc.search(services, "obsoleteworkspace")["results"]
    for directory in ["work", "personal"]:
        vault = parent / directory
        target = svc.node(services, str(vault / "Plan.md"))
        assert [link["source_path"] for link in target["backlinks"]] == [str(vault / "Today.md")]
    (parent / "work/Plan.md").write_text("---\naliases: [Delivery]\n---\nReady")
    svc.ingest(services)
    assert svc.node(services, str(parent / "work/Today.md"))["unresolved"][0]["reason"] == "missing"
    assert not svc.node(services, str(parent / "personal/Today.md"))["unresolved"]


def test_relative_links_respect_the_selected_file_and_heading(tmp_path):
    svc = _sub("atlas_service")
    root = tmp_path / "vault"
    (root / "Project").mkdir(parents=True)
    (root / "Elsewhere").mkdir()
    (root / "Elsewhere/Minutes.md").write_text("other meeting")
    (root / "Overview.md").write_text("# Next steps")
    (root / "Project/Source.md").write_text(
        "[bad](Minutes.md) [good](../Overview.md#Next%20steps) [offsite](https://example.com/file.md) "
        "[[Future]] [mail](mailto:team@example.com)")
    services = _services(tmp_path, roots=[str(root)])
    svc.ingest(services)
    before = svc.node(services, "Source")
    assert [r["target"] for r in before["unresolved"]] == ["Minutes.md", "Future"]
    assert before["outgoing"][0]["references"][0]["heading"] == "Next steps"
    (root / "Project/Minutes.md").write_text("our meeting")
    svc.ingest(services)
    chosen = svc.node(services, "Project/Minutes")
    assert chosen["backlinks"][0]["title"] == "Source"
    assert not svc.node(services, "Elsewhere/Minutes")["backlinks"]
