# TopPIC Parameter Tuning Guide (v1.8.1)

> Conventions: Parameter names match `tool.yml` (CLI flags in parentheses). Claims verified in official docs/code cite `[S#]`; domain reasoning and undocumented diagnostic signs are marked `[Inferred]`.

## 1. End-to-End Algorithm & Input Assumptions

**Input assumptions, upstream dependency & unrepairable errors**: Requires a protein `.fasta` and deconvolved `*_ms2.msalign` from upstream **TopFD** (see `../topfd/PARAMETERS.md` for TopFD internals), plus matching `*_ms2.feature` unless `no_topfd_feature=true` `[S1][S2][S3]`. Upstream TopFD failures appear in TopPIC as empty/low-peak `.msalign` blocks (`# Masses`), mass/charge clipping, low MS1 feature linking (`feature_linked_ratio` -> PrSMs dropped in Stage 5), or >1 Da monoisotopic shifts `[S5][S6]` `[Inferred]`. No TopPIC parameter can fix raw profile/un-deconvolved spectra, wrong-species FASTA, severe deconvolution mass errors beyond ±1 Da (`{0, ±1.00235 Da}` in zero/one-shift; `{0}` only in var-PTM/multi-shift), >100 kDa precursors (`max_prec_mass_=100000`), or PrSMs with `<=4` matched fragments (`comp_evalue_min_match_frag_num_=4`) `[S4][S8]` `[Inferred]`.

1. **Stage 1 — Database Prep, Decoys & Spectrum Indexing**: *In:* `.fasta`, `*_ms2.msalign`. *Does:* Appends shuffled `DECOY_` sequences if `decoy=true`, applies `fixed_mod`, splits DB blocks, indexes `.msalign`, overrides or reads `activation`, and combines `num_combined_spectra` alternating scans `[S2][S3][S4]`. *Parameters:* `decoy`, `fixed_mod`, `activation`, `num_combined_spectra`. *Loss/failure:* Wrong `activation` uses wrong ion series (b/y vs c/z); wrong `fixed_mod` shifts Cys-bearing masses `[Inferred]`. *Inspect:* TSV preamble (`Fragmentation method`, `Search type`, `Fixed modifications`), `Fragmentation`, `Fixed PTMs` `[S2][S7]`.
2. **Stage 2 — Index-Based Protein Filtering**: *In:* Indexed `.msalign` + DB blocks. *Does:* Runs up to 4 sequence filters constrained by `proteoform_type` and `n_terminal_form`: zero-shift, variable-PTM (only if `variable_ptm_file_name` set & `variable_ptm_num>=1`; optionally with `approximate_spectra`), one-shift (`num_shift>=1`, `min_shift..max_shift`), and diagonal 2-shift (`num_shift=2`) `[S3][S9]`. *Parameters:* `proteoform_type`, `n_terminal_form`, `variable_ptm_file_name`, `variable_ptm_num`, `approximate_spectra`, `num_shift`, `min_shift`, `max_shift`. *Loss/failure:* True proteoform excluded if truncated/modified beyond allowed types or shift bounds `[Inferred]`. *Inspect:* Run log filter counts, TSV `# Unexpected modifications`, `# Variable PTMs`, `Protein N-terminal form`, `Previous/Next amino acid` `[S7]`.
3. **Stage 3 — Spectral Alignment**: *In:* Filtered candidate proteins + spectra. *Does:* Aligns deconvolved fragment/precursor masses against candidates within `mass_error_tolerance` (ppm, applied to BOTH precursor and fragments) and merges all branch hits `[S2][S3][S4]`. *Parameters:* `mass_error_tolerance`. *Loss/failure:* Tight ppm misses true peaks; wide ppm adds spurious fragment matches `[Inferred]`. *Inspect:* `# Matched masses`, `# Matched fragments`, `Precursor mass` vs `Adjusted precursor mass` `[S7]`.
4. **Stage 4 — E-value Scoring & Top-1 Selection**: *In:* Merged candidate PrSMs. *Does:* Computes E-values via Top-Down Generating Function (TDGF) or precomputed `lookup_table` (`-e` must be 5/10/15), then retains the single lowest-E-value PrSM per spectrum `[S2][S3][S8]`. *Parameters:* `lookup_table`, plus search-space size from `num_shift`, `min_shift`/`max_shift`, `variable_ptm_file_name`, `mass_error_tolerance`. *Why wider search lowers IDs:* TDGF multiplies P-value by effective search space (`shift_num`, `max(|min_shift|,|max_shift|)`, `var_ptm_type_num`) and wider `-e` increases random peak-match probability, worsening E-values and boosting decoy wins `[S3][S8]` `[Inferred]`. *Inspect:* `E-value`, `# Matched fragments` `[S7]`.
5. **Stage 5 — Proteoform Clustering & PTM Localization**: *In:* Top-1 PrSMs + optional `*_ms2.feature`. *Does:* When `no_topfd_feature=false`, links features and **discards PrSMs lacking a TopFD feature**, then groups by `Feature ID` and merges same-protein/sequence clusters within `proteoform_error_tolerance` (Da); when `no_topfd_feature=true`, keeps all PrSMs and clusters by mass alone `[S3][S5]`. If `local_ptm_file_name` is set, characterizes unexpected shifts (`|shift|>1 Da`) and filters sites by `miscore_threshold` (**v1.8.1 caveat**: when `decoy=true`, `prsm_fdr` reads `toppic_cluster` instead of `toppic_cluster_local`, dropping localization results!) `[S3][S10]`. *Parameters:* `no_topfd_feature`, `proteoform_error_tolerance`, `local_ptm_file_name`, `miscore_threshold`. *Inspect:* `Proteoform ID`, `Feature ID`, `Feature score`, `MIScore`, `Unexpected modifications` `[S7]`.
6. **Stage 6 — Target-Decoy FDR & Cutoff Filtering**: *In:* Clustered PrSMs. *Does:* When `decoy=true`, computes `Spectrum-level Q-value` (`n_decoy / n_target`) and `Proteoform-level Q-value` (by cluster best E-value); filters `*_prsm[_single].tsv` by `spectrum_cutoff_*`, then filters passing PrSMs further by `proteoform_cutoff_*` to emit `*_proteoform[_single].tsv` `[S3][S6]`. *Parameters:* `decoy`, `spectrum_cutoff_type`/`value`, `proteoform_cutoff_type`/`value`. *Loss/failure:* Strict spectrum cutoff starves proteoform table; without `decoy=true`, Q-values are `"-"` and `FDR` mode errors `[S2][S6]`. *Inspect:* `E-value`, `Spectrum-level Q-value`, `Proteoform-level Q-value`, TSV summary counts `[S7]`.

