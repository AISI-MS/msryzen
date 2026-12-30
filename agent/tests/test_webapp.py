"""L4 local HTTP server routes, workspace containment, preview/download, and lineage tests."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from msryzen.runtime import (
    WorkspaceError,
    build_lineage,
    list_folders,
    preview_workspace_file,
    resolve_workspace_file,
    validate_new_workspace,
)
from msryzen.server import _content_disposition_attachment, create_app


class _FakeStore:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = {item["id"]: {k: v for k, v in item.items() if k != "id"} for item in items}

    async def search_items(self, _namespace: list[str], *, limit: int = 1000) -> dict[str, Any]:
        return {"items": [{"key": k, "value": v} for k, v in list(self._items.items())[:limit]]}

    async def put_item(self, _namespace: list[str], key: str, value: dict[str, Any]) -> None:
        self._items[key] = value

    async def delete_item(self, _namespace: list[str], key: str) -> None:
        self._items.pop(key, None)


class _FakeThreads:
    def __init__(self, by_workspace: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self._by_ws = by_workspace or {}

    async def search(self, *, metadata: dict[str, Any], limit: int = 1) -> list[dict[str, Any]]:
        ws_id = metadata.get("workspace_id", "")
        return self._by_ws.get(ws_id, [])[:limit]


class _FakeClient:
    def __init__(self, items: list[dict[str, Any]], threads: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.store = _FakeStore(items)
        self.threads = _FakeThreads(threads)


def _client_with_workspace(ws: Path, threads: dict[str, list[dict[str, Any]]] | None = None) -> TestClient:
    fake = _FakeClient(
        [{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}],
        threads=threads,
    )
    app = create_app(client_factory=lambda: fake)
    return TestClient(app)


def test_workspace_file_rejects_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ok.txt").write_text("x", encoding="utf-8")
    (ws / "link").symlink_to(outside)

    assert resolve_workspace_file(ws, "ok.txt") == (ws / "ok.txt").resolve()
    assert resolve_workspace_file(ws, "/ok.txt") == (ws / "ok.txt").resolve()
    for bad in ("/etc/hostname", "../outside.txt", "link"):
        with pytest.raises((WorkspaceError, FileNotFoundError)):
            resolve_workspace_file(ws, bad)


def test_lineage_filters_thread_and_links_parents(tmp_path: Path) -> None:
    def run(rid: str, thread: str, parent: str | None) -> None:
        d = tmp_path / "runs" / rid
        d.mkdir(parents=True)
        (d / "run.json").write_text(
            json.dumps({"run_id": rid, "thread_id": thread, "inputs": {"x": [{"path": "p", "parent_run": parent}]}}),
            encoding="utf-8",
        )

    run("a", "t1", None)
    run("b", "t1", "a")
    run("c", "t2", "a")
    got = build_lineage(tmp_path, thread_id="t1").to_json_dict()
    assert [n["run_id"] for n in got["nodes"]] == ["a", "b"]
    assert got["edges"] == [{"source": "a", "target": "b", "input": "x"}]


def test_new_workspace_validates_and_dedupes_real_path(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path / "w")
    ws = validate_new_workspace(str(tmp_path / "w"), name="", existing=[], created_at="t")
    assert ws.name == "w" and ws.path == str((tmp_path / "w").resolve()) and ws.created_at == "t"
    with pytest.raises(WorkspaceError) as dup:
        validate_new_workspace(str(tmp_path / "alias"), name="other", existing=[ws.to_json_dict()], created_at="t")
    assert dup.value.code == "WORKSPACE_EXISTS" and dup.value.record == {"id": ws.id}
    for bad in [
        "",
        "relative/dir",
        str(tmp_path / "missing"),
        str(tmp_path / "w" / ".." / "nofile"),
        str(tmp_path.anchor),
        "/tmp/bad\x00dir",
    ]:
        with pytest.raises(WorkspaceError) as err:
            validate_new_workspace(bad, name="x", existing=[], created_at="t")
        assert err.value.code == "INVALID_WORKSPACE"


def test_new_workspace_rejects_symlink_to_filesystem_root(tmp_path: Path) -> None:
    root_link = tmp_path / "root_alias"
    root_link.symlink_to(Path(tmp_path.anchor))
    with pytest.raises(WorkspaceError) as err:
        validate_new_workspace(str(root_link), name="root", existing=[], created_at="t")
    assert err.value.code == "INVALID_WORKSPACE"


def test_folder_listing_shows_visible_subfolders_only(tmp_path: Path) -> None:
    (tmp_path / "b").mkdir()
    (tmp_path / "A").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    got = list_folders(str(tmp_path)).to_json_dict()
    assert [d["name"] for d in got["folders"]] == ["A", "b"]
    assert got["parent"] == str(tmp_path.parent)
    assert got["is_virtual_root"] is False
    with pytest.raises(ValueError):
        list_folders(str(tmp_path / "file.txt"))


@pytest.mark.parametrize("raw_body", ["{not valid json", "[]", '"hello"', "123", "null"])
def test_create_workspace_malformed_or_non_dict_json_returns_400(tmp_path: Path, raw_body: str) -> None:
    with _client_with_workspace(tmp_path) as client:
        res = client.post("/workspaces", content=raw_body, headers={"content-type": "application/json"})
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_JSON"


def test_create_workspace_filesystem_root_returns_400(tmp_path: Path) -> None:
    with _client_with_workspace(tmp_path) as client:
        res = client.post("/workspaces", json={"name": "root", "path": str(tmp_path.anchor)})
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_WORKSPACE"


def test_create_workspace_nul_byte_returns_400(tmp_path: Path) -> None:
    with _client_with_workspace(tmp_path) as client:
        res = client.post("/workspaces", json={"name": "bad", "path": "/tmp/foo\x00bar"})
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_WORKSPACE"


def test_content_disposition_attachment_sanitizes_quotes_and_control_chars() -> None:
    disposition = _content_disposition_attachment('bad"name\r\n.txt')
    assert disposition.startswith("attachment; filename=")
    assert 'bad_name__.txt"' in disposition
    non_ascii = _content_disposition_attachment("结果报告.tsv")
    assert "filename*=UTF-8''" in non_ascii


def test_get_file_download_default_and_headers(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    sample = tmp_path / "data" / "sample_report.txt"
    sample.write_text("hello world", encoding="utf-8")
    with _client_with_workspace(tmp_path) as client:
        res = client.get("/files", params={"workspace_id": "ws1", "path": "/data/sample_report.txt"})
    assert res.status_code == 200
    assert res.text == "hello world"
    assert res.headers["x-content-type-options"] == "nosniff"
    disposition = res.headers["content-disposition"]
    assert disposition == 'attachment; filename="sample_report.txt"'


def test_get_folders_route_returns_canonical_folders_payload(tmp_path: Path) -> None:
    (tmp_path / "sub_a").mkdir()
    with _client_with_workspace(tmp_path) as client:
        res = client.get("/folders", params={"path": str(tmp_path)})
    assert res.status_code == 200
    payload = res.json()
    assert payload["is_virtual_root"] is False
    assert [f["name"] for f in payload["folders"]] == ["sub_a"]


def test_get_file_preview_truncation_binary_and_validation(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    big = tmp_path / "data" / "big.txt"
    big.write_bytes(b"A" * 600_000)
    binary = tmp_path / "data" / "bin.dat"
    binary.write_bytes(b"PK\x00\x01\x02binary")
    small = tmp_path / "data" / "small.txt"
    small.write_text("hello", encoding="utf-8")

    with _client_with_workspace(tmp_path) as client:
        ok = client.get("/files", params={"workspace_id": "ws1", "path": "/data/small.txt", "mode": "preview"})
        assert ok.status_code == 200
        assert ok.json() == {
            "path": "/data/small.txt",
            "content": "hello",
            "truncated": False,
            "total_bytes": 5,
            "returned_bytes": 5,
            "is_binary": False,
        }

        trunc = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "/data/big.txt", "mode": "preview", "max_bytes": "12"},
        )
        assert trunc.status_code == 200
        assert trunc.json() == {
            "path": "/data/big.txt",
            "content": "A" * 12,
            "truncated": True,
            "total_bytes": 600_000,
            "returned_bytes": 12,
            "is_binary": False,
        }

        capped = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "/data/big.txt", "mode": "preview", "max_bytes": "9999999"},
        )
        assert capped.status_code == 200
        assert capped.json()["returned_bytes"] == 512_000
        assert capped.json()["truncated"] is True

        bin_res = client.get("/files", params={"workspace_id": "ws1", "path": "/data/bin.dat", "mode": "preview"})
        assert bin_res.status_code == 200
        assert bin_res.json() == {
            "path": "/data/bin.dat",
            "content": "",
            "truncated": False,
            "total_bytes": 11,
            "returned_bytes": 0,
            "is_binary": True,
        }

        bad_max = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "/data/small.txt", "mode": "preview", "max_bytes": "notanint"},
        )
        assert bad_max.status_code == 400

        bad_mode = client.get("/files", params={"workspace_id": "ws1", "path": "/data/small.txt", "mode": "raw"})
        assert bad_mode.status_code == 400

        escape = client.get("/files", params={"workspace_id": "ws1", "path": "../etc/passwd", "mode": "preview"})
        assert escape.status_code == 403
        assert escape.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"


def test_preview_file_handles_truncated_multibyte_utf8(tmp_path: Path) -> None:
    target = tmp_path / "cn.txt"
    target.write_text("中文测试内容", encoding="utf-8")
    data = preview_workspace_file(target, "/cn.txt", max_bytes=4).to_json_dict()
    assert data["is_binary"] is False
    assert data["truncated"] is True
    assert data["returned_bytes"] == 4
    assert data["total_bytes"] == len("中文测试内容".encode("utf-8"))
    assert data["path"] == "/cn.txt"


def test_lineage_reconciles_dead_running_job_and_dead_batch_children(tmp_path: Path) -> None:
    dead_single = tmp_path / "runs" / "20260101-000001-dead"
    dead_single.mkdir(parents=True)
    (dead_single / "run.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "kind": "tool_run",
                "run_id": dead_single.name,
                "thread_id": "t1",
                "status": "running",
                "worker_pid": 999_999_999,
            }
        ),
        encoding="utf-8",
    )

    batch_id = "20260101-000002-batch"
    batch_dir = tmp_path / "runs" / batch_id
    pending_child = tmp_path / "runs" / "20260101-000002-child"
    batch_dir.mkdir(parents=True)
    pending_child.mkdir(parents=True)
    (pending_child / "run.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "kind": "tool_run",
                "run_id": pending_child.name,
                "batch_id": batch_id,
                "thread_id": "t1",
                "status": "pending",
            }
        ),
        encoding="utf-8",
    )
    (batch_dir / "batch.json").write_text(
        json.dumps(
            {
                "protocol": 1,
                "kind": "tool_batch",
                "batch_id": batch_id,
                "thread_id": "t1",
                "status": "running",
                "worker_pid": 999_999_999,
                "runs": [{"run_id": pending_child.name, "status": "pending", "outputs": []}],
            }
        ),
        encoding="utf-8",
    )

    with _client_with_workspace(tmp_path) as client:
        res = client.get("/runs/lineage", params={"workspace_id": "ws1", "thread_id": "t1"})
    assert res.status_code == 200
    by_id = {n["run_id"]: n for n in res.json()["nodes"]}
    assert by_id[dead_single.name]["status"] == "error"
    assert by_id[dead_single.name]["error_code"] == "WORKER_LOST"
    assert by_id[pending_child.name]["status"] == "error"
    assert by_id[pending_child.name]["error_code"] == "WORKER_LOST"


def test_lineage_enriches_category_and_source_from_plugins(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ws = tmp_path / "ws"
    for rid, tool_id in [("r_deconv", "topfd"), ("r_search", "toppic"), ("r_unknown", "ad_hoc_step")]:
        d = ws / "runs" / rid
        d.mkdir(parents=True)
        (d / "run.json").write_text(
            json.dumps({"run_id": rid, "tool": tool_id, "thread_id": "t1", "status": "completed"}),
            encoding="utf-8",
        )

    graph = build_lineage(ws, thread_id="t1", root=repo_root).to_json_dict()
    by_id = {n["run_id"]: n for n in graph["nodes"]}
    assert by_id["r_deconv"]["category"] == "deconv"
    assert by_id["r_deconv"]["tool_source"] == "builtin"
    assert by_id["r_search"]["category"] == "search"
    assert by_id["r_search"]["tool_source"] == "builtin"
    assert "category" not in by_id["r_unknown"]
    assert "tool_source" not in by_id["r_unknown"]
