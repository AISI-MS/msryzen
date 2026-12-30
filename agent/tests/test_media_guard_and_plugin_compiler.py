"""Unit tests for protocol v1 attached/embedded CLI templates, user plugin replacement, and media payload guard."""
from __future__ import annotations

import base64
import io
import os
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from msryzen.deepagents_ext import (
    MediaPayloadGuardMiddleware,
    prune_request_media_messages,
    sanitize_tool_message_media,
)
from msryzen.protocol import (
    CompileContext,
    FileType,
    PluginSpec,
    ProtocolError,
    Tool,
    ToolSpec,
    compile_command,
    current_platform,
)
from msryzen.runtime import UserPluginError, UserPluginInstallRequest, UserPluginPaths, install_user_plugin


def _make_attached_tool(tmp_path: Path) -> Tool:
    plugin = PluginSpec.model_validate({
        "protocol": 1,
        "id": "demo-cli",
        "version": "1.0.0",
        "platforms": {"any": {"acquire": {"source": "manual"}, "bin_dir": "."}},
    })
    tool_spec = ToolSpec.model_validate({
        "protocol": 1,
        "id": "demo-cli",
        "program": "demo",
        "inputs": [
            {"name": "database", "types": ["fasta"], "required": True, "stage": "link"},
            {"name": "params_file", "types": ["txt"], "required": False, "stage": "link"},
            {"name": "spectra", "types": ["mzml"], "required": True, "multiple": True, "stage": "link"},
        ],
        "params": {
            "threads": {"type": "int", "default": 4, "cli": {"flag": "-t", "style": "attached"}},
            "prefix": {"type": "str", "default": "out", "cli": {"flag": "-N", "style": "attached"}},
        },
        "command": {
            "args": ["{params}", "-P{input:params_file}", "-D{input:database}", "{input:spectra}"],
        },
        "outputs": [{"pattern": "*.txt", "type": "txt"}],
    })
    return Tool(spec=tool_spec, plugin=plugin, skill_dir=tmp_path, is_user=True)


def test_attached_style_and_embedded_input_tokens_compile_cleanly(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "db.fasta").write_text(">p1\nMPEPTIDE\n", encoding="utf-8")
    (ws / "data" / "cfg.txt").write_text("k=v\n", encoding="utf-8")
    (ws / "data" / "s1.mzML").write_text("<mzML/>", encoding="utf-8")
    run_dir = ws / "runs" / "r1"
    run_dir.mkdir(parents=True)

    filetypes = {
        "fasta": FileType(extensions=(".fasta",), label="FASTA"),
        "txt": FileType(extensions=(".txt",), label="Text"),
        "mzml": FileType(extensions=(".mzML",), label="mzML"),
    }
    tool = _make_attached_tool(tmp_path)
    ctx = CompileContext(
        workspace=ws,
        run_dir=run_dir,
        filetypes=filetypes,
        platform="linux-64",
        program=["/usr/bin/demo"],
    )

    compiled_with_opt = compile_command(
        tool,
        ctx,
        inputs={"database": "/data/db.fasta", "params_file": "/data/cfg.txt", "spectra": ["/data/s1.mzML"]},
        params={"threads": 8, "prefix": "run1"},
    )
    assert compiled_with_opt.argv == ["/usr/bin/demo", "-t8", "-Nrun1", "-Pcfg.txt", "-Ddb.fasta", "s1.mzML"]

    compiled_without_opt = compile_command(
        tool,
        ctx,
        inputs={"database": "/data/db.fasta", "spectra": ["/data/s1.mzML"]},
        params={"threads": 4},
    )
    assert compiled_without_opt.argv == ["/usr/bin/demo", "-t4", "-Ddb.fasta", "s1.mzML"]


def _setup_plugin_paths(tmp_path: Path) -> tuple[UserPluginPaths, Path]:
    root = tmp_path / "repo"
    plugins_dir = root / "plugins"
    (plugins_dir / "builtin-tool" / "skills" / "builtin-tool").mkdir(parents=True)
    (plugins_dir / "filetypes.yml").write_text(
        "protocol: 1\ntypes:\n  fasta:\n    extensions: ['.fasta']\n    label: FASTA\n"
        "  mzml:\n    extensions: ['.mzML']\n    label: mzML\n"
        "  txt:\n    extensions: ['.txt']\n    label: Text\n",
        encoding="utf-8",
    )
    (plugins_dir / "builtin-tool" / "plugin.yml").write_text(
        "protocol: 1\nid: builtin-tool\nversion: '1.0'\nplatforms:\n  any:\n    acquire: {source: manual}\n",
        encoding="utf-8",
    )
    (plugins_dir / "builtin-tool" / "skills" / "builtin-tool" / "tool.yml").write_text(
        "protocol: 1\nid: builtin-tool\nprogram: echo\ncommand:\n  args: ['ok']\n",
        encoding="utf-8",
    )
    (plugins_dir / "builtin-tool" / "skills" / "builtin-tool" / "SKILL.md").write_text(
        "---\nname: builtin-tool\ndescription: builtin\n---\n# builtin\n",
        encoding="utf-8",
    )
    exe_dir = tmp_path / "bin"
    exe_dir.mkdir()
    exe = exe_dir / ("custom.exe" if os.name == "nt" else "custom")
    exe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    exe.chmod(0o755)

    paths = UserPluginPaths.from_root(
        root,
        plugins_dir=plugins_dir,
        user_plugins_root=tmp_path / "state" / "user_plugins",
        tools_root=tmp_path / "state" / "tools",
        config_locations_path=root / "config" / "tool_locations.yml",
        user_loc_path=tmp_path / "state" / "tool_locations.yml",
    )
    return paths, exe


