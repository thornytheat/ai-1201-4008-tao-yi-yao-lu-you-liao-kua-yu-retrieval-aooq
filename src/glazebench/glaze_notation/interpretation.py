from dataclasses import dataclass
from ..domain import InputError, integer, object_value, rows, terms, wording
from .contracts import Expansion, Window


@dataclass(frozen=True)
class Alias:
    source: tuple[str, ...]
    canonical: tuple[str, ...]
    region: str
    slot: Window
    priority: int

    @classmethod
    def from_row(cls, raw):
        row = object_value(raw, 'alias')
        original = terms(wording(row.get('from', ''), 'alias from', 120))
        replacement = terms(wording(row.get('to', ''), 'alias to', 120))
        if not original or not replacement:
            raise InputError('alias requires nonempty terms')
        return cls(original, replacement, wording(row.get('zone', ''), 'alias zone', 64),
                   Window.parse([row.get('begin', 0), row.get('until', 2**52)], 'alias effective'),
                   integer(row.get('priority', 0), 'priority', 0, 100))


def active_table(frame, at, region):
    live = []
    errors = []
    for raw in rows(frame.data.get('rules', []), 'dictionary rules', 300):
        try:
            alias = Alias.from_row(raw)
        except InputError:
            errors.append('alias-row-quarantined')
            continue
        if alias.slot.start <= at < alias.slot.stop and (not alias.region or alias.region == region):
            live.append(alias)
    live.sort(key=lambda rule: (-len(rule.source), -bool(rule.region), -rule.priority, rule.canonical))
    return live, errors


def interpret(query, frame, hint):
    region = wording(query.firing_brief.get('zone', ''), 'zone', 64)
    rules, diagnostics = active_table(frame, query.at, region)
    original = query.glaze_keywords
    rewritten = []
    location = 0
    while location < len(original):
        best = next((rule for rule in rules if original[location:location+len(rule.source)] == rule.source), None)
        if best is None:
            rewritten.append(original[location])
            location += 1
            continue
        rewritten.extend(best.canonical)
        location += len(best.source)
        if best.canonical != best.source:
            diagnostics.append('dictionary-rewrite')
    if not rewritten:
        diagnostics.append('empty-search')
    firing_brief = query.firing_brief | {'zone':region}
    return Expansion(tuple(rewritten), tuple(sorted(set(diagnostics)))), firing_brief


def dictionary_ledger(frame):
    accepted = []
    by_name = {}
    repeats = []
    invalid = []
    for index, row in enumerate(frame.data.get('rules', []), 1):
        try:
            alias = Alias.from_row(row)
        except InputError as error:
            invalid.append({'row':index,'reason':str(error)})
            continue
        key = (alias.source,alias.region,alias.priority)
        for previous, previous_row in by_name.get(key, []):
            if alias.slot.intersects(previous.slot) and alias.canonical != previous.canonical:
                repeats.append({'rows':[previous_row,index], 'source':alias.source,
                                'region':alias.region, 'overlap':alias.slot.overlap(previous.slot)})
        by_name.setdefault(key, []).append((alias,index))
        accepted.append(alias)
    return {'accepted':len(accepted),'conflicts':repeats,'invalid':invalid}


def reverse_lookup(frame, target, at, region):
    desired = terms(target)
    rules, _ = active_table(frame, at, region)
    return tuple(sorted({rule.source for rule in rules if rule.canonical == desired}))


def diagnostics(query, frame):
    info = dictionary_ledger(frame)
    return info | {'possible_inputs':reverse_lookup(frame, query.text, query.at, query.firing_brief.get('zone',''))}