## 2. Parameters (Ordered by Stage)

### Stage 1 — Database Prep, Decoys & Spectrum Input

#### `activation` (`-a`, enum `FILE|CID|ETD|HCD|UVPD`, default `FILE`)
- **Algorithm**: Selects theoretical fragment ion series (CID/HCD -> b/y; ETD -> c/z•; UVPD -> mixed) or reads per-scan method from `.msalign` (`FILE`) `[S1][S2]`.
- **Decided by**: MS/MS dissociation method in acquisition (`mzml.py` `activation_methods` or `.msalign` `ACTIVATION=`) `[S1]` `[Inferred]`.
- **Wrong setting**: Near-zero PrSMs and low `# Matched fragments` despite adequate `# Masses` in `.msalign` `[Inferred]`.
- **Interactions & cost**: Zero search-space cost unless switching to UVPD (more ion series -> denser theoretical spectrum -> slightly slower & higher chance of random matches) `[Inferred]`. Use `FILE` when `.msalign` records accurate per-scan activation, especially with `num_combined_spectra > 1` `[S1]`.

#### `fixed_mod` (`-f`, str, default unset; `C57`, `C58`, or fixed-mod file path)
- **Algorithm**: Permanently adds modification mass to every target residue in all database proteins (`C57`: Cys `+57.021464` Da; `C58`: Cys `+58.005479` Da) `[S1][S2]`.
- **Decided by**: Sample reduction/alkylation chemistry (IAA/CAA -> `C57`, iodoacetic acid -> `C58`, unalkylated/native -> omit) `[S1]` `[Inferred]`. Measurable post-run by inspecting `Unexpected modifications` near `+57.02` or `-57.02` Da on Cys-containing proteoforms `[Inferred]`.
- **Omitted when alkylated (or set when unalkylated)**: Cys-bearing proteoforms either fail identification or show systematic `+57.02*N_Cys` (or `-57.02*N_Cys`) unexpected shifts, consuming `num_shift` slots `[Inferred]`.
- **Interactions & cost**: Zero search-space expansion; prevents wasting `num_shift` on alkylated Cys, freeing shifts for real biological PTMs `[Inferred]`.

