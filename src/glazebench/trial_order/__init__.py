"""Compatibility alias for :mod:`glazebench.kiln_order`.

The workshop narrative calls the document a 试烧单 (trial firing order); this
package exposes the same modules under that name so either import path works.
"""
import sys

from ..kiln_order import *  # noqa: F401,F403
from ..kiln_order import contracts, inventory, planning, service

sys.modules[__name__ + '.contracts'] = contracts
sys.modules[__name__ + '.planning'] = planning
sys.modules[__name__ + '.inventory'] = inventory
sys.modules[__name__ + '.service'] = service
