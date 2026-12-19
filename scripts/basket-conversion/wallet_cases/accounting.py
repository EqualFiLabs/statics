"""Reconcile basket holder rewards from raw transaction receipts."""

import json
from collections import Counter

# Ethereum Keccak-256 of the canonical event signatures shown below.
# Transfer(address,address,uint256)
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
# RewardIndexed(address,uint256,uint256)
REWARD_INDEXED = "0x9b6e336ca9a1c97a97af0f8e4a14ea6cfeeedc20aa7a73ee56a045d4f99c98c5"
# BasketHolderRewardClaimed(uint256,address,address,uint256)
REWARD_CLAIMED = "0xf0d9e5db71518c95d67f8a0e5da4e6b89b1f943b2a8b69260493c9ffc91c0fac"
# BasketHolderRewardDustRouted(uint256,address,uint256)
DUST_ROUTED = "0x30af310893530c635aa86d079472aac80054010b734ff56b0c6a716896ac5fbf"
# ProtocolPoolRevenueSettled(bytes32,address,address,uint256,uint256)
REVENUE_SETTLED = "0x5b6cb9b5e07a0b4c5ea0202fd4c78ee9da29628f6b55febde2b88abdedf7117a"
# CreatorRevenueAccrued(bytes32,address,address,uint256)
CREATOR_ACCRUED = "0xe86e248a566ef994470827f524d881ee9efc661f4d212d0ce42b1ab4fe2ce443"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _indexed_address(word):
    return "0x" + word[-40:].lower()


def _amounts(data, count):
    _require(data.startswith("0x") and len(data) == 2 + count * 64, "Unexpected event data length")
    return tuple(int(data[offset : offset + 64], 16) for offset in range(2, len(data), 64))


def _opening_totals(balances):
    totals = {}
    for asset, state in balances.items():
        reserve = state["openingReserve"]
        _require(
            reserve >= 0 and reserve == state["openingEntitled"] and state["openingDust"] == 0,
            f"Invalid opening reward reserve for {asset}",
        )
        totals[asset.lower()] = {
            "opening": reserve,
            "indexed": 0,
            "paid": 0,
            "treasuryDust": 0,
            "closing": reserve,
        }
    _require(len(totals) == len(balances) == 17, "Expected 17 distinct reward assets")
    return totals


def _reconcile_share_fees(report, share, share_totals, fees):
    system = report["systemShares"]
    custody = system["core"]
    settled = {asset.lower(): amount for asset, amount in report["settled"].items()}
    _require(
        fees["gross"] - fees["tip"] - fees["holders"] + share_totals["treasuryDust"]
        == custody
        == system["reserved"],
        "Share fee settlement does not reconcile to protocol custody and reservations",
    )
    _require(fees["holders"] == settled[share], "Share fee holder allocation mismatch")
    _require(fees["creator"] == system["totalCreatorRevenue"], "Share fee creator accrual mismatch")
    _require(
        custody == fees["creator"] + system["fundedGlobalRewards"] == fees["creator"] + system["treasury"],
        "Share fee creator and treasury accruals do not reconcile to custody",
    )
    _require(
        custody + system["pool"] == system["supply"],
        "Share custody and pool balances do not reconcile to supply",
    )


def reconcile(directory, opening, report):
    """Return reward totals for each asset, raising ValueError on accounting mismatches."""
    core = opening["core"].lower()
    ledger = opening["ledger"].lower()
    share = opening["share"].lower()
    totals = _opening_totals(opening["balances"])
    _require(share in totals, "Share token is missing from the reward asset set")

    receipts = sorted(directory.glob("[0-9]*.json"))
    _require(len(receipts) == report["receipts"], "Receipt count mismatch")
    events = Counter()
    payees = set()
    fees = Counter()
    for path in receipts:
        entry = json.loads(path.read_text())
        kind = entry["kind"]
        claimed = Counter()
        transferred = Counter()
        for log in entry["receipt"]["logs"]:
            topics = log["topics"]
            if not topics:
                continue
            event = topics[0].lower()
            emitter = log["address"].lower()
            if emitter == core and event == REVENUE_SETTLED and _indexed_address(topics[2]) == share:
                gross, tip = _amounts(log["data"], 2)
                fees["gross"] += gross
                fees["tip"] += tip
            elif emitter == core and event == CREATOR_ACCRUED and _indexed_address(topics[3]) == share:
                (creator,) = _amounts(log["data"], 1)
                fees["creator"] += creator
            elif emitter == ledger and event == REWARD_INDEXED:
                asset = _indexed_address(topics[1])
                amount, _ = _amounts(log["data"], 2)
                _require(asset in totals and amount > 0, f"Invalid indexed reward in receipt {path.name}")
                totals[asset]["indexed"] += amount
                totals[asset]["closing"] += amount
                events["accepted"] += 1
                if asset == share and kind == "settle-share":
                    fees["holders"] += amount
            elif emitter == core and event in (REWARD_CLAIMED, DUST_ROUTED):
                asset = _indexed_address(topics[2])
                (amount,) = _amounts(log["data"], 1)
                _require(
                    int(topics[1], 16) == 0 and asset in totals and 0 < amount <= totals[asset]["closing"],
                    f"Invalid reward reserve debit in receipt {path.name}",
                )
                totals[asset]["closing"] -= amount
                if event == DUST_ROUTED:
                    totals[asset]["treasuryDust"] += amount
                    events["dust"] += 1
                else:
                    payee = _indexed_address(topics[3])
                    payees.add(payee)
                    claimed[asset, payee, amount] += 1
                    totals[asset]["paid"] += amount
                    events["payouts"] += 1
            elif event == TRANSFER and emitter in totals and _indexed_address(topics[1]) == core:
                (amount,) = _amounts(log["data"], 1)
                transferred[emitter, _indexed_address(topics[2]), amount] += 1
        if claimed or kind.startswith("claim"):
            _require(
                transferred == claimed, f"Reward payout and ERC-20 transfers differ in receipt {path.name}"
            )

    _require(events == Counter(report["events"]), "Reward event counts differ from the run summary")
    _require(len(payees) == 6, f"Expected 6 reward recipients, got {len(payees)}")
    for asset, amounts in totals.items():
        _require(amounts["indexed"] > 0 and amounts["paid"] > 0, f"Incomplete reward activity for {asset}")
        _require(amounts["closing"] == 0, f"Nonzero closing reward reserve for {asset}")
    _require(report["unpaid"] == 0, "Run summary has unpaid holder rewards")
    _reconcile_share_fees(report, share, totals[share], fees)
    return totals
