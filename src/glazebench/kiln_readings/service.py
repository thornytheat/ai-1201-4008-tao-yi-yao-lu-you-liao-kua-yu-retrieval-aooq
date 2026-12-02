from ..domain import InputError, ApprovedRecipes, is_visible, object_value, rows
from .contracts import patch_options
from .selection import choose_source, merge_state, release_readiness, verify_delta_timing


def assemble(current, change, effective=None):
    patch = object_value(change, 'publication patch')
    if not patch:
        raise InputError('publication cannot be empty')
    supported = {'records','changes','config','rules','holds','signals','exposures','campaigns'}
    if set(patch) - supported:
        raise InputError('unknown publication fields')
    options = patch_options(current, patch)
    warnings = []
    if effective is not None and "changes" in patch:
        safe, warnings = verify_delta_timing(effective, rows(patch["changes"], "changes"))
        patch = patch | {"changes":safe}
    updates, trial_notices = merge_state(current, patch)
    journal = updates | options
    journal['issues'] = warnings + trial_notices
    return journal


def resolve(frame, query):
    records, kiln_facts = choose_source(frame, query)
    visible = tuple(item for item in records if is_visible(item, query.actor))
    return ApprovedRecipes(frame.recipe_revision, visible, kiln_facts, tuple(frame.data.get('issues', ())))


def inventory(frame, query):
    source = resolve(frame, query)
    return {'generation': source.recipe_revision.generation, 'eligible_records': len(source.records),
            'quarantined': len(source.trial_notices), 'details':release_readiness(frame, query.at)}


def quarantine_summary(frame):
    labels = {}
    for notice in frame.data.get('issues', ()):
        code = notice.rsplit(':',1)[-1].strip()
        labels[code] = labels.get(code,0) + 1
    return {'total':sum(labels.values()),'reasons':dict(sorted(labels.items()))}
