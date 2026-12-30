---
name: topdown-proteomics
description: >-
  End-to-end top-down proteomics SOP covering TopFD+TopPIC+TopDiff, FLASHDeconv,
  and Informed-Proteomics (PbfGen -> ProMex -> MSPathFinderT) with parser-driven QC checkpoints.
---

# Top-Down Proteomics SOP

Run intact proteoform identification and cross-sample comparison with explicit QC gates between deconvolution, database search, and differential quantification. Always read each tool's plugin `SKILL.md` before calling `run_tool`.

## 1. Intake & Route Selection

Complete `/skills/ms-intake-qc/SKILL.md` first so inputs are centroided `.mzML` (or `.raw` for `pbfgen`) and `ms2_count` is recorded. Select the pipeline route based on study goals and available tools:

- **Route A — Standard TopPIC Suite (recommended default)**:
  `topfd` -> `toppic` -> (for >= 2 samples) `topdiff`
- **Route B — Fast Deconvolution + TopPIC**:
  `flashdeconv` -> `toppic` (note: read `flashdeconv` and `toppic` `SKILL.md`; disable TopFD feature expectation when chaining FLASHDeconv outputs into TopPIC).
- **Route C — Informed-Proteomics (targeted PTM / orthogonal engine)**:
  `pbfgen` -> `promex` -> `mspathfindert` (always supply the `.ms1ft` feature file from `promex` to `mspathfindert`).

For multi-sample cohorts, submit per-sample steps as concurrent batches via `run_tool` (passing a list of input mappings) and use `background=True` for long-running searches, monitoring via `check_run`.

## 2. Deconvolution & Feature QC Checkpoint

After `topfd` or `flashdeconv`, verify deconvolution quality before searching:

```bash
python3 /skills/ms-parsers/scripts/msalign.py /runs/<run_id>/<stem>_ms2.msalign --ms2-count <ms2_count> --json
python3 /skills/ms-parsers/scripts/feature.py /runs/<run_id>/<stem>_ms2.feature --ms2-count <ms2_count> --json
```

Check `deconv_coverage`, `empty_blocks`, `precursor_mass_da`, `peaks_per_spectrum`, `feature_linked_ratio`, and `dynamic_range_p95_p5`. If coverage is unexpectedly low or masses saturate bounds, revisit deconvolution settings before running database search.

## 3. Search, Calibration & Identification QC

- **TopPIC outputs (`*_toppic_prsm_single.tsv`, `*_toppic_proteoform_single.tsv`)**:
  ```bash
  python3 /skills/ms-parsers/scripts/prsm.py /runs/<run_id>/<stem>_ms2_toppic_prsm_single.tsv --ms2-count <ms2_count> --json
  python3 /skills/ms-parsers/scripts/proteoform.py /runs/<run_id>/<stem>_ms2_toppic_proteoform_single.tsv --ms2-count <ms2_count> --json
  python3 /skills/ms-parsers/scripts/mass_error.py /runs/<run_id>/<stem>_ms2_toppic_prsm_single.tsv --json
  ```
  Inspect PrSM vs proteoform vs unique protein counts, decoy-aware FDR/E-value cutoff mode, truncation mix (`COMPLETE`/`PREFIX`/`SUFFIX`/`INTERNAL`), N-terminal forms, MIScore localization, and `mass_error.py` `suggested_tolerance_ppm` / `isotope_error_fraction`.
- **Informed-Proteomics outputs (`*_IcTda.tsv` or `*_IcTarget.tsv`)**:
  ```bash
  python3 /skills/ms-parsers/scripts/ic_tsv.py /runs/<run_id>/<stem>_IcTda.tsv --json
  ```
  Confirm `fdr_status` is `target_decoy_merged` (flag explicitly if only `target_only` exists), then review passing PrSMs, unique proteins, matched fragments, sequence coverage, and top modifications.

## 4. Cross-Sample Comparison & Reporting

For multi-sample TopPIC cohorts, align sibling `*_ms2.msalign`, `*_ms2_toppic_proteoform.xml`, and `*_ms1.feature` files into `topdiff`. Report clear counts (distinct PrSMs, proteoforms, and unique proteins), cutoff criteria, calibration notes, and links to the produced run directories.
