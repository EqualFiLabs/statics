"""Offline regressions for composition observations and reconciliation."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from eth_abi import encode

HELPERS = Path(__file__).resolve().parents[2] / "scripts/phase-one-rehearsal/helpers"
sys.path.insert(0, str(HELPERS))
import credit_composition_lifecycle as composition


def address(number):
    return f"0x{number:040x}"


def log(address_, signature, indexed, fields, values):
    return {
        "address": address_,
        "topics": ["0x" + composition.keccak(signature.encode()).hex(), *map(composition._word, indexed)],
        "data": "0x" + encode(fields, values).hex(),
    }


class CreditCompositionTest(unittest.TestCase):
    def setUp(self):
        self.core, self.actor, self.manager, self.asset, self.second = map(address, range(1, 6))
        self.run = SimpleNamespace(
            diamond=self.core, candidate=dict(actor=self.actor, manager=self.manager, maxAssets=[self.asset, self.second]),
            assets=[], pools={}, identities=[], baskets=[], required={}, send=Mock(), scalar=Mock(return_value="fees"),
        )
        self.cycle = composition.CreditComposition(self.run)

    def test_isolated_lifecycle_tracks_new_fixtures_in_shared_evidence_only(self):
        self.cycle.run.baskets.append((12, address(8)))
        self.cycle.run.required["composition-case"] = {"status": "0x1"}
        self.assertEqual(self.run.assets, [])
        self.assertEqual(self.run.baskets, [])
        self.assertEqual(self.cycle.run.assets, [self.asset, self.second])
        self.assertIn("composition-case", self.run.required)

    def test_borrow_quote_floors_gross_principal_and_rounds_up_in_kind_fees(self):
        self.assertEqual(composition.liquidity_draw_amounts(1003, (composition.UNIT, composition.UNIT // 2)),
                         ((952, 476), (10, 5), (942, 471)))
        self.assertEqual(composition.ceil_bps(composition.UNIT + 1, 17), 1_700_000_000_000_001)

    def test_flash_requires_principal_repayment_and_matching_fee_reserves(self):
        principal, fee = 101, 3
        receipt = {
            "logs": [
                log(self.asset, "Transfer(address,address,uint256)", (self.core, self.actor), ("uint256",), (principal,)),
                log(self.asset, "Transfer(address,address,uint256)", (self.actor, self.core), ("uint256",), (principal + fee,)),
                log(self.core, "GlobalFeeAccrued(address,uint256,uint256,uint256,uint256)", (self.asset,),
                    ("uint256",) * 4, (fee, 1, 2, 100)),
            ],
        }
        self.run.send.return_value = receipt
        self.cycle.balance = Mock(return_value=0)
        self.cycle.num = Mock(return_value=0)
        quotes = [(self.asset, principal, fee)]
        self.cycle.flash_book = Mock(side_effect=[(1_000, 990, 90, 80), (1_003, 993, 93, 82)])
        with patch.object(composition, "data", return_value="0x12345678"):
            self.assertEqual(self.cycle.execute_flash("flash-single", composition.ASSET_FLASH, (self.asset, principal), quotes),
                             receipt)
            self.cycle.flash_book = Mock(side_effect=[(1_000, 990, 90, 80), (1_003, 993, 92, 82)])
            with self.assertRaisesRegex(ValueError, "does not reconcile"):
                self.cycle.execute_flash("flash-single", composition.ASSET_FLASH, (self.asset, principal), quotes)
            self.cycle.flash_book = Mock(side_effect=[(1_000, 990, 90, 80)])
            receipt["logs"][1]["data"] = "0x" + encode(["uint256"], (principal,)).hex()
            with self.assertRaisesRegex(ValueError, "missing exact composition token transfer"):
                self.cycle.execute_flash("flash-single", composition.ASSET_FLASH, (self.asset, principal), quotes)

    def test_basket_flash_requires_earlier_repayment_then_exact_last_shortfall(self):
        basket = 12
        quotes = [(self.asset, 101, 3), (self.second, 60, 2)]
        error = composition.data(composition.FLASH_SHORTFALL, self.actor, 60, 62)
        callback = dict(type="CALL", to=self.actor, **{"from": self.core}, input=composition.data(
            composition.FLASH_CALLBACK, self.actor, basket, [self.asset, self.second], [101, 60], [3, 2], "0x"))
        first = dict(type="CALL", to=self.asset, **{"from": self.core}, output=composition._word(1),
                     input=composition.data(composition.TRANSFER_FROM, self.actor, self.core, 104))
        last = dict(type="CALL", to=self.second, **{"from": self.core}, error="execution reverted", output=error,
                    input=composition.data(composition.TRANSFER_FROM, self.actor, self.core, 62))

        def check(*progress):
            frame = {"error": "execution reverted", "calls": [{"type": "DELEGATECALL", "calls": list(progress)}]}
            composition.check_flash_repayment_progress(frame, self.core, self.actor, basket, quotes, error)

        check(callback, first, last)
        for progress, message in (
            ((first, callback, last), "did not complete its repayment callback"),
            ((callback, first | {"output": composition._word(0)}, last), "did not complete successfully"),
            ((callback, first, last | {"output": "0xdeadbeef"}), "exact shortfall"),
            ((callback, first, last | {"error": ""}), "exact shortfall"),
            ((callback, first, last | {"input": first["input"]}), "wrong ordered basket flash repayment"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                check(*progress)

    def test_restricted_settlement_evidence_requires_authenticated_successful_call(self):
        payload = "0x12345678" + "ab" * 32
        genuine = {"type": "CALL", "to": self.core, "from": self.actor, "input": payload}
        trace = {"calls": [
            {**genuine, "type": "DELEGATECALL"}, {**genuine, "from": self.manager},
            {**genuine, "error": "execution reverted"}, {"error": "rolled back", "calls": [genuine]}, genuine,
        ]}
        with patch.object(composition, "selector", return_value=payload[:10]):
            self.assertEqual(composition._complete_calls(trace, self.core, self.actor, "settlement()"), [genuine])
            trace["error"] = "rolled back"
            self.assertEqual(composition._complete_calls(trace, self.core, self.actor, "settlement()"), [])
