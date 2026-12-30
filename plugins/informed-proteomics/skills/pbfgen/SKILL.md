---
name: pbfgen
description: >-
  Convert Thermo .raw or .mzML spectra to the InformedProteomics .pbf binary
  format (PbfGen) prior to ProMex feature finding and MSPathFinderT search.
---

# PbfGen (InformedProteomics Spectra Converter)

## When to Use

- Converting `.raw` or `.mzML` spectra into `.pbf` before running `promex` or `mspathfindert` (faster repeated reads and scan indexing).
- Call via `run_tool(tool="pbfgen", inputs={"spectra": "<path.raw|.mzML>"}, params={...})`.

## Key Parameters

- `start_scan` / `end_scan`: optional inclusive scan range bounds (`-1` or omitted means no limit).

## Outputs & Pitfalls

- Output: `<stem>.pbf` (`pbf`).
- Pitfall: runs via Wine on Linux (`informed-proteomics`); very large `.mzML`/`.raw` files (>1.5 GB) can hit Wine Mono virtual memory limits—use `flashdeconv` + `toppic` natively if Mono fails to allocate.