#### `num_combined_spectra` (`-r`, int >= 1, default `1`)
- **Algorithm**: Merges consecutive `r` MS2 spectra from alternating fragmentation (e.g., CID+ETD pairs `r=2`, CID+HCD+ETD triplets `r=3`) into one spectrum set before alignment and E-value scoring `[S1][S4]`.
- **Decided by**: Acquisition method (whether consecutive MS2 scans target the same precursor with alternating activations; check `.msalign` consecutive `PRECURSOR_MASS` & `ACTIVATION`) `[S1]` `[Inferred]`.
- **Too low (`1` on alternating scans)**: Each spectrum is scored separately with lower sequence coverage `[Inferred]`.
- **Too high (`>1` on non-alternating DDA)**: Combines unrelated precursors into nonsense merged spectra, collapsing PrSM yield `[Inferred]`.
- **Interactions & cost**: Requires `activation=FILE` when combining different activation types; cuts effective spectrum count by `1/r` `[S1]` `[Inferred]`.

### Stage 2 — Protein Filtering & Modification Space

#### `n_terminal_form` (`-n`, str, default `"NONE,NME,NME_ACETYLATION,M_ACETYLATION"`) & `proteoform_type` (`-R`, str, default `"COMPLETE,PREFIX,SUFFIX,INTERNAL"`)
- **Algorithm**: Restricts allowed protein N-terminal processing (`NONE`, `NME`, `NME_ACETYLATION`, `M_ACETYLATION`) and truncation classes (`COMPLETE`, `PREFIX`, `SUFFIX`, `INTERNAL`) during Stage 2 filtering `[S2][S9]`.
- **Decided by**: Biological sample (intact recombinant/purified standards vs degraded/proteolyzed lysates; bacterial vs eukaryotic N-terminal acetylation) `[Inferred]`. Measurable from `proteoform.py` (`nterm_form_distribution`, `proteoform_type_distribution`) and `First/Last residue` / `Previous/Next amino acid` `[S7]` `[Inferred]`.
- **Too narrow**: Real truncated proteoforms (signal-peptide cleavage -> `SUFFIX`/`INTERNAL`) or N-terminally acetylated/NME forms fail to match or get mis-explained as unexpected mass shifts `[Inferred]`.
- **Too wide**: Allowing `INTERNAL`/`PREFIX`/`SUFFIX` on intact single-protein samples inflates candidate subsequences and decoy competition, worsening E-values `[S9]` `[Inferred]`.
- **Interactions & cost**: `INTERNAL` generates the largest subsequence space (quadratic in protein length), strongly increasing Stage 2–4 runtime and Stage 4 E-values `[Inferred]`.

