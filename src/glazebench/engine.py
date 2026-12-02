from pathlib import Path
import json
import time

from .domain import FiringOperator, InputError, RevisionConflict, fingerprint, integer, object_value, rows, wording
from .ledger import TileRegister
from .glaze_notation import service as intake
from .kiln_readings import service as sources
from .pigment_channels import service as recall
from .firing_match import service as gate
from .glaze_order import service as order
from .tile_trial import service as dispatch
from .kiln_order.inventory import KilnOrderBook
from .kiln_order.service import catalog_from_frame as kiln_catalog
from .kiln_order.service import decide as kiln_decide


class FiringDesk:
    def __init__(self, storage, clock=None):
        self.store = TileRegister(storage)
        self.kiln_book = KilnOrderBook(self.store.database)
        self.clock = clock or (lambda: int(time.time()))

    def publish(self, envelope):
        submitted = object_value(envelope, 'publication')
        at = integer(submitted.get('effective', self.clock()), 'effective')
        expected = integer(submitted.get('expected_cursor'), 'expected_cursor')
        changes = object_value(submitted.get('patch'), 'patch')
        frame = self.store.publish(expected,at, lambda state: sources.assemble(state,changes,at))
        return {'cursor':frame.recipe_revision.cursor,'generation':frame.recipe_revision.generation, 'digest':frame.recipe_revision.digest,
                'quarantined':sources.quarantine_summary(frame)}

    def seed(self, fixture):
        if not self.store.status()['cursor']:
            initial = {'expected_cursor':0,'effective':fixture['effective'],'patch':fixture['initial']}
            try:
                self.publish(initial)
            except RevisionConflict:
                if not self.store.status()['cursor']:
                    raise
        return self.store.status()

    def rollback(self, envelope):
        request = object_value(envelope, 'rollback')
        frame = self.store.rollback(request.get('expected_cursor'),request.get('effective',self.clock()),
                                    request.get('generation'))
        return {'cursor':frame.recipe_revision.cursor,'digest':frame.recipe_revision.digest,'generation':frame.recipe_revision.generation}

    def _read(self, raw, actor):
        envelope = object_value(raw, 'request')
        now = self.clock()
        at = integer(envelope.get('at', now), 'as-of time')
        if not actor.operator and at != now:
            raise InputError('only operators can replay a historical or future view')
        frame, head = self.store.frame(at)
        visibility = fingerprint((actor.key, sorted(actor.roles), actor.operator))
        session = wording(envelope.get('session', ''),'session',80)
        turn = integer(envelope.get('turn',0),'turn')
        anchor = ''
        if frame.recipe_revision.cursor == head and session and turn:
            anchor = self.store.contextual_hint(actor.key,session,turn,head,visibility)
        query = intake.preflight(envelope,actor,frame,now,anchor)
        entry = sources.resolve(frame,query)
        admitted, denials = gate.filter_records(query,entry,frame)
        offers = recall.retrieve(query,entry,admitted,frame)
        return query, frame, entry, admitted, denials, offers, visibility

    def decide(self, raw, actor):
        query, frame, entry, admitted, denials, offers, visibility = self._read(raw, actor)
        choice = order.rank(query,offers,entry,frame)
        overview = recall.compare_recall(query,offers)
        overview['index_digest'] = recall.index_identity(entry,admitted)
        payload, next_anchor = dispatch.finalize(query,choice,entry,frame,overview,denials)
        request_id = dispatch.receipt_identity(raw,query,entry.recipe_revision)
        receipt = dispatch.seal_receipt(payload,request_id)
        next_turn = (query.session,query.turn,visibility,next_anchor) if query.session else None
        return self.store.record(actor.key,request_id,entry.recipe_revision,receipt,next_turn)

    def batch(self, body, actor):
        submitted = rows(body, 'queries', 30)
        if any(not isinstance(row, dict) or row.get('session') for row in submitted):
            raise InputError('batch requires independent query objects')
        # Pin the server clock once for the batch. Every row still computes its own
        # candidate features, permission set and term contributions.
        point = self.clock()
        fixed = FiringDesk.__new__(FiringDesk)
        fixed.store = self.store
        fixed.clock = lambda: point
        replies = [fixed.decide(request, actor) for request in submitted]
        return {'results':replies,'reconciliation':dispatch.replay_summary(replies)}

    def issue_kiln_order(self, raw, actor):
        """Plan and sign a same-kiln trial commission (同炉试烧单).

        Glaze references are resolved against the visible, live release at the
        request as-of time; the atomic batch stock book lives in the same
        SQLite file as the decision register.
        """
        object_value(raw, 'kiln order request')
        now = self.clock()
        at = integer(raw.get('at', now), 'as-of time', 0, 2**52)
        if not actor.operator and at != now:
            raise InputError('only operators can replay a historical or future view')
        frame, _head = self.store.frame(at)
        catalog, unavailable = kiln_catalog(frame, actor, at)
        return kiln_decide(raw, self.kiln_book, catalog, actor=actor,
                           revision=frame.recipe_revision, now=at, unavailable=unavailable)

    def diagnostics(self, raw, actor):
        if not actor.operator:
            raise InputError('diagnostics require operator role')
        query, frame, state, allowed, denials, offers, _ = self._read(raw,actor)
        assigned = order.rank(query,offers,state,frame)
        gate_info = gate.inspect_gate(query,state,frame)
        gate_info['active_withdrawals'] = gate.hold_overview(frame,query.at)
        gate_info['totals'] = gate.exclusion_counts(state,allowed,denials)
        return {'intake':intake.inspect(raw,actor,frame,query.at),'source':sources.inventory(frame,query),
                'gate':gate_info,'recall':recall.diagnose(query,state,allowed,frame),
                'ranking':order.explain_order(offers,assigned,query.limit),
                'released_cursor':frame.recipe_revision.cursor}


def fixture_at(source):
    data = json.loads(Path(source).read_text(encoding='utf-8'))
    return object_value(data, 'demonstration data')


def sample_actor(data):
    return FiringOperator(data['actor'],frozenset(data['roles']),True)
