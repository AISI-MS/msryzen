"""L2 search-space validation, mixed-space codec, intercept Matern-5/2 GP, ModelA_Cal Soft BMA, and LogEI."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .metrics import StudyError, normalize_param_value

LENGTHSCALE_GRID: tuple[float, ...] = (0.20, 0.30, 0.45, 0.70, 1.10, 1.80, 2.50)
NOISE_VAR_GRID: tuple[float, ...] = (1e-3, 5e-3, 2e-2, 8e-2, 0.25)
INTERCEPT_VAR: float = 4.0


def import_numpy() -> Any:
    """Lazily import numpy so cold-start CLI/worker modules never pay scientific-stack import overhead."""
    try:
        import numpy as np
    except ModuleNotFoundError:
        raise StudyError("NUMPY_NOT_INSTALLED", "Optional dependency 'numpy' is not installed.", "Install numpy to enable surrogate suggestions.") from None
    return np


def _is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _parse_bound(spec: Mapping[str, Any], name: str, field: str, *, integer: bool) -> int | float:
    raw = spec.get(field)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
        raise StudyError("INVALID_SEARCH_SPACE", f"Parameter '{name}' requires finite numeric '{field}'.", f"Set finite numeric '{field}'.")
    if integer:
        if isinstance(raw, float) and not raw.is_integer():
            raise StudyError("INVALID_SEARCH_SPACE", f"Integer parameter '{name}' bound '{field}' must be integer.", "Use integer bounds.")
        return int(raw)
    return float(raw)


def _validate_single_param_spec(name: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, Mapping):
        raise StudyError("INVALID_SEARCH_SPACE", f"Parameter '{name}' spec must be an object.", "Provide {type, ...}.")
    kind = str(spec.get("type") or "").strip().lower()
    if kind in ("float", "int"):
        is_int = kind == "int"
        lo, hi = _parse_bound(spec, name, "low", integer=is_int), _parse_bound(spec, name, "high", integer=is_int)
        if lo >= hi:
            raise StudyError("INVALID_SEARCH_SPACE", f"Parameter '{name}' requires low < high ({lo} >= {hi}).", "Fix low/high bounds.")
        is_log = bool(spec.get("log", False))
        if is_log and lo <= 0:
            raise StudyError("INVALID_SEARCH_SPACE", f"Log parameter '{name}' requires low > 0.", "Set low > 0 or log=False.")
        out: dict[str, Any] = {"type": kind, "low": lo, "high": hi, "log": is_log}
        if spec.get("step") is not None:
            step = _parse_bound(spec, name, "step", integer=is_int)
            if step <= 0:
                raise StudyError("INVALID_SEARCH_SPACE", f"Parameter '{name}' step must be > 0.", "Set step > 0.")
            out["step"] = step
        return out
    if kind == "categorical":
        raw_choices = spec.get("choices")
        if not isinstance(raw_choices, list) or not raw_choices:
            raise StudyError("INVALID_SEARCH_SPACE", f"Categorical parameter '{name}' requires non-empty choices.", "Provide choices.")
        return {"type": "categorical", "choices": list(dict.fromkeys(raw_choices))}
    raise StudyError("INVALID_SEARCH_SPACE", f"Unsupported search_space type '{kind}' for '{name}'.", "Use float, int, or categorical.")


def validate_search_space(search_space: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fail-closed validation and normalization of a parameter search space mapping."""
    if not isinstance(search_space, Mapping) or not search_space:
        raise StudyError("INVALID_SEARCH_SPACE", "search_space cannot be empty.", "Specify at least one tunable parameter.")
    return {str(name): _validate_single_param_spec(str(name), spec) for name, spec in search_space.items()}