#### `num_shift` (`-s`, enum `0|1|2`, default `1`), `min_shift` (`-m`, float Da, default `-500`), `max_shift` (`-M`, float Da > 0, default `500`)
- **Algorithm**: Allows up to `0`, `1`, or `2` unannotated mass shifts per PrSM within `[min_shift, max_shift]` Da during Stage 2–3 alignment (`max_shift` must be `> 0`) `[S2][S3]`. Stage 4 TDGF scales E-value test counts using `num_shift` and `max(|min_shift|, |max_shift|)` `[S3]`.
- **Decided by**: Expected unmodeled PTMs, truncations, sequence variants, or adduct shifts `[S1]` `[Inferred]`. Measurable from `# Unexpected modifications` (`prsm.py`: `unmod_ratio`, `multi_mod_ratio`) and `Unexpected modifications` mass histogram `[S7]` `[Inferred]`.
- **Too low (`num_shift` or narrow `min_shift`/`max_shift`)**: Modified proteoforms go unidentified; observed shift distribution clips near `min_shift` or `max_shift`, or `unmod_ratio` is low while many MS2 scans stay unmatched `[Inferred]`.
- **Too high (`num_shift=2` or huge `min_shift`/`max_shift`)**: E-values degrade globally (TDGF test-space penalty), decoy hits rise, unmodified/1-shift PrSMs drop below cutoff, and diagonal filtering (`num_shift=2`) slows runtime substantially `[S3][S8]` `[Inferred]`.
- **Interactions & cost**: Moving `num_shift` `0 -> 1 -> 2` multiplies Stage 2–4 runtime and false-ID risk; `num_shift=2` does NOT test `±1 Da` precursor isotope errors (`multi_shift_search_prec_error_vec_ = {0}`) `[S4]`. Modeling frequent PTMs via `variable_ptm_file_name` or `fixed_mod` reduces pressure on `num_shift` `[Inferred]`.

#### `variable_ptm_file_name` (`-b`, path, optional), `variable_ptm_num` (`-S`, int >= 0, default `3`), `approximate_spectra` (`-A`, bool, default `false`)
- **Algorithm**: Runs a dedicated variable-PTM filter/search branch ONLY when `-b` is provided and `variable_ptm_num >= 1` (allowing up to `-S` known PTM sites per PrSM); `approximate_spectra=true` adds PTM-shifted virtual peaks during Stage 2 variable-PTM filtering to rescue candidates `[S3][S9]`. Stage 4 E-values account for `var_ptm_type_num` `[S3]`.
- **Decided by**: Known high-abundance PTMs (e.g., phosphorylation, acetylation, methylation) `[S1]` `[Inferred]`. Measurable from `# Variable PTMs` and `Variable PTMs` vs recurring masses in `Unexpected modifications` `[S7]` `[Inferred]`.
- **Too low (`-b` omitted or `-S` too small / `-A false`)**: Multiply modified proteoforms (e.g., >2 PTMs) exceed `num_shift` and are missed, or fail Stage 2 filtering without `-A` `[S1][S9]` `[Inferred]`.
- **Too high (many PTM types in `-b`, high `-S`, or `-A true` with many PTMs)**: Combinatorial explosion slows Stage 2–3, inflates `var_ptm_type_num` in Stage 4 E-value calculation, and increases false PTM assignments `[S3][S9]` `[Inferred]`.
- **Interactions & cost**: `variable_ptm_num` and `approximate_spectra` have zero effect if `variable_ptm_file_name` is omitted `[S3]`. Variable-PTM search tests `{0}` Da precursor error only (no ±1 Da isotope offset) `[S4]`.

### Stage 3 & Stage 4 — Mass Tolerance & Statistical Scoring

#### `mass_error_tolerance` (`-e`, int ppm >= 1, default `10`)
- **Algorithm**: Symmetric relative mass tolerance (`ppm * 1e-6 * mass`) used for **both** precursor and fragment ion matching in Stages 2–4 and PTM localization `[S2][S4]`.
- **Decided by**: Mass analyzer resolution/calibration (FT-ICR/Orbitrap vs Q-TOF) and TopFD monoisotopic accuracy `[Inferred]`. Measurable from `prsm.py` (`precursor_correction_mean_ppm`, `precursor_correction_std_ppm`, computed from `(Adjusted precursor mass - Precursor mass) / Precursor mass * 1e6`) `[S7]` `[Inferred]`.
- **Too low**: Low `# Matched fragments`, high E-values, and precursor correction ppm clustering against the `-e` ceiling `[Inferred]`.
- **Too high**: Inflates random peak matches and TDGF P-values/E-values, increases decoy hits, and reduces 1% FDR proteoforms `[S8]` `[Inferred]`.
- **Interactions & cost**: When `lookup_table=true`, `-e` MUST be `5`, `10`, or `15` (otherwise TopPIC exits with error) `[S2]`. Wider `-e` slightly slows filtering and increases false matches `[Inferred]`.

