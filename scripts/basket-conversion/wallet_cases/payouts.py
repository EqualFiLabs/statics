"""Wallet batch payout regressions using mined transactions on a prepared loopback fork."""

import json
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import execution

UNIT = 10**18
ZERO_ADDRESS = "0x" + "00" * 20
HOLDER_COUNT = 21
BATCH_LIMIT = 20
CREATE = (
    "createBasket((string,string,address[],uint256[],(uint256,uint256)[],"
    "(uint256,uint256)[],uint16,uint16,uint16,uint16,uint16,uint40),"
    "(uint24,int24,uint160,uint256,bool)[],uint256[],uint256)"
)
MINT = "mint(uint256,uint256,address,bytes)"
REDEEM = "redeem(uint256,uint256,address,bytes)"
FUND = "fundBasketHolderRewards(uint256,address,uint256)"
BATCH = "claimForMany(uint256,address,address[])"
CLAIM = "claimBasketHolderReward(uint256,address)"
CLAIM_FOR = "claimBasketHolderRewardFor(uint256,address,address)"
PREFERENCE = "setBasketHolderThirdPartyClaimsAllowed(bool)"
SYNC_DUST = "syncBasketHolderRewardDust(uint256,address)"
TRANSFER = "transfer(address,uint256)"
CLAIMED = "BasketHolderRewardClaimed(uint256,address,address,uint256)"
DUST_ROUTED = "BasketHolderRewardDustRouted(uint256,address,uint256)"
FUNDED = "BasketHolderRewardsFunded(uint256,address,address,uint256)"


@lru_cache(maxsize=32)
def keccak(value):
    return subprocess.check_output(["cast", "keccak", value], text=True).strip().lower()


def address_from_word(word):
    return f"0x{int(word, 16):040x}"


def local_wallet(index):
    # Synthetic accounts can transact only through impersonation on this fork.
    return "0x" + keccak(f"Statics wallet batch payout regression {index}")[-40:]


def run(fixtures: Path, output: Path, endpoint, pin, bytecode: str) -> dict[str, int]:
    if not output.is_dir() or any(output.iterdir()):
        raise ValueError("wallet payout output must be an empty directory")
    if not bytecode.startswith("0x"):
        raise ValueError("wallet payout token requires hex creation bytecode")
    creation = bytes.fromhex(bytecode[2:])
    trailer_length = int.from_bytes(creation[-2:], "big")
    if not 0 < trailer_length <= len(creation) - 2:
        raise ValueError("wallet payout token is missing compiler metadata")
    trailer = creation[-2 - trailer_length : -2]
    if b"\x64ipfs\x58\x22\x12\x20" not in trailer:
        raise ValueError("wallet payout token is missing an IPFS metadata commitment")

    with execution.prepared_fixture(fixtures, "16-buy", endpoint, pin) as (url, fixture):
        parsed = urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
            raise ValueError("wallet payouts require a loopback Anvil fork")
        assert int(execution.rpc(url, "eth_chainId", []), 16) == pin["chainId"]
        cases = PayoutCases(url, fixture["core"].lower(), output)
        cases.launch(bytecode)
        cases.check_batch_payouts()
        cases.check_exit_and_dust()
        cases.check_new_period()
        return {"receipts": len(cases.transactions), "reverted": cases.reverted}


