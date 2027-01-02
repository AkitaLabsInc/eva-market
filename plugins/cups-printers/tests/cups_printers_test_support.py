"""Bootstrap + fake CUPS runner for the cups-printers offline tests.

The fake runner replaces ``cups_core.run`` wholesale: it records every argv
list, answers the real CUPS output shapes from tests/fixtures/, fails loudly
on any unexpected command, and can simulate a missing binary, a failing
``lpstat -o`` (lpq fallback) and CUPS permission errors.
"""
from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
PACKAGE_NAME = "eva_cups_printers_plugin"
MUTATING = {"lp", "cancel", "cupsenable", "cupsdisable"}


def load_package():
    if PACKAGE_NAME not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE_NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE_NAME] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE_NAME]


def submodule(file_name: str):
    package = load_package()
    return importlib.import_module(f"{package.__name__}.{file_name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _proc(argv, rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([str(a) for a in argv], rc, stdout, stderr)


class FakeCupsRunner:
    """In-memory CUPS client-tool simulator (strict: unknown argv raises)."""

    def __init__(self, *, missing=(), lpstat_o_fail=False):
        self.calls: list[list[str]] = []
        self.missing = set(missing)
        self.lpstat_o_fail = lpstat_o_fail
        self.text = {
            name: fixture_text(name) for name in (
                "lpstat_p.txt", "lpstat_d.txt", "lpstat_r.txt", "lpstat_o.txt",
                "lpq.txt", "lpoptions_p.txt", "lpoptions_l.txt", "lpstat_l_p.txt")
        }

    def mutating_calls(self) -> list[list[str]]:
        out = []
        for argv in self.calls:
            binary = Path(argv[0]).name
            if binary in MUTATING or (binary == "lpoptions" and "-d" in argv):
                out.append(argv)
        return out

    def __call__(self, argv, timeout=15.0):
        argv = [str(a) for a in argv]
        self.calls.append(list(argv))
        binary = Path(argv[0]).name
        if binary in self.missing:
            return _proc(argv, 127, "", f"{binary}: command not found")
        if binary == "lpstat":
            if "-r" in argv:
                return _proc(argv, 0, self.text["lpstat_r.txt"])
            if "-l" in argv:
                return _proc(argv, 0, self.text["lpstat_l_p.txt"])
            if "-o" in argv:
                if self.lpstat_o_fail:
                    return _proc(argv, 1, "", "lpstat: Unable to contact scheduler\n")
                text = self.text["lpstat_o.txt"]
                extras = [a for a in argv[argv.index("-o") + 1:] if not a.startswith("-")]
                if extras:
                    text = "".join(line for line in text.splitlines(keepends=True)
                                   if line.startswith(extras[0] + "-"))
                return _proc(argv, 0, text)
            if "-d" in argv:
                return _proc(argv, 0, self.text["lpstat_d.txt"])
            if "-p" in argv:
                return _proc(argv, 0, self.text["lpstat_p.txt"])
        elif binary == "lpoptions":
            if "-d" in argv:
                if argv[-1] == "old-printer":
                    return _proc(argv, 1, "", "lpoptions: Forbidden (client-error-forbidden)\n")
                return _proc(argv, 0, "")
            if "-l" in argv:
                return _proc(argv, 0, self.text["lpoptions_l.txt"])
            if "-p" in argv:
                return _proc(argv, 0, self.text["lpoptions_p.txt"])
        elif binary == "lp":
            dest = argv[argv.index("-d") + 1] if "-d" in argv else "office-printer"
            return _proc(argv, 0, f"request id is {dest}-77 (1 file(s))\n")
        elif binary == "lpq":
            return _proc(argv, 0, self.text["lpq.txt"])
        elif binary == "cancel":
            if "other-printer-99" in argv:
                return _proc(argv, 1, "", "cancel: cancel-job failed: Forbidden\n")
            return _proc(argv, 0, "")
        elif binary in ("cupsenable", "cupsdisable"):
            if argv[-1] == "old-printer":
                return _proc(argv, 1, "", f"{binary}: Forbidden (client-error-forbidden)\n")
            return _proc(argv, 0, "")
        raise AssertionError(f"unexpected command: {argv}")
