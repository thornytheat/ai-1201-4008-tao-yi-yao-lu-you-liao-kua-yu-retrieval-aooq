"""Pure kiln-load planning for a same-kiln trial order.

The planner answers the workshop's central trade-off:

* keeping the customary kiln temperature saves kiln adjustment time;
* shifting the temperature a little can make more glaze types share one load.

Hard invariants enforced here (and re-checked by the issuance audit)::

    T in at least one reported kiln zone (closed intervals);
    T lies inside the measured domain of every selected piece (closed);
    sum of prepared pieces <= kiln empty slots (capacity).

Two policies are supported:

``max-load`` (default)
    Enumerate the temperatures where the eligible set changes (zone and range
    endpoints plus the customary temperature).  At each candidate, pack the
    maximum number of glaze *types* whose fixed piece counts fit the slots
    (smallest counts first is optimal for maximum cardinality).  The global
    winner maximises the number of types, then minimises the adjustment from
    the customary temperature, then prefers the lower temperature.

``exact``
    The incoming combination is honoured as a whole: every requested line must
    share one feasible temperature.  Over-capacity or disjoint domains reject
    the commission instead of silently dropping lines.
"""
from dataclasses import dataclass, field

from .contracts import Commission, CommissionLine, KilnReport, TileCandidate

READY = 'issued'
REJECTED = 'rejected'

# Reason codes shared with the receipt and the HTTP/CLI surface.
REASON_UNKNOWN_GLAZE = 'unknown-glaze'
REASON_RANGE_UNCERTIFIED = 'range-uncertified'
REASON_INVALID_RANGE = 'invalid-measured-range'
REASON_LINE_EXCEEDS_CAPACITY = 'line-exceeds-capacity'
REASON_CAPACITY_EXCEEDED = 'kiln-capacity-exceeded'
REASON_NO_COMMON_TEMPERATURE = 'no-common-temperature'
REASON_NO_FEASIBLE_TEMPERATURE = 'no-feasible-temperature'
REASON_NO_ELIGIBLE_GLAZE = 'no-eligible-glaze'
REASON_CAPACITY_PACKED_OUT = 'capacity-packed-out'
REASON_TEMPERATURE_NOT_COVERED = 'temperature-not-covered'
REASON_INVENTORY_EXHAUSTED = 'batch-inventory-exhausted'


def covers(interval, temperature):
    return interval[0] <= temperature <= interval[1]


def in_zones(report, temperature):
    return any(covers(zone, temperature) for zone in report.zones)


def range_intersection(candidates):
    """Intersection of measured domains; ``None`` when disjoint."""
    if not candidates:
        return None
    low = max(candidate.low for candidate in candidates)
    high = min(candidate.high for candidate in candidates)
    return (low, high) if low <= high else None


def feasible_intervals(zones, common):
    """Clip every kiln zone to the common measured-domain intersection."""
    if common is None:
        return ()
    range_low, range_high = common
    intervals = []
    for zone_low, zone_high in zones:
        low = max(zone_low, range_low)
        high = min(zone_high, range_high)
        if low <= high:
            intervals.append((low, high))
    return tuple(intervals)


def nearest_point(temperature, intervals):
    """Nearest point of a union of closed intervals to ``temperature``.

    Ties (symmetric points) prefer the lower temperature.
    """
    best_temperature = None
    best_distance = None
    best_interval = None
    for low, high in intervals:
        if temperature < low:
            point = low
        elif temperature > high:
            point = high
        else:
            point = temperature
        distance = abs(point - temperature)
        if (best_distance is None or distance < best_distance
                or (distance == best_distance and point < best_temperature)):
            best_temperature = point
            best_distance = distance
            best_interval = (low, high)
    return best_temperature, best_distance, best_interval


def midpoint(interval):
    low, high = interval
    return (low + high) / 2


def candidate_temperatures(report, candidates):
    """Critical temperatures: every boundary and the customary temperature."""
    points = set()
    for low, high in report.zones:
        points.add(low)
        points.add(high)
    for candidate in candidates:
        points.add(candidate.low)
        points.add(candidate.high)
    if report.usual is not None:
        points.add(report.usual)
    return tuple(sorted(points))


