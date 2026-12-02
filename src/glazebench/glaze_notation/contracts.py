from dataclasses import dataclass
from ..domain import InputError, integer, rows, terms, wording


@dataclass(frozen=True)
class Expansion:
    words: tuple[str, ...]
    glaze_notices: tuple[str, ...]

    @classmethod
    def keep(cls, original, *messages):
        return cls(terms(original), messages)

    def extend(self, *words):
        return Expansion(tuple(dict.fromkeys((*self.words, *words))), self.glaze_notices)


@dataclass(frozen=True)
class Window:
    start: int
    stop: int

    @classmethod
    def parse(cls, values, label):
        pair = rows(values, label, 2)
        if len(pair) != 2:
            raise InputError(f'{label}: expected two endpoints')
        left, right = (integer(value, label) for value in pair)
        if left >= right:
            raise InputError(f'{label}: start precedes stop')
        return cls(left, right)

    def intersects(self, other):
        return self.start < other.stop and other.start < self.stop

    def overlap(self, other):
        return max(0, min(self.stop, other.stop) - max(self.start, other.start))


def configured(frame, key):
    value = frame.data.get('config', {}).get(key, {})
    if not isinstance(value, dict):
        raise InputError(f'{key}: expected configuration mapping')
    return value


def cleaned_words(items, label):
    return tuple(word for item in rows(items, label, 24) for word in terms(wording(item, label, 100)))


@dataclass(frozen=True)
class QueryBudget:
    text_tokens: int
    expanded_tokens: int
    cross_zone: bool

    @classmethod
    def for_search(cls, frame):
        raw = configured(frame, 'query_budget')
        return cls(integer(raw.get('text_tokens', 100), 'max raw terms', 1, 200),
                   integer(raw.get('expanded_tokens', 180), 'max rewritten terms', 1, 400),
                   raw.get('cross_zone', True) is True)

    def enforce(self, query, expansion, original_count):
        if original_count > self.text_tokens:
            raise InputError('query has too many source terms')
        if len(expansion.words) > self.expanded_tokens:
            raise InputError('rewritten search exceeds term budget')
        zone = query.firing_brief.get('zone','')
        if not self.cross_zone and zone and f'zone:{zone}' not in query.actor.roles:
            raise InputError('request zone is outside actor scope')


from ..domain import bounded_range, classified_labels, number, working_window


def operating_context(submitted):
    checked = dict(submitted)
    if 'fit' in submitted:
        fit = submitted['fit']
        checked['fit'] = wording(fit, 'fit', 80)
    if 'range' in submitted:
        range = submitted['range']
        checked['range'] = bounded_range(range, 'range', 0, 1800)
    if 'clay' in submitted:
        clay = submitted['clay']
        checked['clay'] = wording(clay, 'clay', 80)
    if 'finish' in submitted:
        finish = submitted['finish']
        checked['finish'] = wording(finish, 'finish', 80)
    if 'max_trial_age' in submitted:
        max_trial_age = submitted['max_trial_age']
        checked['max_trial_age'] = integer(max_trial_age, 'max trial age', 1, 315360000)
    if 'zone' in submitted:
        zone = submitted['zone']
        checked['zone'] = wording(zone, 'zone', 64)
    if 'max_ramp_rate' in submitted:
        max_ramp_rate = submitted['max_ramp_rate']
        checked['max_ramp_rate'] = number(max_ramp_rate, 'max ramp rate', 1, 3000)
    if 'sample_count' in submitted:
        sample_count = submitted['sample_count']
        checked['sample_count'] = integer(sample_count, 'sample count', 1, 100)
    return checked
