---
name: diann
description: >-
  Search and quantify DIA proteomics data (mzML, mzXML, Thermo RAW, Bruker .d)
  with DIA-NN in library-based or library-free (directDIA) mode.
---

# DIA-NN (DIA Proteomics Search & Quantification)

## When to Use

- Library-free (directDIA) search and quantification against a FASTA database (`fasta_search: true`, `predictor: true`, `gen_spec_lib: true`).
- Spectral-library-based DIA search and quantification using an existing `.speclib` or `.tsv` library (`library` input, optionally with `fasta` for protein inference).
- Call via `run_tool(tool="diann", inputs={"spectra": [...], ...}, params={...})`.

## Inputs

- `spectra` (`mzml`, `mzxml`, `raw`, `bruker_d`, required, multiple): DIA acquisition files.
- `fasta` (`fasta`, optional): Protein sequence database (`--fasta`); required when `fasta_search: true`.
- `library` (`speclib`, `tsv`, optional): Pre-built spectral library (`--lib`); required when `fasta_search: false`.

## Key Parameters

- `fasta_search` (`false`): Enable library-free in-silico FASTA digest (`--fasta-search`).
- `predictor` (`false`): Enable deep-learning prediction of fragment intensities/RT/IM (`--predictor`).
- `gen_spec_lib` (`false`): Save generated spectral library (`--gen-spec-lib`).
- `reanalyse` (`false`): Two-pass match-between-runs re-analysis (`--reanalyse`).
- `matrices` (`true`): Emit `*.pg_matrix.tsv` / `*.pr_matrix.tsv` tables (`--matrices`).
- `qvalue` (`0.01`): Precursor q-value cutoff (`--qvalue`).
- `threads`: Worker thread count (`--threads`, auto-populated when omitted).
- `cut`, `missed_cleavages`, `min_pep_len`, `max_pep_len`, `min_fr_mz`, `max_fr_mz`, `min_pr_mz`, `max_pr_mz`, `min_pr_charge`, `max_pr_charge`.
- `unimod4` (`false`), `unimod35` (`false`), `mod` (`list[str]` for `--var-mod`), `fixed_mod` (`list[str]` for `--fixed-mod`), `out_name` (default `report.tsv`).
- For algorithm stages, parameter effects, and diagnosing bad settings from run outputs, read `PARAMETERS.md` beside this file before tuning parameters.

## Outputs & Pitfalls

- Outputs: `report.tsv` and `report.*.tsv` (`tsv` matrices/stats), `*.speclib` (`speclib`), `*.log.txt` (`text`).
- Pitfall: either `library` must be supplied OR `fasta_search: true` with `fasta`; passing neither fails command compilation.
- Pitfall: custom `out_name` filenames must stay plain filenames inside `run_dir` (`filename_only: true`).
