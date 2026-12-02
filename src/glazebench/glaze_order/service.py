from collections import Counter
from dataclasses import replace
from ..domain import InputError
from .contracts import RankTuning, Selection
from .ordering import choose, decision_metrics


class ScoringBook:
    def __init__(self, view):
        settings = view.data.get('config',{}).get('ranking',{})
        if not isinstance(settings,dict):
            raise InputError('invalid scoring configuration')
        self.limits = RankTuning.parse(settings)
        self.settings = settings

    def compare(self, query, possible, source):
        supported = tuple(entry for entry in possible if entry.score >= self.limits.minimum)
        if not supported:
            return Selection((),dict(evaluated=len(possible)) if possible else {},
                             'below-retrieval-floor' if possible else 'no-eligible-retrieval')
        candidates = choose(query,supported,source,self.limits,self.settings)
        updated = dict(candidates.substitute_summary,metrics=decision_metrics(query,candidates,self.limits))
        return replace(candidates,substitute_summary=updated)


def _base_rank(query, offers, source, frame):
    if source.recipe_revision != frame.recipe_revision:
        raise InputError('decision cannot span a different release')
    return ScoringBook(frame).compare(query,offers,source)


def score_intervals(selected):
    weights = Counter(round(entry.score,9) for entry in selected.accepted_glazes)
    if not weights:
        return {'low':None,'high':None,'gap':None,'ties':0}
    first, last = min(weights),max(weights)
    return {'low':round(first,6),'high':round(last,6),'gap':round(last-first,6),
            'ties':weights.total()-len(weights)}


def explain_order(offered, selected, limit):
    source = [item.record.key for item in offered]
    trace = []
    moved = []
    all_picks = set()
    for number, result in enumerate(selected.accepted_glazes,1):
        key = result.record.key
        if key not in source:
            raise InputError('ranking added a record not received from search')
        original = source.index(key)+1
        if number != original:
            moved.append({'key':key,'from':original,'to':number})
        all_picks.add(key)
        if number <= limit:
            trace.append({'position':number,'id':key,'label':result.record.label,'routes':result.pigment_routes,
                          'evidence':result.fit_evidence,'score':round(result.score,6),'group':result.record.group})
    skipped = list(filter(lambda key:key not in all_picks,source))
    total = len(source)
    kept = len(all_picks)
    return {'results':trace,'selected':kept,'cause':selected.cause,'evidence':selected.substitute_summary,
            'revision_to_order':{'moved':moved,'removed':skipped},'score_band':score_intervals(selected),
            'recall_to_selection':kept/max(total,1),'funnel':dict(candidates=total,selected=kept,dropped=len(skipped))}


def select_position(selected, key):
    return next((number for number,choice in enumerate(selected.accepted_glazes,1) if choice.record.key==key),None)


from .ordering import final_policy


def rank(query, offers, source, frame):
    raw_choice = _base_rank(query,offers,source,frame)
    return final_policy(query,raw_choice)
