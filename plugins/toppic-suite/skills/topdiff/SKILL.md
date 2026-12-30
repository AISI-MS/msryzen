---
name: topdiff
description: >-
  Cross-sample top-down proteoform comparison and intensity alignment (TopDiff).
  Merges proteoform identifications and precursor feature intensities across
  multiple TopPIC/TopMG runs into a single comparison TSV table.
---

# TopDiff (Cross-Sample Proteoform Comparison)

## When to Use

- Comparing proteoform identifications and precursor intensities across two or more TopPIC (or TopMG) runs.
- Call via `run_tool(tool="topdiff", inputs={"spectra": [...], "proteoforms": [...], "features": [...]}, params={...})`.

## Required Inputs

- `spectra` (`msalign`, multiple): `*_ms2.msalign` files from each sample.
- `proteoforms` (`proteoform_xml`/`xml`, multiple): matching `*_ms2_toppic_proteoform.xml` files produced by TopPIC.
- `features` (`feature`, optional, multiple): matching `*_ms1.feature` files from TopFD/FLASHDeconv for intensity quantification.

All inputs are linked into the same `run_dir` because TopDiff resolves sibling `<stem>_toppic_proteoform.xml` and `<stem>_ms1.feature` files from the `.msalign` basenames.

## Key Parameters

- `error_tolerance` (`-e`): precursor mass error tolerance in Daltons (default `1.2`).
- `tool_name` (`-t`): search engine that produced the XML files (`toppic` or `topmg`, default `toppic`).
- `output_file` (`-o`): output TSV filename inside `run_dir` (default `sample_diff.tsv`).

## Outputs & Pitfalls

- Output: `<output_file>` (`*.tsv`, `tsv` table comparing proteoforms and sample intensities).
- Pitfall: keep each sample's `<stem>_ms2.msalign`, `<stem>_ms2_toppic_proteoform.xml`, and `<stem>_ms1.feature` prefixes aligned; passing mismatched basenames causes TopDiff to miss proteoform XMLs.
