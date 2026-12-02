from dataclasses import dataclass
from ..domain import InputError, integer, number, string_set, wording
from .contracts import Instruction, identifier, integral


@dataclass(frozen=True)
class FiringSlip:
    tile: str
    batch: str
    clay: frozenset[str]
    appearance: str
    tested: int

    @classmethod
    def after_inspection(cls, glaze):
        chip = identifier(glaze, 'tile_ref')
        lot = identifier(glaze, 'lot')
        base = string_set(glaze.recipe_data.get('clay_bodies',[]), 'tested clay bodies')
        finish = identifier(glaze, 'finish')
        date = integral(glaze, 'trial_at',0,largest=2**52)
        if not (chip and lot and base and finish):
            raise InputError('unfinished glaze trial record')
        return cls(chip,lot,base,finish,date)


def issue(query, selection):
    clay = wording(query.firing_brief.get('clay',''), 'clay body',80)
    finish = wording(query.firing_brief.get('finish',''), 'finish',80)
    age = integer(query.firing_brief.get('max_trial_age', 2592000), 'maximum trial age',1)
    mixes = []
    failures = []
    for hit in selection.accepted_glazes:
        try:
            tile = FiringSlip.after_inspection(hit.record)
        except InputError:
            failures.append('trial-card-incomplete')
            continue
        if clay and clay not in tile.clay or finish and tile.appearance != finish:
            failures.append('incompatible-test-tile')
            continue
        if not 0 <= query.at-tile.tested <= age:
            failures.append('trial-outside-age-window')
            continue
        safe = hit.record.recipe_data.get('range')
        requested_heat = query.firing_brief.get('range')
        slack = None
        if safe is not None and requested_heat is not None:
            if safe[0]>requested_heat[0] or safe[1]<requested_heat[1]:
                failures.append('trial-cannot-cover-target-range')
                continue
            slack = min(requested_heat[0]-safe[0],safe[1]-requested_heat[1])
        mixes.append({'id':hit.record.key,'tile':tile.tile,'batch':tile.batch,'finish':tile.appearance,'thermal_headroom':slack,
                      'firing_range':hit.record.recipe_data.get('range'),'trial_at':tile.tested})
    if not mixes:
        return Instruction.manual('fire-a-new-test-tile', blocks=sorted(set(failures)))
    return Instruction('substitute-tested-glaze', tuple(mixes), ('compare-dry-and-fired-color',),
                       details={'checked_clay':clay,'unusable_trials':len(failures)})


def checks_for(instruction):
    groups = {}
    seasons = []
    for trial in instruction.items:
        groups.setdefault(trial['finish'],set()).add(trial['batch'])
        seasons.append(trial['trial_at'])
    by_finish = {finish:sorted(lots) for finish,lots in groups.items()}
    newest = max(seasons,default=None)
    earliest = min(seasons,default=None)
    return {'accepted_lots':by_finish,'newest_trial':newest,'oldest_trial':earliest,
            'test_span':newest-earliest if seasons else 0}




def ops_check(brief, items):
    wanted = brief.get('range')
    stable = []
    for tested in items:
        heat = tested['firing_range']
        common = None
        if heat:
            common = heat if not wanted else [max(heat[0],wanted[0]),min(heat[1],wanted[1])]
        stable.append({'sample_chip':tested['tile'],'firing_interval':common,'shelf_appearance':tested['finish'],
                       'tested_batch':tested['batch']})
    return {'sample_slips':stable,'clay_body_to_verify':brief.get('clay',''),
            'chips_required_per_formula':brief.get('sample_count',1)}