def check_frozen_search_space(frozen: Mapping[str, Mapping[str, Any]], requested: Mapping[str, Mapping[str, Any]]) -> None:
    """Reject any search_space request that alters keys, types, or bounds outside frozen_search_space."""
    if set(requested.keys()) != set(frozen.keys()):
        raise StudyError("FROZEN_SEARCH_SPACE_VIOLATION", f"Requested keys {sorted(requested)} != frozen keys {sorted(frozen)}.", "Reuse frozen keys.")
    for key, f_spec in frozen.items():
        r_spec = requested[key]
        if str(r_spec["type"]).lower() != str(f_spec["type"]).lower():
            raise StudyError("FROZEN_SEARCH_SPACE_VIOLATION", f"Parameter '{key}' type violates frozen_search_space.", "Keep frozen types.")
        if str(f_spec["type"]).lower() in ("float", "int"):
            if float(r_spec["low"]) < float(f_spec["low"]) - 1e-12 or float(r_spec["high"]) > float(f_spec["high"]) + 1e-12:
                raise StudyError("FROZEN_SEARCH_SPACE_VIOLATION", f"Parameter '{key}' bounds exceed frozen_search_space.", "Stay within frozen bounds.")
            if bool(r_spec.get("log", False)) != bool(f_spec.get("log", False)):
                raise StudyError("FROZEN_SEARCH_SPACE_VIOLATION", f"Parameter '{key}' log flag violates frozen_search_space.", "Keep frozen scaling.")
        elif any(choice not in set(f_spec.get("choices") or []) for choice in (r_spec.get("choices") or [])):
            raise StudyError("FROZEN_SEARCH_SPACE_VIOLATION", f"Parameter '{key}' introduces choices outside frozen_search_space.", "Use declared choices.")


def param_within_spec(value: Any, spec: Mapping[str, Any]) -> bool:
    """Return True iff value satisfies a single validated search_space parameter spec."""
    kind = str(spec["type"]).lower()
    if kind == "categorical":
        return any((isinstance(value, bool) == isinstance(ch, bool)) and value == ch for ch in (spec.get("choices") or []))
    if not _is_finite_num(value) or (bool(spec.get("log", False)) and float(value) <= 0.0):
        return False
    if kind == "int" and isinstance(value, float) and not value.is_integer():
        return False
    return float(spec["low"]) - 1e-12 <= float(value) <= float(spec["high"]) + 1e-12


def check_trial_params_against_frozen(
    frozen_space: Mapping[str, Mapping[str, Any]], trial_params: Mapping[str, Any], baseline_params: Mapping[str, Any] | None
) -> list[str]:
    """Fail-closed check that search trial params obey frozen_search_space bounds and keys."""
    violations: list[str] = []
    norm_trial = normalize_param_value(trial_params)
    for key, spec in frozen_space.items():
        if key in norm_trial and not param_within_spec(norm_trial[key], spec):
            violations.append(f"Parameter '{key}' value {norm_trial[key]!r} violates frozen_search_space bounds.")
    if baseline_params is not None:
        norm_base = normalize_param_value(baseline_params)
        for key, val in norm_trial.items():
            if key not in frozen_space and key in norm_base and val != norm_base[key]:
                violations.append(f"Out-of-space parameter '{key}' changed from baseline under frozen_search_space.")
            elif key not in frozen_space and key not in norm_base:
                violations.append(f"Out-of-space parameter '{key}' introduced under frozen_search_space.")
    return violations


