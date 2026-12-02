"""Runnable narrative demo for the same-kiln trial order workflow.

Loads ``sample_data/kiln_orders_demo.json`` into a temporary SQLite book,
runs the ordinary and refusal scenarios sequentially and the paired
commissions concurrently, then returns a JSON-serializable report.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import json
from tempfile import TemporaryDirectory

from ..domain import FiringOperator, KilnRelease
from .contracts import TileCandidate
from .inventory import KilnOrderBook
from .service import decide


def load_scenario(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    return data


def run_kiln_demo(path):
    scenario = load_scenario(path)
    actor = FiringOperator('kiln-desk', frozenset({'workshop'}), True)
    revision = KilnRelease(0, 0, 'kiln-order-demo')
    now = int(scenario.get('clock', 0))
    catalog = {tile['id']: TileCandidate.from_dict(tile) for tile in scenario.get('tiles', [])}
    commissions = {row['commission']: row for row in scenario['commissions']}
    outcomes = {}

    with TemporaryDirectory() as scratch:
        book = KilnOrderBook(Path(scratch) / 'kiln_orders.sqlite')

        grouped = set()
        for group in scenario.get('concurrent_groups', []):
            with ThreadPoolExecutor(max_workers=max(1, len(group))) as pool:
                futures = {
                    pool.submit(decide, commissions[cid], book, catalog,
                               actor=actor, revision=revision, now=now): cid
                    for cid in group
                }
                for future in as_completed(futures):
                    cid = futures[future]
                    outcomes[cid] = future.result()
            grouped.update(group)

        for commission in scenario['commissions']:
            cid = commission['commission']
            if cid in grouped:
                continue
            outcomes[cid] = decide(commission, book, catalog,
                                    actor=actor, revision=revision, now=now)

        stock = book.stock_view()

    ordered = [{'commission': cid, 'receipt': outcomes[cid]}
               for cid in (row['commission'] for row in scenario['commissions'])]
    return {'scenario': scenario.get('description', ''), 'results': ordered, 'batch_stock': stock}
