---
name: ptm-dictionary
description: >-
  Offline curated Unimod PTM dictionary for exact monoisotopic mass lookup by name,
  reverse candidate search by observed mass shift (±Da or ±ppm), isobaric ambiguity
  notes, and verified TopPIC 5-column modification table formatting.
---

# PTM Dictionary (`/skills/ptm-dictionary/scripts/ptm_lookup.py`)

Use this offline zero-dependency CLI via `execute` instead of estimating or recalling PTM monoisotopic mass shifts from memory.

## Invocation Contract

```bash
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py <command> [options] --json
```

- Completely offline two-tier lookup:
  - **Tier 1 (curated)**: reads `/skills/ptm-dictionary/data/unimod_curated.json` (44 curated Unimod entries with curated ambiguity notes and 6 TopPIC scenarios) for high-SNR hits on common PTMs.
  - **Tier 2 (full Unimod snapshot fallback)**: reads `/skills/ptm-dictionary/data/unimod_full.json` (1,540 official PSI-MS Unimod entries) automatically whenever Tier 1 has no match or no exact (`<= 5 mDa`) mass match, or explicitly via `--full`.
- Returns deterministic JSON (`{"ok": true, ...}`) with exit code `0`; invalid arguments, unknown IDs, or invalid `@SITE` overrides fail closed with exit code `1`.

## Commands

### 1. Look Up Exact Mass by Name / Alias / Unimod ID (`name`)

```bash
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py name phosphorylation --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py name "UNIMOD:1" --residue K --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py name 乙酰化 --n-term --json
```

Returns exact monoisotopic `delta_mass`, `unimod_id`, chemical `formula`, `residue_specificity`, `ambiguity_with` / `ambiguity_note`, and ready-to-use `toppic_rows`.

### 2. Reverse-Search Candidate PTMs by Mass Shift (`mass`)

Use `--tol-da` (Dalton window, default `0.05 Da`) or `--tol-ppm` (ppm relative to PTM shift, or relative to `--ref-mass <protein_or_peptide_da>`):

```bash
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py mass 42.011 --tol-da 0.05 --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py mass 79.9663 --tol-ppm 15 --residue S --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py mass -17.0265 --tol-da 0.05 --n-term --json
```

Always check `ambiguity_with` and `ambiguity_note` on returned candidates (for example `+42.0106` Acetyl vs `+42.0470` Trimethyl, `+79.9663` Phospho vs `+79.9568` Sulfo, `+27.9949` Formyl vs `+28.0313` Dimethyl, and `+0.9840` Deamidation vs Citrullination).

### 3. Generate Verified TopPIC Modification Tables (`format`)

```bash
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py format --scenario histone --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py format --ids acetyl_nterm,oxidation_M,phospho_STY --json
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py format --ids unimod_1342_iodotmt6plex@C --json
```

Supports both curated IDs and Tier-2 `unimod_<id>_<slug>` IDs, with optional fail-closed `@<SITE>` site scoping validated against official Unimod specificities.

### 4. List All Curated Entries (`list`)

```bash
python3 /skills/ptm-dictionary/scripts/ptm_lookup.py list --json
```
