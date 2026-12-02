"""Public operations for the same-kiln trial order workflow.

The service turns a commission request plus the currently published glaze
archive into a signed issuance receipt.  Planning is pure (see
:mod:`glazebench.kiln_order.planning`); :class:`KilnOrderBook` owns the
transactional batch stock so concurrent commissions cannot oversell a batch.
"""
from ..domain import (InputError, fingerprint, is_visible, live, read_records)
from .contracts import Commission, TileCandidate, parse_commission
from .inventory import InventoryShortage, KilnOrderBook
from .planning import (READY, REJECTED, REASON_INVENTORY_EXHAUSTED, plan_commission)

# Same implicit batch stock default used by the firing-match inventory gate
# (``firing_match.restrictions.extra_gate``).  Explicit commission stock and
# archive ``trial_stock`` take precedence.
DEFAULT_BATCH_STOCK = 100


def catalog_from_frame(frame, actor, at):
    """Build the glaze catalogue from the visible, currently live archive."""
    records, _rejected = read_records(frame.data.get('records', ()))
    catalog = {}
    unavailable = {}
    for record in records:
        if not live(record, at) or not is_visible(record, actor):
            continue
        meta = record.recipe_data
        if meta.get('range') is None:
            unavailable[record.key] = 'range-uncertified'
            continue
        try:
            candidate = TileCandidate.from_dict({
                'id': record.key,
                'label': record.label,
                'range': meta.get('range'),
                'lot': meta.get('lot', ''),
                'tile_ref': meta.get('tile_ref', ''),
                'trial_stock': meta.get('trial_stock'),
            })
        except InputError:
            unavailable[record.key] = 'invalid-measured-range'
            continue
        catalog[record.key] = candidate
    return catalog, unavailable


def normalize_temperature(value):
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return int(value) if abs(value - round(value)) < 1e-9 else round(float(value), 3)


def audit_order(receipt):
    """Re-check every hard rule against the serialized receipt."""
    lines = receipt.get('lines', ())
    if receipt.get('status') == READY:
        temperature = receipt['temperature']
        range_covered = all(
            line['measured_range'][0] <= temperature <= line['measured_range'][1] for line in lines)
        zone_covered = any(zone[0] <= temperature <= zone[1] for zone in receipt.get('zones', ()))
        piece_count = sum(line['pieces'] for line in lines)
        capacity_respected = (receipt['slots_used'] <= receipt['capacity']
                              and piece_count == receipt['slots_used']
                              and receipt['slots_used'] <= receipt['capacity'])
        batch_totals = {}
        for line in lines:
            if line.get('batch'):
                batch_totals[line['batch']] = batch_totals.get(line['batch'], 0) + line['pieces']
        return {
            'temperature_within_every_measured_range': bool(range_covered),
            'temperature_in_reported_zone': bool(zone_covered),
            'capacity_respected': bool(capacity_respected),
            'line_count': len(lines),
            'piece_count': piece_count,
            'batch_piece_totals': batch_totals,
        }
    return {
        'temperature_within_every_measured_range': False,
        'temperature_in_reported_zone': False,
        'capacity_respected': receipt.get('slots_used', 0) <= receipt.get('capacity', 0),
        'line_count': 0,
        'piece_count': 0,
        'batch_piece_totals': {},
    }


def _base_receipt(commission, plan, revision, token):
    return {
        'status': plan.status,
        'issued': plan.status == READY,
        'commission': commission.commission_id,
        'policy': commission.policy,
        'at': commission.at,
        'temperature': normalize_temperature(plan.temperature),
        'temperature_basis': plan.basis,
        'adjustment': normalize_temperature(plan.deviation) if plan.deviation is not None else None,
        'usual_temperature': normalize_temperature(commission.report.usual)
        if commission.report.usual is not None else None,
        'zones': [[normalize_temperature(low), normalize_temperature(high)]
                  for low, high in commission.report.zones],
        'zone': [normalize_temperature(plan.zone[0]), normalize_temperature(plan.zone[1])]
        if plan.zone is not None else None,
        'capacity': commission.report.capacity,
        'slots_used': plan.slots_used,
        'slots_free': commission.report.capacity - plan.slots_used,
        'requested_pieces': plan.requested_pieces,
        'lines': [line.as_dict() for line in plan.lines],
        'omitted': list(plan.omitted),
        'tradeoff': plan.tradeoff,
        'candidate_evidence': list(plan.evaluations),
        'usual_load': plan.usual_baseline,
        'reasons': list(plan.reasons),
        'cursor': revision.cursor,
        'generation': revision.generation,
        'edition_digest': revision.digest,
        'receipt': token,
    }


