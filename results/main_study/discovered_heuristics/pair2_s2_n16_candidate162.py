"""Winning online bin-packing heuristic discovered by S2-N16 in Pair 2 (wave 42).

Provenance:
    candidate_id: 162
    pair: 2
    ordinal: 42
    source_sha256: 6894842e032b777d9d79c271a056b0df9fde99fa41f6ab23e2f0580bc9a9af56
    body_sha256: 94e6b0ae832fd63ad742b888ee8db871a109eb64a624972704f87d8e552b7717
    development_fitness: -1119.625 (OR3 mean 225.583, Weibull mean 2013.667)
    heldout_fitness: -1112.000 (OR3 mean 224.000, Weibull mean 2000.000)
"""

import numpy as np


def priority_v2(item: float, bins: np.ndarray) -> np.ndarray:
    """Score feasible residual bin capacities for online bin packing.

    Prioritizes exact fits (score 1e6) and otherwise balances normalized residual
    fraction, absolute waste penalty, and bin compactness (1 / capacity).

    Args:
        item: Size of the incoming item to place.
        bins: 1-D array of feasible residual bin capacities (>= item).

    Returns:
        1-D float array of priority scores; evaluator picks the first argmax.
    """
    bins = np.asarray(bins, dtype=float)
    residual = bins - item
    safe = np.where(bins > 0, bins, 1.0)
    ratio = residual / safe
    waste = residual
    compact = np.where(bins > 0, 1.0 / safe, 0.0)
    exact = residual == 0
    score = ratio * 300.0 - waste * 1.5 + compact * 80.0
    score = np.where(exact, 1000000.0, score)
    return score
