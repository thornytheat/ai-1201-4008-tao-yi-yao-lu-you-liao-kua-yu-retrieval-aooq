from dataclasses import replace
from ..domain import InputError, integer, number
from .contracts import Selection


def corroboration(record, query):
    quality = number(record.recipe_data.get('quality', .5), 'inspection quality', 0, 1)
    count = integer(record.recipe_data.get('checks', 0), 'independent checks', 0, 2000)
    failures = integer(record.recipe_data.get('failures', 0), 'failed checks', 0, count)
    reliability = (quality*4 + count-failures)/(count+4)
    agrees = record.recipe_data.get('zone') == query.firing_brief.get('zone') and bool(query.firing_brief.get('zone'))
    return reliability, bool(agrees), count


def choose(query, offers, source, tune, config):
    reliability_min = number(config.get('reliability_floor', .18), 'reliability floor', 0, 1)
    ranked = []
    rejected = 0
    for hit in offers:
        try:
            probability, local, checks = corroboration(hit.record, query)
        except InputError:
            rejected += 1
            continue
        if probability < reliability_min:
            rejected += 1
            continue
        recall, recent = tune.values(hit, query)
        utility = .59*(recall/(recall+.5)) + .28*probability + .1*recent + .03*local
        fit_evidence = hit.fit_evidence | {'inspection_support':round(probability, 5), 'checks':checks, 'freshness':round(recent, 5)}
        ranked.append(replace(hit, score=utility, fit_evidence=fit_evidence))
    if not ranked:
        return Selection.absent('no-inspection-support', rejected=rejected)
    ranked.sort(key=lambda hit:(-hit.score, hit.record.key))
    return Selection(tuple(ranked[:query.limit]), {'rejected':rejected})


def decision_metrics(query, selected, tuning):
    results = []
    for offer in selected.accepted_glazes:
        metadata = offer.fit_evidence
        reliability = metadata.get('inspection_support')
        tests = metadata.get('checks',0)
        if reliability is None:
            continue
        interval = 1.96 * ((reliability*(1-reliability)/(tests+4))**.5)
        results.append({'record':offer.record.key,'evidence_floor':round(max(0,reliability-interval),5),
                        'evidence_ceiling':round(min(1,reliability+interval),5), 'checks':tests})
    return {'inspection_intervals':results,'without_clearance':selected.substitute_summary.get('rejected',0)}




def final_policy(query, chosen):
    from dataclasses import replace

    intended = query.firing_brief.get('range')
    temperatures = []
    samples = {}
    options = []
    for offer in chosen.accepted_glazes:
        recipe = offer.record.recipe_data
        safe = recipe.get('range')
        common = None
        if safe and intended:
            common = [max(safe[0],intended[0]),min(safe[1],intended[1])]
        if common and common[0] <= common[1]:
            temperatures.extend(common)
        reference = recipe.get('tile_ref','')
        appearance = recipe.get('finish','')
        if reference:
            samples.setdefault(appearance,[]).append(reference)
        next_ = {'common_firing_interval':common,'trial_ramp':recipe.get('ramp_rate'),
                 'chip_class':appearance,'firing_type':query.firing_brief.get('fit','')}
        options.append(replace(offer,fit_evidence=offer.fit_evidence | {'kiln_plan_support':next_}))
    bounds = (min(temperatures),max(temperatures)) if temperatures else None
    return replace(chosen,accepted_glazes=tuple(options),substitute_summary=chosen.substitute_summary | {'chip_refs_by_finish':samples,
                    'firing_envelope':bounds,'has_compatible_trial':bool(temperatures)})
