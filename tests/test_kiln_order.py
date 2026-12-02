"""Tests for the M7 same-kiln trial order workflow.

Covers the narrative invariants:

* the signed kiln temperature must lie inside every selected piece's measured
  domain and inside a reported kiln zone (closed intervals);
* the customary temperature is preferred, while a small deviation may fit
  more glaze types;
* combinations over kiln capacity are refused in ``exact`` mode and never
  issued over capacity in ``max-load`` mode;
* concurrent commissions drawing the same batch never sign out more than stock;
* the workflow is reachable through the desk, HTTP and CLI surfaces.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

from glazebench.api import KILN_ORDER_ENDPOINT, TRIAL_ORDER_ENDPOINT, credentials, server
from glazebench.domain import FiringOperator, KilnRelease, InputError
from glazebench.kiln_order.contracts import TileCandidate, parse_commission
from glazebench.kiln_order.inventory import InventoryShortage, KilnOrderBook
from glazebench.kiln_order.planning import plan_commission
from glazebench.kiln_order.service import decide
from glazebench.kiln_order.demo import run_kiln_demo
from glazebench.trial_order.service import decide as alias_decide
from tests.runtime_data import CaseData


def tile(glaze, low, high, batch='BATCH', pieces_stock=None, label=None):
    return TileCandidate(glaze, label or glaze, float(low), float(high),
                        batch=batch, tile=f'T-{glaze}', stock=pieces_stock)


def commission(items, *, zones=((900, 1300),), capacity=10, usual=1200,
                policy='max-load', cid='C1', stock=None, at=12000):
    raw = {
        'commission': cid,
        'at': at,
        'kiln': {'zones': [list(zone) for zone in zones], 'capacity': capacity, 'usual': usual},
        'policy': policy,
        'items': [{'glaze': key, 'pieces': count} for key, count in items],
    }
    if stock is not None:
        raw['stock'] = stock
    return parse_commission(raw, at)


ACTOR = FiringOperator('kiln-desk', frozenset({'workshop'}), True)
REVISION = KilnRelease(1, 1, 'test-digest')


class TestPlanning(unittest.TestCase):
    def test_usual_temperature_is_kept_when_all_domains_cover_it(self):
        catalog = {'H1': tile('H1', 1150, 1250), 'H2': tile('H2', 1180, 1220)}
        plan = plan_commission(commission([('H1', 1), ('H2', 2)]), catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual(plan.temperature, 1200)
        self.assertEqual(plan.basis, 'usual')
        self.assertEqual(plan.deviation, 0.0)
        self.assertEqual({line.glaze for line in plan.lines}, {'H1', 'H2'})
        self.assertEqual(plan.slots_used, 3)
        for line in plan.lines:
            self.assertGreaterEqual(line.margin_low, 0)
            self.assertGreaterEqual(line.margin_high, 0)

    def test_deviating_temperature_fits_more_glaze_types(self):
        # At the customary 1200 only the two high-fire glazes fit.  Shifting
        # to 1080 joins the three low-fire glazes whose domains overlap there.
        catalog = {
            'H1': tile('H1', 1150, 1250, batch='H'),
            'H2': tile('H2', 1180, 1220, batch='H2'),
            'L1': tile('L1', 1000, 1080, batch='L'),
            'L2': tile('L2', 1040, 1100, batch='L'),
            'L3': tile('L3', 1060, 1120, batch='L'),
        }
        plan = plan_commission(commission([('H1', 1), ('H2', 1), ('L1', 1), ('L2', 1), ('L3', 1)]),
                               catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual(plan.temperature, 1080)
        self.assertEqual(plan.basis, 'nearest-usual')
        self.assertEqual(plan.deviation, 120)
        self.assertEqual({line.glaze for line in plan.lines}, {'L1', 'L2', 'L3'})
        self.assertEqual(plan.tradeoff['usual_types'], 2)
        self.assertEqual(plan.tradeoff['best_types'], 3)
        self.assertEqual(plan.tradeoff['extra_types'], 1)
        # The signed temperature is inside every selected measured domain and zone.
        for line in plan.lines:
            self.assertTrue(line.range[0] <= plan.temperature <= line.range[1])
            self.assertTrue(900 <= plan.temperature <= 1300)

    def test_closed_interval_boundaries_count_as_covered(self):
        catalog = {'EDGE': tile('EDGE', 1000, 1080)}
        plan = plan_commission(commission([('EDGE', 1)], zones=((1000, 1080),), usual=1080), catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual(plan.temperature, 1080)
        self.assertEqual(plan.basis, 'usual')

    def test_temperature_must_stay_inside_reported_zones(self):
        catalog = {'G': tile('G', 950, 1250)}
        # The glaze domain spans the gap between two zones; the usual temperature
        # sits in the gap and is therefore not a legal kiln temperature.
        plan = plan_commission(commission([('G', 1)], zones=((900, 1000), (1200, 1300)), usual=1100),
                               catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertIn(plan.temperature, (1000, 1200))
        self.assertTrue(any(zone[0] <= plan.temperature <= zone[1]
                            for zone in ((900, 1000), (1200, 1300))))
        self.assertEqual(plan.deviation, 100)  # nearest zone boundary to 1100

    def test_exact_policy_rejects_over_capacity_combo(self):
        catalog = {'A': tile('A', 1100, 1300), 'B': tile('B', 1100, 1300)}
        plan = plan_commission(commission([('A', 2), ('B', 2)], capacity=3, policy='exact'), catalog)
        self.assertEqual(plan.status, 'rejected')
        self.assertIn('kiln-capacity-exceeded', plan.reasons)
        self.assertEqual(plan.lines, ())
        self.assertEqual(plan.omitted[0]['reason'], 'kiln-capacity-exceeded')

    def test_exact_policy_shifts_to_nearest_feasible_temperature(self):
        # Usual 1200 is outside the whole combo intersection [1000, 1060]; the
        # nearest legal temperature is 1060 (a boundary, still measured).
        catalog = {'A': tile('A', 1000, 1060), 'B': tile('B', 1020, 1080)}
        plan = plan_commission(commission([('A', 1), ('B', 1)], zones=((900, 1300),),
                                         capacity=10, usual=1200, policy='exact'), catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual(plan.temperature, 1060)
        self.assertEqual(plan.basis, 'nearest-usual')
        self.assertEqual(plan.deviation, 140)
        self.assertEqual(len(plan.lines), 2)

    def test_exact_policy_rejects_disjoint_measured_domains(self):
        catalog = {'LOW': tile('LOW', 1000, 1050), 'HIGH': tile('HIGH', 1150, 1250)}
        plan = plan_commission(commission([('LOW', 1), ('HIGH', 1)], policy='exact'), catalog)
        self.assertEqual(plan.status, 'rejected')
        self.assertIn('no-common-temperature', plan.reasons)

    def test_max_load_packs_maximum_types_under_slots(self):
        # Four lines: weights 3, 3, 1, 1 with capacity 4.  Two one-piece lines
        # (2 types) beat one three-piece line (1 type).
        catalog = {key: tile(key, 1000, 1300) for key in ('heavy1', 'heavy2', 'light1', 'light2')}
        plan = plan_commission(commission([('heavy1', 3), ('heavy2', 3), ('light1', 1), ('light2', 1)],
                                         capacity=4), catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual({line.glaze for line in plan.lines}, {'light1', 'light2'})
        self.assertEqual(plan.slots_used, 2)
        reasons = {row['glaze']: row['reason'] for row in plan.omitted}
        self.assertEqual(reasons['heavy1'], 'capacity-packed-out')
        self.assertEqual(reasons['heavy2'], 'capacity-packed-out')

    def test_line_larger_than_capacity_is_refused_and_reported(self):
        catalog = {'BIG': tile('BIG', 1000, 1300)}
        plan = plan_commission(commission([('BIG', 12)], capacity=5), catalog)
        self.assertEqual(plan.status, 'rejected')
        self.assertIn('line-exceeds-capacity', plan.reasons)
        self.assertEqual(plan.omitted[0]['reason'], 'line-exceeds-capacity')

    def test_unknown_glaze_and_uncertified_range_are_diagnosed(self):
        catalog = {'KNOWN': tile('KNOWN', 1000, 1300)}
        plan = plan_commission(commission([('KNOWN', 1), ('GHOST', 1), ('UNSEALED', 1)]),
                               catalog, {'UNSEALED': 'range-uncertified'})
        self.assertEqual(plan.status, 'issued')
        self.assertEqual({line.glaze for line in plan.lines}, {'KNOWN'})
        reasons = {row['glaze']: row['reason'] for row in plan.omitted}
        self.assertEqual(reasons['GHOST'], 'unknown-glaze')
        self.assertEqual(reasons['UNSEALED'], 'range-uncertified')

    def test_bilingual_keys_and_policy_aliases_parse(self):
        raw = {
            '委托号': '中文单',
            'at': 12000,
            '窑炉': {'温区': [[1000, 1200]], '空位': 6, '惯用窑温': 1100},
            '策略': '整单',
            '委托明细': [{'釉料': 'G1', '片数': 2}],
            '库存': {'B1': 9},
        }
        parsed = parse_commission(raw, 12000)
        self.assertEqual(parsed.commission_id, '中文单')
        self.assertEqual(parsed.report.zones, ((1000.0, 1200.0),))
        self.assertEqual(parsed.report.capacity, 6)
        self.assertEqual(parsed.report.usual, 1100.0)
        self.assertEqual(parsed.policy, 'exact')
        self.assertEqual(parsed.lines[0].glaze, 'G1')
        self.assertEqual(parsed.lines[0].pieces, 2)
        self.assertEqual(parsed.stock, {'B1': 9})

    def test_duplicate_glaze_lines_merge_piece_counts(self):
        parsed = parse_commission({
            'kiln': {'zones': [[1, 2000]], 'capacity': 50},
            'items': [{'glaze': 'G', 'pieces': 2}, {'glaze': 'G', 'pieces': 3}],
        }, 0)
        self.assertEqual(len(parsed.lines), 1)
        self.assertEqual(parsed.lines[0].pieces, 5)

    def test_single_interval_zone_string_items_and_temperature_alias(self):
        parsed = parse_commission({
            'kiln': {'range': [1180, 1240], 'available_slots': 4, 'temperature': 1200},
            'items': ['G1', {'glaze': 'G2', 'pieces': 2}],
        }, 0)
        self.assertEqual(parsed.report.zones, ((1180.0, 1240.0),))
        self.assertEqual(parsed.report.capacity, 4)
        self.assertEqual(parsed.report.usual, 1200.0)
        self.assertEqual([(line.glaze, line.pieces) for line in parsed.lines],
                         [('G1', 1), ('G2', 2)])
        catalog = {'G1': tile('G1', 1180, 1240), 'G2': tile('G2', 1190, 1230)}
        plan = plan_commission(parsed, catalog)
        self.assertEqual(plan.status, 'issued')
        self.assertEqual(plan.temperature, 1200)

    def test_invalid_requests_raise_input_error(self):
        with self.assertRaisesRegex(InputError, 'temperature zone'):
            parse_commission({'kiln': {'zones': [], 'capacity': 4}, 'items': [{'glaze': 'G', 'pieces': 1}]})
        with self.assertRaisesRegex(InputError, 'capacity'):
            parse_commission({'kiln': {'zones': [[1, 2]], 'capacity': 0},
                              'items': [{'glaze': 'G', 'pieces': 1}]})
        with self.assertRaisesRegex(InputError, 'pieces'):
            parse_commission({'kiln': {'zones': [[1, 2]], 'capacity': 4},
                              'items': [{'glaze': 'G', 'pieces': 0}]})
        with self.assertRaisesRegex(InputError, 'policy'):
            parse_commission({'kiln': {'zones': [[1, 2]], 'capacity': 4}, 'policy': 'nope',
                              'items': [{'glaze': 'G', 'pieces': 1}]})
        with self.assertRaises(InputError):
            parse_commission({'kiln': {'zones': [[10, 2]], 'capacity': 4},
                              'items': [{'glaze': 'G', 'pieces': 1}]})


class TestBatchStockBook(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.book = KilnOrderBook(Path(self.scratch.name) / 'stock.sqlite')

    def test_seed_commit_and_view(self):
        self.book.seed_stock({'B1': 10})
        payload = {'status': 'issued', 'commission': 'O1', 'temperature': 1200, 'cursor': 1}
        self.book.commit_receipt('tok-1', payload, [('G1', 'B1', 4)], 12000)
        view = self.book.stock_view()['B1']
        self.assertEqual(view, {'stock': 10, 'issued': 4, 'available': 6})
        self.assertEqual(self.book.issued_total('B1'), 4)

    def test_shortage_rolls_back_without_partial_reservation(self):
        self.book.seed_stock({'B1': 3})
        payload = {'status': 'issued', 'commission': 'O1', 'temperature': 1200, 'cursor': 1}
        with self.assertRaises(InventoryShortage) as caught:
            self.book.commit_receipt('tok-1', payload, [('G1', 'B1', 4)], 12000)
        self.assertEqual(caught.exception.available, 3)
        self.assertEqual(self.book.issued_total('B1'), 0)
        self.assertIsNone(self.book.get_receipt('tok-1'))

    def test_same_token_replays_without_double_reservation(self):
        self.book.seed_stock({'B1': 10})
        payload = {'status': 'issued', 'commission': 'O1', 'temperature': 1200, 'cursor': 1}
        first = self.book.commit_receipt('tok', payload, [('G1', 'B1', 2)], 12000)
        second = self.book.commit_receipt('tok', payload, [('G1', 'B1', 2)], 12000)
        self.assertEqual(first, second)
        self.assertEqual(self.book.issued_total('B1'), 2)

    def test_concurrent_commissions_never_oversell_batch(self):
        self.book.seed_stock({'BATCH-X': 10})

        def submit(index):
            token = f'tok-{index}'
            payload = {'status': 'issued', 'commission': f'C{index}', 'temperature': 1200, 'cursor': 1}
            try:
                self.book.commit_receipt(token, payload, [('GX', 'BATCH-X', 2)], 12000)
                return 'issued'
            except InventoryShortage:
                return 'rejected'

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(submit, range(8)))
        self.assertEqual(outcomes.count('issued'), 5)
        self.assertEqual(outcomes.count('rejected'), 3)
        self.assertEqual(self.book.issued_total('BATCH-X'), 10)
        view = self.book.stock_view()['BATCH-X']
        self.assertLessEqual(view['issued'], view['stock'])

    def test_two_large_concurrent_claims_split_stock(self):
        catalog = {'SHARED': tile('SHARED', 1100, 1300, batch='BATCH-S')}
        raw_a = {'commission': 'A', 'at': 12000,
                 'kiln': {'zones': [[1100, 1300]], 'capacity': 10, 'usual': 1200},
                 'policy': 'exact', 'stock': {'BATCH-S': 10},
                 'items': [{'glaze': 'SHARED', 'pieces': 6}]}
        raw_b = dict(raw_a, commission='B')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda raw: decide(raw, self.book, catalog, actor=ACTOR, revision=REVISION, now=12000),
                (raw_a, raw_b)))
        statuses = sorted(r['status'] for r in results)
        self.assertEqual(statuses, ['issued', 'rejected'])
        issued = [r for r in results if r['status'] == 'issued'][0]
        self.assertEqual(sum(line['pieces'] for line in issued['lines']), 6)
        self.assertEqual(self.book.issued_total('BATCH-S'), 6)
        denied = [r for r in results if r['status'] == 'rejected'][0]
        self.assertEqual(denied['reasons'], ['batch-inventory-exhausted'])
        self.assertEqual(denied['shortage']['available'], 4)

    def test_alias_packages_expose_same_service(self):
        from glazebench.kiln_trial.service import decide as kiln_trial_decide
        from glazebench.firing_order.service import decide as firing_order_decide
        self.assertIs(alias_decide, decide)
        self.assertIs(kiln_trial_decide, decide)
        self.assertIs(firing_order_decide, decide)
        import glazebench.kiln_order as canonical
        self.assertIs(canonical.plan_commission, plan_commission)


class TestDeskAndHttpIntegration(CaseData):
    def kiln_body(self, **over):
        body = {
            'commission': 'DESK-1',
            'kiln': {'zones': [[1000, 1300]], 'capacity': 10, 'usual': 1200},
            'policy': 'max-load',
            'items': [{'glaze': 'glz-03', 'pieces': 1}, {'glaze': 'glz-05', 'pieces': 1}],
        }
        body.update(over)
        return body

    def test_desk_issues_order_from_published_records(self):
        receipt = self.desk.issue_kiln_order(self.kiln_body(), self.actor)
        self.assertEqual(receipt['status'], 'issued')
        self.assertTrue(receipt['issued'])
        self.assertEqual(receipt['temperature'], 1200)
        self.assertEqual(receipt['cursor'], 1)
        self.assertTrue(receipt['audit_state']['issuable'])
        self.assertTrue(receipt['audit']['temperature_within_every_measured_range'])
        self.assertTrue(receipt['audit']['capacity_respected'])
        self.assertEqual({line['glaze'] for line in receipt['lines']}, {'glz-03', 'glz-05'})
        self.assertEqual(receipt['audit']['batch_piece_totals'], {'FC-21': 1, 'FX-65': 1})
        self.assertEqual(self.desk.kiln_book.issued_total('FC-21'), 1)

    def test_desk_concurrent_orders_share_batch_stock_six_against_ten(self):
        def body(cid):
            request = self.kiln_body(
                commission=cid, policy='exact',
                stock={'FC-21': 10},
                items=[{'glaze': 'glz-03', 'pieces': 6}])
            request['kiln']['capacity'] = 20
            return request

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(
                lambda cid: self.desk.issue_kiln_order(body(cid), self.actor), ('CONC-A', 'CONC-B')))
        self.assertCountEqual([r['status'] for r in receipts], ['issued', 'rejected'])
        self.assertEqual(self.desk.kiln_book.issued_total('FC-21'), 6)
        signed = [r for r in receipts if r['status'] == 'issued']
        self.assertEqual(sum(sum(line['pieces'] for line in r['lines']) for r in signed), 6)
        denied = [r for r in receipts if r['status'] == 'rejected'][0]
        self.assertEqual(denied['reasons'], ['batch-inventory-exhausted'])

    def test_desk_concurrent_five_pieces_each_stock_ten_both_issue(self):
        def body(cid):
            request = self.kiln_body(
                commission=cid, policy='exact',
                stock={'FC-21': 10},
                items=[{'glaze': 'glz-03', 'pieces': 5}])
            request['kiln']['capacity'] = 20
            return request

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(
                lambda cid: self.desk.issue_kiln_order(body(cid), self.actor), ('CONC-A', 'CONC-B')))
        self.assertTrue(all(r['status'] == 'issued' for r in receipts), receipts)
        self.assertEqual(self.desk.kiln_book.issued_total('FC-21'), 10)
        self.assertEqual(self.desk.kiln_book.stock_view()['FC-21']['available'], 0)

    def test_desk_exact_over_capacity_is_rejected_without_stock_movement(self):
        body = self.kiln_body(
            commission='TOO-BIG', policy='exact',
            items=[{'glaze': 'glz-03', 'pieces': 3}, {'glaze': 'glz-05', 'pieces': 3}])
        body['kiln']['capacity'] = 4
        receipt = self.desk.issue_kiln_order(body, self.actor)
        self.assertEqual(receipt['status'], 'rejected')
        self.assertIn('kiln-capacity-exceeded', receipt['reasons'])
        self.assertEqual(receipt['lines'], [])
        self.assertEqual(self.desk.kiln_book.issued_total('FC-21'), 0)
        self.assertEqual(self.desk.kiln_book.issued_total('FX-65'), 0)

    def test_non_operator_cannot_replay_historical_order(self):
        reader = FiringOperator('reader', frozenset(self.demo['roles']), False)
        with self.assertRaisesRegex(InputError, 'only operators'):
            self.desk.issue_kiln_order(self.kiln_body(at=self.demo['clock'] - 600), reader)

    def test_http_kiln_order_endpoint_and_alias(self):
        from threading import Thread
        instance = server(self.desk, credentials({}, self.demo), '127.0.0.1', 0)
        worker = Thread(target=instance.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        worker.start()
        self.addCleanup(instance.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(instance.shutdown)
        port = instance.server_port

        def post(path, body, key='field-demo-local'):
            content = json.dumps(body).encode()
            target = Request(f'http://127.0.0.1:{port}{path}', data=content,
                             headers={'Content-Type': 'application/json',
                                      'Authorization': f'Bearer {key}'})
            opener = build_opener(ProxyHandler({}))
            try:
                response = opener.open(target, timeout=5)
            except HTTPError as exc:
                response = exc
            with response:
                return response.status, json.load(response)

        route_request = Request(f'http://127.0.0.1:{port}/routes')
        with build_opener(ProxyHandler({})).open(route_request, timeout=5) as response:
            routes = json.load(response)
        self.assertIn(KILN_ORDER_ENDPOINT, routes['POST'])
        self.assertIn(TRIAL_ORDER_ENDPOINT, routes['POST'])

        status, answer = post(KILN_ORDER_ENDPOINT, self.kiln_body())
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer['status'], 'issued')
        self.assertEqual(answer['temperature'], 1200)

        status_alias, answer_alias = post(TRIAL_ORDER_ENDPOINT, self.kiln_body(commission='HTTP-ALIAS'))
        self.assertEqual(status_alias, 200, answer_alias)
        self.assertEqual(answer_alias['status'], 'issued')

        status_bad, bad = post(KILN_ORDER_ENDPOINT, {'commission': 'BAD'})
        self.assertEqual(status_bad, 400)
        self.assertIn('zones', bad['error'])

        status_auth, unauthorized = post(KILN_ORDER_ENDPOINT, self.kiln_body(), key='not-a-real-key')
        self.assertEqual(status_auth, 401)

    def test_cli_kiln_order_uses_seeded_database(self):
        body = self.kiln_body(commission='CLI-1')
        body['at'] = self.demo['clock']
        body_path = self.path.parent / 'order.json'
        body_path.write_text(json.dumps(body), encoding='utf-8')
        from glazebench.cli import execute, options
        args = options().parse_args(['--db', str(self.path), 'kiln-order', str(body_path)])
        receipt = execute(args)
        self.assertEqual(receipt['status'], 'issued')
        self.assertEqual(receipt['commission'], 'CLI-1')
        self.assertTrue(receipt['audit_state']['issuable'])

    def test_kiln_demo_scenario_end_to_end(self):
        sample = Path(__file__).resolve().parents[1] / 'sample_data' / 'kiln_orders_demo.json'
        report = run_kiln_demo(sample)
        receipts = {item['commission']: item['receipt'] for item in report['results']}
        usual = receipts['DEMO-USUAL']
        self.assertEqual(usual['status'], 'issued')
        self.assertEqual(usual['temperature'], 1200)
        deviate = receipts['DEMO-DEVIATE']
        self.assertEqual(deviate['temperature'], 1080)
        self.assertEqual(len(deviate['lines']), 3)
        self.assertEqual(deviate['tradeoff']['extra_types'], 1)
        over_cap = receipts['DEMO-OVER-CAP']
        self.assertEqual(over_cap['status'], 'rejected')
        self.assertIn('kiln-capacity-exceeded', over_cap['reasons'])
        concurrency = [receipts['DEMO-CONC-A']['status'], receipts['DEMO-CONC-B']['status']]
        self.assertCountEqual(concurrency, ['issued', 'rejected'])
        self.assertLessEqual(report['batch_stock']['BATCH-SHARED']['issued'],
                             report['batch_stock']['BATCH-SHARED']['stock'])
