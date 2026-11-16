"""Bounded, periodically refreshed SciPy Nelder-Mead for a measured objective.

No cached value is reused across blocks. Final selection uses three fresh
simplex measurements, never the historical minimum. Independent verification
belongs to the caller and is not used to select the winning candidate.
"""
from dataclasses import dataclass
import math
import numpy as np
from scipy import optimize
from awb_runtime import control_gains


@dataclass
class SearchResult:
    best_index: int
    historical_best_index: int
    success: bool
    status: str
    message: str
    iterations: int
    evaluations: int
    blocks: int
    gain_spread: float
    fresh_distance_spread: float
    max_recheck_change: float


def minimize_measured(measure, start, *, bounds, iterations=20,
                      max_evaluations=120, refresh_iterations=10,
                      gain_xtol=.001, distance_ftol=.001):
    """measure(x, phase) -> D; all calls count against max_evaluations.

    SciPy's final_simplex is carried between blocks, its scores are not.
    Three evaluations are reserved for the final recheck. A collapsed control
    simplex or noisy small simplex stops explicitly without false convergence.
    """
    start = np.asarray(start, dtype=float)
    bounds = np.asarray(bounds, dtype=float)
    if (start.shape != (2,) or bounds.shape != (2, 2) or
            not np.all(np.isfinite(start)) or not np.all(np.isfinite(bounds)) or
            np.any(bounds[:, 0] >= bounds[:, 1]) or iterations < 1 or
            max_evaluations < 6 or refresh_iterations < 1 or
            not all(math.isfinite(v) and v > 0 for v in (gain_xtol, distance_ftol))):
        raise ValueError('Invalid measured optimizer settings')
    history = []
    nit = blocks = 0
    simplex = None
    result = None

    def observed(x, phase):
        if len(history) >= max_evaluations:
            raise RuntimeError('Internal evaluation budget exceeded')
        value = float(measure(np.asarray(x, dtype=float).copy(), phase))
        if not math.isfinite(value):
            raise ValueError('Nonfinite measured objective')
        history.append((np.asarray(x).copy(), value))
        return value

    while nit < iterations and max_evaluations - 3 - len(history) >= 3:
        calls_in_block = 0
        def objective(x):
            nonlocal calls_in_block
            phase = 'refresh' if blocks > 0 and calls_in_block < 3 else 'search'
            calls_in_block += 1
            return observed(x, phase)
        options = dict(maxiter=min(refresh_iterations, iterations-nit),
                       maxfev=max_evaluations-3-len(history),
                       xatol=gain_xtol, fatol=distance_ftol)
        if simplex is not None:
            options['initial_simplex'] = simplex.copy()
        result = optimize.minimize(objective, start, method='Nelder-Mead',
                                   bounds=bounds, options=options)
        nit += max(1, int(result.nit))
        blocks += 1
        simplex = np.asarray(result.final_simplex[0], dtype=float)
        # Same coordinate criterion as SciPy: displacement from best vertex.
        gain_spread = float(np.max(np.abs(simplex[1:]-simplex[0])))
        collapsed = len({control_gains(x) for x in simplex}) < 3
        if result.success or gain_spread <= gain_xtol or collapsed:
            break

    # A minimum of six evaluations guarantees initialization + fresh recheck.
    if result is None:
        raise RuntimeError('No optimizer measurements')
    historical_best = min(range(len(history)), key=lambda i: history[i][1])
    fresh_start = len(history)
    fresh_values = [observed(x, 'final_recheck') for x in simplex]
    best_index = fresh_start + int(np.argmin(fresh_values))
    gain_spread = float(np.max(np.abs(simplex[1:]-simplex[0])))
    spread = float(np.ptp(fresh_values))
    change = float(np.max(np.abs(np.asarray(fresh_values)-result.final_simplex[1])))
    collapsed = len({control_gains(x) for x in simplex}) < 3
    if collapsed:
        status = 'control_resolution_limit'
        message = 'Simplex vertices share float32 control values; stopped without a convergence claim'
    elif gain_spread <= gain_xtol and spread <= distance_ftol:
        status = 'converged_rechecked'
        message = 'Gain and D spread tolerances met after fresh simplex measurements'
    elif gain_spread <= gain_xtol:
        status = 'noise_or_drift_limited'
        message = 'Small gain simplex, but fresh D spread exceeds tolerance; no further shrinking'
    elif len(history) >= max_evaluations-2:
        status = 'evaluation_limit'
        message = 'Measurement budget reached; selected from freshly rechecked final simplex'
    else:
        status = 'iteration_limit'
        message = 'Iteration budget reached; selected from freshly rechecked final simplex'
    return SearchResult(best_index, historical_best, status == 'converged_rechecked',
                        status, message, nit, len(history), blocks, gain_spread, spread, change)
