---
name: uniprot
description: >-
  Query UniProtKB, download reviewed or organism-specific FASTA protein databases
  into workspace /data/, and fetch protein annotation JSON records by accession
  using a zero-dependency standard-library CLI.
---

# UniProt Query & FASTA Download (`/skills/uniprot/scripts/uniprot.py`)

Use this pure-Python standard-library CLI via `execute` whenever a workflow needs a reference `.fasta` database downloaded into `/data/` or authoritative UniProt protein annotations by accession.

## Invocation Contract

Run via `execute` (virtual `/skills/...` and `/data/...` paths are rewritten automatically):

```bash
python3 /skills/uniprot/scripts/uniprot.py <command> [options] --json
```

- Every command prints deterministic JSON (`{"ok": true, ...}`) with exit code `0`.
- Validation or upstream HTTP failures fail closed with `{"ok": false, "error_code": "...", "message": "..."}` and exit code `1`.

## Commands

### 1. Search UniProtKB (`search`)

Find organism taxonomy IDs, gene hits, or candidate accessions before fetching annotations or downloading a proteome FASTA:

```bash
python3 /skills/uniprot/scripts/uniprot.py search --organism 9606 --gene TP53 --reviewed --limit 5 --json
python3 /skills/uniprot/scripts/uniprot.py search --query "histone H3" --organism "Homo sapiens" --reviewed --json
```

Optional flags: `--database {uniprotkb,uniparc,uniref}`, `--limit 1..100`, `--fields accession,id,protein_name,gene_names`, `--raw`, `--timeout <seconds>`.

### 2. Fetch Protein Annotations (`fetch`)

Retrieve full UniProt JSON annotation records for one or more accessions (sequences, domains, PTMs, GO/function notes, isoforms):

```bash
python3 /skills/uniprot/scripts/uniprot.py fetch P04637 --json
python3 /skills/uniprot/scripts/uniprot.py fetch P04637 P68431 --fields accession,protein_name,cc_function,ft_mod_res --json
```

### 3. Download Reference FASTA (`download-fasta` / `fasta`)

Stream a gzip-compressed FASTA directly from UniProt into workspace `/data/` with atomic replacement and non-empty `>` header validation:

```bash
python3 /skills/uniprot/scripts/uniprot.py download-fasta --organism 9606 --reviewed --output /data/human_reviewed.fasta --json
python3 /skills/uniprot/scripts/uniprot.py download-fasta --organism 83333 --reviewed --output /data/ecoli_k12_reviewed.fasta --json
python3 /skills/uniprot/scripts/uniprot.py download-fasta --query "proteome:UP000005640 AND reviewed:true" --isoforms --output /data/human_isoforms.fasta --json
```

- If `--output` is omitted, a sanitized filename is created under `data/`.
- Prefer `--reviewed` (Swiss-Prot) for standard proteomics searches to avoid redundant TrEMBL bloat unless the organism lacks Swiss-Prot coverage.
- Always confirm `entry_count > 0` before passing the downloaded `.fasta` to downstream search tools (`toppic`, `sage`, `fragpipe`, `diann`, `mspathfindert`).
