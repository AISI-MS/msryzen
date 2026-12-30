"""Phase 3 WP3 unit tests for domain skills (uniprot, ptm-dictionary)."""
from __future__ import annotations

import gzip
import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNIPROT_SCRIPT = ROOT / "skills" / "uniprot" / "scripts" / "uniprot.py"
PTM_SCRIPT = ROOT / "skills" / "ptm-dictionary" / "scripts" / "ptm_lookup.py"


def _load_script(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _FakeHTTPResponse:
    def __init__(self, payload: bytes, *, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *_args: Any) -> None:
        self._buf.close()


# ── PTM Dictionary ────────────────────────────────────────────────────────────


def test_ptm_lookup_by_name_alias_unimod_and_filters() -> None:
    ptm = _load_script("msryzen_test_ptm", PTM_SCRIPT)

    phospho = ptm.lookup_by_name("phosphorylation")
    assert phospho["count"] >= 1
    top = phospho["matches"][0]
    assert top["id"] == "phospho_STY"
    assert top["unimod_id"] == 21
    assert abs(top["delta_mass"] - 79.966331) < 1e-6
    assert top["toppic_rows"] == ["Phosphorylation,79.966331,STY,any,21"]

    by_unimod = ptm.lookup_by_name("UNIMOD:1", residue="K")
    assert [m["id"] for m in by_unimod["matches"]] == ["acetyl_K"]

    by_cn_nterm = ptm.lookup_by_name("乙酰化", n_term=True)
    assert by_cn_nterm["matches"][0]["id"] == "acetyl_nterm"
    assert by_cn_nterm["matches"][0]["toppic_rows"] == ["N-terminal acetylation,42.010565,*,N-term,1"]


def test_ptm_lookup_by_mass_da_and_ppm_reverse_search() -> None:
    ptm = _load_script("msryzen_test_ptm_mass", PTM_SCRIPT)

    # Da tolerance finds both Acetyl (+42.010565) and Trimethyl (+42.046950).
    da_res = ptm.lookup_by_mass(42.011, tol_da=0.05)
    ids = [m["id"] for m in da_res["matches"]]
    assert "acetyl_nterm" in ids and "acetyl_K" in ids and "trimethyl_K" in ids
    assert abs(da_res["matches"][0]["delta_da"]) < abs(da_res["matches"][-1]["delta_da"])

    # Tight ppm tolerance separates Phospho (+79.966331) from Sulfo (+79.956815).
    ppm_res = ptm.lookup_by_mass(79.9663, tol_ppm=10.0, residue="S")
    assert [m["id"] for m in ppm_res["matches"]] == ["phospho_STY"]

    # Reference precursor mass ppm mode: 10 ppm on 15000 Da is ±0.15 Da.
    ref_res = ptm.lookup_by_mass(79.96, tol_ppm=10.0, ref_mass=15000.0)
    ref_ids = {m["id"] for m in ref_res["matches"]}
    assert {"phospho_STY", "sulfation_Y"}.issubset(ref_ids)

    # Negative mass shift with N-term filter finds pyroGlu_Q (-17.026549).
    neg_res = ptm.lookup_by_mass(-17.0265, tol_da=0.01, n_term=True)
    assert [m["id"] for m in neg_res["matches"]] == ["pyroGlu_Q"]


def test_ptm_format_scenario_and_cli_fail_closed() -> None:
    ptm = _load_script("msryzen_test_ptm_fmt", PTM_SCRIPT)

    histone = ptm.format_mod_table(scenario="histone")
    assert "Lysine trimethylation,42.04695,K,any,37" in histone["toppic_table"]
    assert histone["scenario"]["fixed_mod"] is None

    ab = ptm.format_mod_table(scenario="antibody_biopharma")
    assert any(item["id"] == "disulfide" for item in ab["skipped"])

    proc_ok = subprocess.run(
        [sys.executable, str(PTM_SCRIPT), "mass", "-17.0265", "--tol-da", "0.02", "--n-term", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    payload_ok = json.loads(proc_ok.stdout)
    assert payload_ok["ok"] is True and payload_ok["matches"][0]["id"] == "pyroGlu_Q"

    proc_bad = subprocess.run(
        [sys.executable, str(PTM_SCRIPT), "mass", "42.01", "--tol-ppm", "-5", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad.returncode == 1
    payload_bad = json.loads(proc_bad.stdout)
    assert payload_bad["ok"] is False and payload_bad["error_code"] == "INVALID_TOLERANCE"


def test_ptm_two_tier_full_unimod_fallback_and_site_scoping() -> None:
    ptm = _load_script("msryzen_test_ptm_tier2", PTM_SCRIPT)

    # Tier-1 miss falls back automatically to full offline Unimod snapshot with primary site first.
    iodo = ptm.lookup_by_mass(329.2266, tol_da=0.05)
    assert iodo["tier"] == "unimod_full_fallback"
    assert iodo["matches"][0]["id"] == "unimod_1342_iodotmt6plex"
    assert iodo["matches"][0]["unimod_id"] == 1342
    assert iodo["matches"][0]["residue_specificity"][0] == "C"

    # Mass reverse-lookup excludes genetic AA substitutions (e.g. Val->Asn at +14.9745 Da).
    no_sub = ptm.lookup_by_mass(14.9745, tol_da=0.02)
    assert all(m["id"] not in ("unimod_1216_val_asn", "unimod_607_xle_gln") for m in no_sub["matches"])

    mmts = ptm.lookup_by_name("UNIMOD:39")
    assert mmts["tier"] == "unimod_full_fallback"
    assert mmts["matches"][0]["id"] == "unimod_39_methylthio"
    assert mmts["matches"][0]["toppic_rows"] == ["Methylthio,45.987721,C,any,39"]

    # Coarse Tier-1 hit (>5 mDa away) triggers exact Tier-2 fallback (Glutaryl vs GG).
    glutaryl = ptm.lookup_by_mass(114.0317, tol_da=0.05, residue="K")
    assert glutaryl["tier"] == "curated+unimod_full_fallback"
    assert glutaryl["matches"][0]["unimod_id"] == 1848

    # Residue-filtered fallback finds Hydroxyproline (Unimod:35 on P).
    hyp = ptm.lookup_by_mass(15.9949, tol_da=0.01, residue="P")
    assert hyp["tier"] == "unimod_full_fallback"
    assert any(m["unimod_id"] == 35 for m in hyp["matches"])

    # Scoped formatting emits a single validated site and fails closed on invalid sites.
    scoped = ptm.format_mod_table(ptm_ids=["unimod_1342_iodotmt6plex@C", "unimod_35_oxidation@P"])
    assert "iodoTMT6plex,329.226595,C,any,1342" in scoped["toppic_table"]
    assert "Oxidation,15.994915,P,any,35" in scoped["toppic_table"]

    with pytest.raises(ptm.PTMLookupError) as exc_info:
        ptm.format_mod_table(ptm_ids=["unimod_108_nethylmaleimide@K"])
    assert exc_info.value.code == "INVALID_SITE"


def test_ptm_engine_position_filter_symmetric_full_mass_and_disulfide_id() -> None:
    ptm = _load_script("msryzen_test_ptm_pos", PTM_SCRIPT)

    # Disulfide C-C entry must not collide with Unimod:374 half-cystine (-1.007825 Da).
    disulf = next(e for e in ptm.load_dictionary()["ptms"] if e["id"] == "disulfide")
    assert disulf["unimod_id"] == -1

    # Explicit full-mass search returns near-isobaric alternatives symmetrically within tolerance.
    full_gg = ptm.search_full_mass(114.042927, tol_da=0.025, residue="K")
    full_uids = {m["unimod_id"] for m in full_gg["matches"]}
    assert {121, 1848}.issubset(full_uids)

    # Named modifications rank ahead of generic Delta:* composition stubs at identical mass error.
    prop = ptm.search_full_mass(56.026215, tol_da=0.01, residue="K")
    assert prop["matches"][0]["unimod_id"] == 58

    # Engine capability filter drops terminal-only rows (e.g. TopPIC 1.8.1 -b/-f supports 'any' only).
    filtered = ptm.format_mod_table(
        ptm_ids=["acetyl_K", "acetyl_nterm", "unimod_2_amidated", "formyl"],
        allowed_positions=("any",),
    )
    table = filtered["toppic_table"]
    assert "Lysine acetylation,42.010565,K,any,1" in table
    assert "Formylation any,27.994915,KST,any,122" in table
    assert "N-term" not in table and "C-term" not in table
    skipped_by_id = {s["id"]: s for s in filtered["skipped"]}
    assert skipped_by_id["acetyl_nterm"]["code"] == "UNSUPPORTED_POSITION"
    assert skipped_by_id["acetyl_nterm"]["partial"] is False
    assert skipped_by_id["unimod_2_amidated"]["partial"] is False
    assert skipped_by_id["formyl"]["partial"] is True

    # Canonical (unimod_id, residue, position) deduplication removes alias overlap; per-residue expansion splits sites.
    expanded = ptm.format_mod_table(
        ptm_ids=["acetyl_K", "unimod_1_acetyl@K", "phospho_STY", "phospho_STY@S"],
        allowed_positions=("any",),
        expand_per_residue=True,
    )
    lines = [ln for ln in expanded["toppic_table"].splitlines() if ln.strip()]
    assert expanded["row_count"] == 4
    assert len(lines) == 4
    assert any(ln.startswith("Phosphorylation_S,79.966331,S,any,21") for ln in lines)
    assert any(ln.startswith("Phosphorylation_T,79.966331,T,any,21") for ln in lines)
    assert any(ln.startswith("Phosphorylation_Y,79.966331,Y,any,21") for ln in lines)
    assert expanded["canonical_keys"] == [[1, "K", "any"], [21, "S", "any"], [21, "T", "any"], [21, "Y", "any"]]

    keys_a = ptm.resolve_canonical_keys(["acetyl_K", "phospho_STY@S"], allowed_positions=("any",))
    keys_b = ptm.resolve_canonical_keys(["phospho_STY@S", "unimod_1_acetyl@K"], allowed_positions=("any",))
    assert keys_a == keys_b == [(1, "K", "any"), (21, "S", "any")]

    proc_exp = subprocess.run(
        [sys.executable, str(PTM_SCRIPT), "format", "--ids", "formyl", "--allowed-positions", "any", "--expand-per-residue", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_exp.returncode == 0, proc_exp.stderr
    payload_exp = json.loads(proc_exp.stdout)
    assert payload_exp["ok"] is True and payload_exp["row_count"] == 3


# ── UniProt CLI ───────────────────────────────────────────────────────────────


def test_uniprot_search_and_fetch_with_mocked_urllib(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    uniprot = _load_script("msryzen_test_uniprot", UNIPROT_SCRIPT)

    assert uniprot.build_query(organism="9606", reviewed=True, gene="TP53") == (
        "organism_id:9606 AND gene:TP53 AND reviewed:true"
    )
    assert uniprot.build_query("kinase", organism="Homo sapiens") == '(kinase) AND organism_name:"Homo sapiens"'

    seen_urls: list[str] = []

    def _fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
        seen_urls.append(req.full_url)
        if "/search?" in req.full_url:
            body = json.dumps({
                "results": [
                    {
                        "primaryAccession": "P04637",
                        "uniProtkbId": "P53_HUMAN",
                        "entryType": "UniProtKB reviewed (Swiss-Prot)",
                        "proteinDescription": {"recommendedName": {"fullName": {"value": "Cellular tumor antigen p53"}}},
                        "genes": [{"geneName": {"value": "TP53"}}],
                        "organism": {"scientificName": "Homo sapiens", "taxonId": 9606},
                        "sequence": {"length": 393, "molWeight": 43653},
                    }
                ]
            }).encode("utf-8")
            return _FakeHTTPResponse(body, headers={"x-total-results": "1"})
        if req.full_url.endswith("/P04637.json"):
            return _FakeHTTPResponse(
                json.dumps({"primaryAccession": "P04637", "uniProtkbId": "P53_HUMAN"}).encode("utf-8")
            )
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b'{"messages":["Not found"]}'))

    monkeypatch.setattr(uniprot.urllib.request, "urlopen", _fake_urlopen)

    rc = uniprot.main(["search", "--organism", "9606", "--gene", "TP53", "--reviewed", "--limit", "5", "--json"])
    assert rc == 0
    search_out = json.loads(capsys.readouterr().out)
    assert search_out["ok"] is True
    assert search_out["total"] == 1
    assert search_out["results"][0]["accession"] == "P04637"
    assert search_out["results"][0]["reviewed"] is True

    rc_fetch = uniprot.main(["fetch", "P04637", "MISSING999", "--json"])
    assert rc_fetch == 0
    fetch_out = json.loads(capsys.readouterr().out)
    assert fetch_out["ok"] is True
    assert fetch_out["found"] == 1
    assert fetch_out["failed_ids"] == ["MISSING999"]
    assert fetch_out["results"][0]["primaryAccession"] == "P04637"
    assert all(url.startswith("https://rest.uniprot.org/uniprotkb/") for url in seen_urls)


def test_uniprot_download_fasta_gzip_atomic_and_rejects_invalid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    uniprot = _load_script("msryzen_test_uniprot_dl", UNIPROT_SCRIPT)

    fasta_text = ">sp|P04637|P53_HUMAN\nMEEPQSDPSV\n>sp|P68431|H31_HUMAN\nMARTKQTARK\n"
    gz_payload = gzip.compress(fasta_text.encode("utf-8"))

    monkeypatch.setattr(
        uniprot.urllib.request,
        "urlopen",
        lambda _req, timeout=120.0: _FakeHTTPResponse(gz_payload),
    )

    out_fasta = tmp_path / "data" / "human_reviewed.fasta"
    rc = uniprot.main(["download-fasta", "--organism", "9606", "--reviewed", "-o", str(out_fasta), "--json"])
    assert rc == 0
    dl_out = json.loads(capsys.readouterr().out)
    assert dl_out["ok"] is True
    assert dl_out["entry_count"] == 2
    assert out_fasta.read_text(encoding="utf-8") == fasta_text

    # Non-FASTA payload fails closed and leaves no leftover temp file.
    monkeypatch.setattr(
        uniprot.urllib.request,
        "urlopen",
        lambda _req, timeout=120.0: _FakeHTTPResponse(b"<html>not fasta</html>"),
    )
    bad_fasta = tmp_path / "data" / "bad.fasta"
    rc_bad = uniprot.main(["fasta", "--query", "organism_id:9606", "-o", str(bad_fasta), "--json"])
    assert rc_bad == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["ok"] is False and err_out["error_code"] == "INVALID_FASTA"
    assert not bad_fasta.exists()
    assert not any(p.name.startswith(".bad.fasta.") for p in (tmp_path / "data").iterdir())