#### `lookup_table` (`-l`, bool, default `false`)
- **Algorithm**: Replaces exact generating-function E-value computation with a precomputed lookup table when spectrum/PrSM falls inside table bounds (`inTable`), falling back to TDGF otherwise `[S1][S8]`.
- **Decided by**: Speed vs sensitivity tradeoff `[S1]`. Measurable by comparing 1% FDR PrSM/proteoform counts and runtime between `false` and `true` `[Inferred]`.
- **Enabled (`true`)**: Faster Stage 4 E-value computation, but official manual notes it may reduce the number of identifications `[S1]`.
- **Interactions & cost**: Hard-requires `mass_error_tolerance` in `{5, 10, 15}` `[S2]`.

### Stage 5 & Stage 6 — Clustering, Localization & FDR Filtering

#### `no_topfd_feature` (`-x`, bool, default `false`) & `proteoform_error_tolerance` (`-p`, float Da > 0, default `1.2`)
- **Algorithm**: With `no_topfd_feature=false`, Stage 5 links `*_ms2.feature`, **removes every PrSM without a TopFD feature**, clusters by `Feature ID`, and merges clusters of the same protein/sequence whose `Adjusted precursor mass` is within `proteoform_error_tolerance` Da `[S5]`. With `no_topfd_feature=true`, retains all PrSMs and clusters directly by protein + `proteoform_error_tolerance` `[S5]`.
- **Decided by**: Presence/quality of upstream TopFD `.feature` (`feature.py`: `feature_linked_ratio`) and deconvolution ±1 Da monoisotopic uncertainty (1.2 Da merges ±1.003 Da isotope-shifted observations of the same proteoform) `[S5]` `[Inferred]`. Measurable from `Feature ID` / `Feature score`, `Proteoform ID` multiplicity, and mass spacing between adjacent proteoforms of the same protein `[S7]` `[Inferred]`.
- **Wrong `no_topfd_feature=false` when feature linking failed (or FLASHDeconv used)**: Huge drop in PrSMs vs `.msalign` / raw search (or hard error if `.feature` missing) because unlinked PrSMs are discarded `[S3][S5]` `[Inferred]`.
- **`proteoform_error_tolerance` too low (e.g. `<1.0` Da)**: ±1 Da isotopologue errors split one proteoform into duplicate `Proteoform ID` rows, inflating proteoform counts and distorting proteoform-level FDR `[S5][S6]` `[Inferred]`.
- **`proteoform_error_tolerance` too high (e.g. `>2` Da)**: Distinct proteoforms differing by small PTMs (e.g., deamidation +0.98 Da, disulfide -2 Da, methylation +14 Da if huge) merge into one cluster, undercounting true proteoforms `[Inferred]`.
- **Interactions & cost**: Directly shapes Stage 6 proteoform-level FDR groups (`prsm_fdr.cpp:getGroups`) `[S6]`. Setting `no_topfd_feature=true` forfeits MS1 `Proteoform intensity` / `Feature intensity` quantification `[S5][S7]`.

#### `local_ptm_file_name` (`-B`, path, optional) & `miscore_threshold` (`-H`, float in `(0,1]`, default `0.15`)
- **Algorithm**: Post-clustering (`LocalProcessor`), matches unexpected mass shifts (`|shift| > 1 Da`) against common PTMs in `-B` and computes site localization probabilities (`MIScore`), reporting localized PTMs passing `-H` `[S1][S10]`.
- **Decided by**: Need to localize unexpected shifts to known PTMs and desired site-confidence stringency `[S1]` `[Inferred]`. Measurable from `MIScore` and `Unexpected modifications` (`proteoform.py`: `miscore_localized_proteoform_count`) `[S7]` `[Inferred]`.
- **`miscore_threshold` too low / too high**: Too low accepts poorly supported ambiguous PTM sites; too high leaves valid modifications unlocalized `[Inferred]`.
- **Interactions & cost**: **v1.8.1 source caveat**: in `toppic_process.cpp:458`, enabling `decoy=true` (`-d`) reads `toppic_cluster` instead of `toppic_cluster_local`, bypassing `-B`/`-H` localization output `[S3]`. Does not change PrSM counts or E-values `[S3][S10]`.

