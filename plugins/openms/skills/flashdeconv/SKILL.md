---
name: flashdeconv
description: >-
  Fast top-down spectral deconvolution using OpenMS FLASHDeconv. Converts .mzML
  spectra into deconvolved .tsv features plus TopPIC-compatible .msalign and .feature files.
---

# FLASHDeconv (Fast Top-Down Deconvolution)

## When to Use

- Deconvolving top-down `.mzML` spectra as a fast alternative to `topfd`, or when TopPIC/MSPathFinderT needs deconvolved `.msalign`/`.feature` files.
- Call via `run_tool(tool="flashdeconv", inputs={"spectra": "<path.mzML>"}, params={...})`.

## Key Parameters

- `write_msalign1` / `write_msalign2` / `write_feature1` / `write_feature2`: default `true` to emit TopFD/TopPIC-compatible MS1/MS2 `.msalign` and `.feature` files.
- `threads`: CPU threads (auto-populated when omitted).
- `sd_min_mass` / `sd_max_mass`: deconvolved mass bounds in Da.
- `sd_min_charge` / `sd_max_charge`: charge state bounds.
- `sd_tol`: comma-separated ppm tolerances per MS level (e.g. `"10.0,10.0"`).
- `sd_min_snr`: comma-separated charge SNR thresholds per MS level (e.g. `"1.0,1.0"`, each `>= 0.25`).
- `min_rt` / `max_rt`, `min_mz` / `max_mz`, `max_ms_level`, `fd_report_fdr`.

## Outputs & Pitfalls

- Outputs: `<stem>.tsv` (required feature summary), plus `<stem>_ms1.msalign`, `<stem>_ms2.msalign`, `<stem>_ms1.feature`, and `<stem>_ms2.feature`.
- Pitfall: when chaining `flashdeconv` output into `toppic`, set `no_topfd_feature: true` on `toppic` (FLASHDeconv `.feature` format omits a column TopPIC expects from TopFD).
- Pitfall: `sd_min_snr` values below `0.25` are rejected by FLASHDeconv.