def pack_max_types(entries, capacity):
    """Maximum-cardinality subset under ``capacity`` pieces.

    ``entries`` is a sequence of ``(line, candidate)``.  With each line having
    a fixed weight (its piece count) and value one (one glaze type), taking the
    smallest weights first yields the largest feasible number of types.  Equal
    weights keep the incoming order stable.
    """
    ordered = sorted(entries, key=lambda entry: (entry[0].pieces, entry[0].order, entry[0].glaze))
    chosen = []
    used = 0
    for line, candidate in ordered:
        if used + line.pieces <= capacity:
            chosen.append((line, candidate))
            used += line.pieces
    return tuple(chosen), used


@dataclass(frozen=True)
class PlannedLine:
    glaze: str
    label: str
    pieces: int
    batch: str
    tile: str
    range: tuple[float, float]
    margin_low: float
    margin_high: float
    order: int

    def as_dict(self):
        return {
            'glaze': self.glaze,
            'label': self.label,
            'pieces': self.pieces,
            'batch': self.batch,
            'tile_ref': self.tile,
            'measured_range': [self.range[0], self.range[1]],
            'thermal_headroom_low': round(self.margin_low, 6),
            'thermal_headroom_high': round(self.margin_high, 6),
        }


@dataclass(frozen=True)
class Evaluation:
    temperature: float
    chosen_temperature: float | None
    coverage: int
    packed: int
    slots_used: int
    deviation: float | None
    keys: tuple[str, ...]

    def as_dict(self):
        return {
            'temperature': _number(self.temperature),
            'chosen_temperature': _number(self.chosen_temperature) if self.chosen_temperature is not None else None,
            'coverage_count': self.coverage,
            'packed_types': self.packed,
            'slots_used': self.slots_used,
            'adjustment': round(self.deviation, 6) if self.deviation is not None else None,
            'selected': list(self.keys),
        }


@dataclass(frozen=True)
class FiringPlan:
    status: str
    policy: str
    temperature: float | None
    zone: tuple[float, float] | None
    basis: str
    deviation: float | None
    lines: tuple[PlannedLine, ...]
    slots_used: int
    capacity: int
    requested_pieces: int
    reasons: tuple[str, ...] = ()
    omitted: tuple[dict, ...] = field(default_factory=tuple)
    evaluations: tuple[dict, ...] = field(default_factory=tuple)
    usual_baseline: dict = field(default_factory=dict)
    tradeoff: dict = field(default_factory=dict)

    @property
    def ready(self):
        return self.status == READY and bool(self.lines)

    def line_by_glaze(self):
        return {line.glaze: line for line in self.lines}


def _number(value):
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return int(value) if abs(value - round(value)) < 1e-9 else round(float(value), 3)


def _planned_line(line, candidate, temperature):
    return PlannedLine(
        glaze=line.glaze, label=candidate.label, pieces=line.pieces,
        batch=candidate.batch, tile=candidate.tile, range=(candidate.low, candidate.high),
        margin_low=temperature - candidate.low, margin_high=candidate.high - temperature,
        order=line.order)


def _resolve(commission, catalog, unavailable):
    """Return ``(resolved, problems)`` preserving the incoming line order."""
    resolved = []
    problems = {}
    for line in commission.lines:
        reason = unavailable.get(line.glaze)
        candidate = catalog.get(line.glaze)
        if reason is None and candidate is None:
            reason = REASON_UNKNOWN_GLAZE
        if reason is not None or candidate is None:
            problems[line.glaze] = reason or REASON_UNKNOWN_GLAZE
            continue
        resolved.append((line, candidate))
    return tuple(resolved), problems


def _zone_containing(report, temperature):
    for zone in report.zones:
        if covers(zone, temperature):
            return zone
    return None


def _omission_entries(commission, resolved_keys, problems, temperature, catalog):
    """Classify every requested line not present in the issued load."""
    selected = set(resolved_keys)
    omitted = []
    for line in commission.lines:
        if line.glaze in selected:
            continue
        reason = problems.get(line.glaze)
        if reason is None:
            candidate = catalog.get(line.glaze)
            if candidate is None:
                reason = REASON_UNKNOWN_GLAZE
            elif line.pieces > commission.report.capacity:
                reason = REASON_LINE_EXCEEDS_CAPACITY
            elif temperature is None or not covers((candidate.low, candidate.high), temperature):
                reason = REASON_TEMPERATURE_NOT_COVERED
            else:
                reason = REASON_CAPACITY_PACKED_OUT
        omitted.append({'glaze': line.glaze, 'pieces': line.pieces, 'reason': reason})
    return tuple(omitted)