def test_install_user_plugin_replace_existing_updates_user_plugin_and_protects_builtins(tmp_path: Path) -> None:
    paths, exe = _setup_plugin_paths(tmp_path)
    plat = current_platform()
    plugin_yml_v1 = f"protocol: 1\nid: custom-search\nversion: '1.0'\nplatforms:\n  {plat}:\n    acquire: {{source: manual}}\n    bin_dir: '.'\n"
    tool_yml_v1 = (
        f"protocol: 1\nid: custom-search\nprogram: {exe.name}\n"
        "inputs:\n  - {name: database, types: [fasta], required: true, stage: link}\n"
        "  - {name: spectra, types: [mzml], required: true, stage: link}\n"
        "command:\n  args: ['-D{input:database}', '{input:spectra}']\n"
        "outputs:\n  - {pattern: '*.txt', type: txt}\n"
    )
    skill_v1 = "---\nname: custom-search\ndescription: v1\n---\n# v1\n"

    req_v1 = UserPluginInstallRequest(
        plugin_id="custom-search",
        plugin_yaml=plugin_yml_v1,
        tool_yaml=tool_yml_v1,
        skill_md=skill_v1,
        tool_location=str(exe),
    )
    res1 = install_user_plugin(req_v1, paths=paths)
    assert res1.version == "1.0"

    # Fail closed by default when replace_existing=False.
    with pytest.raises(UserPluginError) as exc_exists:
        install_user_plugin(req_v1, paths=paths)
    assert exc_exists.value.code == "USER_PLUGIN_EXISTS"

    # Succeeds atomically when replace_existing=True.
    req_v2 = UserPluginInstallRequest(
        plugin_id="custom-search",
        plugin_yaml=plugin_yml_v1.replace("'1.0'", "'2.0'"),
        tool_yaml=tool_yml_v1,
        skill_md="---\nname: custom-search\ndescription: v2\n---\n# v2\n",
        tool_location=str(exe),
        replace_existing=True,
    )
    res2 = install_user_plugin(req_v2, paths=paths)
    assert res2.version == "2.0"
    assert "v2" in (paths.user_plugins_root / "custom-search" / "skills" / "custom-search" / "SKILL.md").read_text(encoding="utf-8")

    # Builtin collision is ALWAYS rejected even with replace_existing=True.
    req_builtin = UserPluginInstallRequest(
        plugin_id="builtin-tool",
        plugin_yaml=plugin_yml_v1.replace("custom-search", "builtin-tool"),
        tool_yaml=tool_yml_v1.replace("custom-search", "builtin-tool"),
        skill_md="---\nname: builtin-tool\ndescription: hijack\n---\n# hijack\n",
        tool_location=str(exe),
        replace_existing=True,
    )
    with pytest.raises(UserPluginError) as exc_builtin:
        install_user_plugin(req_builtin, paths=paths)
    assert exc_builtin.value.code == "BUILTIN_COLLISION"


def test_embedded_undeclared_input_placeholder_rejected(tmp_path: Path) -> None:
    paths, exe = _setup_plugin_paths(tmp_path)
    plat = current_platform()
    req = UserPluginInstallRequest(
        plugin_id="bad-ref",
        plugin_yaml=f"protocol: 1\nid: bad-ref\nversion: '1.0'\nplatforms:\n  {plat}:\n    acquire: {{source: manual}}\n",
        tool_yaml=(
            f"protocol: 1\nid: bad-ref\nprogram: {exe.name}\n"
            "inputs:\n  - {name: spectra, types: [mzml], required: true, stage: link}\n"
            "command:\n  args: ['-D{input:missing_db}', '{input:spectra}']\n"
        ),
        skill_md="---\nname: bad-ref\ndescription: bad\n---\n# bad\n",
        tool_location=str(exe),
    )
    with pytest.raises(ProtocolError) as exc:
        install_user_plugin(req, paths=paths)
    assert exc.value.code == "INVALID_PLUGIN_SCHEMA"


