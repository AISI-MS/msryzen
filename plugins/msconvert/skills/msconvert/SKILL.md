---
name: msconvert
description: >-
  Convert vendor mass spectrometry data (.raw, .wiff, .d) and open formats
  (.mzML, .mzXML) using ProteoWizard msconvert with centroiding and DIA demultiplexing filters.
---

# MSConvert (ProteoWizard Format Conversion)

## When to Use

- Converting vendor raw files (Thermo `.raw`, SCIEX `.wiff`, Bruker `.d`) to centroided `.mzML` before deconvolution (`topfd`, `flashdeconv`) or database search.
- Re-filtering or demultiplexing existing `.mzML`/`.mzXML` files (e.g. `filters: ["demultiplex optimization=overlap_only"]` for staggered DIA).
- Call via `run_tool(tool="msconvert", inputs={"spectra": "<path>"}, params={...})`.

## Key Parameters

- `output_format`: `mzML` (default), `mzXML`, `mgf`, `ms1`, `ms2`, or `text`.
- `precision`: `64` (default) or `32` bit binary encoding.
- `zlib`: `true` (default) enables zlib compression; `false` emits `--zlib=off`.
- `filters`: list of `--filter` strings applied in order (default `["peakPicking true 1-"]` for vendor centroiding).
- `outfile`, `verbose` (`true`), `gzip` (`false`), `noindex` (`false`), `merge` (`false`), `single_threaded` (`false`).

## Outputs & Pitfalls

- Outputs: `*.mzML` (`mzml`), `*.mzXML` (`mzxml`), `*.mgf` (`mgf`), or `*.ms1`/`*.ms2`/`*.txt` (`text`).
- Pitfall: when converting `.mzML` -> `.mzML` without `outfile`, `build_cmd.py` sets `--outfile <stem>_converted.mzML` to avoid overwriting the staged input symlink in-place.
- Pitfall: runs via Wine on Linux (`msconvert`); ensure `/opt/ProteoWizard_Win` is configured in `tool_locations.yml`.
