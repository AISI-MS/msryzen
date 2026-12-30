---
name: mspathfindert
description: >-
  Top-down proteoform database search using InformedProteomics MSPathFinderT.
  Searches .pbf/.mzML/.raw spectra (and optional .ms1ft features) against a FASTA database.
---

# MSPathFinderT (Top-Down Database Search)

## When to Use

- Identifying intact proteoforms with InformedProteomics against a FASTA sequence database.
- Call via `run_tool(tool="mspathfindert", inputs={"spectra": "<path.pbf>", "database": "<path.fasta>", "feature": "<path.ms1ft>"}, params={...})`.

## Key Parameters

- `ic_mode`: internal cleavage mode (`NoInternalCleavage`, `SingleInternalCleavage`, `MultipleInternalCleavages`).
- `tda`: `1` (target + shuffled decoy, default) for FDR calculation, `0` (target only), `-1` (internal decoy).
- `pm_tolerance` / `frag_tolerance`: precursor/fragment mass tolerance in ppm (default `10.0`).
- `min_length` / `max_length`: sequence length bounds (`21–500`).
- `min_mass` / `max_mass`: sequence mass bounds in Da (`3000.0–50000.0`).
- `min_charge` / `max_charge`: precursor charge bounds (`2–50`).
- `activation`: `CID|ETD|HCD|ECD|PQD|UVPD|Unknown`.
- `tag_search`, `include_decoys`, `overwrite` (default `true`), `threads`, `mod_file`.

## Outputs & Pitfalls

- Outputs: `*_IcTarget.tsv` (`ic_tsv`, required), `*_IcDecoy.tsv`, `*_IcTda.tsv`, and `*.mzid` (`mzid`).
- Pitfall: under Linux/Wine, pass a `feature` (`.ms1ft` from `promex` with `feature_map: false`); omitting `feature` makes MSPathFinderT run ProMex internally and invoke OxyPlot PNG export, which can crash under Wine.
- Pitfall: database `.fasta` is staged into `run_dir` so concurrent runs never corrupt shared `.icdb` index files.
