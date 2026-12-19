import json
import tempfile
import unittest
from pathlib import Path

from wallet_cases.accounting import (
    CREATOR_ACCRUED,
    DUST_ROUTED,
    REVENUE_SETTLED,
    REWARD_CLAIMED,
    REWARD_INDEXED,
    TRANSFER,
    reconcile,
)


def address(value):
    return f"0x{value:040x}"


def word(value):
    if isinstance(value, str):
        value = int(value, 16)
    return f"{value:064x}"


def event(emitter, signature, indexed, values):
    return {
        "address": emitter,
        "topics": [signature, *("0x" + word(value) for value in indexed)],
        "data": "0x" + "".join(word(value) for value in values),
    }


class WalletAccountingTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.core = address(30)
        self.ledger = address(31)
        self.assets = [address(index) for index in range(1, 18)]
        self.share = self.assets[-1]
        self.opening = {
            "core": self.core,
            "ledger": self.ledger,
            "share": self.share,
            "balances": {
                asset: {"openingReserve": 2, "openingEntitled": 2, "openingDust": 0}
                for asset in self.assets
            },
        }
        self.report = {
            "receipts": 3,
            "events": {"accepted": 17, "payouts": 17, "dust": 17},
            "unpaid": 0,
            "settled": {self.share: 3},
            "systemShares": {
                "core": 10,
                "reserved": 10,
                "totalCreatorRevenue": 3,
                "fundedGlobalRewards": 7,
                "treasury": 7,
                "pool": 100,
                "supply": 110,
            },
        }
        self.funding = [event(self.ledger, REWARD_INDEXED, (asset,), (3, 1)) for asset in self.assets]
        self.funding.extend(
            [
                event(self.core, REVENUE_SETTLED, (0, self.share, address(32)), (14, 2)),
                event(self.core, CREATOR_ACCRUED, (0, address(33), self.share), (3,)),
            ]
        )
        self.claims = []
        for index, asset in enumerate(self.assets):
            payee = address(40 + index % 6)
            self.claims.extend(
                [
                    event(asset, TRANSFER, (self.core, payee), (4,)),
                    event(self.core, REWARD_CLAIMED, (0, asset, payee), (4,)),
                ]
            )
        self.dust = [event(self.core, DUST_ROUTED, (0, asset), (1,)) for asset in self.assets]

    def reconcile(self):
        for sequence, (kind, logs) in enumerate(
            [
                ("settle-share", self.funding),
                ("claim-batch", self.claims),
                ("cleanup", self.dust),
            ],
            start=1,
        ):
            receipt = {"kind": kind, "receipt": {"logs": logs}}
            (self.directory / f"{sequence:05}.json").write_text(json.dumps(receipt))
        return reconcile(self.directory, self.opening, self.report)

    def test_reconciles_all_17_legs_and_share_fee_custody(self):
        self.opening["core"] = "0x" + self.core[2:].upper()
        self.opening["share"] = "0x" + self.share[2:].upper()
        self.funding.append(event(address(99), REWARD_INDEXED, (self.share,), (100, 2)))
        self.claims.insert(0, event(self.assets[0], TRANSFER, (address(99), address(40)), (100,)))

        self.assertEqual(
            self.reconcile(),
            {
                asset: {"opening": 2, "indexed": 3, "paid": 4, "treasuryDust": 1, "closing": 0}
                for asset in self.assets
            },
        )

    def test_rejects_missing_payout_transfer(self):
        self.claims.pop(0)
        with self.assertRaisesRegex(ValueError, "payout and ERC-20 transfers differ"):
            self.reconcile()

    def test_rejects_duplicate_payout_transfer(self):
        self.claims.append(self.claims[0])
        with self.assertRaisesRegex(ValueError, "payout and ERC-20 transfers differ"):
            self.reconcile()

    def test_rejects_payout_transfer_to_wrong_payee(self):
        self.claims[0]["topics"][2] = "0x" + word(address(41))
        with self.assertRaisesRegex(ValueError, "payout and ERC-20 transfers differ"):
            self.reconcile()

    def test_rejects_invalid_opening_reserve(self):
        self.opening["balances"][self.assets[0]]["openingEntitled"] = 1
        with self.assertRaisesRegex(ValueError, "Invalid opening reward reserve"):
            self.reconcile()

    def test_rejects_short_asset_set(self):
        del self.opening["balances"][self.assets[0]]
        with self.assertRaisesRegex(ValueError, "Expected 17 distinct reward assets"):
            self.reconcile()

    def test_rejects_receipt_count_mismatch(self):
        self.report["receipts"] = 4
        with self.assertRaisesRegex(ValueError, "Receipt count mismatch"):
            self.reconcile()

    def test_rejects_report_event_count_mismatch(self):
        self.report["events"]["accepted"] -= 1
        with self.assertRaisesRegex(ValueError, "Reward event counts differ"):
            self.reconcile()

    def test_rejects_reserve_overdraw(self):
        self.dust[0]["data"] = "0x" + word(2)
        with self.assertRaisesRegex(ValueError, "Invalid reward reserve debit"):
            self.reconcile()

    def test_rejects_nonzero_closing_reserve(self):
        self.dust.pop(0)
        self.report["events"]["dust"] -= 1
        with self.assertRaisesRegex(ValueError, "Nonzero closing reward reserve"):
            self.reconcile()

    def test_rejects_share_settlement_mismatch(self):
        self.funding[-2]["data"] = "0x" + word(15) + word(2)
        with self.assertRaisesRegex(ValueError, "Share fee settlement does not reconcile"):
            self.reconcile()

    def test_rejects_share_creator_accrual_mismatch(self):
        self.funding[-1]["data"] = "0x" + word(2)
        with self.assertRaisesRegex(ValueError, "Share fee creator accrual mismatch"):
            self.reconcile()

    def test_rejects_share_supply_mismatch(self):
        self.report["systemShares"]["supply"] += 1
        with self.assertRaisesRegex(ValueError, "pool balances do not reconcile to supply"):
            self.reconcile()


if __name__ == "__main__":
    unittest.main()