def _seal(receipt):
    audit = audit_order(receipt)
    receipt['audit'] = audit
    receipt['audit_state'] = {
        'issuable': receipt['status'] == READY
        and audit['temperature_within_every_measured_range']
        and audit['temperature_in_reported_zone']
        and audit['capacity_respected'],
        'checked_rules': 3,
    }
    return receipt


def _stock_shortage_receipt(commission, plan, revision, token, shortage):
    attempted = [line.as_dict() for line in plan.lines]
    receipt = _base_receipt(commission, plan, revision, token)
    receipt['status'] = REJECTED
    receipt['issued'] = False
    receipt['temperature'] = None
    receipt['temperature_basis'] = ''
    receipt['zone'] = None
    receipt['adjustment'] = None
    receipt['slots_used'] = 0
    receipt['slots_free'] = commission.report.capacity
    receipt['lines'] = []
    receipt['reasons'] = [REASON_INVENTORY_EXHAUSTED]
    receipt['shortage'] = {
        'batch': shortage.batch,
        'requested': shortage.requested,
        'stock': shortage.stock,
        'already_issued': shortage.issued,
        'available': shortage.available,
    }
    receipt['attempted_lines'] = attempted
    return _seal(receipt)


def receipt_token(raw, actor, revision, commission):
    audience = (actor.key, tuple(sorted(actor.roles)), actor.operator)
    return fingerprint([audience, revision.cursor, commission.at, raw])


def decide(raw, book, catalog, *, actor, revision, now=None, unavailable=None):
    """Plan and issue one commission against a :class:`KilnOrderBook`.

    Returns the signed receipt dict.  Business refusals (infeasible load or
    batch stock exhausted by a concurrent commission) are returned as
    ``status == 'rejected'`` receipts rather than raised; malformed requests
    raise :class:`~glazebench.domain.InputError`.
    """
    commission = Commission.parse(raw, now if now is not None else 0)
    seeds = {batch: amount for batch, amount in commission.stock.items()}
    referenced = {line.glaze for line in commission.lines}
    for key, candidate in catalog.items():
        if key not in referenced or not candidate.batch or candidate.batch in seeds:
            continue
        seeds[candidate.batch] = candidate.stock if candidate.stock is not None else DEFAULT_BATCH_STOCK
    book.seed_stock(seeds)

    token = receipt_token(raw, actor, revision, commission)
    cached = book.get_receipt(token)
    if cached is not None:
        return cached

    plan = plan_commission(commission, catalog, unavailable)
    receipt = _seal(_base_receipt(commission, plan, revision, token))

    if plan.status != READY:
        book.save_rejection(token, receipt, commission.at)
        return receipt

    lines = [(line.glaze, line.batch, line.pieces) for line in plan.lines]
    try:
        stored = book.commit_receipt(token, receipt, lines, commission.at)
    except InventoryShortage as shortage:
        denied = _seal(_stock_shortage_receipt(commission, plan, revision, token, shortage))
        book.save_rejection(token, denied, commission.at)
        return denied
    return stored


def stock_summary(book):
    return book.stock_view()


def plan_request(raw, catalog, unavailable=None, now=0):
    """Parse a raw commission object and return its :class:`FiringPlan`."""
    return plan_commission(Commission.parse(raw, now), catalog, unavailable)