class SpaceCodec:
    """Mixed continuous/log/int + exact-Hamming categorical parameter encoder/decoder."""

    def __init__(self, search_space: Mapping[str, Mapping[str, Any]]) -> None:
        self.space = {str(k): dict(v) for k, v in search_space.items()}
        self.num_names = [k for k, v in self.space.items() if str(v["type"]).lower() in ("float", "int")]
        self.cat_names = [k for k, v in self.space.items() if str(v["type"]).lower() == "categorical"]
        self.dim = max(1, len(self.num_names) + len(self.cat_names))
        self._oov_map: dict[tuple[str, str], int] = {}

    def encode_numeric_value(self, name: str, raw: float) -> float:
        """Map a numeric parameter to [0, 1] inside bounds (soft-clipped to [-0.5, 1.5] for historical points)."""
        spec = self.space[name]
        if bool(spec.get("log", False)):
            lo, hi, val = math.log10(float(spec["low"])), math.log10(float(spec["high"])), math.log10(max(float(raw), 1e-300))
        else:
            lo, hi, val = float(spec["low"]), float(spec["high"]), float(raw)
        return 0.5 if hi <= lo else max(-0.5, min(1.5, (val - lo) / (hi - lo)))

    def decode_numeric_value(self, name: str, u_val: float) -> int | float:
        """Map normalized u in [0, 1] back to a clean int or float honoring log/step/bounds."""
        spec, u = self.space[name], max(0.0, min(1.0, float(u_val)))
        if bool(spec.get("log", False)):
            lo, hi = math.log10(float(spec["low"])), math.log10(float(spec["high"]))
            raw = 10.0 ** (lo + u * (hi - lo))
        else:
            raw = float(spec["low"]) + u * (float(spec["high"]) - float(spec["low"]))
        if str(spec["type"]).lower() == "int":
            step, low_i, high_i = max(1, int(spec.get("step") or 1)), int(spec["low"]), int(spec["high"])
            return int(max(low_i, min(high_i, low_i + round((raw - low_i) / step) * step)))
        if spec.get("step") is not None:
            step_f = float(spec["step"])
            raw = float(spec["low"]) + round((raw - float(spec["low"])) / step_f) * step_f
        return float(f"{max(float(spec['low']), min(float(spec['high']), raw)):.9g}")

    def _encode_cat_value(self, name: str, raw: Any) -> int:
        for idx, ch in enumerate(self.space[name]["choices"]):
            if (isinstance(raw, bool) == isinstance(ch, bool)) and raw == ch:
                return idx
        key = (name, f"{type(raw).__name__}:{raw!r}")
        if key not in self._oov_map:
            self._oov_map[key] = -(len(self._oov_map) + 1)
        return self._oov_map[key]

    def encode_point(self, params: Mapping[str, Any]) -> tuple[list[float], list[int]] | None:
        """Encode a parameter dict into (numeric_vec, categorical_idx_vec); None if keys missing."""
        u_vec: list[float] = []
        for name in self.num_names:
            if name not in params or not _is_finite_num(params[name]) or (bool(self.space[name].get("log", False)) and float(params[name]) <= 0.0):
                return None
            u_vec.append(self.encode_numeric_value(name, float(params[name])))
        c_vec: list[int] = []
        for name in self.cat_names:
            if name not in params:
                return None
            c_vec.append(self._encode_cat_value(name, params[name]))
        return u_vec, c_vec

    def decode_point(self, u_row: Sequence[float], c_row: Sequence[int]) -> dict[str, Any]:
        """Decode numeric and categorical vectors back into a typed parameter dictionary."""
        out: dict[str, Any] = {name: self.decode_numeric_value(name, float(u_row[i])) for i, name in enumerate(self.num_names)}
        for idx, name in enumerate(self.cat_names):
            choices = list(self.space[name]["choices"])
            out[name] = choices[int(c_row[idx]) % len(choices)]
        return out

    def sample_lhs(self, n_samples: int, rng: Any, *, bounds: tuple[float, float] = (0.0, 1.0)) -> tuple[Any, Any]:
        """Generate stratified Latin Hypercube numeric samples inside bounds and balanced categorical draws."""
        np = import_numpy()
        lo, span, edges = float(bounds[0]), max(0.0, float(bounds[1]) - float(bounds[0])), np.arange(n_samples, dtype=float)
        u_mat = np.empty((n_samples, len(self.num_names)), dtype=float)
        for col in range(len(self.num_names)):
            u_mat[:, col] = lo + span * ((edges[rng.permutation(n_samples)] + rng.random(n_samples)) / max(1, n_samples))
        c_mat = np.empty((n_samples, len(self.cat_names)), dtype=int)
        for col, name in enumerate(self.cat_names):
            c_mat[:, col] = rng.integers(0, len(self.space[name]["choices"]), size=n_samples)
        return u_mat, c_mat

    def sample_local(self, centers_u: Any, centers_c: Any, n_samples: int, radius: float, rng: Any) -> tuple[Any, Any]:
        """Generate bounded local perturbations around one or more incumbent centers."""
        np = import_numpy()
        idx = rng.integers(0, max(1, int(centers_u.shape[0])), size=n_samples)
        d_num, d_cat = len(self.num_names), len(self.cat_names)
        u_mat = np.clip(centers_u[idx] + rng.normal(0.0, radius, size=(n_samples, d_num)), 0.0, 1.0) if d_num else np.empty((n_samples, 0), dtype=float)
        c_mat = centers_c[idx].copy() if d_cat else np.empty((n_samples, 0), dtype=int)
        for col, name in enumerate(self.cat_names):
            k = len(self.space[name]["choices"])
            if k > 1:
                flip_mask = rng.random(n_samples) < 0.25
                c_mat[flip_mask, col] = rng.integers(0, k, size=int(np.sum(flip_mask)))
        return u_mat, c_mat


