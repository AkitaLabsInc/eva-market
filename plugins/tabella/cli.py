"""CLI actions for Tabella (``eva tabella install``).

Reports what tabella's external tools and Python packages need on this host and
installs missing external tools through the OS package manager after a prompt
(or immediately with ``--yes``). Nothing here runs during plugin import,
validation or ``eva plugins doctor``.

External-tool matrix:
  NetBSD   pkgin install pandoc tesseract texlive-collection-latex
  FreeBSD  pkg install pandoc tesseract texlive-full
  Linux    apt-get install -y pandoc tesseract-ocr texlive-xetex
  macOS    brew install pandoc tesseract  +  brew install --cask basictex
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import shutil
import subprocess
import sys

from hermes_sdk import CliContext, CliResult

# key, executables to look for (first match wins), what it is for
TOOLS = (
    ("pandoc", ("pandoc",), "format conversion (doc_convert)"),
    ("tesseract", ("tesseract",), "OCR for images and scanned PDFs (doc_read)"),
    ("latex", ("xelatex", "pdflatex"), "PDF output (doc_convert to_format=pdf)"),
)

# Extra fallbacks that improve PDF/OCR behaviour when present (never installed)
OPTIONAL_TOOLS = (
    ("pdftotext", ("pdftotext",), "PDF text fallback when firecrawl-anydoc is unavailable"),
    ("pdftoppm", ("pdftoppm",), "render scanned PDF pages for tesseract OCR"),
)

PY_PACKAGES = (
    ("python-docx", "docx", "create and read .docx"),
    ("openpyxl", "openpyxl", "create and read .xlsx"),
    ("python-pptx", "pptx", "create and read .pptx"),
    ("odfpy", "odf", "create and read .odt/.ods/.odp"),
    ("weasyprint", "weasyprint", "create .pdf from HTML/CSS"),
    ("firecrawl-anydoc", "anydoc", "primary Office/PDF reader (no NetBSD/FreeBSD wheel)"),
    ("liteparse", "liteparse", "OCR engine (no NetBSD/FreeBSD wheel)"),
)

# Package names per OS family (task-specified defaults).
PACKAGES = {
    "netbsd": {
        "manager": "pkgin",
        "pause": ["-y"],
        "pandoc": ["pandoc"],
        "tesseract": ["tesseract"],
        "latex": ["texlive-collection-latex"],
        "sudo": True,
        "hint": "pkgin install pandoc tesseract texlive-collection-latex",
    },
    "freebsd": {
        "manager": "pkg",
        "pause": ["-y"],
        "pandoc": ["pandoc"],
        "tesseract": ["tesseract"],
        "latex": ["texlive-full"],
        "sudo": True,
        "hint": "pkg install pandoc tesseract texlive-full",
    },
    "linux": {
        "manager": "apt-get",
        "pause": ["-y"],
        "pandoc": ["pandoc"],
        "tesseract": ["tesseract-ocr"],
        "latex": ["texlive-xetex"],
        "sudo": True,
        "hint": "sudo apt-get install -y pandoc tesseract-ocr texlive-xetex",
    },
    "darwin": {
        "manager": "brew",
        "pause": [],
        "pandoc": ["pandoc"],
        "tesseract": ["tesseract"],
        "latex": [],  # installed as a separate cask below
        "sudo": False,
        "hint": "brew install pandoc tesseract; brew install --cask basictex",
    },
}


def _os_family() -> str:
    """Platform family for the package-manager matrix."""
    if sys.platform.startswith("netbsd"):
        return "netbsd"
    if sys.platform.startswith("freebsd"):
        return "freebsd"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    return sys.platform or "unknown"


def _which(name: str) -> str | None:
    return shutil.which(name)


def _probe_external() -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for key, names, _purpose in TOOLS:
        path = None
        for name in names:
            path = _which(name)
            if path:
                break
        found[key] = path
    return found


def _probe_optional() -> dict[str, str | None]:
    found: dict[str, str | None] = {}
    for key, names, _purpose in OPTIONAL_TOOLS:
        path = None
        for name in names:
            path = _which(name)
            if path:
                break
        found[key] = path
    return found


def _py_package_version(dist_name: str, module_name: str) -> str | None:
    try:
        if importlib.util.find_spec(module_name) is None:
            return None
    except (ImportError, ValueError):
        return None
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return "installed"


def _root_prefix(needs_root: bool) -> list[str]:
    """``sudo`` when the manager needs root and we are not root."""
    if not needs_root:
        return []
    try:
        import os

        if os.geteuid() == 0:
            return []
    except AttributeError:  # pragma: no cover - non-POSIX
        pass
    return ["sudo"] if shutil.which("sudo") else []


def _install_commands(family: str, missing: list[str]) -> list[list[str]]:
    """Build argv-list package-manager commands for the missing tool keys."""
    spec = PACKAGES.get(family)
    if not spec or not missing:
        return []
    if family == "darwin":
        commands: list[list[str]] = []
        brew_pkgs: list[str] = []
        for key in ("pandoc", "tesseract"):
            if key in missing:
                brew_pkgs.extend(spec[key])
        if brew_pkgs:
            commands.append(["brew", "install", *brew_pkgs])
        if "latex" in missing:
            commands.append(["brew", "install", "--cask", "basictex"])
        return commands

    packages: list[str] = []
    for key in ("pandoc", "tesseract", "latex"):
        if key in missing:
            packages.extend(spec[key])
    if not packages:
        return []
    prefix = _root_prefix(bool(spec.get("sudo")))
    return [[*prefix, spec["manager"], "install", *spec["pause"], *packages]]


def _report_lines() -> tuple[list[str], list[str], dict[str, str | None]]:
    external = _probe_external()
    lines = ["tabella external tools", "----------------------"]
    for key, _names, purpose in TOOLS:
        path = external.get(key)
        state = f"found: {path}" if path else "MISSING"
        lines.append(f"  {key:<10} {state:<34} {purpose}")

    optional = _probe_optional()
    lines.append("")
    lines.append("optional fallbacks (helpful, not required):")
    for key, _names, purpose in OPTIONAL_TOOLS:
        path = optional.get(key)
        state = f"found: {path}" if path else "not installed"
        lines.append(f"  {key:<10} {state:<34} {purpose}")

    lines.append("")
    lines.append("Python packages (installed by Eva's plugin manager):")
    for dist, module, purpose in PY_PACKAGES:
        version = _py_package_version(dist, module)
        state = version if version else "MISSING"
        lines.append(f"  {dist:<18} {state:<12} {purpose}")
    lines.append("")
    lines.append("If a Python package is MISSING: run `eva pm repair` (or reinstall the "
                 "plugin with `eva plugins install tabella --force`), then restart Eva.")
    missing = [key for key, _names, _purpose in TOOLS if external.get(key) is None]
    return lines, missing, external


def cmd_install(ctx: CliContext, args) -> CliResult:
    """Report external tools and Python packages; install missing tools with consent."""
    assume_yes = bool(args.get("yes"))
    family = _os_family()
    lines, missing, _external = _report_lines()

    if not missing:
        lines.append("All external tools tabella uses are installed.")
        return CliResult("\n".join(lines), 0)

    spec = PACKAGES.get(family)
    if spec is None:
        lines.append(f"Missing external tools: {', '.join(missing)}")
        lines.append(
            f"No package-manager mapping for {family}; install pandoc, tesseract "
            "and a TeX engine (xelatex or pdflatex) manually."
        )
        return CliResult("\n".join(lines), 1)

    commands = _install_commands(family, missing)
    lines.append(f"Missing external tools: {', '.join(missing)}")
    lines.append(f"Install command for {family}: {spec['hint']}")
    if not commands:
        return CliResult("\n".join(lines), 1)

    if assume_yes:
        proceed = True
    elif ctx.ui is not None and ctx.interactive:
        prompt = "Install missing tools now with: " + " && ".join(" ".join(c) for c in commands) + "?"
        proceed = bool(ctx.ui.confirm(prompt, default=False))
    else:
        proceed = False
        lines.append(
            "Not installing: no interactive terminal to confirm. Re-run "
            "`eva tabella install --yes` to install, or run the command above manually."
        )

    if not proceed:
        if ctx.ui is not None and ctx.interactive:
            lines.append("Skipped. You can run the command above manually later.")
        return CliResult("\n".join(lines), 1)

    for cmd in commands:
        lines.append("$ " + " ".join(cmd))
        try:
            result = subprocess.run(cmd, check=False)
            if result.returncode != 0:
                lines.append(f"  command failed (exit {result.returncode})")
        except OSError as exc:
            lines.append(f"  could not run: {exc}")

    after = _probe_external()
    still = [key for key, _names, _purpose in TOOLS if after.get(key) is None]
    lines.append("")
    lines.append("done." if not still else "Still missing: " + ", ".join(still))
    return CliResult("\n".join(lines), 0 if not still else 1)


def cmd_group(ctx: CliContext, args) -> CliResult:
    """``eva tabella`` without a subcommand prints the available actions."""
    return CliResult("usage: eva tabella install [--yes]", 2)
