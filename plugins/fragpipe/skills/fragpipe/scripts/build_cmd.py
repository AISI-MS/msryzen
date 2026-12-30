"""Generate FragPipe manifest/workflow files inside run_dir and emit headless argv."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

_WORKFLOWS_DIR = Path(__file__).resolve().parents[3] / "workflows"
_WORKFLOW_PRESETS: dict[str, str] = {
    "Default": "Basic-Search.workflow",
    "LFQ-MBR": "LFQ-MBR.workflow",
    "TMT10": "TMT10.workflow",
    "TMT16": "TMT16.workflow",
    "DIA_SpecLib_Quant": "DIA_SpecLib_Quant.workflow",
    "Open": "Open.workflow",
}
_DATA_TYPES: frozenset[str] = frozenset({"DDA", "DIA", "GPF-DIA", "DIA-Quant", "DIA-Lib"})
_STRIP_KEY_PREFIX = "fragpipe-config.bin-"


def _validate_manifest_field(value: str, label: str) -> str:
    if not value or any(ch in value for ch in ("\t", "\r", "\n", "\x00")):
        raise ValueError(f"Invalid manifest {label}: {value!r}")
    return value


def _escape_properties_value(value: str) -> str:
    # FragPipe parses .workflow with java.util.Properties; unescaped Windows backslashes break loading.
    return value.replace("\\", "\\\\")


def _parse_overrides(raw_overrides: Any) -> dict[str, str]:
    if not raw_overrides:
        return {}
    if not isinstance(raw_overrides, list):
        raise TypeError("overrides must be a list of key=value strings")
    parsed: dict[str, str] = {}
    for item in raw_overrides:
        if not isinstance(item, str) or "=" not in item or any(ch in item for ch in ("\r", "\n", "\x00")):
            raise ValueError(f"Malformed workflow override (expected 'key=value'): {item!r}")
        raw_key, val = item.split("=", 1)
        key = raw_key.strip()
        if not key or key.startswith(("#", "!")) or any(ch.isspace() for ch in key):
            raise ValueError(f"Invalid workflow override key: {item!r}")
        parsed[key] = _escape_properties_value(val) if ":\\" in val or val.startswith("\\\\") else val
    return parsed


def _write_manifest(run_dir: Path, inputs: dict[str, Any], params: dict[str, Any]) -> None:
    manifest_dst = run_dir / "manifest.fp-manifest"
    manifest_inputs = inputs.get("manifest_file") or []
    if manifest_inputs:
        manifest_src = Path(str(manifest_inputs[0]))
        if not manifest_src.is_file():
            raise ValueError(f"manifest_file does not exist: {manifest_src}")
        if manifest_src.resolve() != manifest_dst.resolve():
            text = manifest_src.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
            for idx, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    continue
                cols = line.split("\t")
                if len(cols) != 4 or (idx == 1 and cols[0].strip().lower() in ("sample", "sample_key")):
                    raise ValueError(f"manifest_file line {idx} must be 4-column headerless fp-manifest: {line!r}")
            manifest_dst.write_text(text, encoding="utf-8", newline="\n")
        return

    spectra = inputs.get("spectra") or []
    if not spectra:
        raise ValueError("At least one spectra input is required")
    experiment = _validate_manifest_field(str(params.get("experiment", "exp1")), "experiment")
    data_type = str(params.get("data_type", "DDA"))
    if data_type not in _DATA_TYPES:
        raise ValueError(f"Unsupported data_type: {data_type!r}")
    rows = [
        f"{_validate_manifest_field(str(raw_path), 'spectra path')}\t{experiment}\t{idx}\t{data_type}"
        for idx, raw_path in enumerate(spectra, start=1)
    ]
    manifest_dst.write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")


def _resolve_workflow_template(inputs: dict[str, Any], params: dict[str, Any]) -> Path:
    workflow_inputs = inputs.get("workflow_file") or []
    if workflow_inputs:
        custom_path = Path(str(workflow_inputs[0]))
        if not custom_path.is_file():
            raise ValueError(f"workflow_file does not exist: {custom_path}")
        return custom_path

    raw_name = str(params.get("workflow_name") or "").strip()
    if raw_name:
        fname = raw_name if raw_name.endswith(".workflow") else f"{raw_name}.workflow"
        base_dir = _WORKFLOWS_DIR.resolve()
        named_path = (_WORKFLOWS_DIR / fname).resolve()
        if not named_path.is_relative_to(base_dir) or not named_path.is_file():
            raise ValueError(f"Unknown bundled workflow_name: {raw_name!r}")
        return named_path

    preset = str(params.get("workflow_preset", "Default"))
    filename = _WORKFLOW_PRESETS.get(preset)
    if filename is None:
        raise ValueError(f"Unknown workflow_preset: {preset!r}")
    template_path = _WORKFLOWS_DIR / filename
    if not template_path.is_file():
        raise ValueError(f"Bundled workflow template missing: {template_path}")
    return template_path


def _extract_prop_key(line: str) -> str | None:
    stripped = line.lstrip()
    if not stripped or stripped.startswith(("#", "!")) or "=" not in line:
        return None
    return line.split("=", 1)[0].strip()


def _disable_percolator_analytics(line_val: str) -> str:
    # Prevent Percolator 3.7+ from blocking ~8.5 min in TCP SYN-SENT to google-analytics.com on offline/firewalled hosts.
    if "--no-analytics" in line_val.split():
        return line_val
    return f"{line_val} --no-analytics".strip()


def _render_workflow(template_text: str, updates: dict[str, str]) -> str:
    written: set[str] = set()
    out_lines: list[str] = []
    for line in template_text.splitlines():
        key = _extract_prop_key(line)
        if key is not None and key.startswith(_STRIP_KEY_PREFIX):
            continue
        if key is not None and key in updates:
            if key not in written:
                val = _disable_percolator_analytics(updates[key]) if key == "percolator.cmd-opts" else updates[key]
                out_lines.append(f"{key}={val}")
                written.add(key)
            continue
        if key == "percolator.cmd-opts":
            _, raw_val = line.split("=", 1)
            out_lines.append(f"{key}={_disable_percolator_analytics(raw_val)}")
            written.add(key)
            continue
        out_lines.append(line)
    for key, val in updates.items():
        if key not in written:
            rendered_val = _disable_percolator_analytics(val) if key == "percolator.cmd-opts" else val
            out_lines.append(f"{key}={rendered_val}")
    return "\n".join(out_lines) + "\n"


def _write_workflow(run_dir: Path, inputs: dict[str, Any], params: dict[str, Any]) -> None:
    db_inputs = inputs.get("database") or []
    if not db_inputs:
        raise ValueError("database input is required")
    template_path = _resolve_workflow_template(inputs, params)
    updates = {"database.db-path": _escape_properties_value(str(db_inputs[0]))}
    updates.update(_parse_overrides(params.get("overrides")))
    rendered = _render_workflow(template_path.read_text(encoding="utf-8"), updates)
    (run_dir / "run.workflow").write_text(rendered, encoding="utf-8", newline="\n")


def _stage_annotation_file(run_dir: Path, inputs: dict[str, Any]) -> None:
    ann_inputs = inputs.get("annotation_file") or []
    if not ann_inputs:
        return
    src = Path(str(ann_inputs[0]))
    if not src.is_file():
        raise ValueError(f"annotation_file does not exist: {src}")
    if src.parent.resolve() == run_dir.resolve() and src.name.endswith("annotation.txt"):
        return
    dst = run_dir / (src.name if src.name.endswith("annotation.txt") else "annotation.txt")
    if dst.resolve() != src.resolve():
        shutil.copyfile(src, dst)


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble shell-free FragPipe headless CLI argv targeting run_dir."""
    params = payload.get("params") or {}
    argv = [
        *(str(part) for part in (payload.get("program") or [])),
        "--headless",
        "--workflow",
        "run.workflow",
        "--manifest",
        "manifest.fp-manifest",
        "--workdir",
        ".",
    ]
    threads = params.get("threads")
    if threads is not None:
        argv.extend(["--threads", str(threads)])
    ram_gb = params.get("ram_gb", 0)
    argv.extend(["--ram", str(ram_gb)])
    tools_folder = params.get("tools_folder")
    if tools_folder:
        argv.extend(["--config-tools-folder", str(tools_folder)])
    diann_path = params.get("diann_path")
    if diann_path:
        argv.extend(["--config-diann", str(diann_path)])
    python_path = params.get("python_path")
    if python_path:
        argv.extend(["--config-python", str(python_path)])
    if params.get("dry_run"):
        argv.append("--dry-run")
    return argv


def main() -> None:
    """Materialize manifest.fp-manifest and run.workflow in run_dir, then emit argv JSON."""
    out_json = Path(sys.argv[2])
    run_dir = out_json.parent
    try:
        payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
        inputs = payload.get("inputs") or {}
        params = payload.get("params") or {}
        _write_manifest(run_dir, inputs, params)
        _stage_annotation_file(run_dir, inputs)
        _write_workflow(run_dir, inputs, params)
        out_json.write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(f"fragpipe build_cmd error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