def pairwise_sq_dist(u_a: Any, c_a: Any, u_b: Any, c_b: Any, dim: int) -> Any:
    """Compute normalized mixed-space squared distance using exact Hamming overlap on categoricals."""
    np = import_numpy()
    total = np.zeros((int(u_a.shape[0]), int(u_b.shape[0])), dtype=float)
    if u_a.shape[1] > 0:
        diff = u_a[:, None, :] - u_b[None, :, :]
        total += np.sum(diff * diff, axis=2)
    if c_a.shape[1] > 0:
        # Exact Hamming overlap I[c_i != c_j] preserves positive definiteness of Matern kernels.
        total += np.sum((c_a[:, None, :] != c_b[None, :, :]).astype(float), axis=2)
    return total / float(max(1, dim))


def _compress_lower_tail(val: float, floor: float, scale: float) -> float:
    """Smoothly compress catastrophic cliff drops below floor while preserving strict monotonicity."""
    if val >= floor:
        return val
    return floor - scale * math.log1p((floor - val) / scale)


def iqr_linear_standardize(
    y_raw: Sequence[float | None], valid_mask: Sequence[bool] | None = None, *, y0: float | None = None
) -> tuple[Any, float, float, float]:
    """Incumbent-anchored lower-tail robust standardization preserving linearity in the active regime."""
    np = import_numpy()
    n_obs = len(y_raw)
    mask = [(valid_mask[i] if valid_mask is not None else True) and _is_finite_num(y_raw[i]) for i in range(n_obs)]
    valid_vals = [float(y_raw[i]) for i in range(n_obs) if mask[i]]  # type: ignore[arg-type]: guarded by mask
    if y0 is not None and _is_finite_num(y0):
        y_ref = float(y0)
    elif n_obs > 0 and mask[0]:
        y_ref = float(y_raw[0])  # type: ignore[arg-type]: guarded by mask[0]
    else:
        y_ref = valid_vals[0] if valid_vals else 0.0
    y_best = max(valid_vals) if valid_vals else y_ref
    mag = max(abs(y_best), abs(y_ref), 1e-6)
    # Anchor lower-tail compression to the active gain span so >=25% cliff collapses cannot blow up GP variance.
    gain_span = max(y_best - y_ref, 0.10 * mag)
    cliff_floor = min(y_ref, y_best) - 1.5 * gain_span
    iqr_floor = float("-inf")
    if len(valid_vals) >= 4:
        arr = np.asarray(valid_vals, dtype=float)
        q1, q3 = float(np.percentile(arr, 25.0)), float(np.percentile(arr, 75.0))
        iqr_floor = (q1 - 1.5 * (q3 - q1)) if (q3 - q1) > 1e-9 else float(np.percentile(arr, 5.0))
    floor = max(iqr_floor, cliff_floor)
    clipped = np.asarray([_compress_lower_tail(v, floor, gain_span) for v in valid_vals], dtype=float) if valid_vals else np.asarray([y_ref], dtype=float)
    center = float(np.mean(clipped)) if len(clipped) else y_ref
    s_floor = 0.05 * abs(y_ref) if abs(y_ref) > 1e-9 else 1e-6
    std_val = float(np.std(clipped)) if len(valid_vals) >= 2 else s_floor
    s_y = max(std_val, s_floor) if math.isfinite(std_val) else max(1.0, s_floor)
    s_y = 1.0 if s_y < 1e-9 else s_y
    fail_z = ((float(np.min(clipped)) if len(clipped) else y_ref) - 0.5 * s_y - center) / s_y
    z_out = [(_compress_lower_tail(float(y_raw[i]), floor, gain_span) - center) / s_y if mask[i] else fail_z for i in range(n_obs)]  # type: ignore[arg-type]: guarded by mask
    return np.asarray(z_out, dtype=float), center, s_y, fail_z


