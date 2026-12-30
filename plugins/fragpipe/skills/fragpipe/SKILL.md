---
name: fragpipe
description: >-
  Run official FragPipe 24.0 headless bottom-up proteomics workflows (DDA, LFQ-MBR,
  TMT10, TMT16, DIA_SpecLib_Quant, Open search) for identification and quantification.
---

# FragPipe (Official Headless Proteomics Workflow)

## When to Use

- End-to-end bottom-up proteomics identification and quantification (MSFragger + Philosopher + IonQuant / TMT-Integrator / DIA-NN) via official FragPipe workflows.
- Call via `run_tool(tool="fragpipe", inputs={"spectra": [...], "database": "<fasta>"}, params={...}, background=True)`.
- **Always use `background=True` for real searches** (runs take minutes to hours). Use `dry_run: true` for quick preflight checks.

## Inputs

- `spectra` (required, multiple): `.mzML`, `.mzXML`, `.raw`, or Bruker `.d` directories (referenced in place via `manifest.fp-manifest`, never copied).
- `database` (required): target-decoy or target protein sequence `.fasta` file.
- `workflow_file` (optional): custom `.workflow` file; overrides `workflow_preset`.
- `manifest_file` (optional): custom 4-column `.fp-manifest` or `.tsv` file; overrides auto-generated manifest.
- `annotation_file` (optional): TMT/iTRAQ channel-to-sample `annotation.txt` file staged alongside spectra in `run_dir`.

## Key Parameters

- `workflow_preset`: `Default` (`Basic-Search`, default), `LFQ-MBR`, `TMT10`, `TMT16`, `DIA_SpecLib_Quant`, or `Open`.
- `workflow_name`: optional filename from the 78 bundled official templates under `/plugins/fragpipe/workflows/` (e.g. `LFQ-phospho.workflow`, `TMT18.workflow`, `DIA_SpecLib_Quant_diaPASEF.workflow`; list with `ls /plugins/fragpipe/workflows/`). Overrides `workflow_preset`.
- `experiment`: default experiment label (`exp1`) when `manifest_file` is omitted.
- `data_type`: `DDA` (default), `DIA`, `GPF-DIA`, `DIA-Quant`, or `DIA-Lib` for generated manifests.
- `threads`: CPU thread count (auto-populated if omitted).
- `ram_gb`: max memory in GB for `--ram` (`0` = auto).
- `tools_folder` / `diann_path` / `python_path`: optional overrides passed to `--config-tools-folder` / `--config-diann` / `--config-python`.
- `overrides`: list of `key=value` entries patched into `run.workflow` (e.g. `["msfragger.allowed_missed_cleavage_1=1"]`).
- `dry_run`: `true` passes `--dry-run` to validate configuration without executing the search.

## Outputs & Pitfalls

- Primary outputs: `combined_protein.tsv`, `combined_peptide.tsv`, `psm.tsv`, `report.tsv`, `*.tsv`, plus generated `run.workflow` and `manifest.fp-manifest`.
- `build_cmd.py` automatically sets `database.db-path` to the staged FASTA and strips stale `fragpipe-config.bin-*` paths from workflow templates.
- Pitfall: for `DIA_SpecLib_Quant`, set `data_type: "DIA"` (or provide a custom `manifest_file`).
- Pitfall: TMT workflows require an `*annotation.txt` file in the spectra folder.
- Pitfall: FragPipe is `source: manual` (academic license); ensure its install root is configured in Settings or `tool_locations.yml`.