def _baseline_at_usual(commission, resolved):
    """Pack the eligible lines at the literal customary temperature."""
    usual = commission.report.usual
    if usual is None:
        return {'temperature': None, 'feasible': False, 'packed_types': 0, 'slots_used': 0,
                'selected': [], 'note': 'no customary temperature reported'}
    if not in_zones(commission.report, usual):
        return {'temperature': _number(usual), 'feasible': False, 'packed_types': 0,
                'slots_used': 0, 'selected': [], 'note': 'usual temperature is outside reported zones'}
    eligible = [(line, candidate) for line, candidate in resolved
                if covers((candidate.low, candidate.high), usual) and line.pieces <= commission.report.capacity]
    chosen, used = pack_max_types(eligible, commission.report.capacity)
    return {'temperature': _number(usual), 'feasible': True, 'packed_types': len(chosen),
            'slots_used': used, 'selected': [line.glaze for line, _ in chosen]}


def plan_exact(commission, catalog, unavailable):
    report = commission.report
    resolved, problems = _resolve(commission, catalog, unavailable)
    requested_pieces = sum(line.pieces for line in commission.lines)
    reasons = []
    if problems:
        reasons.extend(sorted(set(problems.values())))
    capacity_violation = requested_pieces > report.capacity or any(
        line.pieces > report.capacity for line in commission.lines)
    if capacity_violation:
        reasons.append(REASON_CAPACITY_EXCEEDED)

    common = range_intersection(tuple(candidate for _, candidate in resolved)) if resolved else None
    intervals = feasible_intervals(report.zones, common)
    if not intervals:
        reasons.append(REASON_NO_COMMON_TEMPERATURE)

    if reasons:
        if capacity_violation and not problems:
            omitted = tuple(
                {'glaze': line.glaze, 'pieces': line.pieces, 'reason': REASON_CAPACITY_EXCEEDED}
                for line in commission.lines)
        else:
            omitted = _omission_entries(commission, (), problems, None, catalog)
        baseline = _baseline_at_usual(commission, resolved)
        return FiringPlan(
            status=REJECTED, policy=commission.policy, temperature=None, zone=None, basis='',
            deviation=None, lines=(), slots_used=0, capacity=report.capacity,
            requested_pieces=requested_pieces, reasons=tuple(dict.fromkeys(reasons)),
            omitted=omitted, evaluations=(), usual_baseline=baseline,
            tradeoff={'usual_types': baseline['packed_types'], 'best_types': 0,
                      'extra_types': 0, 'adjustment': None})

    if report.usual is not None:
        temperature, deviation, _interval = nearest_point(report.usual, intervals)
        basis = 'usual' if deviation <= 1e-9 else 'nearest-usual'
    else:
        # No customary anchor: take the midpoint of the widest feasible
        # interval, preferring the lowest interval on ties.
        interval = sorted(intervals, key=lambda item: (-(item[1] - item[0]), item[0]))[0]
        temperature = midpoint(interval)
        deviation = None
        basis = 'intersection-midpoint'
    zone = _zone_containing(report, temperature)
    lines = tuple(_planned_line(line, candidate, temperature) for line, candidate in resolved)
    baseline = _baseline_at_usual(commission, resolved)
    return FiringPlan(
        status=READY, policy=commission.policy, temperature=temperature, zone=zone, basis=basis,
        deviation=deviation, lines=lines, slots_used=requested_pieces, capacity=report.capacity,
        requested_pieces=requested_pieces, reasons=(), omitted=(), evaluations=(),
        usual_baseline=baseline,
        tradeoff={'usual_types': baseline['packed_types'], 'best_types': len(lines),
                  'extra_types': len(lines) - baseline['packed_types'],
                  'adjustment': round(deviation, 6) if deviation is not None else None})


