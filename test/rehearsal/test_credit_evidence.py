"""Credit release evidence must bind the operation, payer and rollback."""

from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from eth_abi import encode

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS / "phase-one-rehearsal/helpers")]
from credit_evidence import (
    CREDIT_FEE_EVENT, CREDIT_SIGNATURES, FAILURES, GAS_CAP, RECOVERY_ORDER, SIZES, STAKER_DUST_EVENT,
    STAKER_ELIGIBILITY_VIEW, USDG, _Evidence, _execution, _fee_execution, _matrix, _sig, _staker_baseline,
    _check_recovery_order, validate_staker_baseline,
    validate_credit_summary,
)
from packed_amounts import pack_amounts
from phase_two_pin import CREDIT_ARGUMENTS


class CreditEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.core = "0x" + "01" * 20
        self.payer = "0x" + "02" * 20
        self.borrower = "0x" + "03" * 20
        self.pool = bytes.fromhex("04" * 32)
        self.tx = "0x" + "05" * 32
        self.zap = "0x" + "06" * 20
        self.market = dict(core=self.core, holder=self.payer, buyer=self.borrower, zap=self.zap,
                           conversionPool="0x" + self.pool.hex(), assets=[USDG], basketId=0,
                           basket="0x" + "f0" * 20, bundleAmounts=[10**18])
        self.request = (100, 200, pack_amounts([200]), bytes(32), [([USDG], [], [])])
        calldata = _sig(CREDIT_SIGNATURES[1])[:10] + encode(
            CREDIT_ARGUMENTS[1], [self.pool, 7, pack_amounts([170]), self.request]).hex()
        word = lambda value: "0x" + f"{value:064x}"
        event = dict(address=self.core, topics=[
            _sig("LoanRepaidWithQuote(uint256,bytes32,address,address,uint256)"), word(7),
            self.market["conversionPool"], word(int(self.payer, 16))],
            data="0x" + encode(["address", "uint256"], [USDG, 170]).hex())
        principal = dict(address=self.core, topics=[
            _sig("LoanPrincipalChanged(uint256,address,uint256,address,uint256,uint256)"), word(7),
            word(int(self.borrower, 16)), word(0)], data="0x" + encode(["address", "uint256", "uint256"], [USDG, 200, 30]).hex())
        self.row = dict(
            receipt=dict(to=self.core, transactionHash=self.tx, status="0x1", **{"from": self.payer},
                         gasUsed=hex(200_000), logs=[event, principal]),
            transaction=dict(input=calldata),
            trace=dict(output=word(170)),
            expected=None, block=dict(timestamp=hex(99)),
        )
        self.effect = dict(transactionHash=self.tx, actor=self.payer, operation=1, poolSwaps=[],
                           amount=170, borrower=self.borrower, collateral=3, quoteBefore=1_000, quoteAfter=830,
                           lockedBefore=4, lockedAfter=1, loanId=7, preset=False, selected=[170],
                           allowanceBefore=230, allowanceAfter=60)

    def test_zero_hop_requires_the_measured_payment_and_collateral(self):
        self.assertEqual(_execution(self.row, self.effect, self.market, 1, None), 200_000)
        for change in ({"quoteAfter": 829}, {"actor": self.borrower}, {"loanId": 8}, {"operation": 2},
                       {"lockedAfter": 0}, {"poolSwaps": [self.market["conversionPool"]]},
                       {"allowanceAfter": 59}, {"preset": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                _execution(self.row, self.effect | change, self.market, 1, None)
        bad = deepcopy(self.row)
        bad["receipt"]["logs"].clear()
        with self.assertRaises(ValueError):
            _execution(bad, self.effect, self.market, 1, None)

    def test_inline_paths_and_directional_commitment_match_the_request(self):
        self.assertEqual(_execution(self.row, self.effect, self.market, 1, None,
                                    inline=[([USDG], [], [])]), 200_000)
        with self.assertRaisesRegex(ValueError, "inline route"):
            _execution(self.row, self.effect, self.market, 1, None, inline=[([self.zap], [], [])])

        commitment = bytes.fromhex("07" * 32)
        preset_call = deepcopy(self.row)
        preset_call["transaction"]["input"] = _sig(CREDIT_SIGNATURES[1])[:10] + encode(
            CREDIT_ARGUMENTS[1], [self.pool, 7, pack_amounts([170]), (*self.request[:3], commitment, [])]).hex()
        effect = self.effect | {"preset": True}
        self.assertEqual(_execution(preset_call, effect, self.market, 1, None,
                                    commitment=commitment), 200_000)
        with self.assertRaisesRegex(ValueError, "mined directional preset"):
            _execution(preset_call, effect, self.market, 1, None, commitment=bytes.fromhex("08" * 32))

    def test_reverted_payment_requires_raw_error_and_unchanged_books(self):
        error = "ConversionBound()"
        row = deepcopy(self.row)
        row["expected"] = error
        row["actual"] = _sig(error)[:10]
        row["trace"] = dict(error="execution reverted", output=row["actual"])
        row["receipt"].update(status="0x0", logs=[])
        effect = self.effect | dict(error=error, bookBefore=[[["balance"], [1]]], bookAfter=[[["balance"], [1]]],
                                    financialBefore="a" * 64, financialAfter="a" * 64)
        self.assertEqual(_execution(row, effect, self.market, 1, error), 200_000)
        for change in ({"bookAfter": []}, {"financialAfter": "b" * 64}, {"error": "ConversionExpired()"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                _execution(row, effect | change, self.market, 1, error)

    def test_allowance_failure_binds_usdg_revert_in_root_and_nested_transfer(self):
        operation, error = FAILURES["quote-allowance"]
        self.assertEqual((operation, error), (1, "InsufficientAllowance()"))
        selector = "0x13be252b"
        transfer = dict(to=USDG, input="0x23b872dd", error="execution reverted", output=selector,
                        **{"from": self.zap})
        row = deepcopy(self.row)
        row["expected"] = error
        row["actual"] = selector
        row["trace"] = dict(error="execution reverted", output=selector, calls=[transfer])
        row["receipt"].update(status="0x0", logs=[])
        effect = self.effect | dict(error=error, bookBefore=[[["allowance"], [0]]],
                                    bookAfter=[[["allowance"], [0]]], financialBefore="a" * 64,
                                    financialAfter="a" * 64)
        self.assertEqual(_execution(row, effect, self.market, operation, error), 200_000)
        row["trace"]["calls"] = []
        with self.assertRaisesRegex(ValueError, "real USDG payment"):
            _execution(row, effect, self.market, operation, error)
        row["trace"]["calls"] = [transfer | {"output": "0x08c379a0"}]
        with self.assertRaisesRegex(ValueError, "real USDG payment"):
            _execution(row, effect, self.market, operation, error)
        self.assertEqual(FAILURES["insufficient-liquidity"], (1, "ConversionBound()"))

    def test_extension_requires_full_underlying_fee_and_independent_fallback(self):
        word = lambda value: "0x" + f"{value:064x}"
        fees = dict(gross=111, holders=49, stakers=0, treasury=62, caller=0,
                    holderWeight=3, stakerEligible=False, loanId=7,
                    books=dict(indexed=49, holderReserve=49, stakerReserve=0, treasury=62, feeCustody=62,
                               globalReserved=111, physical=111, vault=0, recovery=0, principal=0))
        distribution = dict(address=self.core, topics=[_sig(CREDIT_FEE_EVENT), word(7), word(0), word(int(USDG, 16))],
                            data="0x" + encode(["uint8", "uint256", "uint256", "uint256", "uint256"],
                                               [1, 111, 49, 0, 62]).hex())
        payment = dict(address=self.core,
                       topics=[_sig("LoanExtensionFeePaid(uint256,address,uint256,address,uint256,uint256)"), word(7),
                               word(int(self.borrower, 16)), word(0)],
                       data="0x" + encode(["address", "uint256", "uint256"], [USDG, 111, 111]).hex())
        row = dict(kind="quote-extend", receipt=dict(to=self.core, status="0x1", logs=[distribution, payment]),
                   transaction=dict(input=_sig(CREDIT_SIGNATURES[2])[:10]),
                   creditFees=dict(kind=1, allocation=[4500, 4500], assets={USDG: fees}))
        market = self.market | dict(basketId=0)
        self.assertEqual(_fee_execution(row, market, (4500, 4500)), 1)
        with self.assertRaisesRegex(ValueError, "operation or policy"):
            _fee_execution(row, market, (4000, 3000))
        fees.update(stakerEligible=True)
        with self.assertRaisesRegex(ValueError, "distribution or rounding"):
            _fee_execution(row, market, (4500, 4500))
        fees.update(stakerEligible=False)
        fees["books"]["feeCustody"] += 1
        with self.assertRaisesRegex(ValueError, "custody or reserve"):
            _fee_execution(row, market, (4500, 4500))
        fees["books"]["feeCustody"] -= 1
        row["receipt"]["logs"].append(dict(address=self.core, topics=[_sig(STAKER_DUST_EVENT), word(int(USDG, 16))],
                                             data=word(2)))
        with self.assertRaisesRegex(ValueError, "custody or reserve"):
            _fee_execution(row, market, (4500, 4500))
        fees["books"].update(stakerReserve=-2, treasury=64)
        self.assertEqual(_fee_execution(row, market, (4500, 4500)), 1)
        payment["data"] = "0x" + encode(["address", "uint256", "uint256"], [USDG, 111, 110]).hex()
        with self.assertRaisesRegex(ValueError, "full payment"):
            _fee_execution(row, market, (4500, 4500))

    def test_recovery_order_requires_matching_close_and_token_burn(self):
        word = lambda value: "0x" + f"{int(value, 16) if isinstance(value, str) else value:064x}"
        receipts = {}
        for i, (label, burn) in enumerate(zip(RECOVERY_ORDER, (80, 0, 50, 30))):
            owner, caller = (self.borrower, self.payer) if i < 2 else (self.payer, self.borrower)
            indexed = [word(i), word(owner), word(0)]
            recovered = dict(address=self.core,
                             topics=[_sig("LoanRecovered(uint256,address,uint256,address,uint256,uint256)"), *indexed],
                             data="0x" + encode(["address", "uint256", "uint256"], [caller, burn, 0]).hex())
            closed = dict(address=self.core,
                          topics=[_sig("LoanClosed(uint256,address,uint256)"), *indexed], data="0x")
            logs = [recovered, closed]
            if burn:
                logs.append(dict(address=self.market["basket"],
                                 topics=[_sig("Transfer(address,address,uint256)"), word(owner), word(0)], data=word(burn)))
            receipts[label] = dict(logs=logs)
        _check_recovery_order(receipts, self.market)
        receipts[RECOVERY_ORDER[0]]["logs"][-1]["data"] = word(79)
        with self.assertRaisesRegex(ValueError, "token receipt"):
            _check_recovery_order(receipts, self.market)

    def test_credit_staker_eligibility_includes_inherited_stake_in_candidate_books(self):
        assets = ["0x" + f"{index:02x}" * 20 for index in range(11, 15)]
        eligibility = [True, True, False, True]
        market = self.market | {"assets": assets, "stakerEligibility": eligibility}
        opened = dict(number="0x3", hash="0x" + "bc" * 32)
        view_selector = _sig(STAKER_ELIGIBILITY_VIEW)[:10]
        for invalid in ([True, True, True, True], [False, True, False, True], [1, 1, 0, 1]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "independently unavailable"):
                validate_staker_baseline(invalid)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            view_block = "opening-block.json"
            (root / view_block).write_text(json.dumps(opened))
            views = [dict(status="0x1", request=dict(to=self.core, data=view_selector + encode(["address"], [asset]).hex()),
                          to=self.core, selector=view_selector, blockFile=view_block, blockNumber=opened["number"],
                          blockHash=opened["hash"], result="0x" + encode(["bool"], [available]).hex())
                     for asset, available in zip(assets, eligibility)]
            journal = root / "observed-views.jsonl"
            journal.write_text("".join(json.dumps(view) + "\n" for view in views))
            self.assertEqual(_staker_baseline(_Evidence(root), market, opened), eligibility)
            with self.assertRaisesRegex(ValueError, "differs from saved views"):
                _staker_baseline(_Evidence(root), market | {"stakerEligibility": [True, True, False, False]}, opened)
            views[2]["request"]["data"] = views[3]["request"]["data"]
            journal.write_text("".join(json.dumps(view) + "\n" for view in views))
            with self.assertRaisesRegex(ValueError, "another asset or checkpoint"):
                _staker_baseline(_Evidence(root), market, opened)

    def test_summary_requires_same_checkpoint_and_gas_for_every_size_and_selector(self):
        anchor = dict(number="0x2", hash="0x" + "ab" * 32)
        summary = dict(core=self.core, postUpgradeBlock=anchor, sha256="cd" * 32,
                       cases={f"credit-{size}": dict(receipts=100, reverted=len(_matrix(size)[1]) + (size == 4),
                                                    feeKinds=[0, 1, 2] if size == 4 else [0, 1],
                                                    maxGas=dict.fromkeys(CREDIT_SIGNATURES, 200_000))
                              for size in SIZES})
        validate_credit_summary(summary, self.core, anchor)
        with self.assertRaises(ValueError):
            validate_credit_summary(summary, self.core, anchor | {"number": "0x3"})
        missing = deepcopy(summary)
        del missing["cases"]["credit-16"]
        with self.assertRaises(ValueError):
            validate_credit_summary(missing, self.core, anchor)
        summary["cases"]["credit-16"]["maxGas"][CREDIT_SIGNATURES[0]] = GAS_CAP
        with self.assertRaises(ValueError):
            validate_credit_summary(summary, self.core, anchor)


if __name__ == "__main__":
    unittest.main()
