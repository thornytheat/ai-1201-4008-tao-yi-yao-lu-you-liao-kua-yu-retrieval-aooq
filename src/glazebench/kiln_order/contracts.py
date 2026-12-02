"""Contracts for the same-kiln trial order (同炉试烧单) workflow.

A commission reports the kiln's usable temperature zones and vacant slots and
lists glaze lines with the piece counts requested from the incoming order.
Every issued temperature has to lie inside the measured firing domain of every
selected trial piece.  Parsing is strict about types but accepts the bilingual
field names used by the workshop narrative.
"""
from dataclasses import dataclass

from ..domain import InputError, bounded_range, integer, number, object_value, rows, wording

TEMPERATURE_MIN = 0
TEMPERATURE_MAX = 5000
POLICIES = ('max-load', 'exact')

_POLICY_ALIASES = {
    'maximize': 'max-load', 'best': 'max-load', 'best-load': 'max-load',
    'optimize': 'max-load', 'max': 'max-load', '多试几款': 'max-load',
    'all': 'exact', 'full': 'exact', 'whole': 'exact', 'strict': 'exact',
    'exact-combo': 'exact', '整单': 'exact',
}

_KILN_KEYS = ('kiln', 'kiln_report', 'kilnReport', 'kiln_report', '窑炉', '窑况')
_ZONE_KEYS = ('zones', 'temperature_zones', 'temperatureZones', 'temperature_windows',
              'kiln_zones', 'range', 'temperature_range', 'kiln_range', '温区', '可用温区')
_CAPACITY_KEYS = ('capacity', 'slots', 'empty_slots', 'vacant_slots', 'free_slots',
                  'available_slots', 'slot_count', '空位', '空位数', '容量')
_USUAL_KEYS = ('usual', 'usual_temperature', 'usual_temp', 'customary_temperature',
               'preferred_temperature', 'customary', 'temperature', 'kiln_temperature',
               'target_temperature', 'set_temperature', '惯用窑温', '常用窑温', '惯用温度', '窑温', '设定温度')
_ITEM_KEYS = ('items', 'lines', 'glazes', 'requests', 'details', '委托明细', '试片明细', '釉料明细')
_GLAZE_KEYS = ('glaze', 'glaze_id', 'glazeId', 'id', 'key', 'code', 'ref', 'glaze_ref', '釉料', '釉号', '代号')
_PIECES_KEYS = ('pieces', 'piece_count', 'count', 'quantity', 'qty', 'samples', 'chips', '片数', '数量', '件数')
_STOCK_KEYS = ('stock', 'inventory', 'batches', 'batch_stock', 'lot_stock', '库存', '批库存', '批次库存')
_BATCH_KEYS = ('batch', 'lot', 'batch_id', 'lot_id', 'batch_ref', '批次', '批号')
_TILE_KEYS = ('tile', 'tile_ref', 'tileRef', 'chip', 'sample_chip', '试片', '样片')
_RANGE_KEYS = ('range', 'measured_range', 'measured_ranges', 'firing_range', 'firing_domain', 'temperature_range',
               '温域', '实测温域', '可烧温域')
_LABEL_KEYS = ('label', 'name', '名称', '标签')
_CID_KEYS = ('commission', 'commission_id', 'commissionId', 'order_id', 'orderId', 'id', '委托号', '单号', '委托编号')
_POLICY_KEYS = ('policy', 'mode', 'selection', '策略', '选择方式')
_REQUEST_ID_KEYS = ('request_id', 'requestId', 'idempotency_key', 'idempotencyKey', 'token', '幂等键')


def pick(raw, names, default=None):
    """Return the first present, non-None field among ``names``."""
    for name in names:
        if isinstance(raw, dict) and name in raw and raw[name] is not None:
            return raw[name]
    return default


def temperature(value, label):
    return number(value, label, TEMPERATURE_MIN, TEMPERATURE_MAX)


def normalize_zones(value, label):
    """Accept either a list of zones or a single ``[low, high]`` interval."""
    zone_list = rows(value, label, 32)
    if len(zone_list) == 2 and all(type(edge) in (int, float) for edge in zone_list):
        return [zone_list]
    return zone_list


@dataclass(frozen=True)
class KilnReport:
    """The kiln report attached to a commission: usable zones and empty slots."""

    zones: tuple[tuple[float, float], ...]
    capacity: int
    usual: float | None = None

    @classmethod
    def parse(cls, raw):
        source = object_value(raw, 'kiln order request')
        report_raw = pick(source, _KILN_KEYS)
        if report_raw is None:
            # Allow a flat kiln report (zones/capacity at the top level).
            report_raw = source if pick(source, _ZONE_KEYS) is not None else {}
        report = object_value(report_raw, 'kiln report')
        zone_raw = pick(report, _ZONE_KEYS)
        if zone_raw is None:
            raise InputError('kiln.zones: at least one usable temperature zone is required')
        zones = tuple(tuple(bounded_range(zone, 'kiln temperature zone', TEMPERATURE_MIN, TEMPERATURE_MAX))
                      for zone in normalize_zones(zone_raw, 'kiln zones'))
        if not zones:
            raise InputError('kiln.zones: at least one usable temperature zone is required')
        capacity = integer(pick(report, _CAPACITY_KEYS), 'kiln capacity (empty slots)', 1, 100000)
        usual_raw = pick(report, _USUAL_KEYS)
        usual = None if usual_raw is None else temperature(usual_raw, 'usual kiln temperature')
        return cls(zones, capacity, usual)


