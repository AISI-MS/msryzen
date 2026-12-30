---
name: promex
description: >-
  MS1 proteoform feature detection using InformedProteomics ProMex. Detects
  isotopic envelopes in .pbf, .mzML, or .raw files and outputs .ms1ft tables.
---

# ProMex (MS1 Feature Detection)

## When to Use

- Detecting MS1 LC-MS features (`.ms1ft`) prior to `mspathfindert` database search.
- Call via `run_tool(tool="promex", inputs={"spectra": "<path.pbf|.mzML|.raw>"}, params={...})`.

## Key Parameters

- `min_charge` / `max_charge`: precursor charge bounds (`1–60`).
- `min_mass` / `max_mass`: neutral mass bounds in Da (`600–100000`).
- `threads`: max worker threads (`-MaxThreads`, auto-populated when omitted).
- `bin_res_ppm`: mass binning resolution (`1|2|4|8|16|32|64|128`).
- `score_threshold`: likelihood score cutoff (engine default `-10`).
- `feature_map`: keep `false` (default) on Linux/Wine; enabling PNG export triggers an OxyPlot crash under Wine.
- `write_csv`: set `true` to also export features as `.csv`.

## Outputs & Pitfalls

- Outputs: `<stem>.ms1ft` (`ms1ft`, required), optional `<stem>.csv` (`csv`).
- Pitfall: always run `promex` before `mspathfindert` when running on Linux/Wine so `mspathfindert` receives a precomputed `.ms1ft` and does not invoke ProMex's heatmap exporter internally.
