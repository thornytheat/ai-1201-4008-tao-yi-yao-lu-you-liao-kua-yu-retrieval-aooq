from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from glazebench.domain import FiringOperator, FiringSnapshot, KilnRelease, canonical
from glazebench.engine import FiringDesk, fixture_at, sample_actor
from glazebench.glaze_notation.service import prepare
from glazebench.kiln_readings.service import resolve
from glazebench.pigment_channels.service import retrieve
from glazebench.firing_match.service import filter_records
from glazebench.glaze_order.service import rank


class CaseData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).resolve().parents[1] / 'sample_data' / 'glaze_specs.json'
        cls.demo = fixture_at(fixture)

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'ops.sqlite'
        self.desk = FiringDesk(self.path, lambda:self.demo['clock'])
        self.desk.seed(self.demo)
        self.actor = sample_actor(self.demo)
        self.request = deepcopy(self.demo['request'])
        self.frame, _ = self.desk.store.frame(self.demo['clock'])
        self.query = prepare(self.request,self.actor,self.frame,self.demo['clock'])
        self.source = resolve(self.frame,self.query)
        self.admitted, self.denials = filter_records(self.query,self.source,self.frame)
        self.offers = retrieve(self.query,self.source,self.admitted,self.frame)
        self.choice = rank(self.query,self.offers,self.source,self.frame)

    def with_state(self, **settings):
        original = self.frame
        state = deepcopy(original.data)
        state.update(settings)
        return FiringSnapshot(KilnRelease(original.recipe_revision.cursor,original.recipe_revision.generation,original.recipe_revision.digest),state)

    def public_json(self, value):
        return canonical(value)
