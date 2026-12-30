---
name: sage
description: >-
  Fast bottom-up proteomics database search engine (Sage v0.14.x). Searches
  centroided mzML spectra against a FASTA database with built-in target-decoy FDR.
---

# Sage (Fast Proteomics Database Search)

## When to Use

- Bottom-up DDA (or wide-window) peptide identification against a FASTA protein database.
- Generating PSM/peptide/protein FDR tables (`results.sage.tsv`) and optional Percolator `.pin` features (`write_pin: true`).
- Call via `run_tool(tool="sage", inputs={"spectra": [...], "database": "..."}, params={...})`.

## Inputs

- `spectra` (`mzml`, required, multiple): Centroided `.mzML` spectrum files.
- `database` (`fasta`, required): Protein sequence database (`.fasta` / `.fa` / `.fas`).

## Key Parameters

- `precursor_tol_lo` / `precursor_tol_hi` (ppm, defaults `-20.0` / `20.0`): Precursor mass tolerance window.
- `fragment_tol_lo` / `fragment_tol_hi` (ppm, defaults `-10.0` / `10.0`): Fragment mass tolerance window.
- `missed_cleavages` (`2`), `min_len` (`6`), `max_len` (`50`), `enzyme_cleave_at` (`KR`), `enzyme_restrict` (`P`).
- `generate_decoys` (`true`), `decoy_tag` (`rev_`): Set `generate_decoys: false` if the FASTA already contains decoys.
- `static_mod_C` (`57.02146`), `static_mod_K` (`0.0`), `static_mod_nterm` (`0.0`), `variable_mod_M` (`0.0`; e.g. `15.994915` for Met oxidation).
- `predict_rt` (`false`), `write_pin` (`false`), `threads` (via `RAYON_NUM_THREADS`, auto-populated when omitted).
- For algorithm stages, parameter effects, and diagnosing bad settings from run outputs, read `PARAMETERS.md` beside this file before tuning parameters.

## Outputs & Pitfalls

- Outputs: `results.sage.tsv` (`tsv`, required), `results.json` (`json`), `*.pin` (`pin`, when `write_pin: true`), `sage_config.json` (`json`).
- Pitfall: Sage requires **centroided** MS2 spectra; profile-mode `.mzML` files panic at runtime (convert with `msconvert` first).
- Pitfall: `enzyme_restrict` must be a single character (e.g. `P`) or empty string (disabled).
