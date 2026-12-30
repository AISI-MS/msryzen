---
name: sample-manifest
description: >-
  Generate a structured sample manifest (manifest.tsv and/or FragPipe 4-column
  manifest.fp-manifest) mapping spectrum files to experiments, replicates, and acquisition modes.
---

# Sample Manifest Generator

## When to Use

- Grouping multiple mass spectrometry files into experimental conditions and biological replicates before downstream workflows (e.g., FragPipe, DIA-NN, TopDiff).
- Producing a standard 4-column `.fp-manifest` (`path`, `experiment`, `bio_rep`, `data_type`) or a 5-column `manifest.tsv` with `sample_key`.
- Call via `run_tool(tool="sample-manifest", inputs={"spectra": [...]}, params={...})`.

## Inputs

- `spectra` (`mzml`, `mzxml`, `raw`, `bruker_d`, `wiff`, `msalign`, `pbf`, required, multiple): Input spectrum files or `.d` folders (`stage: as_is`).

## Key Parameters

- `experiments` (`"exp1"`): Comma-separated experiment names (either one shared name or one per spectrum in order).
- `replicates`: Optional comma-separated bio-replicate labels (defaults to `1..N` per experiment).
- `data_type` (`"DDA"`): One of `DDA`, `DIA`, `GPF-DIA`, `DIA-Quant`, `DIA-Lib`.
- `output_format` (`"both"`): One of `tsv`, `fp_manifest`, or `both`.

## Outputs & Pitfalls

- Outputs: `manifest.tsv` (`tsv`, with header `sample_key\tpath\texperiment\tbio_rep\tdata_type`) and `manifest.fp-manifest` (`fp_manifest`, headerless 4-column FragPipe format).
- Pitfall: when passing multiple `experiments` or `replicates`, the comma-separated count must equal `1` or the exact number of `spectra` inputs.