def test_sanitize_tool_message_drops_oversized_or_corrupt_image() -> None:
    bad_b64 = base64.b64encode(b"NOT_A_PNG" * 80_000).decode("ascii")
    bad_msg = ToolMessage(
        content=[{"type": "image", "base64": bad_b64, "mime_type": "image/png"}],
        name="read_file",
        tool_call_id="tc2",
        additional_kwargs={"read_file_path": "/figures/corrupt.png"},
    )
    bad_sanitized = sanitize_tool_message_media(bad_msg, max_image_bytes=10_000)
    assert isinstance(bad_sanitized.content, list)
    assert bad_sanitized.content[0]["type"] == "text"
    assert "omitted" in bad_sanitized.content[0]["text"]


def test_sanitize_tool_message_downscales_large_png_when_pillow_installed() -> None:
    pil_image = pytest.importorskip("PIL.Image")

    img = pil_image.new("RGB", (2400, 1800))
    img.frombytes(os.urandom(2400 * 1800 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_png = buf.getvalue()
    assert len(raw_png) > 200_000

    msg = ToolMessage(
        content=[{"type": "image", "base64": base64.b64encode(raw_png).decode("ascii"), "mime_type": "image/png"}],
        name="read_file",
        tool_call_id="tc1",
        additional_kwargs={"read_file_path": "/figures/volcano.png"},
    )
    sanitized = sanitize_tool_message_media(msg, max_image_bytes=200_000, max_image_dim=800)
    assert isinstance(sanitized.content, list)
    assert sanitized.content[0]["type"] == "image"
    new_raw = base64.b64decode(sanitized.content[0]["base64"])
    assert len(new_raw) <= 200_000
    assert "downscaled from 2400x1800" in sanitized.content[1]["text"]


def test_prune_request_media_messages_keeps_only_recent_within_budget() -> None:
    small_b64 = "A" * 4000
    huge_b64 = "B" * 20_000
    msgs = [
        HumanMessage(content="inspect figures"),
        ToolMessage(content=[{"type": "image", "base64": small_b64, "mime_type": "image/png"}], name="read_file", tool_call_id="1"),
        ToolMessage(content=[{"type": "image", "base64": small_b64, "mime_type": "image/png"}], name="read_file", tool_call_id="2"),
        ToolMessage(content=[{"type": "image", "base64": small_b64, "mime_type": "image/png"}], name="read_file", tool_call_id="3"),
        ToolMessage(content=[{"type": "image", "base64": huge_b64, "mime_type": "image/png"}], name="read_file", tool_call_id="4"),
    ]
    pruned = prune_request_media_messages(msgs, max_recent_blocks=2, max_total_b64_bytes=10_000)
    # msg[4] (20KB) exceeds 10KB budget -> dropped; msg[3] & msg[2] (4KB each = 8KB <= 10KB) kept; msg[1] dropped.
    assert pruned[1].content[0]["type"] == "text"
    assert pruned[2].content[0]["type"] == "image"
    assert pruned[3].content[0]["type"] == "image"
    assert pruned[4].content[0]["type"] == "text"
    # Original list remains untouched.
    assert msgs[1].content[0]["type"] == "image"
    assert "re-read if needed" not in pruned[1].content[0]["text"]
    assert isinstance(MediaPayloadGuardMiddleware(), MediaPayloadGuardMiddleware)


def test_prune_request_media_messages_default_keeps_multi_page_small_images() -> None:
    page_b64 = "A" * 80_000
    msgs = [
        HumanMessage(content="compare 4 rendered pages"),
        *[
            ToolMessage(
                content=[{"type": "image", "base64": page_b64, "mime_type": "image/png"}],
                name="read_file",
                tool_call_id=str(i),
            )
            for i in range(4)
        ],
    ]
    pruned = prune_request_media_messages(msgs)
    assert [m.content[0]["type"] for m in pruned[1:]] == ["image", "image", "image", "image"]

    many = [
        HumanMessage(content="compare 9 rendered pages"),
        *[
            ToolMessage(
                content=[{"type": "image", "base64": page_b64, "mime_type": "image/png"}],
                name="read_file",
                tool_call_id=str(i),
            )
            for i in range(9)
        ],
    ]
    pruned_many = prune_request_media_messages(many)
    assert pruned_many[1].content[0]["type"] == "text"
    assert "re-read if needed" not in pruned_many[1].content[0]["text"]
    assert [m.content[0]["type"] for m in pruned_many[2:]] == ["image"] * 8
