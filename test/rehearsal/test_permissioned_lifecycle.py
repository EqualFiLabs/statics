"""Check venue integration bindings and receipt reconciliation without a fork."""

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"))
import permissioned_lifecycle as venue
import phase_two_runtime as runtime


def address(number):
    return f"0x{number:040x}"


def word(number):
    return f"0x{number % 2**256:064x}"


def log(emitter, signature, indexed, values):
    return {"address": emitter, "topics": [venue._hash(signature.encode()), *indexed],
            "data": "0x" + "".join(word(value)[2:] for value in values)}


class Permit2ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock()
        self.token, self.permit2, self.spender, self.payer = map(address, range(1, 5))
        self.amount, self.expiry = 100, 500
        self.run.call.return_value = [str(self.amount), str(self.expiry), "9"]
        self.token_read = call.scalar(self.token, "allowance(address,address)(uint256)", self.payer, self.permit2)
        self.permit_read = call.call(self.permit2, "allowance(address,address,address)(uint160,uint48,uint48)",
                                     self.payer, self.token, self.spender)
        self.permit_write = call.send(None, self.permit2,
                                      ("approve(address,address,uint160,uint48)", self.token, self.spender,
                                       self.amount, self.expiry), sender=self.payer)

    def approve(self):
        with patch.object(runtime, "data", side_effect=lambda signature, *args: (signature, *args)):
            runtime.Rehearsal.approve_permit2(self.run, self.token, self.permit2, self.spender, payer=self.payer,
                                            amount=self.amount, expiry=self.expiry)

    def test_fixed_unlimited_token_allowance_is_left_intact(self):
        self.run.scalar.return_value = str(runtime.MAX)
        self.approve()
        self.assertEqual(self.run.mock_calls, [self.token_read, self.permit_write, self.permit_read])

    def test_insufficient_token_allowance_sets_and_verifies_a_finite_allowance(self):
        self.run.scalar.side_effect = ["10", str(self.amount)]
        self.approve()
        self.assertEqual(self.run.mock_calls, [
            self.token_read,
            call.send(None, self.token, ("approve(address,uint256)", self.permit2, self.amount), sender=self.payer),
            self.token_read, self.permit_write, self.permit_read,
        ])

    def test_inadequate_token_readback_stops_before_granting_spender_allowance(self):
        self.run.scalar.side_effect = ["0", str(self.amount - 1)]
        with self.assertRaisesRegex(ValueError, "ERC-20 allowance"):
            self.approve()
        self.assertEqual(self.run.send.call_args.args[1], self.token)
        self.run.call.assert_not_called()

    def test_inexact_permit2_amount_or_expiry_fails(self):
        for amount, expiry in ((self.amount + 1, self.expiry), (self.amount, self.expiry - 1)):
            with self.subTest(amount=amount, expiry=expiry):
                self.run.scalar.return_value = str(self.amount)
                self.run.call.return_value = [str(amount), str(expiry), "9"]
                with self.assertRaisesRegex(ValueError, "Permit2 allowance or expiry"):
                    self.approve()


class PermissionedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock()
        self.run.diamond, self.run.alice, self.run.bob, self.run.statics, self.run.weth, self.run.state_view, self.run.pool_manager = (
            map(address, (1, 2, 3, 5, 4, 6, 18))
        )
        self.hook, self.router, self.posm, self.quoter, self.claims, self.permit2 = map(address, range(7, 13))
        self.creator, self.successor, self.controller = map(address, range(13, 16))
        self.pool = word(31)
        self.run.pool_id.return_value = self.pool
        self.run.deadline.return_value = 500
        self.run.call.return_value = [self.hook, self.router, self.posm, self.quoter, True]
        bindings = {
            (self.router, "permit2()(address)"): self.permit2,
            (self.posm, "permit2()(address)"): self.permit2,
            (self.posm, "positionClaims()(address)"): self.claims,
            (self.claims, "positionManager()(address)"): self.posm,
            (self.hook, "trustedPeriphery(address)(bool)", self.router): True,
            (self.hook, "trustedPeriphery(address)(bool)", self.posm): True,
            (self.run.diamond, "rewardRestricted(address)(bool)", self.run.statics): False,
            (self.run.diamond, "rewardRestricted(address)(bool)", self.run.weth): False,
        }
        for contract in (self.router, self.posm, self.claims):
            bindings[(contract, "poolManager()(address)")] = self.run.pool_manager
            bindings[(contract, "permissionedHook()(address)")] = self.hook
        self.run.scalar.side_effect = lambda *args: bindings[args]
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
        self.assertEqual(lifecycle.updated_terms[1], 2)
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
        revoked_quote = [*quote[:3], word(26)]
        self.run.scalar.side_effect = [False, False, True, quote, revoked_quote, True, True, initial, invalidated]
        with (
            patch.object(lifecycle, "create_controller", return_value=self.controller),
            patch.object(venue, "data", side_effect=lambda signature, *args: (signature, *args)),
            patch.object(venue, "_wallet", return_value="authorization") as wallet,
            patch.object(venue, "reject") as reject,
        ):
            self.assertEqual(lifecycle.open(), self.controller)
        self.assertEqual(wallet.call_args_list, [
            call("sign", 10, "--no-hash", word(26)), call("sign", 10, "--no-hash", word(25)),
        ])
        self.assertEqual(reject.call_args.args[1], "policy-venue-creation-nonce-denied")
        self.assertEqual(reject.call_args.args[2][0][8], 2)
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

    def swap_fixture(self, lifecycle, normalized):
        size, gross = venue.SWAP_SIZE, 90 * 10**15
        fee = gross * 60 // 10_000
        creator, staker = fee * 8000 // 10_000, fee * 1000 // 10_000
        treasury = fee - creator - staker
        weth, statics = self.run.weth, self.run.statics
        output = statics if normalized else weth
        input_token = weth if normalized else statics
        external = (size, gross) if normalized else (gross, size)
        flags = 5 if normalized else 4
        tick = -60
        packed = (-size << 128) | gross if normalized else (gross << 128) | (-size % 2**128)
        fees = (0, fee) if normalized else (fee, 0)
        normalized_out = staker - 100
        internal = (normalized_out, staker) if normalized else (0, 0)
        sequence = 2 if normalized else 1
        logs = [log(self.hook, venue.VENUE_FEE, [self.pool, word(int(output, 16))],
                    [gross, fee, creator, treasury, 0 if normalized else staker, 0])]
        if normalized:
            logs += [
                log(self.hook, venue.NORMALIZED, [self.pool, word(int(statics, 16)), word(int(weth, 16))],
                    [staker, normalized_out]),
                log(self.run.diamond, venue.MARKET_SWAP, [self.pool, word(1)],
                    [(normalized_out << 128) | (-staker % 2**128), 0, tick, 3000, 12]),
            ]
        logs.append(log(self.run.diamond, venue.MARKET_SWAP, [self.pool, word(sequence)],
                        [packed, fees[0] | (fees[1] << 128), tick, 3000, flags]))
        after = list(map(str, [*external, *internal, *fees, 1, int(normalized), sequence, 0, 10, tick, 3000, flags, 0]))
        reads = [str(size), "0", ["0"] * 15, "0", "4", "7", "0", str(gross - fee),
                 str(creator), str(creator + 4), str(treasury + 7), after]
        self.run.call.return_value = [str(venue.Q96), str(tick), "0", "3000"]
        return input_token, normalized_out if normalized else 0, logs, reads

    def test_swap_checks_wallet_fee_liability_and_canonical_market(self):
        lifecycle = self.lifecycle()
        for normalized in (False, True):
            with self.subTest(normalized=normalized):
                input_token, received, logs, reads = self.swap_fixture(lifecycle, normalized)
                self.run.scalar.side_effect = reads
                self.run.send.return_value = {"logs": logs}
                with patch.object(venue, "data", side_effect=lambda signature, *args: (signature, *args)):
                    self.assertEqual(lifecycle.swap("swap-after", lifecycle.updated_terms, input_token), received)
                self.run.send.assert_called_with(
                    "venue-swap-after", self.router,
                    (venue.SWAP, (lifecycle.key, normalized, venue.SWAP_SIZE, 1, "0x"), 500), sender=self.run.bob)

    def test_normalized_swap_rejects_incorrect_market_totals_and_order(self):
        lifecycle = self.lifecycle()
        input_token, _, logs, reads = self.swap_fixture(lifecycle, True)
        volume_drift = [*reads[-1][:2], "0", *reads[-1][3:]]
        for statements, market in ((logs, volume_drift), ([*logs[:2], logs[3], logs[2]], reads[-1])):
            with self.subTest(statements=statements):
                self.run.scalar.side_effect = [*reads[:-1], market]
                self.run.send.return_value = {"logs": statements}
                with (
                    patch.object(venue, "data", side_effect=lambda signature, *args: (signature, *args)),
                    self.assertRaisesRegex(ValueError, "canonical venue market"),
                ):
                    lifecycle.swap("swap-normalized", lifecycle.updated_terms, input_token)

    def test_normalized_swap_requires_increased_funded_and_claimable_weth(self):
        lifecycle = self.lifecycle()
        initial = (50, [0] * 5 + [20], 8)
        settled = (57, [0] * 5 + [27], 8)
        for claimable in (10, 11):
            with (
                self.subTest(claimable=claimable),
                patch.object(lifecycle, "permit"),
                patch.object(lifecycle, "send"),
                patch.object(lifecycle, "view", side_effect=[*initial, *settled]),
                patch.object(lifecycle, "pending_weth", side_effect=[10, claimable]),
                patch.object(lifecycle, "swap", return_value=7),
            ):
                if claimable == 10:
                    with self.assertRaisesRegex(ValueError, "funded and claimable"):
                        lifecycle.normalize_reward()
                else:
                    lifecycle.normalize_reward()

    def test_rollback_market_checkpoint_preserves_only_persisted_values(self):
        lifecycle = self.lifecycle()
        start = {"hash": word(20), "timestamp": hex(31)}
        successor = {"hash": word(21), "timestamp": hex(32)}
        for tick in (972, -972, 0):
            persisted = (1, 2, 3, 4, 5, 6, 7, 8, 9, 88, 10, tick, 3000, 4, 0)
            before = (*persisted[:9], persisted[9] + 21 * tick, *persisted[10:])
            after = (*persisted[:9], persisted[9] + 22 * tick, *persisted[10:])
            changed_integral = (*after[:9], after[9] + 1, *after[10:])
            advance_sequence = (*after[:8], after[8] + 1, *after[9:])
            with self.subTest(tick=tick), patch.object(
                lifecycle, "view", side_effect=(before, after, changed_integral, advance_sequence),
            ):
                self.run.rpc.side_effect = [start] * 2 + [successor] * 6
                self.assertEqual(lifecycle.market_checkpoint(), persisted)
                self.assertEqual(lifecycle.market_checkpoint(), persisted)
                self.assertNotEqual(lifecycle.market_checkpoint(), persisted)
                self.assertNotEqual(lifecycle.market_checkpoint(), persisted)

    def test_rollback_market_checkpoint_requires_stable_head_and_honors_uninitialized_tape(self):
        lifecycle = self.lifecycle()
        market = (0, 0, 0, 0, 0, 0, 0, 0, 0, 88, 10, -972, 3000, 4, 0)
        start = {"hash": word(20), "timestamp": hex(31)}
        successor = {"hash": word(21), "timestamp": hex(32)}
        self.run.rpc.side_effect = [start, start, start, successor]
        with patch.object(lifecycle, "view", return_value=market):
            self.assertEqual(lifecycle.market_checkpoint(), market)
            with self.assertRaisesRegex(ValueError, "market view crossed a block boundary"):
                lifecycle.market_checkpoint()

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
                      self.run.bob, 3 * venue.SWAP_SIZE),
            call.permit(self.run.statics, lifecycle.router, self.run.bob, 3 * venue.SWAP_SIZE),
            call.check_router_permissions(),
            call.swap("swap-before", venue.INITIAL_TERMS, self.run.statics), call.handover(self.controller),
            call.swap("swap-after", lifecycle.updated_terms, self.run.statics), call.normalize_reward(),
            call.exit(replacement),
        ])


if __name__ == "__main__":
    unittest.main()
