---
name: ms-intake-qc
description: >-
  Mass spectrometry data intake, file inventory, mzML streaming QC, centroid/profile
  verification, and format conversion routing before top-down, bottom-up DDA, or DIA analysis.
---

# MS Data Intake & QC SOP

Follow this workflow at the start of any proteomics analysis to verify input integrity, acquisition mode, and format readiness before launching search or deconvolution jobs.

## 1. Workspace Inventory

- List `/data` to inventory spectra (`.raw`, `.d`, `.wiff`, `.mzML`, `.mzXML`, `.pbf`, `.msalign`), protein databases (`.fasta`/`.fa`), spectral libraries (`.speclib`/`.tsv`), and sample sheets.
- Confirm every sample has a clear stem, check file sizes for zero-byte or truncated transfers, and verify a matching FASTA database is present before proposing downstream search steps.
- Record multi-step plans with `write_todos` when the dataset contains multiple files or conversion stages.

## 2. Streaming mzML Quality Profiling

For every `.mzML` file (or a representative subset first on very large cohorts), run the zero-dependency streaming profiler via `execute`:

```bash
python3 /skills/ms-parsers/scripts/mzml.py /data/<sample>.mzML --json
```

Inspect the returned metrics:
- **Acquisition completeness**: `ms1_count`, `ms2_count`, `ms1_ms2_ratio`, and `gradient_minutes`. Flag empty MS2 channels or unexpectedly short gradients before running searches.
- **Spectrum representation**: compare `centroid_spectra` vs `profile_spectra`. Most deconvolution and search engines expect centroided peaks; profile data should be centroided first.
- **Fragmentation & charge regime**: inspect `activation_methods` (`HCD`, `CID`, `ETD`, `ECD`, `EThcD`, `UVPD`) and `ms2_charge_summary`. High charge states (`+5` to `+30+`) indicate intact top-down acquisitions; low charges (`+2` to `+4`) indicate bottom-up peptides.
- Retain `ms2_count` for downstream coverage and yield denominators.

## 3. Format Conversion Routing

Before calling any conversion tool via `run_tool`, read its plugin `SKILL.md` first:
- **Vendor raw files (`.raw`, `.wiff`, `.d`) -> `.mzML`**: use `msconvert` with vendor peak picking (centroiding). For multi-file datasets, pass a list of inputs to `run_tool` for concurrent batch conversion.
- **Staggered / overlapping-window DIA `.mzML` or `.raw`**: route through `msconvert` with demultiplexing enabled before DIA search.
- **Profile `.mzML` needing centroiding**: route through `msconvert` to produce centroided `.mzML`.
- **Informed-Proteomics top-down pipeline**: convert `.raw`/`.mzML` to `.pbf` using `pbfgen` (or pass `.raw` directly only on native Windows if supported).

## 4. Handoff to Analysis SOP

Once files are verified and converted, read the matching experiment SOP skill before running computations:
- Intact proteoforms / high precursor charges -> `/skills/topdown-proteomics/SKILL.md`
- Digested peptides, DDA acquisition -> `/skills/bottomup-dda/SKILL.md`
- Digested peptides, DIA acquisition -> `/skills/dia-proteomics/SKILL.md`

Summarize intake QC metrics (file counts, MS1/MS2 totals, gradient length, activation, centroid status, and any anomalies) concisely to the user before proceeding if acquisition mode or database choice is ambiguous.