def aggregate_duplicates(u_mat: Any, c_mat: Any, y_vec: Sequence[float], psi_mat: Any | None = None) -> tuple[Any, Any, Any, Any | None]:
    """Aggregate identical encoded X points by mean y to keep GP Gram matrices well-conditioned."""
    np = import_numpy()
    grouped_y: dict[tuple[tuple[float, ...], tuple[int, ...]], list[float]] = {}
    grouped_row: dict[tuple[tuple[float, ...], tuple[int, ...]], tuple[Any, Any, Any | None]] = {}
    for idx in range(len(y_vec)):
        key = (tuple(round(float(x), 9) for x in u_mat[idx]), tuple(int(c) for c in c_mat[idx]))
        grouped_y.setdefault(key, []).append(float(y_vec[idx]))
        grouped_row.setdefault(key, (u_mat[idx], c_mat[idx], psi_mat[idx] if psi_mat is not None else None))
    u_out = np.asarray([grouped_row[k][0] for k in grouped_y], dtype=float).reshape(len(grouped_y), u_mat.shape[1])
    c_out = np.asarray([grouped_row[k][1] for k in grouped_y], dtype=int).reshape(len(grouped_y), c_mat.shape[1])
    y_out = np.asarray([sum(vals) / len(vals) for vals in grouped_y.values()], dtype=float)
    psi_out = None if psi_mat is None else np.asarray([grouped_row[k][2] for k in grouped_y], dtype=float).reshape(len(grouped_y), psi_mat.shape[1])
    return u_out, c_out, y_out, psi_out


def _matern52(dist: Any, lengthscale: float) -> Any:
    np = import_numpy()
    s = math.sqrt(5.0) * (dist / lengthscale)
    return (1.0 + s + (s * s) / 3.0) * np.exp(-s)


@dataclass(frozen=True)
class GPTrainData:
    """Standardized input container for fitting ModelA_Cal or cardless M0."""

    u_train: Any
    c_train: Any
    y_raw: Sequence[float | None]
    dim: int
    valid_mask: Sequence[bool] | None = None
    noise_var_floor: float = 0.0


@dataclass(frozen=True)
class CardPriorMatrix:
    """Aligned belief-card basis and calibrated Gaussian prior parameters."""

    card_ids: tuple[str, ...]
    psi_train: Any
    prior_deltas: tuple[float, ...]
    prior_taus: tuple[float, ...]


