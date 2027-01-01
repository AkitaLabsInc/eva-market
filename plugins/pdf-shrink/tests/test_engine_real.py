"""Real-engine checks for PDF Shrink (pikepdf, Pillow; offline).

Skipped when pikepdf is not available to the interpreter — neither the PyPI wheel
(Linux/macOS/Windows) nor the pkgsrc/ports package picked up by the BSD fallback.
"""

from __future__ import annotations

import importlib.util
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_MODULE_COUNTER = 0


def _engine():
    """Load ``engine.py`` as a fresh module (no shared ``_PIKEPDF`` cache)."""
    global _MODULE_COUNTER
    _MODULE_COUNTER += 1
    name = f"pdf_shrink_engine_real_{_MODULE_COUNTER}"
    spec = importlib.util.spec_from_file_location(name, ROOT / "engine.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _have_pikepdf(engine) -> bool:
    try:
        engine._pikepdf()
    except engine.MissingDependency:
        return False
    return True


def _noise_pdf(path: Path, size: int = 1000) -> Path:
    Image = pytest.importorskip("PIL.Image")
    random.seed(17)
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(0, size, 4):
        for x in range(0, size, 4):
            colour = (random.randrange(256), random.randrange(256), random.randrange(256))
            for yy in range(y, min(y + 4, size)):
                for xx in range(x, min(x + 4, size)):
                    px[xx, yy] = colour
    img.save(path, "PDF", resolution=120.0)
    return path


@pytest.mark.parametrize("installed", [False, True], ids=["fallback", "venv-first"])
def test_bsd_pikepdf_import_precedence(monkeypatch, tmp_path, installed):
    engine = _engine()
    venv = tmp_path / "venv" / "site-packages"
    venv.mkdir(parents=True)
    if installed:
        (venv / "pikepdf.py").write_text("__version__ = 'fake-venv'\n")
    site = tmp_path / "pkgsrc" / "site-packages"
    site.mkdir(parents=True)
    (site / "pikepdf.py").write_text("__version__ = 'fake-pkgsrc'\n")
    # The test runner may itself have pikepdf. Only expose the two fixture locations.
    monkeypatch.setattr(engine, "_bsd_site_dirs", lambda: (str(site),))
    monkeypatch.delitem(sys.modules, "pikepdf", raising=False)
    monkeypatch.setattr(sys, "path", [str(venv)])
    try:
        pk = engine._pikepdf()
        assert pk.__version__ == ("fake-venv" if installed else "fake-pkgsrc")
        assert (str(site) in sys.path) is not installed
    finally:
        sys.modules.pop("pikepdf", None)  # do not leak the fake module into later tests


def test_bsd_site_dirs_match_the_running_platform(monkeypatch, tmp_path):
    engine = _engine()
    monkeypatch.setattr(engine, "_BSD_SITE_DIRS", (str(tmp_path),))
    expected = (str(tmp_path),) if sys.platform.startswith(("netbsd", "freebsd")) else ()
    assert engine._bsd_site_dirs() == expected


def test_real_engine_inspects_and_shrinks_a_pdf(tmp_path):
    engine = _engine()
    if not _have_pikepdf(engine):
        pytest.skip("pikepdf is not available on this interpreter/host")
    src = _noise_pdf(tmp_path / "big.pdf")
    source_bytes = src.stat().st_size
    source_hash = engine.sha256_file(src)

    inspection = engine.inspect_pdf(src)
    assert inspection.pages == 1
    assert inspection.bytes == source_bytes
    assert inspection.images

    out = tmp_path / "small.pdf"
    result = engine.shrink_to_target(
        src,
        target_bytes=int(source_bytes * 0.6),
        destination=out,
        max_seconds=90,
    )
    assert result.ok, result.reason
    assert result.output is not None and Path(result.output).resolve() == out.resolve()
    assert out.stat().st_size == result.output_bytes
    assert result.output_bytes <= int(source_bytes * 0.6)
    assert result.output_bytes < source_bytes
    # the source is untouched, by measurement
    assert src.stat().st_size == source_bytes
    assert engine.sha256_file(src) == source_hash
    # the output re-opens cleanly
    with engine._pikepdf().Pdf.open(out) as pdf:
        assert len(pdf.pages) == 1
