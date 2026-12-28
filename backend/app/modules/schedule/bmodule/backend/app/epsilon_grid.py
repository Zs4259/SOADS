"""Sampling rules for the conditional ε front. Thresholds are CP-SAT integers."""

DEFAULT_STEPS = 5
LOSS_BPS = (0, 50, 100, 200, 500)  # 0%, 0.5%, 1%, 2%, 5%


def duration_layers(seconds, losses=LOSS_BPS):
    """Round the allowed loss down to whole minutes and skip duplicate floors."""
    result = {}
    for bps in losses:
        result.setdefault(seconds - (seconds // 60 * bps // 10000) * 60, bps)
    return list(result.items())


def axis(values, steps):
    """Keep an open edge, then sample the observed trade-off up to the best anchor."""
    if not values or max(values) <= 0:
        return [0]
    low, high = min(values), max(values)
    # Ties on one axis need not imply a constant across all feasible schedules.
    return sorted({0, *(low + round((high - low) * i / (steps - 1)) for i in range(1, steps))})


def grid(anchors, steps, certified):
    """The first (unrestricted data) cell is already evaluated by the caller."""
    if certified and anchors and tuple(map(max, zip(*anchors))) in anchors:
        # A single witness attains all certified optima in this model.
        return [0], [0]
    return (axis([q for q, _, _ in anchors], steps),
            axis([f for _, f, _ in anchors], steps))


def scan_order(quality, fairness):
    """Sample the two free edges first, alternating axes to protect small budgets."""
    cells = [(i, j) for i in range(len(quality)) for j in range(len(fairness)) if i or j]
    cells.sort(key=lambda ij: (min(ij) > 0, sum(ij), ij[0]))
    return [(quality[i], fairness[j]) for i, j in cells]