@dataclass(frozen=True)
class FittedMaternGP:
    """Fitted MAP-MLL isotropic Matern-5/2 GP with explicit intercept and optional linear belief prior."""

    u_train: Any
    c_train: Any
    y_mu: float
    y_std: float
    y_best_z: float
    lengthscale: float
    noise_var: float
    raw_mll: float
    map_mll: float
    chol_l: Any
    alpha: Any
    dim: int
    psi_train: Any | None = None
    prior_deltas: tuple[float, ...] = ()
    prior_taus: tuple[float, ...] = ()

    def predict(self, u_cand: Any, c_cand: Any, psi_cand: Any | None = None) -> tuple[Any, Any]:
        """Return posterior (mu_z, sigma_z) in standardized space for candidate points."""
        np = import_numpy()
        dist = np.sqrt(np.maximum(0.0, pairwise_sq_dist(u_cand, c_cand, self.u_train, self.c_train, self.dim)))
        k_star = _matern52(dist, self.lengthscale) + INTERCEPT_VAR
        k_diag = np.full(int(u_cand.shape[0]), 1.0 + INTERCEPT_VAR, dtype=float)
        if self.psi_train is not None and psi_cand is not None and self.prior_taus:
            tau_sq = np.asarray(self.prior_taus, dtype=float) ** 2
            k_star = k_star + (psi_cand * tau_sq[None, :]) @ self.psi_train.T
            k_diag = k_diag + np.sum((psi_cand * psi_cand) * tau_sq[None, :], axis=1)
        mu_z = k_star @ self.alpha
        if psi_cand is not None and self.prior_deltas:
            mu_z = mu_z + psi_cand @ np.asarray(self.prior_deltas, dtype=float)
        v_mat = np.linalg.solve(self.chol_l, k_star.T)
        return mu_z, np.sqrt(np.maximum(1e-9, k_diag - np.sum(v_mat * v_mat, axis=0)))


def _score_gp_candidate(k_base: Any, resid: Any, lengthscale: float, noise_var: float) -> tuple[float, float, float, float, Any, Any] | None:
    np = import_numpy()
    n = int(k_base.shape[0])
    try:
        chol = np.linalg.cholesky(k_base + (noise_var + 1e-6) * np.eye(n))
    except np.linalg.LinAlgError:
        return None
    w = np.linalg.solve(chol, resid)
    alpha = np.linalg.solve(chol.T, w)
    raw_mll = -0.5 * float(np.dot(w, w)) - float(np.sum(np.log(np.diag(chol)))) - 0.5 * n * math.log(2.0 * math.pi)
    prior = -0.5 * ((math.log(lengthscale) - math.log(0.55)) / 0.75) ** 2 - 0.5 * ((math.log(noise_var) - math.log(0.02)) / 2.0) ** 2
    return raw_mll, raw_mll + prior, lengthscale, noise_var, chol, alpha


def _fit_gp_from_z(u_uniq: Any, c_uniq: Any, z_uniq: Any, meta: Mapping[str, Any], card_prior: CardPriorMatrix | None = None) -> FittedMaternGP:
    np = import_numpy()
    n, dim = int(u_uniq.shape[0]), int(meta["dim"])
    dist_mat = np.sqrt(np.maximum(0.0, pairwise_sq_dist(u_uniq, c_uniq, u_uniq, c_uniq, dim)))
    extra, resid = np.full((n, n), INTERCEPT_VAR, dtype=float), z_uniq.copy()
    psi_tr = card_prior.psi_train if (card_prior is not None and len(card_prior.card_ids) > 0) else None
    deltas, taus = (card_prior.prior_deltas, card_prior.prior_taus) if (psi_tr is not None and card_prior is not None) else ((), ())
    if psi_tr is not None:
        tau_sq = np.asarray(taus, dtype=float) ** 2
        extra, resid = extra + (psi_tr * tau_sq[None, :]) @ psi_tr.T, resid - psi_tr @ np.asarray(deltas, dtype=float)
    floor = max(0.0, min(0.5, float(meta.get("noise_var_floor", 0.0))))
    noise_grid = NOISE_VAR_GRID if floor <= 0.0 else tuple(sorted({max(sn, floor) for sn in NOISE_VAR_GRID} | {floor}))
    best: tuple[float, float, float, float, Any, Any] | None = None
    for ls in LENGTHSCALE_GRID:
        k_base = _matern52(dist_mat, ls) + extra
        for sn in noise_grid:
            cand = _score_gp_candidate(k_base, resid, ls, sn)
            if cand is not None and (best is None or cand[1] > best[1]):
                best = cand
    if best is None:
        best = (-1e6, -1e6, 0.55, max(0.05, noise_grid[0]), np.eye(n, dtype=float), resid)
    return FittedMaternGP(u_uniq, c_uniq, float(meta["y_mu"]), float(meta["y_std"]), float(meta["y_best_z"]), best[2], best[3], best[0], best[1], best[4], best[5], dim, psi_tr, deltas, taus)


