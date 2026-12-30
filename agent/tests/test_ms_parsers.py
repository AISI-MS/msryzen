"""Unit and CLI tests for the 7 zero-dependency MS parsers under skills/ms-parsers/scripts/."""
from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "skills" / "ms-parsers" / "scripts"
PARSER_NAMES = (
    "mzml",
    "msalign",
    "feature",
    "prsm",
    "proteoform",
    "ic_tsv",
    "mass_error",
)


def _load_parser(name: str) -> ModuleType:
    script = SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ms_parser_{name}", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_cli(name: str, *args: str) -> tuple[int, dict[str, object]]:
    script = SCRIPTS_DIR / f"{name}.py"
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    payload = json.loads(proc.stdout)
    return proc.returncode, payload


@pytest.mark.parametrize("name", PARSER_NAMES)
def test_parsers_use_stdlib_only_and_expose_entrypoints(name: str) -> None:
    script = SCRIPTS_DIR / f"{name}.py"
    assert script.is_file()
    tree = ast.parse(script.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in sys.stdlib_module_names, f"Non-stdlib import {top} in {script.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in sys.stdlib_module_names, f"Non-stdlib import {top} in {script.name}"

    mod = _load_parser(name)
    assert callable(getattr(mod, "analyze", None))
    assert callable(getattr(mod, "summarize", None))


@pytest.mark.parametrize("name", PARSER_NAMES)
def test_parsers_fail_closed_on_missing_and_malformed_inputs(name: str, tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.dat"
    rc_missing, err_missing = _run_cli(name, str(missing), "--json")
    assert rc_missing == 1
    assert err_missing["ok"] is False
    assert err_missing["error_code"] == "FILE_NOT_FOUND"

    malformed = tmp_path / "garbage.txt"
    malformed.write_text("not a valid mass spectrometry file\ncolumn_a\tcolumn_b\n1\t2\n", encoding="utf-8")
    rc_bad, err_bad = _run_cli(name, str(malformed), "--json")
    assert rc_bad == 1
    assert err_bad["ok"] is False
    assert err_bad["error_code"] != "FILE_NOT_FOUND"


def test_mzml_parser_streams_namespaces_seconds_and_activations(tmp_path: Path) -> None:
    mzml = tmp_path / "sample.mzML"
    mzml.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<mzML xmlns="http://psi.hupo.org/ms/mzml">
  <run id="r1">
    <spectrumList count="3">
      <spectrum index="0" id="scan=1">
        <cvParam accession="MS:1000511" name="ms level" value="1"/>
        <cvParam accession="MS:1000127" name="centroid spectrum"/>
        <scanList><scan>
          <cvParam accession="MS:1000016" name="scan start time" value="60.0" unitAccession="UO:0000010" unitName="second"/>
        </scan></scanList>
      </spectrum>
      <spectrum index="1" id="scan=2">
        <cvParam accession="MS:1000511" name="ms level" value="2"/>
        <cvParam accession="MS:1000127" name="centroid spectrum"/>
        <scanList><scan>
          <cvParam accession="MS:1000016" name="scan start time" value="180.0" unitAccession="UO:0000010" unitName="second"/>
        </scan></scanList>
        <precursorList><precursor>
          <selectedIonList><selectedIon>
            <cvParam accession="MS:1000041" name="charge state" value="10"/>
          </selectedIon></selectedIonList>
          <activation><cvParam accession="MS:1000422" name="HCD"/></activation>
        </precursor></precursorList>
      </spectrum>
      <spectrum index="2" id="scan=3">
        <cvParam accession="MS:1000511" name="ms level" value="2"/>
        <cvParam accession="MS:1000128" name="profile spectrum"/>
        <scanList><scan>
          <cvParam accession="MS:1000016" name="scan start time" value="360.0" unitAccession="UO:0000010" unitName="second"/>
        </scan></scanList>
        <precursorList><precursor>
          <selectedIonList><selectedIon>
            <cvParam accession="MS:1000041" name="charge state" value="12"/>
          </selectedIon></selectedIonList>
          <activation><cvParam accession="MS:1000598" name="ETD"/></activation>
        </precursor></precursorList>
      </spectrum>
    </spectrumList>
  </run>
</mzML>
""",
        encoding="utf-8",
    )
    rc, data = _run_cli("mzml", str(mzml), "--json")
    assert rc == 0 and data["ok"] is True
    assert data["ms1_count"] == 1
    assert data["ms2_count"] == 2
    assert data["total_spectra"] == 3
    assert data["gradient_minutes"] == 5.0
    assert data["centroid_spectra"] == 2
    assert data["profile_spectra"] == 1
    assert data["activation_methods"] == {"ETD": 0.5, "HCD": 0.5}
    charge = data["ms2_charge_summary"]
    assert isinstance(charge, dict) and charge["min"] == 10 and charge["max"] == 12


def test_msalign_parser_extracts_header_blocks_and_coverage(tmp_path: Path) -> None:
    msalign = tmp_path / "sample_ms2.msalign"
    msalign.write_text(
        "#MS/MS signal/noise ratio: 1.5\n"
        "#Maximum charge: 30\n"
        "#Number of MS1 scans: 10\n"
        "#Number of MS/MS scans: 4\n"
        "BEGIN IONS\n"
        "ID=0\n"
        "PRECURSOR_MASS=15000.5\n"
        "100.1\t500.0\t1\n"
        "200.2\t800.0\t2\n"
        "END IONS\n"
        "BEGIN IONS\n"
        "ID=1\n"
        "PRECURSOR_MASS=18000.0\n"
        "END IONS\n",
        encoding="utf-8",
    )
    rc, data = _run_cli("msalign", str(msalign), "--json")
    assert rc == 0 and data["ok"] is True
    assert data["header_params"] == {"ms2_sn": 1.5, "max_charge": 30, "ms1_scans": 10, "ms2_scans": 4}
    assert data["total_blocks"] == 2
    assert data["nonempty_blocks"] == 1
    assert data["empty_blocks"] == 1
    assert data["deconv_coverage"] == 0.25

    mod = _load_parser("msalign")
    with_override = mod.summarize(msalign, mzml_ms2_count=2)
    assert with_override["deconv_coverage"] == 0.5
    assert with_override["deconv_coverage_source"] == "mzml_ms2_count"

    unclosed = tmp_path / "unclosed.msalign"
    unclosed.write_text("BEGIN IONS\nID=0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Unclosed"):
        mod.analyze(unclosed)


def test_feature_parser_handles_sentinel_scores_sources_and_ratios(tmp_path: Path) -> None:
    modern = tmp_path / "modern_ms2.feature"
    modern.write_text(
        "Spectrum_ID\tPrecursor_neutral_monoisotopic_mass\tFraction_feature_score\tFraction_feature_intensity\tFraction_feature_time_apex\n"
        "1\t14500.1\t0.85\t1000.0\t10.5\n"
        "2\t15200.2\t-1000.0\t0.0\t0.0\n"
        "3\t16100.3\t0.42\t5000.0\t25.5\n",
        encoding="utf-8",
    )
    rc, data = _run_cli("feature", str(modern), "--ms2-count", "4", "--json")
    assert rc == 0 and data["ok"] is True
    assert data["source"] == "topfd_modern"
    assert data["total_rows"] == 3
    assert data["linked_spectra"] == 2
    assert data["feature_linked_ratio"] == 0.5
    assert data["legacy_high_quality_ratio"] is None
    assert data["rt_span_minutes"] == 15.0

    legacy = tmp_path / "legacy_ms2.feature"
    legacy.write_text(
        "Spec_ID\tPrecursor_neutral_monoisotopic_mass\tFraction_feature_score\tFraction_feature_intensity\tFraction_feature_apex_time\n"
        "1\t14500.1\t12.5\t100.0\t5.0\n"
        "2\t15200.2\t-2.0\t400.0\t10.0\n",
        encoding="utf-8",
    )
    mod = _load_parser("feature")
    legacy_res = mod.analyze(legacy)
    assert legacy_res["source"] == "topfd_legacy"
    assert legacy_res["legacy_high_quality_ratio"] == 0.5


def test_prsm_parser_strips_preamble_filters_decoys_and_cutoffs(tmp_path: Path) -> None:
    prsm = tmp_path / "sample_toppic_prsm_single.tsv"
    prsm.write_text(
        "********************** Parameters **********************\n"
        "Search type: TARGET+DECOY\n"
        "Error tolerance for matching masses: 10 ppm\n"
        "Maximum number of unexpected modifications: 1\n"
        "Spectrum-level cutoff type: FDR\n"
        "Spectrum-level cutoff value: 0.01\n"
        "Proteoform-level cutoff type: FDR\n"
        "Proteoform-level cutoff value: 0.01\n"
        "********************** Parameters **********************\n"
        "Data file name\tPrsm ID\tProteoform ID\tProtein accession\tPrecursor mass\tAdjusted precursor mass\t# Unexpected modifications\tE-value\tSpectrum-level Q-value\tProteoform-level Q-value\n"
        "s.msalign\t1\t10\tSP|P001\t10000.0\t10000.05\t0\t1e-12\t0.001\t0.002\n"
        "s.msalign\t2\t10\tSP|P001\t10000.0\t10000.05\t2\t1e-8\t0.005\t0.005\n"
        "s.msalign\t3\t11\tSP|P002\t12000.0\t12000.0\t0\t0.5\t0.25\t0.25\n"
        "s.msalign\t4\t12\tDECOY_P003\t12000.0\t12000.0\t0\t1e-9\t0.001\t0.001\n",
        encoding="utf-8",
    )
    rc, data = _run_cli("prsm", str(prsm), "--ms2-count", "10", "--json")
    assert rc == 0 and data["ok"] is True
    assert data["prsm_total"] == 3
    assert data["prsm_pass_count"] == 2
    assert data["proteoform_pass_count"] == 1
    assert data["protein_pass_count"] == 1
    assert data["prsm_yield_ratio"] == 0.2
    assert data["precursor_correction_mean_ppm"] == 5.0
    assert data["unmod_ratio"] == 0.5
    assert data["multi_mod_ratio"] == 0.5


def test_proteoform_parser_classifies_truncation_nterm_and_miscore(tmp_path: Path) -> None:
    pf = tmp_path / "sample_toppic_proteoform_single.tsv"
    pf.write_text(
        "********************** Parameters **********************\n"
        "Proteoform-level cutoff type: EVALUE\n"
        "Proteoform-level cutoff value: 0.01\n"
        "MIScore threshold: 0.45\n"
        "********************** Parameters **********************\n"
        "Data file name\tProtein accession\tFirst residue\tPrevious amino acid\tNext amino acid\tProtein N-terminal form\t# Unexpected modifications\t# Variable PTMs\tUnexpected modifications\tMIScore\tE-value\n"
        "s.msalign\tSP|P001\t2\tM\t-\tNME_ACETYLATION\t0\t1\t-\t[S10:0.90;T12:0.10]\t1e-10\n"
        "s.msalign\tSP|P001\t1\t-\tK\tNONE\t0\t0\t-\t-\t1e-6\n"
        "s.msalign\tSP|P002\t15\tA\t-\tNONE\t1\t0\t+15.99:[20]\t[M20:0.95]\t1e-5\n"
        "s.msalign\tSP|P003\t5\tR\tL\tNONE\t0\t0\t-\t-\t0.5\n",
        encoding="utf-8",
    )
    rc, data = _run_cli("proteoform", str(pf), "--json")
    assert rc == 0 and data["ok"] is True
    assert data["proteoform_total"] == 4
    assert data["proteoform_pass_count"] == 3
    assert data["unique_proteins_pass"] == 2
    assert data["proteoform_type_distribution"] == {"COMPLETE": 1, "PREFIX": 1, "SUFFIX": 1}
    assert data["nterm_form_distribution"] == {"NME_ACETYLATION": 1, "NONE": 2}
    assert data["modified_proteoform_count"] == 2
    assert data["miscore_localized_proteoform_count"] == 1


def test_ic_tsv_parser_handles_tda_and_target_only_tables(tmp_path: Path) -> None:
    tda = tmp_path / "sample_IcTda.tsv"
    tda.write_text(
        "Scan\tProteinName\tSpecEValue\tQValue\tCharge\tProbability\t#MatchedFragments\tMs1Features\tStart\tEnd\tProteinLength\tModifications\n"
        "10\tSP|P001\t1e-15\t0.001\t12\t0.99\t24\t2\t1\t100\t100\tAcetyl 1; Oxidation 15\n"
        "11\tSP|P002\t1e-2\t0.05\t8\t0.40\t6\t1\t10\t50\t100\t-\n",
        encoding="utf-8",
    )
    rc, data = _run_cli("ic_tsv", str(tda), "--json")
    assert rc == 0 and data["ok"] is True
    assert data["fdr_status"] == "target_decoy_merged"
    assert data["prsm_total"] == 2
    assert data["prsm_pass_count"] == 1
    assert data["unique_proteins_pass"] == 1
    assert data["sequence_coverage_median"] == 1.0
    assert data["top_modifications"] == {"Acetyl": 1, "Oxidation": 1}

    target_only = tmp_path / "sample_IcTarget.tsv"
    target_only.write_text(
        "Scan\tProteinName\tSpecEValue\tCharge\n"
        "10\tSP|P001\t1e-12\t10\n",
        encoding="utf-8",
    )
    mod = _load_parser("ic_tsv")
    target_res = mod.analyze(target_only)
    assert target_res["fdr_status"] == "target_only"
    assert target_res["prsm_pass_count"] == 1


def test_mass_error_parser_estimates_tolerance_and_isotope_fraction(tmp_path: Path) -> None:
    prsm = tmp_path / "sample_toppic_prsm.tsv"
    rows = [
        "********************** Parameters **********************",
        "Error tolerance for matching masses: 10 ppm",
        "Spectrum-level cutoff type: FDR",
        "Spectrum-level cutoff value: 0.01",
        "********************** Parameters **********************",
        "Data file name\tProtein accession\tPrecursor mass\tAdjusted precursor mass\t# Unexpected modifications\t# Variable PTMs\tUnexpected modifications\tSpectrum-level Q-value",
        "s.msalign\tSP|P1\t10000.01\t10000.0\t0\t0\t-\t0.001",
        "s.msalign\tSP|P1\t10000.02\t10000.0\t0\t0\t-\t0.001",
        "s.msalign\tSP|P2\t10000.015\t10000.0\t0\t0\t-\t0.001",
        "s.msalign\tSP|P2\t10000.018\t10000.0\t0\t0\t-\t0.001",
        "s.msalign\tSP|P3\t10001.01235\t10000.0\t0\t0\t-\t0.001",
        "s.msalign\tSP|P4\t10001.002\t10000.0\t1\t0\t+1.0024:[3]\t0.001",
        "s.msalign\tSP|P5\t10042.011\t10000.0\t1\t0\t+42.0106:[1]\t0.001",
        "s.msalign\tDECOY_X\t10000.09\t10000.0\t0\t0\t-\t0.001",
    ]
    prsm.write_text("\n".join(rows) + "\n", encoding="utf-8")

    rc, data = _run_cli("mass_error", str(prsm), "--json")
    assert rc == 0 and data["ok"] is True
    assert data["passing_rows"] == 7
    assert data["unmodified_n"] == 5
    assert data["tolerance_ppm"] == 10.0
    assert data["isotope_shift_rows"] == 1
    assert data["isotope_error_fraction"] == round(1 / 7, 4)
    assert isinstance(data["suggested_tolerance_ppm"], int)
    assert data["suggested_tolerance_ppm"] >= 2
