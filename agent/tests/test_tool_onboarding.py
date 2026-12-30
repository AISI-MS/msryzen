"""Tests for declarative plugin installability, remote install route, install_tool HITL, and Windows packaging."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from starlette.testclient import TestClient

from msryzen.deepagents_ext.approval import build_interrupt_on, should_interrupt_install_tool
from msryzen.deepagents_ext.plugin_tools import make_install_tool
from msryzen.protocol import (
    DiscoveryError,
    PlatformSpec,
    PluginSpec,
    current_platform,
    invalidate_probe_cache,
    is_plugin_installable,
    load_registry,
    plugin_download_url,
    probe_all_plugins,
    resolve_program,
)
from msryzen.runtime import (
    DownloadOptions,
    InstallProgressEvent,
    ToolkitError,
    install_plugin,
    install_registered_plugin,
)
from msryzen.runtime.toolkit import _SafeRedirectHandler, _stream_download_sha256
from msryzen.runtime.version_probe import compare_versions, enrich_statuses_with_versions, invalidate_version_cache
from msryzen.server import create_app


def _build_zip_bytes(entries: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, (data, mode) in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


def _seed_plugin_root(
    tmp_path: Path,
    *,
    plugin_id: str,
    license_meta: dict[str, Any],
    acquire: dict[str, Any],
    bin_dir: str = "bin",
) -> Path:
    root = tmp_path / "repo"
    plat = current_platform()
    p_dir = root / "plugins" / plugin_id
    s_dir = p_dir / "skills" / f"{plugin_id}-cmd"
    s_dir.mkdir(parents=True)
    (root / "plugins" / "filetypes.yml").write_text(
        yaml.safe_dump({"protocol": 1, "types": {"txt": {"extensions": [".txt"], "label": "Text"}}}),
        encoding="utf-8",
    )
    (p_dir / "plugin.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": plugin_id,
            "version": "1.0.0",
            "license": license_meta,
            "platforms": {
                plat: {
                    "bin_dir": bin_dir,
                    "exe_suffix": ".exe" if plat == "win-64" else "",
                    "acquire": acquire,
                }
            },
        }),
        encoding="utf-8",
    )
    (s_dir / "tool.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": f"{plugin_id}-cmd",
            "program": "demo_bin",
            "inputs": [{"name": "raw", "types": ["txt"], "required": True}],
            "params": {},
            "command": {"args": ["{input:raw}"]},
        }),
        encoding="utf-8",
    )
    (s_dir / "SKILL.md").write_text(
        f"---\nname: {plugin_id}-cmd\ndescription: Demo.\n---\n# Demo\n",
        encoding="utf-8",
    )
    return root


class _FakeResponse(io.BytesIO):
    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


class _FakeOpener:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.seen_urls: list[str] = []

    def open(self, url: str, timeout: float = 0.0) -> _FakeResponse:
        _ = timeout
        self.seen_urls.append(url)
        return _FakeResponse(self._payload)


@pytest.fixture(autouse=True)
def _clean_cache() -> Any:
    invalidate_probe_cache()
    yield
    invalidate_probe_cache()


@pytest.mark.parametrize("platform", ["linux-64", "win-64"])
def test_builtin_plugins_installability_and_official_links(platform: str) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    registry = load_registry(repo_root / "plugins", platform=platform)
    plugins = {t.plugin.id: t.plugin for t in registry.tools.values()}

    assert is_plugin_installable(plugins["sage"], platform) is True
    sage_url = plugin_download_url(plugins["sage"], platform)
    assert sage_url is not None and sage_url.startswith("https://github.com/lazear/sage/releases/")

    for manual_id in ("toppic-suite", "openms", "fragpipe", "diann", "msconvert", "informed-proteomics"):
        assert is_plugin_installable(plugins[manual_id], platform) is False
        url = plugin_download_url(plugins[manual_id], platform)
        assert url is not None and url.startswith("https://"), f"{manual_id} missing HTTPS URL on {platform}"


def test_is_plugin_installable_fails_closed_for_unsafe_or_restricted_specs() -> None:
    valid_sha = "a" * 64
    base_url = "https://example.com/pkg-1.0.zip"
    good = PluginSpec(
        protocol=1,
        id="ok-tool",
        version="1.0",
        license={"spdx": "MIT", "redistributable": True},
        platforms={"linux-64": PlatformSpec(acquire={"source": "url", "url": base_url, "sha256": valid_sha})},
    )
    assert is_plugin_installable(good, "linux-64") is True
    assert is_plugin_installable(good, "linux-64", is_user_plugin=True) is False

    non_redis = good.model_copy(update={"license": {"spdx": "Custom", "redistributable": False}})
    assert is_plugin_installable(non_redis, "linux-64") is False

    http_only = good.model_copy(
        update={"platforms": {"linux-64": PlatformSpec(acquire={"source": "url", "url": "http://example.com/a.zip", "sha256": valid_sha})}}
    )
    assert is_plugin_installable(http_only, "linux-64") is False

    cred_url = good.model_copy(
        update={"platforms": {"linux-64": PlatformSpec(acquire={"source": "url", "url": "https://u:p@example.com/a.zip", "sha256": valid_sha})}}
    )
    assert is_plugin_installable(cred_url, "linux-64") is False
    assert plugin_download_url(cred_url, "linux-64") is None


def test_remote_only_rejects_file_http_non_redistributable_and_redirect_downgrade(tmp_path: Path) -> None:
    valid_sha = "b" * 64
    local_zip = tmp_path / "pkg.zip"
    local_zip.write_bytes(_build_zip_bytes({"bin/demo_bin": (b"ok", 0o100755)}))
    file_plugin = PluginSpec(
        protocol=1,
        id="file-pkg",
        version="1.0",
        license={"redistributable": True},
        platforms={"linux-64": PlatformSpec(acquire={"source": "url", "url": local_zip.as_uri(), "sha256": valid_sha})},
    )
    with pytest.raises(ToolkitError) as file_err:
        install_plugin(file_plugin, "linux-64", tmp_path / "tools", remote_only=True)
    assert file_err.value.code == "INVALID_URL"

    non_redis = PluginSpec(
        protocol=1,
        id="prop-pkg",
        version="1.0",
        license={"redistributable": False},
        platforms={"linux-64": PlatformSpec(acquire={"source": "url", "url": "https://example.com/a.zip", "sha256": valid_sha})},
    )
    with pytest.raises(ToolkitError) as lic_err:
        install_plugin(non_redis, "linux-64", tmp_path / "tools", remote_only=True)
    assert lic_err.value.code == "NON_REDISTRIBUTABLE"

    handler = _SafeRedirectHandler(frozenset({"https"}), "ok-pkg")
    req = urllib.request.Request("https://example.com/a.zip")
    with pytest.raises(ToolkitError) as redir_err:
        handler.redirect_request(req, object(), 302, "Found", {}, "http://example.com/downgrade.zip")
    assert redir_err.value.code == "INVALID_URL"


def test_stream_download_enforces_max_bytes_and_emits_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(b"0123456789abcdef")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args, **_kw: opener)
    dest = tmp_path / "out.zip"
    events: list[InstallProgressEvent] = []
    sha = _stream_download_sha256(
        "https://example.com/ok.zip",
        dest,
        options=DownloadOptions(allowed_schemes=frozenset({"https"}), plugin_id="ok-pkg", on_progress=events.append),
    )
    assert sha == hashlib.sha256(b"0123456789abcdef").hexdigest()
    assert events and events[0].phase == "downloading" and events[-1].downloaded_bytes == 16 and events[-1].percent == 100.0

    with pytest.raises(ToolkitError) as size_err:
        _stream_download_sha256(
            "https://example.com/big.zip",
            dest,
            options=DownloadOptions(allowed_schemes=frozenset({"https"}), plugin_id="big-pkg", max_bytes=8),
        )
    assert size_err.value.code == "DOWNLOAD_TOO_LARGE"


def test_install_route_and_settings_probe_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe_name = "demo_bin.exe" if current_platform() == "win-64" else "demo_bin"
    archive = _build_zip_bytes({f"demo-1.0/{exe_name}": (b"#!/bin/sh\necho ok\n", 0o100755)})
    sha = hashlib.sha256(archive).hexdigest()
    root = _seed_plugin_root(
        tmp_path,
        plugin_id="open-demo",
        license_meta={"spdx": "MIT", "redistributable": True},
        acquire={
            "source": "url",
            "url": "https://example.com/demo-1.0.zip",
            "sha256": sha,
            "format": "zip",
            "strip_components": 1,
        },
        bin_dir=".",
    )
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", "")

    invalidations: list[int] = []
    opener = _FakeOpener(archive)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args, **_kw: opener)

    app = create_app(
        client_factory=lambda: SimpleNamespace(store=None),
        root=root,
        on_invalidate=lambda: invalidations.append(1),
    )
    with TestClient(app) as client:
        before = client.get("/settings").json()["tools"]
        assert len(before) == 1
        assert before[0]["status"] == "missing"
        assert before[0]["installable"] is True
        assert before[0]["download_url"] == "https://example.com/demo-1.0.zip"

        assert client.post("/settings/tools/not-here/install").status_code == 404
        assert client.post("/settings/tools/BAD_ID/install").status_code == 400

        installed = client.post("/settings/tools/open-demo/install")
        assert installed.status_code == 200, installed.text
        body = installed.json()
        assert body["plugin_id"] == "open-demo"
        assert body["tools"][0]["status"] == "ready"
        assert body["tools"][0]["installed_via"] == "managed"
        assert opener.seen_urls == ["https://example.com/demo-1.0.zip"]
        assert invalidations

        streamed = client.post(
            "/settings/tools/open-demo/install",
            headers={"accept": "application/x-ndjson"},
        )
        assert streamed.status_code == 200
        assert "application/x-ndjson" in streamed.headers["content-type"]
        ndjson_events = [json.loads(line) for line in streamed.text.splitlines() if line.strip()]
        phases = [ev["phase"] for ev in ndjson_events]
        assert "downloading" in phases and "verifying" in phases and "extracting" in phases and phases[-1] == "done"
        assert ndjson_events[-1]["tools"][0]["status"] == "ready"

    manual_root = _seed_plugin_root(
        tmp_path / "m",
        plugin_id="prop-demo",
        license_meta={"spdx": "Academic", "redistributable": False},
        acquire={"source": "manual", "url": "https://example.com/manual"},
    )
    with pytest.raises(ToolkitError) as err:
        install_registered_plugin(manual_root, "prop-demo", remote_only=True)
    assert err.value.code == "NON_REDISTRIBUTABLE"


@pytest.mark.parametrize(("mode", "expected"), [("ask", True), ("auto", True), ("yolo", False)])
def test_install_tool_hitl_policy(mode: str, expected: bool) -> None:
    rules = build_interrupt_on()
    assert "install_tool" in rules
    req = SimpleNamespace(
        tool_call={"name": "install_tool", "args": {"plugin_id": "sage"}, "id": "c1", "type": "tool_call"},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": mode}}),
    )
    assert should_interrupt_install_tool(req) is expected  # type: ignore[arg-type]: lightweight request stub


def test_install_tool_fails_closed_for_manual_plugin_and_hints_next_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _seed_plugin_root(
        tmp_path,
        plugin_id="manual-demo",
        license_meta={"spdx": "MIT", "redistributable": True},
        acquire={"source": "manual", "url": "https://example.com/manual-release"},
    )
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    registry = load_registry(root / "plugins", platform=current_platform())
    statuses = probe_all_plugins(registry, tools_root=tmp_path / "data" / "tools", search_path="")
    assert statuses[0].installable is False
    assert statuses[0].download_url == "https://example.com/manual-release"
    with pytest.raises(DiscoveryError) as disc_err:
        resolve_program(
            registry.tools["manual-demo-cmd"],
            current_platform(),
            {},
            tmp_path / "data" / "tools",
            search_path="",
            use_cache=False,
        )
    assert "https://example.com/manual-release" in disc_err.value.next_step

    tool = make_install_tool(root)
    msg = asyncio.run(
        tool.ainvoke({"name": "install_tool", "args": {"plugin_id": "manual-demo"}, "id": "t1", "type": "tool_call"})
    )
    assert msg.status == "error"
    payload = json.loads(str(msg.content))
    assert payload["error_code"] == "MANUAL_INSTALL_REQUIRED"


def test_version_probe_detects_match_and_mismatch(tmp_path: Path) -> None:
    invalidate_version_cache()
    assert compare_versions("0.14.7", "0.14.7") == "match"
    assert compare_versions("0.14.7", "0.14.6") == "mismatch"
    assert compare_versions("24.0", "24.0") == "match"
    assert compare_versions("1.8.2", None) == "unknown"

    root = _seed_plugin_root(
        tmp_path,
        plugin_id="ver-demo",
        license_meta={"spdx": "MIT", "redistributable": True},
        acquire={"source": "manual"},
        bin_dir=".",
    )
    py_exe = Path(sys.executable)
    plat = current_platform()
    p_yml = root / "plugins" / "ver-demo" / "plugin.yml"
    p_data = yaml.safe_load(p_yml.read_text(encoding="utf-8"))
    p_data["version"] = "2.0.0"
    p_data["version_probe"] = {
        "args": ["-c", "print('ver-demo 1.9.5')"],
        "regex": r"ver-demo\s+(\d+\.\d+\.\d+)",
        "tool_id": "ver-demo-cmd",
    }
    p_data["platforms"][plat]["exe_suffix"] = ""
    p_yml.write_text(yaml.safe_dump(p_data), encoding="utf-8")

    t_yml = root / "plugins" / "ver-demo" / "skills" / "ver-demo-cmd" / "tool.yml"
    t_data = yaml.safe_load(t_yml.read_text(encoding="utf-8"))
    t_data["program"] = py_exe.name
    t_yml.write_text(yaml.safe_dump(t_data), encoding="utf-8")

    registry = load_registry(root / "plugins", platform=plat)
    u_locs = {"ver-demo": str(py_exe)}
    statuses = probe_all_plugins(registry, user_locations=u_locs, tools_root=tmp_path / "tools", search_path="")
    enriched = enrich_statuses_with_versions(
        statuses,
        registry,
        user_locations=u_locs,
        config_locations={},
        tools_root=tmp_path / "tools",
    )
    assert enriched[0].status == "ready"
    assert enriched[0].detected_version == "1.9.5"
    assert enriched[0].version_status == "mismatch"


def test_assemble_win_package_strips_linux_tool_paths_and_copies_docs(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "desktop" / "scripts" / "assemble-win-package.py"
    spec = importlib.util.spec_from_file_location("assemble_win_package", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    electron = tmp_path / "electron"
    electron.mkdir()
    (electron / "MSRyzen.exe").write_text("exe", encoding="utf-8")
    runtime = tmp_path / "runtime"
    (runtime / "python").mkdir(parents=True)
    (runtime / "python" / "python.exe").write_text("py", encoding="utf-8")
    (runtime / "git" / "usr" / "bin").mkdir(parents=True)
    (runtime / "git" / "usr" / "bin" / "bash.exe").write_text("bash", encoding="utf-8")
    ui_out = tmp_path / "ui-out"
    ui_out.mkdir()
    (ui_out / "index.html").write_text("<html></html>", encoding="utf-8")
    out_dir = tmp_path / "pkg"

    mod.assemble(
        repo_root=repo_root,
        electron_unpacked=electron,
        runtime_dir=runtime,
        ui_out=ui_out,
        output_dir=out_dir,
        zip_output=None,
    )
    shipped_cfg = (out_dir / "resources" / "payload" / "app" / "config" / "tool_locations.yml").read_text(encoding="utf-8")
    assert "/opt/" not in shipped_cfg
    assert yaml.safe_load(shipped_cfg) == {}
    assert (out_dir / "README.md").is_file()
    assert (out_dir / "INSTALL_GUIDE.md").is_file()
    assert (out_dir / "LICENSE_NOTICE.md").is_file()


def test_optimize_python_runtime_prunes_bloat_and_bundles_pure_packages(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "desktop" / "scripts" / "assemble-win-package.py"
    spec = importlib.util.spec_from_file_location("assemble_win_package_opt", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    py_root = tmp_path / "python"
    sp = py_root / "Lib" / "site-packages"
    (sp / "purepkg").mkdir(parents=True)
    (sp / "purepkg" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    (sp / "purepkg" / "sub.py").write_text("def greet(): return 'ok'\n", encoding="utf-8")
    (sp / "purepkg" / "_ns").mkdir()
    (sp / "purepkg" / "_ns" / "leaf.py").write_text("LEAF = 99\n", encoding="utf-8")
    (sp / "purepkg-1.0.dist-info").mkdir()
    (sp / "purepkg-1.0.dist-info" / "METADATA").write_text("Name: purepkg\nVersion: 1.0\n", encoding="utf-8")
    (sp / "purepkg-1.0.dist-info" / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (sp / "purepkg-1.0.dist-info" / "RECORD").write_text("dummy\n", encoding="utf-8")

    (sp / "nspkg" / "sub").mkdir(parents=True)
    (sp / "nspkg" / "sub" / "mod.py").write_text("NS = 1\n", encoding="utf-8")
    (sp / "pythonwin").mkdir()
    (sp / "pythonwin" / "ide.py").write_text("", encoding="utf-8")

    (sp / "binpkg").mkdir()
    (sp / "binpkg" / "__init__.py").write_text("BIN = True\n", encoding="utf-8")
    (sp / "binpkg" / "_native.pyd").write_bytes(b"dll")

    (sp / "pip").mkdir()
    (sp / "pip" / "__init__.py").write_text("", encoding="utf-8")
    (py_root / "Lib" / "ensurepip").mkdir(parents=True)
    (py_root / "Lib" / "ensurepip" / "__init__.py").write_text("", encoding="utf-8")

    stats = mod.optimize_python_runtime(py_root)
    assert stats["bundled_site_py"] == 4
    assert (sp / "_site_bundle.zip").is_file()
    assert (sp / "_msryzen_bundle.pth").read_text(encoding="utf-8").strip() == "_site_bundle.zip"
    assert not (sp / "purepkg").exists()
    assert not (sp / "nspkg").exists()
    assert not (sp / "pythonwin").exists()
    assert (sp / "binpkg" / "_native.pyd").is_file()
    assert not (sp / "pip").exists()
    assert not (py_root / "Lib" / "ensurepip").exists()
    assert (sp / "purepkg-1.0.dist-info" / "METADATA").is_file()
    assert (sp / "purepkg-1.0.dist-info" / "LICENSE").is_file()
    assert not (sp / "purepkg-1.0.dist-info" / "RECORD").exists()

    with zipfile.ZipFile(sp / "_site_bundle.zip") as zf:
        names = set(zf.namelist())
        assert "purepkg/_ns/" in names
        assert "purepkg/_ns/leaf.py" in names
        assert "purepkg/_ns/leaf.pyc" in names
        assert "nspkg/" in names
        assert "nspkg/sub/mod.py" in names
        assert "nspkg/sub/mod.pyc" in names

    # Verify wrong configured folder reports the user's configured path rather than default managed path.
    root = _seed_plugin_root(
        tmp_path / "wrong_dir_case",
        plugin_id="wrong-demo",
        license_meta={"spdx": "MIT", "redistributable": True},
        acquire={"source": "manual"},
    )
    empty_dir = tmp_path / "empty_folder"
    empty_dir.mkdir()
    reg = load_registry(root / "plugins", platform=current_platform())
    with pytest.raises(DiscoveryError) as wrong_err:
        resolve_program(
            reg.tools["wrong-demo-cmd"],
            current_platform(),
            {},
            tmp_path / "tools",
            user_locations={"wrong-demo": str(empty_dir)},
            search_path="",
            use_cache=False,
        )
    assert str(empty_dir) in wrong_err.value.message


def test_assemble_win_package_pack_payload_creates_verified_archive(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "desktop" / "scripts" / "assemble-win-package.py"
    spec = importlib.util.spec_from_file_location("assemble_win_package_packed", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    electron = tmp_path / "electron_pack"
    electron.mkdir()
    (electron / "MSRyzen.exe").write_text("exe", encoding="utf-8")
    rt_pack = tmp_path / "rt_pack"
    (rt_pack / "python").mkdir(parents=True)
    (rt_pack / "python" / "python.exe").write_text("py", encoding="utf-8")
    (rt_pack / "git" / "usr" / "bin").mkdir(parents=True)
    (rt_pack / "git" / "usr" / "bin" / "bash.exe").write_text("bash", encoding="utf-8")
    ui_pack = tmp_path / "ui_pack"
    ui_pack.mkdir()
    (ui_pack / "index.html").write_text("<html></html>", encoding="utf-8")
    packed_dir = tmp_path / "packed_out"
    packed_zip = tmp_path / "packed_out.zip"

    mod.assemble(
        repo_root=repo_root,
        electron_unpacked=electron,
        runtime_dir=rt_pack,
        ui_out=ui_pack,
        output_dir=packed_dir,
        zip_output=packed_zip,
        pack_payload=True,
    )
    assert (packed_dir / "resources" / "payload" / "payload.zip").is_file()
    assert (packed_dir / "resources" / "payload" / "payload.sha256").is_file()
    assert not (packed_dir / "resources" / "payload" / "runtime").exists()
    with zipfile.ZipFile(packed_zip) as outer_zf:
        outer_names = set(outer_zf.namelist())
        assert "packed_out/resources/payload/payload.zip" in outer_names
        assert "packed_out/resources/payload/payload.sha256" in outer_names
        assert not any("/resources/payload/runtime/" in n for n in outer_names)


def test_assemble_linux_package_creates_clean_tarball(tmp_path: Path) -> None:
    import tarfile

    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / "desktop" / "scripts" / "assemble-linux-package.py"
    spec = importlib.util.spec_from_file_location("assemble_linux_package", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    ui_out = tmp_path / "ui-out"
    ui_out.mkdir()
    (ui_out / "index.html").write_text("<html></html>", encoding="utf-8")
    out_dir = tmp_path / "MSRyzen-1.0.0-linux-x64"
    tar_path = tmp_path / "MSRyzen-1.0.0-linux-x64.tar.gz"

    mod.assemble(repo_root=repo_root, ui_out=ui_out, output_dir=out_dir, tar_output=tar_path)
    shipped_cfg = (out_dir / "config" / "tool_locations.yml").read_text(encoding="utf-8")
    assert "/opt/" not in shipped_cfg
    assert yaml.safe_load(shipped_cfg) == {}
    assert (out_dir / "install-linux.sh").stat().st_mode & 0o111
    assert (out_dir / "start-prod.sh").stat().st_mode & 0o111
    assert (out_dir / "ui" / "out" / "index.html").is_file()
    with tarfile.open(tar_path, "r:gz") as tf:
        names = set(tf.getnames())
        assert "MSRyzen-1.0.0-linux-x64/start-prod.sh" in names
        assert "MSRyzen-1.0.0-linux-x64/install-linux.sh" in names
        assert "MSRyzen-1.0.0-linux-x64/ui/out/index.html" in names
        assert not any("/tests/" in n for n in names)