class PayoutCases:
    def __init__(self, url, core, output):
        self.url = url
        self.core = core
        self.output = output
        self.holders = [local_wallet(index) for index in range(HOLDER_COUNT)]
        self.funder, self.caller, self.new_holder = [local_wallet(i) for i in (100, 101, 102)]
        self.wallets = [*self.holders, self.new_holder, self.caller]
        self.transactions = set()
        self.reverted = 0

    def read(self, target, signature, *args):
        return execution.read(self.url, target, signature, *args)

    def rpc(self, method, params):
        return execution.rpc(self.url, method, params)

    def write_evidence(self, row):
        path = self.output / f"{row['number']:03}-{row['case']}.json"
        path.write_text(json.dumps(row, indent=2) + "\n")

    def send(self, case, sender, target, payload, *, value=0, revert=None):
        request = {"from": sender, "gas": hex(execution.CAP), "value": hex(value), "data": payload}
        if target is not None:
            request["to"] = target
        latest = self.rpc("eth_getBlockByNumber", ["latest", False])
        timestamp = int(latest["timestamp"], 16) + 1
        self.rpc("evm_setNextBlockTimestamp", [timestamp])
        tx_hash = self.rpc("eth_sendTransaction", [request])
        receipt = execution.wait_receipt(self.url, tx_hash)
        transaction = self.rpc("eth_getTransactionByHash", [tx_hash])
        block = self.rpc("eth_getBlockByNumber", [receipt["blockNumber"], False])

        assert tx_hash not in self.transactions, case
        self.transactions.add(tx_hash)
        status = int(receipt["status"], 16)
        row = {
            "case": case,
            "number": len(self.transactions),
            "receipt": receipt,
            "transaction": transaction,
            "block": {key: block[key] for key in ("hash", "number", "timestamp")},
        }
        if status != 1 or revert is not None:
            row["trace"] = self.rpc("debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
        self.write_evidence(row)

        assert receipt["transactionHash"] == transaction["hash"] == tx_hash, case
        assert receipt["blockHash"] == transaction["blockHash"] == block["hash"], case
        assert int(block["timestamp"], 16) == timestamp, case
        assert tx_hash in block["transactions"], case
        assert transaction["from"].lower() == sender.lower(), case
        assert (transaction["to"] or "").lower() == (target or "").lower(), case
        assert transaction["input"].lower() == payload.lower(), case
        assert int(transaction["value"], 16) == value, case
        assert int(receipt["gasUsed"], 16) < execution.CAP, case
        assert status == (0 if revert is not None else 1), f"{case}: unexpected mined status {status}"
        if revert is not None:
            assert row["trace"].get("output", "").lower() == revert.lower(), case
            assert not receipt["logs"], case
            self.reverted += 1
        return row

    def send_core(self, case, sender, signature, *args, **kwargs):
        return self.send(case, sender, self.core, execution.calldata(signature, *args), **kwargs)

    def logs(self, row, signature):
        topic = keccak(signature)
        return [
            log
            for log in row["receipt"]["logs"]
            if log["address"].lower() == self.core and log["topics"] and log["topics"][0].lower() == topic
        ]

    def launch(self, bytecode):
        owner = f"0x{self.read(self.core, 'owner()'):040x}"
        for account in [owner, self.funder, *self.wallets]:
            self.rpc("anvil_impersonateAccount", [account])
            self.rpc("anvil_setBalance", [account, hex(20 * UNIT)])

        deployed = self.send("deploy-payout-token", self.funder, None, bytecode)
        self.asset = deployed["receipt"]["contractAddress"].lower()
        assert self.read(self.asset, "balanceOf(address)", self.funder) == 1_000 * UNIT

        self.basket = self.read(self.core, "basketCount()")
        now = int(self.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        params = f"(BatchRehearsal,BATCH,[{self.asset}],[{UNIT}],[],[],0,0,0,7500,500,2592000)"
        launched = self.send_core(
            "launch-unseeded-basket",
            owner,
            CREATE,
            params,
            f"[(3000,60,{1 << 96},0,false)]",
            "[0]",
            now + 3600,
            value=self.read(self.core, "creationFee()"),
        )
        created = self.logs(launched, "BasketCreated(uint256,address,address,string,string)")
        assert len(created) == 1 and int(created[0]["topics"][1], 16) == self.basket
        self.token = address_from_word(created[0]["topics"][2])
        self.ledger = f"0x{self.read(self.token, 'rewardLedger()'):040x}"
        assert self.read(self.ledger, "protocol()") == int(self.core, 16)
        assert self.read(self.ledger, "basketToken()") == int(self.token, 16)

        approval = execution.calldata("approve(address,uint256)", self.core, 1_000 * UNIT)
        self.send("approve-backing-and-funding", self.funder, self.asset, approval)

    def snapshot(self):
        return {
            "physical": self.read(self.asset, "balanceOf(address)", self.core),
            "reserved": self.read(self.core, "globalReservedByToken(address)", self.asset),
            "backing": self.read(self.core, "vaultBalance(uint256,address)", self.basket, self.asset),
            "reserve": self.read(
                self.core, "basketHolderRewardReserve(uint256,address)", self.basket, self.asset
            ),
            "treasury": self.read(self.core, "treasuryAccrued(address)", self.asset),
            "eligible": self.read(self.ledger, "effectiveEligibleShares()"),
            "dust": self.read(self.ledger, "treasuryDust(address)", self.asset),
            "index": execution.read_words(self.url, self.ledger, "rewardIndexState(address)", self.asset),
            "supply": self.read(self.token, "totalSupply()"),
            "wallets": {
                wallet: {
                    "earned": self.read(
                        self.core,
                        "basketHolderEarned(uint256,address,address)",
                        self.basket,
                        wallet,
                        self.asset,
                    ),
                    "balance": self.read(self.asset, "balanceOf(address)", wallet),
                }
                for wallet in self.wallets
            },
        }

    def record(self, case, sender, signature, *args, revert=None):
        before = self.snapshot()
        row = self.send_core(case, sender, signature, *args, revert=revert)
        after = self.snapshot()
        row.update(before=before, after=after)
        self.write_evidence(row)

        for state in (before, after):
            assert state["physical"] == state["reserved"], case
            assert state["reserved"] == state["backing"] + state["reserve"] + state["treasury"], case
        if revert is not None:
            assert before == after, case
        return row

    def reward_logs(self, row, signature):
        logs = self.logs(row, signature)
        for log in logs:
            assert int(log["topics"][1], 16) == self.basket, row["case"]
            assert address_from_word(log["topics"][2]) == self.asset, row["case"]
        return logs

    def assert_payouts(self, row, recipients, amount):
        case = row["case"]
        before, after = row["before"], row["after"]
        paid = self.reward_logs(row, CLAIMED)
        assert [address_from_word(log["topics"][3]) for log in paid] == recipients, case
        assert all(int(log["data"], 16) == amount for log in paid), case
        total = len(recipients) * amount
        dust = sum(int(log["data"], 16) for log in self.reward_logs(row, DUST_ROUTED))
        assert after["physical"] == before["physical"] - total, case
        assert after["reserve"] == before["reserve"] - total - dust, case
        assert after["treasury"] == before["treasury"] + dust, case
        assert after["backing"] == before["backing"], case
        for wallet in self.wallets:
            payout = amount if wallet in recipients else 0
            old, new = before["wallets"][wallet], after["wallets"][wallet]
            assert new["balance"] == old["balance"] + payout, case
            assert new["earned"] == old["earned"] - payout, case
        return dust

    def mint(self, case, wallet):
        self.send_core(case, self.funder, MINT, self.basket, UNIT, wallet, execution.pack_amounts_hex([UNIT]))
        assert self.read(self.token, "balanceOf(address)", wallet) == UNIT, case

    def mature(self, wallet):
        eligibility = execution.read_words(self.url, self.ledger, "walletEligibility(address)", wallet)
        assert eligibility[:2] == [0, UNIT] and eligibility[3] > 0
        self.rpc("evm_setNextBlockTimestamp", [eligibility[3]])
        self.rpc("evm_mine", [])
        eligibility = execution.read_words(self.url, self.ledger, "walletEligibility(address)", wallet)
        assert eligibility[:2] == [UNIT, 0]

    def reject_funding(self, case):
        error = execution.calldata(
            "BasketHolderRewardFundingUnavailable(uint256,address)", self.basket, self.asset
        )
        self.record(case, self.funder, FUND, self.basket, self.asset, UNIT, revert=error)

    def fund(self, case, amount):
        row = self.record(case, self.funder, FUND, self.basket, self.asset, amount)
        before, after = row["before"], row["after"]
        logs = self.reward_logs(row, FUNDED)
        assert len(logs) == 1 and int(logs[0]["data"], 16) == amount, case
        assert address_from_word(logs[0]["topics"][3]) == self.funder, case
        assert after["physical"] == before["physical"] + amount, case
        assert after["reserve"] == before["reserve"] + amount, case
        return after

    def batch(self, case, wallets, *, revert=None):
        accounts = "[" + ",".join(wallets) + "]"
        return self.record(case, self.caller, BATCH, self.basket, self.asset, accounts, revert=revert)

    def allow_third_party(self, case, wallet, allowed):
        self.send_core(case, wallet, PREFERENCE, str(allowed).lower())
        preference = self.read(self.core, "basketHolderThirdPartyClaimsAllowed(address)", wallet)
        assert preference == allowed, case

    def block_recipient(self, case, wallet):
        payload = execution.calldata("setBlocked(address)", wallet)
        self.send(case, self.funder, self.asset, payload)

    def check_batch_payouts(self):
        self.reject_funding("fund-empty-supply")
        for index, wallet in enumerate(self.holders, start=1):
            self.mint(f"mint-holder-{index:02}", wallet)
        self.reject_funding("fund-pending-only")
        self.mature(self.holders[-1])
        funded = self.fund("fund-first-period", HOLDER_COUNT * UNIT + 1)
        assert funded["eligible"] == HOLDER_COUNT * UNIT
        assert all(funded["wallets"][wallet]["earned"] == UNIT for wallet in self.holders)

        too_many = execution.calldata(
            "BasketHolderClaimBatchTooLarge(uint256,uint256)", HOLDER_COUNT, BATCH_LIMIT
        )
        self.batch("batch-over-limit", self.holders, revert=too_many)
        self.assert_payouts(self.batch("batch-single", self.holders[:1]), self.holders[:1], UNIT)
        self.assert_payouts(self.batch("batch-duplicate", self.holders[1:2] * 2), self.holders[1:2], UNIT)
        self.assert_payouts(self.batch("batch-replay", self.holders[:2]), [], 0)

        opted_out, blocked = self.holders[-1], self.holders[-2]
        self.allow_third_party("opt-out", opted_out, False)
        disabled = execution.calldata("BasketHolderThirdPartyClaimsDisabled(address)", opted_out)
        self.record(
            "claim-for-opted-out",
            self.caller,
            CLAIM_FOR,
            self.basket,
            opted_out,
            self.asset,
            revert=disabled,
        )

        limit_batch = self.holders[-BATCH_LIMIT:]
        unpaid_allowed = self.holders[2:-1]
        self.block_recipient("block-one-beneficiary", blocked)
        rejected = execution.calldata("RecipientBlocked(address)", blocked)
        failure = self.batch("batch-at-limit-blocked-payout", limit_batch, revert=rejected)
        expected = [execution.calldata(TRANSFER, wallet, UNIT).lower() for wallet in unpaid_allowed]
        selector = expected[0][:10]
        transfers = [
            call
            for call in execution.trace_calls(failure["trace"])
            if call.get("to", "").lower() == self.asset
            and call.get("input", "").lower().startswith(selector)
        ]
        assert [item["input"].lower() for item in transfers] == expected
        assert all(not call.get("error") for call in transfers[:-1])
        assert transfers[-1].get("error"), (
            "blocked transfer did not revert after earlier successful transfers"
        )

        self.block_recipient("unblock-beneficiary", ZERO_ADDRESS)
        self.assert_payouts(self.batch("batch-at-limit-skips-opt-out", limit_batch), unpaid_allowed, UNIT)
        self.allow_third_party("restore-third-party-claims", opted_out, True)
        claimed = self.record(
            "claim-for-re-enabled", self.caller, CLAIM_FOR, self.basket, opted_out, self.asset
        )
        self.assert_payouts(claimed, [opted_out], UNIT)
        assert claimed["after"]["reserve"] == 1

    def check_exit_and_dust(self):
        credit = 2 * UNIT
        self.fund("fund-credit-before-all-exit", HOLDER_COUNT * credit + 1)
        for index, wallet in enumerate(self.holders, start=1):
            self.send_core(
                f"redeem-holder-{index:02}", wallet, REDEEM, self.basket, UNIT, wallet, execution.pack_amounts_hex([UNIT])
            )
            assert self.read(self.token, "balanceOf(address)", wallet) == 0
        closed = self.snapshot()
        assert closed["eligible"] == closed["supply"] == closed["backing"] == 0
        assert closed["dust"] == 2 and closed["reserve"] == HOLDER_COUNT * credit + 2
        assert all(closed["wallets"][wallet]["earned"] == credit for wallet in self.holders)

        dust = self.record("sync-closed-period-dust", self.caller, SYNC_DUST, self.basket, self.asset)
        assert self.assert_payouts(dust, [], 0) == 2
        assert dust["after"]["dust"] == 0 and dust["after"]["reserve"] == HOLDER_COUNT * credit
        repeated = self.record("repeat-dust-sync", self.caller, SYNC_DUST, self.basket, self.asset)
        assert repeated["before"] == repeated["after"] and not self.reward_logs(repeated, DUST_ROUTED)

        last_holder = self.holders[-1]
        direct = self.record("direct-claim-after-exit", last_holder, CLAIM, self.basket, self.asset)
        self.assert_payouts(direct, [last_holder], credit)
        repeated = self.record("repeat-direct-claim", last_holder, CLAIM, self.basket, self.asset)
        self.assert_payouts(repeated, [], 0)
        recipients = self.holders[:BATCH_LIMIT]
        self.assert_payouts(self.batch("batch-at-limit-after-exit", recipients), recipients, credit)
        self.assert_payouts(self.batch("batch-after-exit-replay", recipients), [], 0)
        assert self.snapshot()["reserve"] == 0

    def check_new_period(self):
        self.reject_funding("fund-cold-after-all-exit")
        self.mint("mint-new-period-holder", self.new_holder)
        self.reject_funding("fund-new-period-still-pending")
        self.mature(self.new_holder)
        renewed = self.fund("fund-new-period-only", 3 * UNIT)
        assert renewed["wallets"][self.new_holder]["earned"] == 3 * UNIT
        assert all(renewed["wallets"][wallet]["earned"] == 0 for wallet in self.holders)

        accounts = [self.holders[0], self.new_holder, self.new_holder]
        self.assert_payouts(self.batch("batch-new-period-only", accounts), [self.new_holder], 3 * UNIT)
        final = self.snapshot()
        assert final["reserve"] == final["dust"] == 0
        assert final["eligible"] == final["supply"] == final["backing"] == UNIT
        assert final["treasury"] == 2 and final["physical"] == final["backing"] + final["treasury"]
