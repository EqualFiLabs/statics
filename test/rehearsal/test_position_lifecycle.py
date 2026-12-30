"""Exercise handover checks against decoded responses without starting a fork."""

from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
import position_lifecycle as lifecycle


def address(number):
    return f"0x{number:040x}"


MAIN = 4
POOL = "0x" + "ab" * 32
FEE = 17
# ABI-encoded LibPosition keys for the fixture Diamond and pool.
FUNDED_LEGS = {
    "staking": "0x41a514b2173a19d01dc7635249e5d92ff1abe048723df0ffe1a494b622301824",
    "lp": "0x4157a557be60cac41d40d390db8ff472ac71cbb2ad383948dea0fe5ffd1cc3d1",
    "gauge.allocator": "0xab79005651ffa5ee3b0e5a5989c1aa9ee7035b4c3ac18c5e5122519f026a03e6",
}
UNKNOWN_LEG = "0x" + "00" * 32


class HandoverRun:
    diamond, alice, bob, liquidator, weth, statics, hook, manager, posm, treasury = map(address, range(1, 11))
    key = (weth, statics, 3000, 60, hook)

    def __init__(self, defect=None):
        self.defect = defect
        self.owners = {1: self.alice, 2: self.alice, 3: self.bob, MAIN: self.alice}
        self.token_approval = lifecycle.ZERO
        self.operator_approval = False
        self.royalty = (self.treasury, 321)
        self.transactions = []
        self.pages = []

    def scalar(self, address, signature, *args):
        return self.call(address, signature, *args)[0]

    def call(self, target, signature, *args):
        name = signature.split("(", 1)[0]
        moved = self.owners[MAIN] == self.bob
        if name == "ownerOf":
            if target == self.posm:
                return [self.manager]
            return [self.owners[int(args[0])]]
        if name == "balanceOf":
            self.assert_diamond(target)
            balance = sum(owner == args[0] for owner in self.owners.values())
            return [str(balance + (moved and self.defect == "nft-balance"))]
        if name == "activeLegCount":
            self.assert_diamond(target)
            return ["2" if moved and self.defect == "leg-count" else "3"]
        if name == "isLegActive":
            self.assert_diamond(target)
            position, leg = args
            if position != MAIN:
                raise AssertionError("checked an unrelated position's leg")
            if moved and self.defect == "inactive-lp" and leg == FUNDED_LEGS["lp"]:
                return [False]
            if moved and self.defect == "unknown-leg" and leg == UNKNOWN_LEG:
                return [True]
            return [leg in FUNDED_LEGS.values()]
        if name in ("positionsOfOwner", "positionCount"):
            positions = sorted(str(token) for token, owner in self.owners.items() if owner == args[0])
            if name == "positionCount":
                return [str(len(positions))]
            account, cursor, limit = args
            self.pages.append((account, cursor, limit))
            return self.page(positions, cursor, limit)
        if name in ("globalRewardAssetsOfPosition", "positionGaugeAllocatorPools", "positionGaugePools"):
            _, cursor, limit = args
            if self.defect == "reward-cursor" and name == "globalRewardAssetsOfPosition" and cursor == 0:
                return [[self.weth], "0"]
            return self.page([self.weth, self.statics] if name == "globalRewardAssetsOfPosition" else [POOL],
                             cursor, limit)
        if name == "isApprovedForAll":
            return [args == (self.alice, self.liquidator) and self.operator_approval]
        if name == "royaltyInfo":
            return [self.royalty[0], str(args[1] * self.royalty[1] // 10_000)]
        return {
            "protocolPool": [[POOL, [self.weth, self.statics, "3000", "60", self.hook]]],
            "protocolPoolCreator": [self.bob if moved and self.defect == "creator" else self.alice],
            "name": ["Statics Position"], "symbol": ["STXPOS"],
            "tokenURI": ["data:application/json;base64,e30="],
            "positionState": [[True, "20", "3", "0"]],
            "positionInitializing": [False], "isPositionClosable": [False], "locked": [False],
            "positionCreationFee": [str(FEE)], "nextPositionId": [str(max(self.owners) + 1)],
            "getApproved": [self.token_approval], "positionRoyalty": [self.royalty[0], str(self.royalty[1])],
            "stakePosition": [["1000", "10000", "0", "2"]], "positionPortfolioCounts": [["2", "0", "0"]],
            "positionRewardAssets": [[self.weth, self.statics]], "isRewardAssetOptedIn": [True],
            "rewardSelection": [[True, "1000", "1000", "0", "0", "0"]],
            "pendingRewards": [["16" if moved and self.defect == "global-reward" else "17", "31"]],
            "gaugePositionAllocations": ["50", "1000", [[POOL, "1000", POOL]], "1000"],
            "lpLeg": [[self.manager, "19", "-1200", "1200", "899" if moved and self.defect == "liquidity" else "900",
                       ["1"] * 5, ["2"] * 5, ["3"] * 5]],
            "positionManager": [self.posm],
            "previewLpRewards": [["2", [self.statics, self.weth] + [lifecycle.ZERO] * 3,
                                  ["60" if moved and self.defect == "statics-lp" else "61",
                                   "52" if moved else "51", "0", "0", "0"]]],
            "previewGaugeAllocatorRewards": [[["1", self.weth, "1000",
                                               "40" if moved and self.defect == "allocator" else "41"]]],
            "previewNativeLpFees": ["43", "47"],
        }[name]

    def assert_diamond(self, target):
        if target != self.diamond:
            raise AssertionError("queried a PositionNFT view outside the Diamond")

    @staticmethod
    def page(values, cursor, limit):
        return [values[cursor:cursor + limit], str(min(cursor + limit, len(values)))]

    def send(self, label, target, payload, sender, value=0):
        signature, args = payload
        self.transactions.append((label, target, signature, args, sender, value))
        if signature == "createPosition(address)":
            self.owners[max(self.owners) + 1] = args[0]
        elif signature == "setApprovalForAll(address,bool)":
            self.operator_approval = args[1]
        elif signature == "approve(address,uint256)":
            self.token_approval = args[0]
        elif signature.startswith(("safeTransferFrom(", "transferFrom(")):
            _, recipient, token_id, *_ = args
            self.owners[token_id] = recipient
            if token_id == MAIN and self.defect != "approval":
                self.token_approval = lifecycle.ZERO

    def deadline(self):
        return 99999

    def govern(self, label, signature, receiver, bps):
        self.transactions.append((label, self.diamond, signature, (receiver, bps), "safe", 0))
        self.royalty = (receiver if bps else lifecycle.ZERO, bps)


class PositionHandoverTests(TestCase):
    def setUp(self):
        encoder = patch.object(lifecycle, "data", side_effect=lambda signature, *args: (signature, args))
        encoder.start()
        self.addCleanup(encoder.stop)
        rejection = patch.object(lifecycle, "reject")
        self.reject = rejection.start()
        self.addCleanup(rejection.stop)

    def test_moves_three_positions_and_preserves_economics(self):
        run = HandoverRun()
        lifecycle.handover(run, MAIN, POOL, run.key)
        transactions = {row[0]: row[1:] for row in run.transactions}
        self.assertEqual(tuple(row[0] for row in run.transactions), lifecycle.HANDOVER)
        self.assertEqual(transactions["position-live-transfer"], (
            run.diamond, "transferFrom(address,address,uint256)", (run.alice, run.bob, MAIN), run.liquidator, 0))
        self.assertEqual(transactions["position-safe-transfer"], (
            run.diamond, "safeTransferFrom(address,address,uint256)", (run.alice, run.bob, 5), run.liquidator, 0))
        self.assertEqual(transactions["position-safe-transfer-data"], (
            run.diamond, "safeTransferFrom(address,address,uint256,bytes)", (run.alice, run.bob, 6, "0x73746174696373"),
            run.alice, 0))
        self.assertTrue(all(transactions[f"position-create-empty-{suffix}"][-1] == FEE for suffix in ("a", "b")))
        self.assertEqual(run.owners, {1: run.alice, 2: run.alice, 3: run.bob, MAIN: run.bob, 5: run.bob, 6: run.bob})
        self.assertIn((run.alice, 3, 1), run.pages)
        self.assertIn((run.bob, 4, 1), run.pages)
        self.assertEqual(run.token_approval, lifecycle.ZERO)
        self.assertFalse(run.operator_approval)
        self.assertEqual(run.royalty, (run.treasury, 321))
        self.assertEqual([(item.args[1], item.args[3]) for item in self.reject.call_args_list], [
            ("policy-position-royalty-over-limit", (1001, 1000)),
            ("policy-position-former-owner-denied", (MAIN, run.alice)),
            ("policy-position-former-operator-denied", (MAIN, run.liquidator)),
        ])

    def test_rejects_lost_approval_clearance_or_economic_state(self):
        for defect, message in (
            ("approval", "retained operator approval"), ("global-reward", "reward state changed"),
            ("liquidity", "managed liquidity or reward state changed"), ("allocator", "accrued rewards fell"),
            ("creator", "changed pool creator"),
        ):
            with self.subTest(defect=defect):
                run = HandoverRun(defect)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.handover(run, MAIN, POOL, run.key)

    def test_rejects_falling_statics_lp_rewards_with_weth_rewards_intact(self):
        run = HandoverRun("statics-lp")
        with self.assertRaisesRegex(ValueError, "position accrued rewards fell"):
            lifecycle.handover(run, MAIN, POOL, run.key)

    def test_rejects_nft_balance_and_funded_leg_drift(self):
        for defect, message in (
            ("nft-balance", "ERC-721 balance differs from the position owner index"),
            ("leg-count", "funded position active-leg count differs"),
            ("inactive-lp", "funded position leg is inactive: lp"),
            ("unknown-leg", "unknown funded position leg is active"),
        ):
            with self.subTest(defect=defect):
                run = HandoverRun(defect)
                with self.assertRaisesRegex(ValueError, message):
                    lifecycle.handover(run, MAIN, POOL, run.key)

    def test_rejects_nonadvancing_reward_pagination(self):
        run = HandoverRun("reward-cursor")
        with self.assertRaisesRegex(ValueError, "invalid pagination for globalRewardAssetsOfPosition"):
            lifecycle.handover(run, MAIN, POOL, run.key)
