"""Module-level compatibility shim for :mod:`glazebench.kiln_order`.

All names and submodules resolve to the canonical kiln_order package so that
``from glazebench.firing_order.service import decide`` works as well.
"""
import sys

from .kiln_order import *  # noqa: F401,F403
from .kiln_order import contracts, inventory, planning, service

sys.modules[__name__ + '.contracts'] = contracts
sys.modules[__name__ + '.planning'] = planning
sys.modules[__name__ + '.inventory'] = inventory
sys.modules[__name__ + '.service'] = service
