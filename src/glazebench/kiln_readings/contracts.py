from dataclasses import dataclass
from ..domain import InputError, GlazeSample, integer, object_value, rows, wording


@dataclass(frozen=True)
class Mutation:
    key: str
    action: str
    recorded: int
    raw: dict

    @classmethod
    def decode(cls, entry):
        item = object_value(entry, 'delta event')
        kind = wording(item.get('action', ''), 'action', 16)
        body = object_value(item.get('record', {}), 'delta record')
        key = wording(item.get('id', body.get('id', '')), 'id', 80)
        if kind not in ('upsert', 'withdraw') or not key:
            raise InputError('delta requires id and upsert or withdraw')
        when = integer(item.get('at', body.get('updated', 0)), 'event time')
        if kind == 'upsert':
            if body.get('id', key) != key:
                raise InputError('event id does not match record id')
            body = body | {'id':key,'updated':when}
            body = validated_record(body)
        return cls(key, kind, when, body)


def catalogue(raw):
    display = []
    errors = []
    for position, item in enumerate(rows(raw, 'source records')):
        try:
            normalized = validated_record(item)
        except InputError as issue:
            errors.append(f'row {position + 1}: {issue}')
        else:
            display.append(normalized)
    return display, errors


def patch_options(current, payload):
    config = object_value(payload.get('config', current.get('config', {})), 'config')
    settings = {'config':config}
    for key in ('rules', 'holds','signals','exposures','campaigns'):
        settings[key] = rows(payload.get(key, current.get(key, [])), key)
    return settings


from ..domain import bounded_range, classified_labels, number, working_window


def catalogue_metadata(submitted):
    checked = {key:value for key,value in submitted.items() if not key.startswith('_')}
    if 'profiles' in submitted:
        profiles = submitted['profiles']
        checked['profiles'] = classified_labels(profiles, 'profiles', 24)
    if 'range' in submitted:
        range = submitted['range']
        checked['range'] = bounded_range(range, 'range', 0, 1800)
    if 'tile_ref' in submitted:
        tile_ref = submitted['tile_ref']
        checked['tile_ref'] = wording(tile_ref, 'tile ref', 120)
    if 'lot' in submitted:
        lot = submitted['lot']
        checked['lot'] = wording(lot, 'lot', 120)
    if 'clay_bodies' in submitted:
        clay_bodies = submitted['clay_bodies']
        checked['clay_bodies'] = classified_labels(clay_bodies, 'clay bodies', 24)
    if 'finish' in submitted:
        finish = submitted['finish']
        checked['finish'] = wording(finish, 'finish', 80)
    if 'trial_at' in submitted:
        trial_at = submitted['trial_at']
        checked['trial_at'] = integer(trial_at, 'trial at', 0, 4503599627370496)
    if 'checks' in submitted:
        checks = submitted['checks']
        checked['checks'] = integer(checks, 'checks', 0, 2000)
    if 'quality' in submitted:
        quality = submitted['quality']
        checked['quality'] = number(quality, 'quality', 0, 1)
    if 'distance' in submitted:
        distance = submitted['distance']
        checked['distance'] = number(distance, 'distance', 0, 1000000)
    if 'ramp_rate' in submitted:
        ramp_rate = submitted['ramp_rate']
        checked['ramp_rate'] = number(ramp_rate, 'ramp rate', 1, 3000)
    if 'trial_stock' in submitted:
        trial_stock = submitted['trial_stock']
        checked['trial_stock'] = integer(trial_stock, 'trial stock', 0, 100000)
    return checked


def validated_record(raw):
    parsed = GlazeSample.parse(raw)
    return dict(raw, **{'meta':catalogue_metadata(parsed.recipe_data)})