#### `decoy` (`-d`, bool, default `false`), `spectrum_cutoff_type`/`value` (`-t`/`-v`, default `EVALUE`/`0.01`), `proteoform_cutoff_type`/`value` (`-T`/`-V`, default `EVALUE`/`0.01`)
- **Algorithm**: `decoy=true` appends shuffled `DECOY_` proteins and enables Stage 6 `Spectrum-level Q-value` and `Proteoform-level Q-value` (`n_decoy / n_target`) `[S2][S6]`. `-t`/`-v` filter PrSMs first, then `-T`/`-V` filter those surviving PrSMs into the proteoform table `[S3]`.
- **Decided by**: Required statistical error control (standard proteome-wide analyses use `decoy=true` + `FDR` `0.01` at both levels; small targeted FASTAs with too few decoys require `EVALUE`) `[S1][S6]` `[Inferred]`. Measurable from `E-value`, `Spectrum-level Q-value`, `Proteoform-level Q-value`, and `DECOY_` count (with `keep_decoy_ids=true`) `[S6][S7]` `[Inferred]`.
- **Too strict (`-v`/`-V` too small, or `EVALUE` `0.01` on large DB)**: Discards genuine low-intensity proteoforms; if `-v` is stricter than `-V`, proteoform recovery is capped by Stage 6 PrSM filtering `[S3]` `[Inferred]`.
- **Too loose (or `decoy=false` with relaxed `EVALUE`)**: Admits high false-discovery rate PrSMs/proteoforms without empirical FDR control `[S6]` `[Inferred]`.
- **Interactions & cost**: `decoy=true` roughly doubles FASTA size and Stage 2–4 runtime `[S3]` `[Inferred]`. Setting `-t FDR` or `-T FDR` with `decoy=false` fails argument validation `[S2]`.

### I/O, Output & Runtime-Only Parameters
- `thread_number` (`-u`, default `1`): CPU worker threads (filter stages self-cap threads by memory) `[S3]`; `keep_temp_files` (`-k`, default `false`): keeps intermediate files `[S1]`; `keep_decoy_ids` (`-K`, default `false`): retains `DECOY_` rows in TSV when `decoy=true` `[S6]`; `skip_html_folder` (`-g`, default `false`): skips TopMSV XML/JSON/HTML generation (faster) `[S1][S3]`.

## 3. Diagnostic Table (Observation -> Cause)