def plan_max_load(commission, catalog, unavailable):
    report = commission.report
    resolved, problems = _resolve(commission, catalog, unavailable)
    requested_pieces = sum(line.pieces for line in commission.lines)
    baseline = _baseline_at_usual(commission, resolved)

    evaluations = []
    for point in candidate_temperatures(report, tuple(candidate for _, candidate in resolved)):
        if not in_zones(report, point):
            continue
        eligible = []
        coverage = 0
        for line, candidate in resolved:
            if covers((candidate.low, candidate.high), point):
                coverage += 1
                if line.pieces <= report.capacity:
                    eligible.append((line, candidate))
        chosen, used = pack_max_types(eligible, report.capacity)
        if chosen:
            common = range_intersection(tuple(candidate for _, candidate in chosen))
            intervals = feasible_intervals(report.zones, common)
            if report.usual is not None and intervals:
                picked, deviation, _ = nearest_point(report.usual, intervals)
            else:
                picked, deviation = point, None
        else:
            picked, deviation = point, None
        evaluation = Evaluation(temperature=point, chosen_temperature=picked, coverage=coverage,
                                packed=len(chosen), slots_used=used, deviation=deviation,
                                keys=tuple(line.glaze for line, _ in chosen))
        evaluations.append(evaluation)

    non_empty = [evaluation for evaluation in evaluations if evaluation.packed > 0]
    if not non_empty:
        reasons = []
        if not resolved:
            reasons.append(REASON_NO_ELIGIBLE_GLAZE)
        elif all(line.pieces > report.capacity for line, _ in resolved):
            reasons.append(REASON_LINE_EXCEEDS_CAPACITY)
        else:
            reasons.append(REASON_NO_FEASIBLE_TEMPERATURE)
        reasons.extend(sorted(set(problems.values())))
        omitted = _omission_entries(commission, (), problems, None, catalog)
        return FiringPlan(
            status=REJECTED, policy=commission.policy, temperature=None, zone=None, basis='',
            deviation=None, lines=(), slots_used=0, capacity=report.capacity,
            requested_pieces=requested_pieces, reasons=tuple(dict.fromkeys(reasons)),
            omitted=omitted, evaluations=tuple(item.as_dict() for item in evaluations),
            usual_baseline=baseline,
            tradeoff={'usual_types': baseline['packed_types'], 'best_types': 0,
                      'extra_types': 0, 'adjustment': None})

    def rank_key(evaluation):
        deviation = evaluation.deviation if evaluation.deviation is not None else 0.0
        temperature = evaluation.chosen_temperature if evaluation.chosen_temperature is not None else evaluation.temperature
        return (-evaluation.packed, round(deviation, 9), temperature, evaluation.slots_used)

    best = min(non_empty, key=rank_key)
    temperature = best.chosen_temperature if best.chosen_temperature is not None else best.temperature
    chosen_map = {key for key in best.keys}
    chosen_entries = [(line, candidate) for line, candidate in resolved if line.glaze in chosen_map]
    # Preserve incoming order on the receipt while keeping the packed set exact.
    chosen_entries = sorted(chosen_entries, key=lambda entry: entry[0].order)
    zone = _zone_containing(report, temperature)
    lines = tuple(_planned_line(line, candidate, temperature) for line, candidate in chosen_entries)
    omitted = _omission_entries(commission, chosen_map, problems, temperature, catalog)
    adjustment = best.deviation
    basis = 'usual' if adjustment is not None and adjustment <= 1e-9 else (
        'nearest-usual' if report.usual is not None else 'boundary-optimum')
    tradeoff = {
        'usual_temperature': baseline.get('temperature'),
        'usual_types': baseline['packed_types'],
        'best_temperature': _number(temperature),
        'best_types': best.packed,
        'extra_types': best.packed - baseline['packed_types'],
        'adjustment': round(adjustment, 6) if adjustment is not None else None,
    }
    return FiringPlan(
        status=READY, policy=commission.policy, temperature=temperature, zone=zone, basis=basis,
        deviation=adjustment, lines=lines, slots_used=best.slots_used, capacity=report.capacity,
        requested_pieces=requested_pieces, reasons=(), omitted=omitted,
        evaluations=tuple(item.as_dict() for item in sorted(
            evaluations, key=lambda item: (item.temperature, item.chosen_temperature or item.temperature))),
        usual_baseline=baseline, tradeoff=tradeoff)


def plan_commission(commission, catalog, unavailable=None):
    """Plan the load for a parsed commission against a glaze catalogue."""
    unavailable = dict(unavailable or {})
    catalog = dict(catalog or {})
    if commission.policy == 'exact':
        return plan_exact(commission, catalog, unavailable)
    return plan_max_load(commission, catalog, unavailable)