def fit_matern52_gp(u_train: Any, c_train: Any, y_raw: Sequence[float], dim: int, *, noise_var_floor: float = 0.0) -> FittedMaternGP:
    """Fit cardless intercept Matern-5/2 GP via MAP-MLL over a 2D log grid."""
    np = import_numpy()
    z_all, y_mu, y_std, _ = iqr_linear_standardize(y_raw)
    u_uniq, c_uniq, z_uniq, _ = aggregate_duplicates(u_train, c_train, z_all)
    return _fit_gp_from_z(u_uniq, c_uniq, z_uniq, {"dim": dim, "y_mu": y_mu, "y_std": y_std, "y_best_z": float(np.max(z_uniq)) if len(z_uniq) else 0.0, "noise_var_floor": noise_var_floor})


@dataclass(frozen=True)
class FittedModelACal:
    """Two-model Soft BMA posterior combining belief-card GP M1 with cardless baseline GP M0."""

    u_orig: Any
    c_orig: Any
    psi_orig: Any | None
    y_mu: float
    y_std: float
    y_best_z: float
    dim: int
    gp0: FittedMaternGP
    gp1: FittedMaternGP | None
    gate_weight: float
    card_ids: tuple[str, ...] = ()
    prior_deltas: tuple[float, ...] = ()
    prior_taus: tuple[float, ...] = ()
    beta_post_mean: tuple[float, ...] = ()
    beta_post_std: tuple[float, ...] = ()

    def predict(self, u_cand: Any, c_cand: Any, psi_cand: Any | None = None) -> tuple[Any, Any]:
        """Return exact Soft BMA two-component Gaussian mixture (mu_z, sigma_z)."""
        np = import_numpy()
        mu0, sig0 = self.gp0.predict(u_cand, c_cand)
        if self.gp1 is None or psi_cand is None or self.gate_weight <= 0.0:
            return mu0, sig0
        mu1, sig1 = self.gp1.predict(u_cand, c_cand, psi_cand)
        w1 = self.gate_weight
        mu = w1 * mu1 + (1.0 - w1) * mu0
        var = w1 * (sig1 * sig1 + (mu1 - mu) ** 2) + (1.0 - w1) * (sig0 * sig0 + (mu0 - mu) ** 2)
        return mu, np.sqrt(np.maximum(1e-9, var))

    def predict_train(self) -> tuple[Any, Any]:
        """Return Soft BMA posterior (mu_z, sigma_z) evaluated at every original training point."""
        return self.predict(self.u_orig, self.c_orig, self.psi_orig)