| Observation (File / Column) | Stage | Parameters to Suspect | How to Tell Causes Apart (incl. Look-Alikes) |
|---|---|---|---|
| Near-zero PrSMs despite normal `.msalign` (`deconv_coverage`, `# Masses`) | 1, 2, 3, 5 | `activation`, `mass_error_tolerance`, `no_topfd_feature`, `fixed_mod`, `n_terminal_form`/`proteoform_type` | Check `feature.py` `feature_linked_ratio`: if near 0, test `no_topfd_feature=true` (Stage 5 drops unlinked PrSMs) `[S5]` `[Inferred]`. If linked, check `.msalign` `ACTIVATION=` vs `activation` `[S1]`, then widen `mass_error_tolerance` or relax `proteoform_type` `[Inferred]`. Look-alike: wrong-species FASTA or severe TopFD mass error `[Inferred]`. |
| PrSM count drops sharply relative to TopFD MS2 count, and surviving rows all have `Feature ID != "-"` | 5 (upstream TopFD) | `no_topfd_feature` (or upstream TopFD `ecscore_cutoff`/`ms_one_sn_ratio`) | Compare `feature.py` `feature_linked_ratio` against `msalign.py` `deconv_coverage`: low linking means Stage 5 discarded unlinked PrSMs `[S5]`; retry with `no_topfd_feature=true` to isolate TopPIC vs TopFD `[Inferred]`. |
| Many passing PrSMs show recurring `+57.02` / `-57.02` Da or known PTM masses in `Unexpected modifications` | 1, 2 | `fixed_mod`, `variable_ptm_file_name`, `variable_ptm_num` | Recurring `±57.02*N` on Cys proteins -> wrong `fixed_mod` (`C57` vs unset) `[Inferred]`; recurring `+79.97`/`+42.01`/`+15.99` Da -> move to `-b` variable PTM file `[Inferred]`. Look-alike: `±1.003 Da` shifts are upstream TopFD monoisotopic errors, not chemical PTMs `[S4]` `[Inferred]`. |
| Widening `num_shift` (1->2), `min_shift`/`max_shift`, or `mass_error_tolerance` lowers passing PrSMs/proteoforms | 2, 3, 4, 6 | `num_shift`, `min_shift`/`max_shift`, `mass_error_tolerance`, `variable_ptm_file_name` | Check `E-value` median shifting upward and `multi_mod_ratio` staying small: TDGF search-space penalty & decoy inflation outpaced real gains `[S3][S8]` `[Inferred]`. Tighten the over-wide parameter back `[Inferred]`. |
| Same protein splits into multiple `Proteoform ID` clusters ~1 Da apart (or distinct PTMs collapse into one `Proteoform ID`) | 5 | `proteoform_error_tolerance` | Inspect `Adjusted precursor mass` differences within the same `Protein accession`: ~1.00 Da splits -> `-p` too small (`<1.2` Da) `[S5]` `[Inferred]`; distinct modifications merged -> `-p` too large `[Inferred]`. Look-alike: true deamidation (+0.98 Da) vs 13C error (+1.003 Da) cannot be separated by `-p` alone `[Inferred]`. |
| `MIScore` is empty (`"-"`) despite setting `local_ptm_file_name` | 5, 6 | `decoy`, `local_ptm_file_name`, `miscore_threshold` | Check whether `decoy=true`: in TopPIC v1.8.1, `prsm_fdr` reads `toppic_cluster` instead of `toppic_cluster_local`, dropping localization `[S3]`. If `decoy=false`, check `abs(shift) <= 1 Da` (skipped by `LocalProcessor`) or high `miscore_threshold` `[S10]`. |
| Startup error on `FDR` cutoff, `lookup_table`, or `max_shift` | 1, 4, 6 | `decoy`, `lookup_table`, `mass_error_tolerance`, `max_shift` | `FDR` cutoff requires `decoy=true`; `lookup_table=true` requires `-e` in `{5,10,15}`; `max_shift` must be `> 0` `[S2]`. |

## 4. Sources
- `[S1]` TopPIC v1.8.1 official manual (`doc/toppic_manual.md`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/doc/toppic_manual.md
- `[S2]` TopPIC v1.8.1 CLI options, defaults & validation (`src/console/toppic_argument.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/console/toppic_argument.cpp
- `[S3]` TopPIC v1.8.1 end-to-end pipeline (`src/console/toppic_process.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/console/toppic_process.cpp
- `[S4]` TopPIC v1.8.1 tolerance & isotope offset vectors (`src/para/sp_para.cpp`, `src/para/peak_tolerance.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/para/sp_para.cpp , https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/para/peak_tolerance.cpp
- `[S5]` TopPIC v1.8.1 feature & simple clustering (`src/prsm/prsm_feature_cluster.cpp`, `src/prsm/prsm_simple_cluster.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/prsm/prsm_feature_cluster.cpp , https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/prsm/prsm_simple_cluster.cpp
- `[S6]` TopPIC v1.8.1 target-decoy FDR (`src/prsm/prsm_fdr.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/prsm/prsm_fdr.cpp
- `[S7]` TopPIC v1.8.1 TSV output columns (`src/prsm/prsm_match_table_writer.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/prsm/prsm_match_table_writer.cpp
- `[S8]` TopPIC v1.8.1 TDGF E-value & lookup table (`src/stat/tdgf/evalue_processor.cpp`, `src/stat/tdgf/tdgf_mng.hpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/stat/tdgf/evalue_processor.cpp , https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/stat/tdgf/tdgf_mng.hpp
- `[S9]` TopPIC v1.8.1 variable-PTM & approximate-spectra filtering (`src/filter/varptm/var_ptm_filter_processor.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/filter/varptm/var_ptm_filter_processor.cpp
- `[S10]` TopPIC v1.8.1 MIScore PTM localization (`src/stat/local/local_processor.cpp`): https://raw.githubusercontent.com/toppic-suite/toppic-suite/v1.8.1/src/stat/local/local_processor.cpp
