"""Check the exact ABI encoding used by the fork credit requests."""

from collections import Counter
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from eth_abi import decode, encode
from eth_utils import keccak
from wallet_cases import credit, market
from wallet_cases.model import ZT, ceil_div, credit_requirement
from packed_amounts import pack_amounts_hex
from phase_two_pin import CONVERSION_ROUTE, CREDIT_ARGUMENTS
from phase_two_runtime import ZERO, abi, command, data


class CreditPathsTest(TestCase):
    def setUp(self):
        manifest = json.loads((credit.execution.ROOT / "test/fixtures/basket-conversion/routes-16.json").read_text())
        self.quote = manifest["quote"]
        self.paths = [
            ([self.quote, row["token"]], [
                market.pool_key(self.quote, row["token"], row["fee"], row["tickSpacing"], ZERO)
            ], ["0x"])
            for row in manifest["routes"]
        ]
        self.pool = "0x" + "01" * 32
        self.borrower = "0x" + "02" * 20
        self.model = credit.CreditScenarios.__new__(credit.CreditScenarios)
        self.model.run = Mock()
        self.model.views = Mock()
        self.model.core = "0x" + "03" * 20
        self.model.pool_manager = "0x" + "04" * 20
        self.model.basket_id = 0
        self.model.fixture = dict(conversionPool=self.pool, hook="0x" + "05" * 20, basketId=0)
        self.model.stamp = 100
        self.model.state, self.model.loans, self.model.effects, self.model.preset_routes = {}, {}, {}, {}
        self.model.last_receipt = {"transactionHash": "0x" + "06" * 32}
        self.model.bind_pools = Mock()
        self.model.financial = Mock(return_value={})
        self.model.synchronize = Mock()
        self.model.send = Mock(return_value={})
        self.model.settlement = Mock()

    def check_calldata(self, routes, limits, operation=1, preset=credit.NULL_HASH):
        window = self.model.stamp + 1 + 3600
        signature = credit.CREDIT_SIGNATURES[operation]
        encoded_paths = routes if preset == credit.NULL_HASH else []
        selected = tuple(100 if currencies else 0 for currencies, *_ in routes)
        self.model.assets = tuple(currencies[-1] if currencies else self.borrower for currencies, *_ in routes)
        self.model.healthy_amounts = Mock(return_value=selected)
        request = (window, 123, pack_amounts_hex(limits), "0x" + preset.hex(), encoded_paths)
        args = ((0, False, 0, pack_amounts_hex(selected), credit.MAX, "0x"),) if operation == 0 else (
            (7, pack_amounts_hex(selected)) if operation == 1 else (7,)
        )
        expected = data(signature, self.pool, *args, request)
        self.model.credit("test-credit", operation, self.borrower, 7,
                          paths=routes, limit=123, limits=limits, preset=preset, gross=selected)
        actual = self.model.send.call_args.args[3]
        self.assertEqual(actual, expected)
        return decode(CREDIT_ARGUMENTS[operation], bytes.fromhex(actual[10:]))[-1]

    def test_four_asset_fixture_supplies_lifecycle_eligibility_and_staker_claim_position(self):
        model = self.model
        run = model.run
        run.diamond, run.alice, run.pool_manager = model.core, self.borrower, model.pool_manager
        run.candidate = {
            "conversionZap": "0x" + "11" * 20,
            "conversionHook": "0x" + "12" * 20,
            "conversionRouter": "0x" + "13" * 20,
            "router": "0x" + "14" * 20,
        }
        run.reward_ledger.return_value = "0x" + "15" * 20
        run.deadline.return_value = 100
        eligibility = [True, True, False, True]
        run.scalar.side_effect = ["72", "0", True, "true", "false", True]
        share = "0x" + "16" * 20
        with (
            patch.object(market, "routes_from_fork", return_value=(self.paths, [], [])),
            patch.object(market, "create_basket", return_value=(0, share)),
            patch.object(market, "conversion", return_value=(None, self.pool)),
            patch.object(market, "fund_quote"),
        ):
            model.fixture = credit.fixture_for(run, 4)

        seeds = {
            label: decode(ZT, bytes.fromhex(calldata[10:]))[1]
            for (label, _, calldata), _ in run.send.call_args_list
            if label.startswith("credit-seed-")
        }
        bundle, = set(model.fixture["bundleAmounts"])
        increment = credit.U // bundle

        def recovery_burn(principal):
            penalty = ceil_div(principal * 500, 10_000)
            return (principal + penalty) * increment

        buyer_after_recovery = seeds["credit-seed-buyer"] - 3 * credit.U
        buyer_after_recovery -= recovery_burn(2 * bundle * 9_500 // 10_000)
        buyer_after_recovery -= recovery_burn(2 * bundle)
        ordinary_requirement = credit_requirement(bundle * 9_500 // 10_000)
        impaired_only_requirement = credit_requirement(bundle)
        peak_lock = max(3 * ordinary_requirement, 2 * ordinary_requirement + impaired_only_requirement) * increment
        self.assertGreaterEqual(buyer_after_recovery, peak_lock)
        self.assertLess(buyer_after_recovery - credit.U, peak_lock)

        model.assets = model.fixture["assets"]
        model.buyer, model.holder = model.fixture["buyer"], model.fixture["holder"]
        model.wallet = {model.buyer: (0, seeds["credit-seed-buyer"], 0, 90_000)}
        model.num = Mock(return_value=0)
        model.state = {
            ("creditPolicy",): credit.DEFAULT_CREDIT_FEE_SPLIT,
            **{("stakerEligible", asset): int(available) for asset, available in zip(model.assets, eligibility)},
        }
        model.credit = Mock(side_effect=RuntimeError("first borrow reached"))
        with self.assertRaisesRegex(RuntimeError, "first borrow reached"):
            model.lifecycle(4)
        model.credit.assert_called_once_with("quote-borrow", 0, model.buyer, 3 * credit.U)

        asset = model.assets[0]
        balance_key = ("balance", model.holder, asset)
        model.state[balance_key] = 100
        model.call = Mock(side_effect=["0x" + encode(["uint256[]"], [[7]]).hex(),
                                       "0x" + encode(["uint256[]"], [[0]]).hex()])
        model.send = Mock(side_effect=lambda *args: model.state.update({balance_key: 107}))
        model.claim_staker(model.holder, asset)
        self.assertEqual(model.call.call_args.args, (model.core, "pendingRewards(uint256,address[])", 72, (asset,)))
        self.assertEqual(decode(["uint256", "address[]", "address", "uint256[]"],
                                bytes.fromhex(model.send.call_args.args[3][10:])),
                         (72, (asset,), model.holder, (7,)))

    def test_tracks_lock_updates_from_diamond_and_basket_token_without_accepting_foreign_logs(self):
        model = self.model
        model.basket_id = 12
        model.share = "0x" + "f0" * 20
        model.ledger = "0x" + "f1" * 20
        model.recorded_locks = Counter()
        user = self.borrower
        wallet_topic = "0x" + encode(["address"], [user]).hex()
        topics = [credit.topic("WalletCreditLockChanged(uint256,address,uint256,uint256,uint256)"),
                  "0x" + encode(["uint256"], [12]).hex(), wallet_topic]

        def lock(emitter, previous, required):
            return dict(address=emitter, topics=topics,
                        data="0x" + encode(["uint256"] * 3, [previous, required, 0]).hex())

        model.apply_receipt(dict(logs=[
            dict(address=model.core, topics=[], data="0x"),
            lock(model.core, 0, 80), lock(model.share, 80, 50), lock(model.fixture["hook"], 50, 20),
        ]), "lock-update")
        self.assertEqual(model.recorded_locks[user], 50)
        with self.assertRaises(AssertionError):
            model.apply_receipt(dict(logs=[lock(model.share, 50, 60)]), "invalid-token-increase")

    def test_snapshot_reads_recorded_and_required_lock_for_fixture_basket(self):
        model = self.model
        model.basket_id = 12
        model.wallets = [self.borrower]
        model.share = "0x" + "f0" * 20
        model.ledger = "0x" + "f1" * 20
        model.quote = self.quote
        model.assets, model.reward_assets = [], [model.share]
        model.fixture.update(zap=model.core, router=model.core)
        model.batch = Mock(side_effect=RuntimeError("requests captured"))
        with self.assertRaisesRegex(RuntimeError, "requests captured"):
            model.snapshot()
        requests, = model.batch.call_args.args
        self.assertEqual(requests["requiredLock", self.borrower],
                         (model.core, data("requiredCreditLock(uint256,address)", 12, self.borrower)))
        self.assertEqual(requests["walletCredit", self.borrower],
                         (model.core, data("walletCredit(uint256,address)", 12, self.borrower)))

    def test_credit_inline_calldata_matches_cast_for_every_basket_size(self):
        zero = ([self.quote], [], [])
        for size in credit.SIZES:
            paths = [zero] if size == 1 else self.paths[:1] + [zero] if size == 2 else self.paths[:size]
            for operation in range(3):
                with self.subTest(size=size, operation=operation):
                    request = self.check_calldata(paths, [11] * size, operation)
                    self.assertEqual(len(request[-1]), size)

    def test_multihop_impaired_and_committed_routes_match_cast(self):
        first, second = (path[0][-1] for path in self.paths[:2])
        bridge = market.pool_key(first, second, 2257, 10, ZERO)
        deep = [*self.paths[:1], ([self.quote, first, second], [self.paths[0][1][0], bridge], ["0x", "0x1234"]),
                *self.paths[2:4]]
        self.assertEqual(self.check_calldata(deep, [11] * 4)[-1][1][-1], (b"", b"\x12\x34"))
        impaired = [*deep[:3], ([], [], [])]
        self.assertEqual(self.check_calldata(impaired, [11, 11, 11, 0])[-1][-1], ((), (), ()))

        encoded = command("cast", "abi-encode", "f(" + CONVERSION_ROUTE + "[])", abi(deep))
        commitment = keccak(bytes.fromhex(encoded[2:]))
        self.model.views.call.return_value = encoded
        for buying in (True, False):
            self.assertEqual(self.model.set_preset(buying, deep), commitment)
            safe_call = self.model.run.safe.call_args
            self.assertEqual(safe_call.kwargs["case_data"],
                             data("setPreset(bytes32,bool," + CONVERSION_ROUTE + "[])", self.pool, buying, deep))
        for operation in range(3):
            request = self.check_calldata(deep, [11] * 4, operation, commitment)
            self.assertEqual(request[-2:], (commitment, ()))