def _compute_beta_posterior(gp1: FittedMaternGP) -> tuple[tuple[float, ...], tuple[float, ...]]:
    np = import_numpy()
    if gp1.psi_train is None or not gp1.prior_taus:
        return (), ()
    deltas, tau_sq = np.asarray(gp1.prior_deltas, dtype=float), np.asarray(gp1.prior_taus, dtype=float) ** 2
    mean_arr = deltas + tau_sq * (gp1.psi_train.T @ gp1.alpha)
    v_psi = np.linalg.solve(gp1.chol_l, gp1.psi_train)
    var_arr = np.maximum(1e-9, tau_sq - (tau_sq * tau_sq) * np.sum(v_psi * v_psi, axis=0))
    return tuple(round(float(x), 6) for x in mean_arr), tuple(round(math.sqrt(float(v)), 6) for v in var_arr)


def fit_model_a_cal(data: GPTrainData, card_prior: CardPriorMatrix | None = None) -> FittedModelACal:
    """Fit M0 and optional belief-card M1 with exact Soft BMA gating w1 = sigmoid(MLL1 - MLL0)."""
    np = import_numpy()
    n_obs = len(data.y_raw)
    z_all, y_mu, y_std, _ = iqr_linear_standardize(data.y_raw, data.valid_mask)
    valid_zs = [float(z_all[i]) for i in range(n_obs) if (data.valid_mask[i] if data.valid_mask is not None else True) and _is_finite_num(data.y_raw[i])]
    y_best_z = max(valid_zs) if valid_zs else (float(np.max(z_all)) if n_obs else 0.0)
    has_cards = card_prior is not None and len(card_prior.card_ids) > 0
    psi_orig = card_prior.psi_train if has_cards else None
    u_uniq, c_uniq, z_uniq, psi_uniq = aggregate_duplicates(data.u_train, data.c_train, z_all, psi_orig)
    meta = {"dim": data.dim, "y_mu": y_mu, "y_std": y_std, "y_best_z": y_best_z, "noise_var_floor": data.noise_var_floor}
    gp0 = _fit_gp_from_z(u_uniq, c_uniq, z_uniq, meta)
    if not has_cards or card_prior is None:
        return FittedModelACal(data.u_train, data.c_train, None, y_mu, y_std, y_best_z, data.dim, gp0, None, 0.0)
    gp1 = _fit_gp_from_z(u_uniq, c_uniq, z_uniq, meta, CardPriorMatrix(card_prior.card_ids, psi_uniq, card_prior.prior_deltas, card_prior.prior_taus))
    w1 = 1.0 if n_obs < 2 else 1.0 / (1.0 + math.exp(-float(np.clip(gp1.raw_mll - gp0.raw_mll, -20.0, 20.0))))
    b_mean, b_std = _compute_beta_posterior(gp1)
    return FittedModelACal(data.u_train, data.c_train, psi_orig, y_mu, y_std, y_best_z, data.dim, gp0, gp1, round(float(w1), 6), card_prior.card_ids, card_prior.prior_deltas, card_prior.prior_taus, b_mean, b_std)


def log_expected_improvement_scalar(mu: float, sigma: float, y_best: float) -> float:
    """Compute numerically stable LogEI (Ament et al., NeurIPS 2023) without underflow for extreme negative z."""
    s = max(float(sigma), 1e-12)
    z = (float(mu) - float(y_best)) / s
    if z < -10.0:
        inv_z2 = 1.0 / (z * z)
        poly = max(1e-12, 1.0 - 3.0 * inv_z2 + 15.0 * inv_z2 * inv_z2)
        return math.log(s) - 0.5 * z * z - 0.5 * math.log(2.0 * math.pi) - 2.0 * math.log(-z) + math.log(poly)
    phi = math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
    h = max(1e-300, z * 0.5 * math.erfc(-z / math.sqrt(2.0)) + phi)
    return math.log(s) + math.log(h)


def log_expected_improvement(mu_arr: Any, sigma_arr: Any, y_best: float) -> Any:
    """Vectorized wrapper computing numerically stable LogEI over candidate arrays."""
    np = import_numpy()
    return np.asarray([log_expected_improvement_scalar(float(m), float(s), y_best) for m, s in zip(mu_arr, sigma_arr, strict=True)], dtype=float)
