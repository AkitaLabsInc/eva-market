"""USB phones: adb/idevice parsers, missing-tool degradation, confirm gate,
path validation and fixed-argv safety — all against an in-memory device
simulator (no real phone, no real adb)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from usb_phones_test_support import ROOT, load_package, submodule

ADB_FIXTURE = (
    "List of devices attached\n"
    "ZX123456\tdevice usb:1-2 product:testproduct model:TestPhone device:testdevice transport_id:1\n"
    "emulator-5554\toffline transport_id:2\n"
    "BAD999\tunauthorized usb:1-3 transport_id:3\n"
    "\n"
    "* daemon not running; starting now at tcp:5037\n"
    "* daemon started successfully\n"
)
IOS_FIXTURE = "00008110-001A2B3C4D5E6F7A\n\n00008020-00AB12CD34EF5678\n"
IOS_SERIAL = "00008110-001A2B3C4D5E6F7A"
ANDROID_SERIAL = "ZX123456"
GETPROPS = {
    "ro.product.manufacturer": "Acme",
    "ro.product.model": "TestPhone One",
    "ro.product.device": "testdevice",
    "ro.build.version.release": "14",
    "ro.build.version.sdk": "34",
    "ro.build.id": "AB1.234",
}
IDEVICEINFO_FIXTURE = (
    "DeviceName: Test iPhone\n"
    "ProductType: iPhone15,2\n"
    "ProductVersion: 17.4\n"
    "BuildVersion: 21E219\n"
    "SerialNumber: SECRET-SERIAL-NUMBER\n"
)
LS_FIXTURE = "IMG_1.jpg\nIMG_2.jpg\nsubfolder\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-png-payload"


def _cp(argv, rc=0, stdout=b"", stderr=b""):
    if isinstance(stdout, str):
        stdout = stdout.encode()
    if isinstance(stderr, str):
        stderr = stderr.encode()
    return subprocess.CompletedProcess(list(argv), rc, stdout=stdout, stderr=stderr)


class FakeRun:
    """In-memory adb / libimobiledevice simulator answering the real output shapes.

    Unknown argv raises AssertionError so an unimplemented shim fails loudly.
    """

    def __init__(self, *, tools=("adb", "idevice_id", "ideviceinfo"),
                 adb_devices=ADB_FIXTURE, udids=IOS_FIXTURE, getprops=None,
                 ls_text=LS_FIXTURE, screenshot_bytes=PNG_BYTES,
                 pull_content=b"pulled-bytes"):
        self.tools = set(tools)
        self.calls: list[list[str]] = []
        self.adb_devices = adb_devices
        self.udids = udids
        self.getprops = dict(GETPROPS if getprops is None else getprops)
        self.ls_text = ls_text
        self.screenshot_bytes = screenshot_bytes
        self.pull_content = pull_content

    def which(self, name):
        return f"/fake/bin/{name}" if name in self.tools else None

    def __call__(self, argv, timeout=30.0):
        argv = [str(a) for a in argv]
        self.calls.append(list(argv))
        base = Path(argv[0]).name
        if len(argv) == 2 and argv[1] == "--version":
            return _cp(argv, stdout=f"{base} 9.9.9-test\nsecond line\n")
        if base == "adb":
            return self._adb(argv)
        if base == "idevice_id" and argv[1:] == ["-l"]:
            return _cp(argv, stdout=self.udids)
        if base == "ideviceinfo" and (len(argv) == 1 or argv[1:] == ["-u", IOS_SERIAL]):
            return _cp(argv, stdout=IDEVICEINFO_FIXTURE)
        raise AssertionError(f"unexpected argv: {argv}")

    def _adb(self, argv):
        rest = list(argv[1:])
        if rest[:1] == ["-s"]:
            assert len(rest) >= 3, f"bad -s argv: {argv}"
            rest = rest[2:]
        if rest == ["devices", "-l"]:
            return _cp(argv, stdout=self.adb_devices)
        if len(rest) == 3 and rest[:2] == ["shell", "getprop"]:
            return _cp(argv, stdout=self.getprops.get(rest[2], "") + "\n")
        if len(rest) == 5 and rest[:4] == ["shell", "ls", "-1", "--"]:
            return _cp(argv, stdout=self.ls_text)
        if len(rest) == 3 and rest[0] == "pull":
            Path(rest[2]).write_bytes(self.pull_content)
            return _cp(argv, stdout=f"{rest[1]}: 1 file pulled\n")
        if rest == ["exec-out", "screencap", "-p"]:
            return _cp(argv, stdout=self.screenshot_bytes)
        raise AssertionError(f"unexpected adb argv: {argv}")


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _install(monkeypatch, fake):
    service = submodule("service")
    monkeypatch.setattr(service, "run", fake)
    monkeypatch.setattr(service, "which", fake.which)
    return service


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["phone_files", "phone_info", "phone_list", "phone_pull",
                            "phone_screenshot", "phone_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: usb-phones" in text and "manifest_version: 2" in text


def test_parsers():
    service = submodule("service")
    phones = service.parse_adb_devices(ADB_FIXTURE)
    assert [p["serial"] for p in phones] == [ANDROID_SERIAL, "emulator-5554", "BAD999"]
    first = phones[0]
    assert first["platform"] == "android" and first["state"] == "device"
    assert first["model"] == "TestPhone" and first["product"] == "testproduct"
    assert first["device"] == "testdevice" and first["transport_id"] == "1"
    assert phones[2]["state"] == "unauthorized"

    assert service.parse_idevice_id(IOS_FIXTURE) == [IOS_SERIAL, "00008020-00AB12CD34EF5678"]

    info = service.parse_ideviceinfo(IDEVICEINFO_FIXTURE)
    assert info["ProductType"] == "iPhone15,2" and info["ProductVersion"] == "17.4"

    assert service.parse_getprop(" 14\n15\n") == "14"
    assert service.parse_getprop("\n\n") is None

    entries, truncated = service.parse_ls_output("a\nb\nc\n", 2)
    assert entries == ["a", "b"] and truncated is True
    entries, truncated = service.parse_ls_output("a\nb\n", 5)
    assert entries == ["a", "b"] and truncated is False


def test_missing_tools_degrade_with_install_hint(tmp_path, monkeypatch):
    fake = FakeRun(tools=())
    _install(monkeypatch, fake)
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.list_(services)
    assert isinstance(result, ToolError), result
    assert result.details["reason"] == "tool_missing"
    assert "are missing" in result.message or "not installed" in result.message
    assert "android-tools-adb" in result.message or "Platform-Tools" in result.message
    status = tools.status(services)
    assert status["android_ready"] is False and status["ready"] is False
    assert status["tools"]["adb"]["install_hint"]


def test_list_both_platforms_and_unauthorized_note(tmp_path, monkeypatch):
    _install(monkeypatch, FakeRun())
    tools = submodule("tools")
    result = tools.list_(_services(tmp_path))
    assert result["count"] == 5
    by_serial = {p["serial"]: p for p in result["phones"]}
    assert by_serial[ANDROID_SERIAL]["platform"] == "android"
    assert by_serial[IOS_SERIAL]["platform"] == "ios"
    assert any("unauthorized" in note and "BAD999" in note for note in result["notes"])
    assert result["tools"] == {"adb": True, "idevice_id": True}


def test_info_android_and_ios(tmp_path, monkeypatch):
    _install(monkeypatch, FakeRun())
    tools = submodule("tools")
    services = _services(tmp_path)
    android = tools.info(services, tools.InfoParams(serial=ANDROID_SERIAL, platform="android"))
    assert android["model"] == "TestPhone One" and android["manufacturer"] == "Acme"
    assert android["android_version"] == "14" and android["sdk"] == "34"
    ios = tools.info(services, tools.InfoParams(serial=IOS_SERIAL, platform="ios"))
    assert ios["product_type"] == "iPhone15,2" and ios["ios_version"] == "17.4"
    # The device SerialNumber from ideviceinfo must not leak into the result.
    assert "SECRET-SERIAL-NUMBER" not in json.dumps(ios)


def test_info_ambiguous_without_serial(tmp_path, monkeypatch):
    _install(monkeypatch, FakeRun())
    tools = submodule("tools")
    result = tools.info(_services(tmp_path), tools.InfoParams())
    assert isinstance(result, ToolError) and result.details["reason"] == "ambiguous_device"


def test_files_listing_and_hard_cap(tmp_path, monkeypatch):
    big_ls = "".join(f"file{i:04d}.txt\n" for i in range(600))
    _install(monkeypatch, FakeRun(ls_text=big_ls))
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.files(services, tools.FilesParams(
        path="/sdcard", serial=ANDROID_SERIAL, platform="android"))
    assert result["count"] == 200 and result["truncated"] is True
    assert result["entries"][0] == "file0000.txt"

    _install(monkeypatch, FakeRun(ls_text=big_ls, tools=("adb", "idevice_id", "ideviceinfo")))
    capped = tools.files(_services(tmp_path, max_file_entries=500), tools.FilesParams(
        path="/sdcard", serial=ANDROID_SERIAL, platform="android", limit=10000))
    assert capped["count"] == 500 and capped["limit"] == 500 and capped["truncated"] is True


def test_files_ios_is_honest_unsupported(tmp_path, monkeypatch):
    _install(monkeypatch, FakeRun())
    tools = submodule("tools")
    result = tools.files(_services(tmp_path), tools.FilesParams(
        path="/Documents", serial=IOS_SERIAL, platform="ios"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "unsupported_platform"


@pytest.mark.parametrize("bad_path", [
    "relative/path", "/sdcard/../etc", "/sdcard/a;b", "/sdcard/$(id)", "/sdcard/a b",
    "/sdcard/a|b", "", "/sdcard/x\ny", "/sdcard/`id`", "/sdcard/a&b",
])
def test_device_path_validation_rejections(bad_path):
    service = submodule("service")
    with pytest.raises(service.PhoneError) as excinfo:
        service.validate_device_path(bad_path)
    assert excinfo.value.reason == "bad_path"


def test_device_path_normalisation():
    service = submodule("service")
    assert service.validate_device_path("/sdcard/") == "/sdcard"
    assert service.validate_device_path("//sdcard//DCIM/") == "/sdcard/DCIM"
    assert service.validate_device_path("/") == "/"


def test_serial_validation():
    service = submodule("service")
    for good in (ANDROID_SERIAL, "emulator-5554", "192.168.1.5:5555", IOS_SERIAL):
        assert service.validate_serial(good) == good
    for bad in ("-s", "-evil", "A B", "A;id", "$(x)", "A|B", "A`B`"):
        with pytest.raises(service.PhoneError) as excinfo:
            service.validate_serial(bad)
        assert excinfo.value.reason == "bad_serial"


def test_pull_requires_confirm_and_never_calls_adb_without_it(tmp_path, monkeypatch):
    fake = FakeRun()
    _install(monkeypatch, fake)
    tools = submodule("tools")
    result = tools.pull(_services(tmp_path), tools.PullParams(
        device_path="/sdcard/DCIM/photo.jpg", serial=ANDROID_SERIAL,
        platform="android", confirm=False))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "confirmation_required"
    assert fake.calls == []


def test_pull_happy_path_fixed_argv_and_default_dest(tmp_path, monkeypatch):
    fake = FakeRun()
    _install(monkeypatch, fake)
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.pull(services, tools.PullParams(
        device_path="/sdcard/DCIM/photo.jpg", serial=ANDROID_SERIAL,
        platform="android", confirm=True))
    assert result["size_bytes"] == len(b"pulled-bytes")
    dest = Path(result["local_path"])
    assert dest.read_bytes() == b"pulled-bytes"
    assert dest.parent == Path(services.data_dir) / "pulls"
    pull_calls = [c for c in fake.calls if "pull" in c]
    assert pull_calls == [["/fake/bin/adb", "-s", ANDROID_SERIAL, "pull",
                           "/sdcard/DCIM/photo.jpg", str(dest)]]


def test_pull_dest_outside_allowed_roots_rejected(tmp_path, monkeypatch):
    fake = FakeRun()
    _install(monkeypatch, fake)
    tools = submodule("tools")
    services = _services(tmp_path)
    outside = tmp_path.parent / "usb-phones-outside.txt"
    result = tools.pull(services, tools.PullParams(
        device_path="/sdcard/photo.jpg", local_path=str(outside),
        serial=ANDROID_SERIAL, platform="android", confirm=True))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "dest_outside_allowed_roots"
    assert not outside.exists()
    assert [c for c in fake.calls if "pull" in c] == []

    escaping = tools.pull(services, tools.PullParams(
        device_path="/sdcard/photo.jpg", local_path="../../escape.txt",
        serial=ANDROID_SERIAL, platform="android", confirm=True))
    assert isinstance(escaping, ToolError)

    # Explicitly enabled setting allows the same outside destination.
    allowed = tools.pull(_services(tmp_path, allow_external_destinations=True),
                         tools.PullParams(
                             device_path="/sdcard/photo.jpg", local_path=str(outside),
                             serial=ANDROID_SERIAL, platform="android", confirm=True))
    try:
        assert allowed["local_path"] == str(outside.resolve())
        assert outside.read_bytes() == b"pulled-bytes"
    finally:
        outside.unlink(missing_ok=True)


def test_screenshot_png_and_ios_unsupported(tmp_path, monkeypatch):
    fake = FakeRun()
    _install(monkeypatch, fake)
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.screenshot(services, tools.ScreenshotParams(
        serial=ANDROID_SERIAL, platform="android"))
    saved = Path(result["path"])
    assert saved.read_bytes() == PNG_BYTES
    assert saved.parent == Path(services.data_dir) / "screenshots"
    assert ["/fake/bin/adb", "-s", ANDROID_SERIAL, "exec-out", "screencap", "-p"] in fake.calls

    ios = tools.screenshot(services, tools.ScreenshotParams(serial=IOS_SERIAL, platform="ios"))
    assert isinstance(ios, ToolError) and ios.details["reason"] == "unsupported_platform"

    _install(monkeypatch, FakeRun(screenshot_bytes=b"not-a-png"))
    bad = tools.screenshot(services, tools.ScreenshotParams(
        serial=ANDROID_SERIAL, platform="android"))
    assert isinstance(bad, ToolError) and bad.details["reason"] == "screenshot_failed"


def test_fixed_argv_safety_source_scan():
    service_src = (ROOT / "service.py").read_text(encoding="utf-8")
    assert "shell=True" not in service_src
    assert "os.system" not in service_src
    assert "shell=False" in service_src
    tools = submodule("tools")
    for params in (tools.InfoParams, tools.FilesParams, tools.PullParams, tools.ScreenshotParams):
        assert "command" not in params.model_fields
        assert "cmd" not in params.model_fields
        assert "shell" not in params.model_fields


def test_cli_status_json_and_pull_confirm_gate(tmp_path, monkeypatch):
    _install(monkeypatch, FakeRun(tools=()))
    module = load_package()
    host = TestHost(module.plugin,
                    services=FakeServices(profile_home=tmp_path),
                    plugin_id="usb-phones")
    with host:
        status = host.run_command("phone status", {"json": True})
        assert status.status == 0
        payload = json.loads(status.text)
        assert payload["tools"]["adb"]["available"] is False

        refused = host.run_command("phone pull", {
            "device_path": "/sdcard/photo.jpg", "serial": ANDROID_SERIAL,
            "platform": "android", "json": True})
        assert refused.status == 1
        assert json.loads(refused.text)["reason"] == "confirmation_required"
