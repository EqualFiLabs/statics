"""Check basket backing and conservation against custody already on the fork."""

from copy import deepcopy
from unittest import TestCase

from wallet_cases.assets import E6, E18, check_backing_custody


class WalletAssetCustodyTests(TestCase):
    def setUp(self):
        self.existing = {
            "probe": {"physical": 0, "globalReserved": 0},
            "usdg": {"physical": 300 * E6, "globalReserved": 200 * E6},
        }
        self.state = {
            key: {
                "physical": self.existing[key]["physical"] + backing,
                "globalReserved": self.existing[key]["globalReserved"] + backing,
                "backing": backing,
                "earned": 0,
                "rewardReserve": 0,
            }
            for key, backing in (("probe", E18), ("usdg", E6))
        }

    def test_preserves_existing_reservations_and_surplus_separately(self):
        check_backing_custody(self.state, self.existing)

    def test_detects_single_unit_custody_or_reservation_drift(self):
        for key in self.state:
            for field in ("physical", "globalReserved", "backing", "earned", "rewardReserve"):
                with self.subTest(asset=key, field=field):
                    changed = deepcopy(self.state)
                    changed[key][field] += 1
                    with self.assertRaises(AssertionError):
                        check_backing_custody(changed, self.existing)

    def test_rejects_preexisting_shortfall(self):
        self.existing["usdg"]["globalReserved"] = self.existing["usdg"]["physical"] + 1
        self.state["usdg"]["globalReserved"] = self.existing["usdg"]["globalReserved"] + E6
        with self.assertRaises(AssertionError):
            check_backing_custody(self.state, self.existing)