@dataclass(frozen=True)
class CommissionLine:
    """One requested glaze line with the piece count from the incoming order."""

    glaze: str
    pieces: int
    order: int = 0

    @classmethod
    def parse(cls, raw, index):
        if isinstance(raw, str):
            key = wording(raw, f'items[{index}].glaze', 80)
            if not key:
                raise InputError(f'items[{index}]: glaze reference is required')
            return cls(key, 1, index)
        item = object_value(raw, f'items[{index}]')
        key = wording(pick(item, _GLAZE_KEYS), f'items[{index}].glaze', 80)
        if not key:
            raise InputError(f'items[{index}]: glaze reference is required')
        pieces = integer(pick(item, _PIECES_KEYS), f'items[{index}].pieces', 1, 100000)
        return cls(key, pieces, index)


@dataclass(frozen=True)
class TileCandidate:
    """A recommendation's measured firing domain and its test-piece batch."""

    glaze: str
    label: str
    low: float
    high: float
    batch: str = ''
    tile: str = ''
    stock: int | None = None

    @classmethod
    def from_dict(cls, raw):
        candidate = object_value(raw, 'tile candidate')
        key = wording(pick(candidate, _GLAZE_KEYS), 'tile candidate.glaze', 80)
        if not key:
            raise InputError('tile candidate requires a glaze id')
        bounds = bounded_range(pick(candidate, _RANGE_KEYS), f'measured range of {key}',
                               TEMPERATURE_MIN, TEMPERATURE_MAX)
        batch = wording(pick(candidate, _BATCH_KEYS) or '', f'batch of {key}', 120)
        tile = wording(pick(candidate, _TILE_KEYS) or '', f'tile ref of {key}', 120)
        stock_raw = pick(candidate, ('trial_stock', 'stock', 'inventory'))
        stock = None if stock_raw is None else integer(stock_raw, f'stock of {key}', 0, 10_000_000)
        label = wording(pick(candidate, _LABEL_KEYS) or key, f'label of {key}', 200)
        return cls(key, label, bounds[0], bounds[1], batch, tile, stock)


def parse_stock(raw):
    """Parse an explicit batch inventory map (``{batch: count}`` or rows)."""
    stock_raw = pick(raw, _STOCK_KEYS)
    if stock_raw is None:
        return {}
    result = {}
    if isinstance(stock_raw, dict):
        for batch, amount in stock_raw.items():
            name = wording(batch, 'stock batch', 120)
            if not name:
                raise InputError('stock batch name is required')
            result[name] = integer(amount, f'stock[{name}]', 0, 10_000_000)
        return result
    for index, entry in enumerate(rows(stock_raw, 'stock entries', 256)):
        row = object_value(entry, f'stock[{index}]')
        batch = wording(pick(row, _BATCH_KEYS), f'stock[{index}].batch', 120)
        if not batch:
            raise InputError(f'stock[{index}]: batch is required')
        amount = integer(pick(row, ('stock', 'quantity', 'inventory', 'available', '库存')),
                         f'stock[{batch}]', 0, 10_000_000)
        if batch in result:
            raise InputError(f'duplicate stock batch {batch}')
        result[batch] = amount
    return result


@dataclass(frozen=True)
class Commission:
    """A submitted same-kiln trial commission (委托)."""

    commission_id: str
    at: int
    report: KilnReport
    lines: tuple[CommissionLine, ...]
    stock: dict[str, int]
    policy: str = 'max-load'
    request_id: str = ''

    @classmethod
    def parse(cls, raw, now=0):
        source = object_value(raw, 'kiln order request')
        commission_id = wording(pick(source, _CID_KEYS) or '', 'commission id', 120)
        at = integer(source.get('at', now), 'as-of time', 0, 2**52)
        report = KilnReport.parse(source)
        items_raw = pick(source, _ITEM_KEYS)
        if items_raw is None:
            raise InputError('items: commission requires at least one glaze line')
        parsed = [CommissionLine.parse(row, index)
                 for index, row in enumerate(rows(items_raw, 'commission items', 200))]
        if not parsed:
            raise InputError('items: commission requires at least one glaze line')
        # Repeated references to the same glaze describe one preparation line;
        # their piece counts are prepared together.
        merged = {}
        order = []
        for line in parsed:
            if line.glaze in merged:
                previous = merged[line.glaze]
                merged[line.glaze] = CommissionLine(previous.glaze, previous.pieces + line.pieces,
                                                    previous.order)
            else:
                merged[line.glaze] = line
                order.append(line.glaze)
        lines = tuple(merged[key] for key in order)
        policy_raw = str(pick(source, _POLICY_KEYS, 'max-load')).strip().casefold()
        policy = _POLICY_ALIASES.get(policy_raw, policy_raw)
        if policy not in POLICIES:
            raise InputError(f'policy must be one of {", ".join(POLICIES)}')
        request_id = wording(pick(source, _REQUEST_ID_KEYS) or '', 'request id', 120)
        return cls(commission_id, at, report, lines, parse_stock(source), policy, request_id)


def parse_commission(raw, now=0):
    """Parse and validate a commission request object."""
    return Commission.parse(raw, now)
