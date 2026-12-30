---
name: ms-parsers
description: >-
  Zero-dependency pure-Python mass spectrometry parsers for mzML streaming QC,
  deconvolved msalign/feature inspection, TopPIC PrSM/proteoform statistics,
  Informed-Proteomics IC TSV summaries, and precursor mass-error / 13C isotope-shift diagnostics.
---

# MS Parsers (`/skills/ms-parsers/scripts/`)

Use these standalone Python 3 standard-library scripts via `execute` instead of writing ad-hoc parsing code for complex mass spectrometry formats (XML namespaces, TopPIC parameter preambles, sentinel scores, MIScore syntax, and 13C isotope-spacing error math).

## Invocation Contract

Run any parser through `execute`:

```bash
python3 /skills/ms-parsers/scripts/<script>.py <file_path> --json
```

- Virtual `/skills/...` and workspace `/data/...` or `/runs/...` paths are rewritten automatically by `execute`.
- Every script outputs deterministic JSON (`{"ok": true, ...}`) to stdout with exit code `0`.
- Missing files or malformed/missing headers fail closed with `{"ok": false, "error_code": "...", "message": "..."}` and exit code `1`.

## Script Index

| Script | Target Format | When to Use | Optional Flags |
| --- | --- | --- | --- |
| `mzml.py` | `*.mzML` | Streaming intake QC: MS1/MS2 counts & ratio, gradient duration (minutes), centroid vs profile check, activation methods, MS2 precursor charge distribution. | — |
| `msalign.py` | `*_ms2.msalign` | Post-deconvolution QC: `#` header parameters, non-empty/empty ion blocks, deconvolution coverage, precursor mass & peaks-per-spectrum percentiles. | `--ms2-count <N>` |
| `feature.py` | `*_ms1.feature`, `*_ms2.feature` | Feature table QC: auto-detects MS1 (`topfd_ms1` / `flashdeconv_ms1`, mass/charge/intensity/EC_score/RT) and MS2 (`topfd_modern` / `topfd_legacy` / `alt_deconv`, sentinel `-1000.0` filtering, linked-spectrum ratio, dynamic range `p95/p5`, RT span). | `--ms2-count <N>` |
| `prsm.py` | `*_toppic_prsm*.tsv` | TopPIC PrSM summary: preamble parameter extraction, decoy exclusion, E-value/FDR cutoff counts (PrSMs, proteoforms, proteins), precursor mass correction ppm, modification ratios, top proteins. | `--ms2-count <N>`, `--top-proteins <K>` |
| `proteoform.py` | `*_toppic_proteoform*.tsv` | TopPIC proteoform characterization: truncation class (`COMPLETE`/`PREFIX`/`SUFFIX`/`INTERNAL`), N-terminal form distribution, MIScore localization count, top proteins. | `--ms2-count <N>`, `--top-proteins <K>` |
| `ic_tsv.py` | `*_IcTda.tsv`, `*_IcTarget.tsv` | Informed-Proteomics summary: FDR status (`target_decoy_merged` vs `target_only`), PrSM & protein counts, SpecEValue/QValue/Probability/fragment medians, sequence coverage, top modifications. | `--qvalue-cutoff <F>`, `--top-proteins <K>` |
| `mass_error.py` | `*_toppic_prsm*.tsv` | Precursor calibration & isotope diagnostics: median/MAD sigma ppm on unmodified PrSMs, tolerance truncation warning, suggested ppm tolerance, 13C isotope-shift fraction. | `--tolerance-ppm <F>` |

## Chaining Tips

- Run `mzml.py` first and pass its `ms2_count` via `--ms2-count` to `msalign.py`, `feature.py`, `prsm.py`, and `proteoform.py` so deconvolution coverage and identification yield use the true MS2 denominator.
- For TopPIC tables, never parse with a naive `csv.DictReader` starting on line 1; always use `prsm.py`, `proteoform.py`, or `mass_error.py` so the parameter preamble is stripped and cutoffs are respected.
