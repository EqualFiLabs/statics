"""Check venue integration bindings and receipt reconciliation without a fork."""

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))
import permissioned_lifecycle as venue


def address(number):
    return f"0x{number:040x}"


def word(number):
    return f"0x{number % 2**256:064x}"


def log(emitter, signature, indexed, values):
    return {"address": emitter, "topics": [venue._hash(signature.encode()), *indexed],
            "data": "0x" + "".join(word(value)[2:] for value in values)}


class PermissionedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock()
        self.run.diamond, self.run.alice, self.run.bob, self.run.statics, self.run.weth, self.run.state_view = (
            map(address, range(1, 7))
        )
        self.hook, self.router, self.posm, self.quoter, self.claims, self.permit2 = map(address, range(7, 13))
        self.creator, self.successor, self.controller = map(address, range(13, 16))
        self.pool = word(31)
        self.run.pool_id.return_value = self.pool
        self.run.deadline.return_value = 500
        self.run.call.return_value = [self.hook, self.router, self.posm, self.quoter, True]
        self.run.scalar.side_effect = {
            (self.router, "permit2()(address)"): self.permit2,
            (self.posm, "permit2()(address)"): self.permit2,
            (self.posm, "positionClaims()(address)"): self.claims,
            (self.claims, "positionManager()(address)"): self.posm,
        }.__getitem__
        scalar = self.run.scalar.side_effect
        self.run.scalar.side_effect = lambda *args: scalar(args)
        self.run.code.return_value = "0x1122"

    def lifecycle(self):
        runtime_hash = venue._hash(bytes.fromhex(self.run.code.return_value[2:]))
        with (
            patch.object(venue, "_wallet", side_effect=[self.creator, self.successor]),
            patch.object(venue, "VENUE_FACTORY_HASH", runtime_hash),
        ):
            return venue.Venue(self.run)

    def test_claims_bind_to_position_manager_and_quoter_is_never_used_for_claims(self):
        lifecycle = self.lifecycle()
        self.assertEqual(lifecycle.claims, self.claims)
        self.assertEqual(lifecycle.permit2, self.permit2)
        self.assertNotIn(self.quoter, [entry.args[0] for entry in self.run.scalar.call_args_list])
        self.run.code.assert_any_call(venue.VENUE_FACTORY)

    def test_unknown_factory_runtime_fails_before_funding_or_authorization(self):
        with patch.object(venue, "_wallet", side_effect=[self.creator, self.successor]):
            with self.assertRaisesRegex(ValueError, "factory runtime"):
                venue.Venue(self.run)
        self.run.send.assert_not_called()
        self.run.govern.assert_not_called()

    def test_open_invalidates_unused_nonce_and_consumes_creation_nonce_through_safe(self):
        lifecycle = self.lifecycle()
        quote = [[*lifecycle.assets, "3000", "60", self.hook], self.pool, str(venue.Q96), word(25)]
        initial = [self.pool, quote[0], self.creator, self.controller, False, "0", ["50", "0", ["8000", "1000", "1000", "0"]]]
        invalidated = [*initial[:5], "1", initial[6]]
        self.run.scalar.side_effect = [False, False, True, quote, True, True, initial, invalidated]
        with (
            patch.object(lifecycle, "create_controller", return_value=self.controller),
            patch.object(venue, "data", side_effect=lambda signature, *args: (signature, *args)),
            patch.object(venue, "_wallet", return_value="authorization") as wallet,
        ):
            self.assertEqual(lifecycle.open(), self.controller)
        wallet.assert_called_once_with("sign", 10, "--no-hash", word(25))
        self.assertEqual(self.run.send.call_args_list, [
            call("venue-creation-nonce-invalidate", self.run.diamond,
                 ("invalidatePermissionedAuthorizationNonce(uint256)", 2), sender=self.creator),
            call("venue-configuration-nonce-invalidate", self.run.diamond,
                 ("invalidatePermissionedConfigurationNonce(bytes32,uint256)", self.pool, 0),
                 sender=self.creator),
        ])
        args = self.run.govern.call_args.args
        self.assertEqual(args[:2], ("venue-create", f"createPermissionedPool({venue.PARAMS},bytes)"))
        self.assertEqual(args[2][6:9], (self.controller, venue.INITIAL_TERMS, 1))
        self.assertEqual(args[-1], "authorization")

    def test_swap_checks_wallet_fee_liability_and_canonical_market(self):
        lifecycle = self.lifecycle()
        size, gross = venue.SWAP_SIZE, 90 * 10**15
        fee = gross * 60 // 10_000
        creator_fee = fee * 8000 // 10_000
        trader = self.run.bob
        tick = -60
        packed = (-size << 128) | gross
        topics = [self.pool, word(int(self.run.weth, 16))]
        logs = [
            log(self.hook, venue.VENUE_FEE, topics, [gross, fee, creator_fee, fee - creator_fee, 0, 0]),
            log(self.run.diamond, venue.MARKET_SWAP, [self.pool, word(1)], [packed, fee << 128, tick, 3000, 5]),
        ]
        initial = ["0"] * 15
        after = list(map(str, [size, gross, 0, 0, 0, fee, 1, 0, 1, 0, 10, tick, 3000, 5, 0]))
        for observed, message in ((after, None), ([*after[:8], "2", *after[9:]], "expected one"),
                                  ([*after[:4], "1", *after[5:]], "canonical venue market")):
            with self.subTest(market=observed):
                reads = [str(size), "0", initial, "0", "4", "0", str(gross - fee),
                         str(creator_fee), str(creator_fee + 4), observed]
                self.run.scalar.side_effect = reads
                self.run.call.return_value = [str(venue.Q96), str(tick), "0", "3000"]
                self.run.send.return_value = {"logs": logs}
                with patch.object(venue, "data", side_effect=lambda signature, *args: (signature, *args)):
                    if message is None:
                        lifecycle.swap("swap-after", venue.UPDATED_TERMS)
                    else:
                        with self.assertRaisesRegex(ValueError, message):
                            lifecycle.swap("swap-after", venue.UPDATED_TERMS)
                self.run.send.assert_called_with(
                    "venue-swap-after", self.router,
                    (venue.SWAP, (lifecycle.key, True, size, 1, "0x"), 500), sender=trader)

    def test_exercise_preserves_order_and_one_pool(self):
        lifecycle = Mock(creator=self.creator, trader=self.run.bob, lp=self.run.alice)
        lifecycle.open.return_value = self.controller
        replacement = address(17)
        lifecycle.handover.return_value = replacement
        with patch.object(venue, "Venue", return_value=lifecycle):
            venue.exercise(SimpleNamespace(statics=self.run.statics))
        self.assertEqual(lifecycle.mock_calls, [
            call.open(), call.permissions(self.controller, self.creator, "permissions"), call.mint(),
            call.send(None, self.run.statics, self.run.alice, "transfer(address,uint256)",
                      self.run.bob, 2 * venue.SWAP_SIZE),
            call.permit(self.run.statics, lifecycle.router, self.run.bob, 2 * venue.SWAP_SIZE),
            call.swap("swap-before", venue.INITIAL_TERMS), call.handover(self.controller),
            call.swap("swap-after", venue.UPDATED_TERMS), call.exit(replacement),
        ])


if __name__ == "__main__":
    unittest.main()
