"""Check independent reserves with a controlled constituent and USDG."""

import json
import subprocess

import execution as conversion

from .local import ViewRecorder, impersonated, mined_evidence

E18 = 10**18
E6 = 10**6
ZERO = "0x" + "00" * 20
FUNDER = "0x" + "00" * 18 + "ae01"
SUBMITTER = "0x" + "00" * 18 + "ae02"

rpc = conversion.rpc
calldata = conversion.calldata

LAUNCH = "createBasket((string,string,address[],uint256[],(uint256,uint256)[],(uint256,uint256)[],uint16,uint16,uint16,uint16,uint16,uint40),(uint24,int24,uint160,uint256,bool)[],uint256[],uint256)"
FUND = "fundBasketHolderRewards(uint256,address,uint256)"
CLAIM = "claimBasketHolderRewards(uint256,uint32)"
CLAIM_FOR = "claimBasketHolderRewardFor(uint256,address,address)"
CLAIMED = "BasketHolderRewardClaimed(uint256,address,address,uint256)"
FUNDED = "BasketHolderRewardsFunded(uint256,address,address,uint256)"
REENTRY = "ReentrancyGuardReentrantCall()"
INEXACT = "IncompatibleBasketHolderRewardPayout(address,uint256,uint256)"
SHORTFALL = "GlobalReservationShortfall(address,uint256,uint256)"


def keccak(text):
    return subprocess.check_output(["cast", "keccak", text], text=True).strip().lower()


def word(value):
    return f"{int(value, 16) if isinstance(value, str) else value:064x}"


def check_backing_custody(state, existing):
    for key, backing in (("probe", E18), ("usdg", E6)):
        book, opening = state[key], existing[key]
        assert book["backing"] == backing, (key, "basket backing", book)
        assert book["earned"] == book["rewardReserve"] == 0, (key, "reward balance", book)
        assert opening["physical"] >= opening["globalReserved"] >= 0, (key, "existing custody", opening)
        for field in ("physical", "globalReserved"):
            assert book[field] == opening[field] + backing, (key, field, book[field], opening[field], backing)


class Rehearsal:
    def __init__(self, run, output, quote):
        self.local, self.output = run.url, output
        self.core, self.wallet, self.quote = run.diamond.lower(), run.alice.lower(), quote.lower()
        self.views = ViewRecorder(output, self.core, self.rpc)
        self.creator = run.owner.lower() if self.at(self.core, "creationFee()") == 0 else self.wallet
        self.receipts = []

    def rpc(self, method, params):
        return rpc(self.local, method, params)

    def send(self, name, sender, target, data, *, expected_error=None, value=0):
        tx = {"from": sender, "data": data, "gas": hex(conversion.CAP), "value": hex(value)}
        if target:
            tx["to"] = target
        next_block = int(rpc(self.local, "eth_getBlockByNumber", ["latest", False])["timestamp"], 16) + 1
        rpc(self.local, "evm_setNextBlockTimestamp", [next_block])
        tx_hash = rpc(self.local, "eth_sendTransaction", [tx])
        receipt = conversion.wait_receipt(self.local, tx_hash)
        mined = mined_evidence(self.rpc, tx_hash, tx, receipt)
        trace = mined["trace"]
        result = {"name": name, **mined}
        (self.output / f"{len(self.receipts) + 1:02}-{name}.json").write_text(
            json.dumps(result, indent=2) + "\n"
        )
        tx_actual = mined["transaction"]
        assert tx_actual["from"].lower() == sender.lower() and tx_actual["input"] == data, name
        if target:
            assert receipt["to"].lower() == target.lower(), name
        assert int(receipt["gasUsed"], 16) < conversion.CAP
        if expected_error is None:
            assert int(receipt["status"], 16) == 1, (name, trace.get("output"), trace.get("revertReason"))
        else:
            assert int(receipt["status"], 16) == 0 and receipt["logs"] == [], name
            assert trace.get("output") == expected_error, (name, trace.get("output"), expected_error)
        self.receipts.append(
            {
                "name": name,
                "hash": tx_hash,
                "status": int(receipt["status"], 16),
                "gasUsed": int(receipt["gasUsed"], 16),
                "revertData": trace.get("output") if expected_error is not None else None,
            }
        )
        return receipt

    def typed(self, name, sender, target, signature, *args, **expectations):
        return self.send(name, sender, target, calldata(signature, *args), **expectations)

    def at(self, target, signature, *args):
        return int(self.views.call(target, calldata(signature, *args)), 16)

    def read_words(self, target, signature, *args):
        return self.views.read_words(target, calldata(signature, *args))

    def balance(self, asset, account):
        return self.at(asset, "balanceOf(address)", account)

    def custody(self, asset):
        return {
            "physical": self.balance(asset, self.core),
            "globalReserved": self.at(self.core, "globalReservedByToken(address)", asset),
        }

    def logs(self, receipt, address, signature):
        signature = keccak(signature)
        return [
            log
            for log in receipt["logs"]
            if log["address"].lower() == address.lower() and log["topics"][0].lower() == signature
        ]

    def lifecycle_event(self, receipt, signature, asset, account, amount):
        (event,) = self.logs(receipt, self.core, signature)
        assert event["topics"][1:] == ["0x" + word(self.id), "0x" + word(asset), "0x" + word(account)]
        assert int(event["data"], 16) == amount

    def init(self, creation):
        for actor in (FUNDER, SUBMITTER):
            rpc(self.local, "anvil_setBalance", [actor, hex(10 * E18)])
        assert self.balance(self.quote, self.wallet) >= 10 * E6
        assert self.at(self.core, "basketCount()") == 0

        self.probe = self.send("deploy-simulated-constituent", self.wallet, None, creation)[
            "contractAddress"
        ].lower()
        probe_code = bytes.fromhex(rpc(self.local, "eth_getCode", [self.probe, "latest"])[2:])
        metadata_size = int.from_bytes(probe_code[-2:], "big")
        assert bytes.fromhex("64697066735822") in probe_code[-metadata_size - 2 : -2]
        # The existing Diamond may already hold USDG. Record its custody and
        # reservations before this basket creates any backing or reward liabilities.
        self.existing_custody = {"probe": self.custody(self.probe), "usdg": self.custody(self.quote)}
        assert self.existing_custody["probe"] == {"physical": 0, "globalReserved": 0}

        params = f"(Compatibility,COMP,[{self.probe},{self.quote}],[{E18},{E6}],[(0,0)],[(0,0)],5,100,25,9500,500,2592000)"
        pools = f"[(3000,10,{2**96},0,false),(3000,10,{2**96 // 10**6},0,false)]"
        now = int(rpc(self.local, "eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        launch = self.typed(
            "launch-on-pinned-pool-manager",
            self.creator,
            self.core,
            LAUNCH,
            params,
            pools,
            "[0,0]",
            now + 3600,
            value=self.at(self.core, "creationFee()"),
        )
        (event,) = self.logs(launch, self.core, "BasketLaunched(uint256,address,address,uint256,uint256)")
        self.id, self.token = int(event["topics"][1], 16), "0x" + event["topics"][2][-40:]
        assert event["topics"][3] == "0x" + word(self.creator) and self.id == 0
        init = "Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)"
        assert len(self.logs(launch, conversion.PM, init)) == 2
        assert self.at(self.core, "basketStatus(uint256)", self.id) == 0
        self.ledger = "0x" + f"{self.at(self.token, 'rewardLedger()'):040x}"
        assert self.at(self.ledger, "basketToken()") == int(self.token, 16)
        assert self.at(self.ledger, "protocol()") == int(self.core, 16)
        assert self.at(self.ledger, "poolManager()") == int(conversion.PM, 16)

        quote_mint = self.read_words(self.core, "quoteMint(uint256,uint256)", self.id, E18)
        assert quote_mint == [32, 2, E18, E6]
        self.typed(
            "mint-backing-constituent", self.wallet, self.probe, "mint(address,uint256)", self.wallet, E18
        )
        self.typed(
            "approve-backing-constituent",
            self.wallet,
            self.probe,
            "approve(address,uint256)",
            self.core,
            E18,
        )
        self.typed(
            "approve-backing-usdg", self.wallet, self.quote, "approve(address,uint256)", self.core, E6
        )
        self.typed(
            "mint-wallet-basket",
            self.wallet,
            self.core,
            "mint(uint256,uint256,address,bytes)",
            self.id,
            E18,
            self.wallet,
            conversion.pack_amounts_hex([E18, E6]),
        )
        pending = self.read_words(self.ledger, "walletEligibility(address)", self.wallet)
        assert pending[0:2] == [0, E18]
        rpc(self.local, "evm_setNextBlockTimestamp", [pending[3]])
        rpc(self.local, "evm_mine", [])
        assert self.read_words(self.ledger, "walletEligibility(address)", self.wallet)[:2] == [
            E18,
            0,
        ]
        self.typed("fund-usdg-actor", self.wallet, self.quote, "transfer(address,uint256)", FUNDER, 4 * E6)

    def state(self):
        def asset_book(asset):
            return {
                **self.custody(asset),
                "wallet": self.balance(asset, self.wallet),
                "funder": self.balance(asset, FUNDER),
                "submitter": self.balance(asset, SUBMITTER),
                "supply": self.at(asset, "totalSupply()"),
                "backing": self.at(self.core, "vaultBalance(uint256,address)", self.id, asset),
                "rewardReserve": self.at(
                    self.core, "basketHolderRewardReserve(uint256,address)", self.id, asset
                ),
                "earned": self.at(
                    self.core, "basketHolderEarned(uint256,address,address)", self.id, self.wallet, asset
                ),
                "index": self.read_words(self.ledger, "rewardIndexState(address)", asset),
                "dust": self.at(self.ledger, "treasuryDust(address)", asset),
            }

        return {
            "probe": asset_book(self.probe),
            "usdg": asset_book(self.quote),
            "shares": self.balance(self.token, self.wallet),
            "basketSupply": self.at(self.token, "totalSupply()"),
            "eligibility": self.read_words(self.ledger, "walletEligibility(address)", self.wallet),
        }

    def callback(self, name, sender, target):
        data = calldata(CLAIM_FOR, self.id, self.wallet, self.probe)
        self.typed(
            name, self.wallet, self.probe, "setCallback(address,address,bytes)", sender, target, data
        )

    def check_callback(self, receipt):
        (event,) = self.logs(receipt, self.probe, "CallbackObserved(bool,bytes)")
        selector = calldata(REENTRY)[2:]
        assert event["data"] == "0x" + word(0) + word(64) + word(4) + selector.ljust(64, "0")

    def fund(self, name, key, amount, expected):
        asset = self.probe if key == "probe" else self.quote
        if key == "probe":
            self.typed(name + "-topup", self.wallet, asset, "mint(address,uint256)", FUNDER, amount)
        self.typed(name + "-approve", FUNDER, asset, "approve(address,uint256)", self.core, amount)
        before = self.state()
        receipt = self.typed(name, FUNDER, self.core, FUND, self.id, asset, amount)
        after = self.state()
        self.lifecycle_event(receipt, FUNDED, asset, FUNDER, expected)
        for field in ("physical", "globalReserved", "rewardReserve", "earned"):
            assert after[key][field] - before[key][field] == expected, (name, field)
        assert after[key]["funder"] - before[key]["funder"] == -amount
        assert after[key]["backing"] == before[key]["backing"]
        assert all(after[k] == before[k] for k in before if k != key), name
        return receipt, before, after

    def claim_once(self, name, key, *, direct=False, callback=False):
        asset = self.probe if key == "probe" else self.quote
        sender, signature, args = (
            (self.wallet, CLAIM, (self.id, 2 if key == "probe" else 4))
            if direct
            else (SUBMITTER, CLAIM_FOR, (self.id, self.wallet, asset))
        )
        before = self.state()
        amount = before[key]["earned"]
        assert amount > 0
        receipt = self.typed(name, sender, self.core, signature, *args)
        after = self.state()
        self.lifecycle_event(receipt, CLAIMED, asset, self.wallet, amount)
        if callback:
            self.check_callback(receipt)
        assert after[key]["wallet"] - before[key]["wallet"] == amount
        for field in ("physical", "globalReserved", "rewardReserve", "earned"):
            assert after[key][field] - before[key][field] == -amount, (name, field)
        assert after[key]["physical"] >= after[key]["globalReserved"] >= after[key]["backing"]
        for field in ("backing", "funder", "submitter", "supply"):
            assert after[key][field] == before[key][field]
        # The first wallet action after maturity accounts for every asset.
        # The sole holder's unmaterialized USDG becomes assigned, with no transfer.
        expected_other = {k: v for k, v in before.items() if k != key}
        if callback:
            assert before["usdg"]["index"] == [2 * 10**15, 0, 2 * E6, 0]
            expected_other["usdg"] = before["usdg"] | {"index": [2 * 10**15, 0, 2 * E6, 2 * E6]}
        assert {k: v for k, v in after.items() if k != key} == expected_other, name
        again = self.typed(name + "-repeat", sender, self.core, signature, *args)
        assert not self.logs(again, self.core, CLAIMED) and self.state() == after
        return {"amount": amount, "before": before, "after": after, "repeatAfter": self.state()}

    def rejects_payout(self, name, error, *args):
        before = self.state()
        self.typed(
            name, self.wallet, self.core, CLAIM, self.id, 2, expected_error=calldata(error, *args)
        )
        after = self.state()
        assert after == before, name
        return {"before": before, "after": after}

    def exercise(self):
        initial = self.state()
        check_backing_custody(initial, self.existing_custody)
        self.callback("configure-funding-callback", FUNDER, self.core)
        receipt, pre_fund, post_fund = self.fund("fund-through-callback", "probe", 3 * E18, 3 * E18)
        self.check_callback(receipt)
        self.fund("fund-usdg-isolation", "usdg", 2 * E6, 2 * E6)
        self.callback("configure-payout-callback", self.core, self.core)
        callbacks = self.claim_once("claim-through-callback", "probe", callback=True)
        self.callback("disable-callback", ZERO, ZERO)

        tax = "setTaxedSender(address)"
        self.typed("configure-inbound-transfer-fee", self.wallet, self.probe, tax, FUNDER)
        _, taxed_before, taxed_after = self.fund(
            "fund-measured-fee-on-transfer", "probe", 100 * E18, 99 * E18
        )
        assert taxed_before["probe"]["supply"] - taxed_after["probe"]["supply"] == E18
        self.typed("configure-outbound-transfer-fee", self.wallet, self.probe, tax, self.core)
        inexact = self.rejects_payout(
            "reject-inexact-payout", INEXACT, self.probe, 99 * E18, 9801 * E18 // 100
        )
        isolated_tax = self.claim_once("claim-usdg-during-inexact-payout", "usdg")
        self.typed("restore-exact-transfers", self.wallet, self.probe, tax, ZERO)
        exact = self.claim_once("claim-after-tax-removal", "probe")

        self.fund("fund-shortfall-asset", "probe", E18, E18)
        self.fund("fund-usdg-shortfall-isolation", "usdg", E6, E6)
        healthy = self.state()
        assert healthy["probe"]["physical"] == healthy["probe"]["globalReserved"]
        self.typed(
            "simulate-one-unit-external-loss",
            self.wallet,
            self.probe,
            "simulateLoss(address,uint256)",
            self.core,
            1,
        )
        deficient = self.state()
        assert deficient["probe"] == healthy["probe"] | {
            "physical": healthy["probe"]["physical"] - 1,
            "supply": healthy["probe"]["supply"] - 1,
        }
        assert all(deficient[k] == healthy[k] for k in healthy if k != "probe")
        shortfall = self.rejects_payout(
            "reject-global-reservation-shortfall",
            SHORTFALL,
            self.probe,
            deficient["probe"]["globalReserved"] - E18,
            deficient["probe"]["physical"] - E18,
        )
        isolated_shortfall = self.claim_once("claim-usdg-during-shortfall", "usdg")
        self.typed(
            "restore-one-unit-physical-backing",
            self.wallet,
            self.probe,
            "mint(address,uint256)",
            self.core,
            1,
        )
        assert self.state()["probe"] == healthy["probe"]
        restored = self.claim_once("claim-after-backing-restoration", "probe", direct=True)
        final = self.state()
        check_backing_custody(final, self.existing_custody)
        assert final["probe"]["wallet"] - initial["probe"]["wallet"] == 103 * E18
        assert final["usdg"]["wallet"] - initial["usdg"]["wallet"] == 3 * E6
        assert final["shares"] == final["basketSupply"] == E18
        return {
            "existingCustody": self.existing_custody,
            "initial": initial,
            "callbackFunding": {"before": pre_fund, "after": post_fund},
            "callbackClaim": callbacks,
            "taxedFunding": {"before": taxed_before, "after": taxed_after},
            "inexactPayout": inexact,
            "isolatedTaxClaim": isolated_tax,
            "exactPayoutAfterTax": exact,
            "healthyBeforeLoss": healthy,
            "shortfall": shortfall,
            "isolatedShortfallClaim": isolated_shortfall,
            "restoredPayout": restored,
            "final": final,
        }


def run(run, output, bytecode):
    from .market import USDG, fund_quote

    local = run.url
    assert run.pool_manager.lower() == conversion.PM.lower()
    upstream_pm = rpc(local, "eth_getCode", [conversion.PM, "latest"])
    assert keccak(upstream_pm) == "0xbd3881180b547f5fe817545743cfb4343e96b1bc6640dcd70c106b0066e95626"
    upstream_quote = rpc(local, "eth_getCode", [USDG, "latest"])
    assert upstream_quote != "0x"

    replay = Rehearsal(run, output, USDG)
    funding = fund_quote(run, replay.wallet, 10 * E6, capture_evidence=True)
    (output / "funding.json").write_text(json.dumps(funding, indent=2) + "\n")
    with impersonated(run, (replay.creator, replay.wallet, FUNDER, SUBMITTER)):
        replay.init(bytecode)
        states = replay.exercise()
    assert rpc(local, "eth_getCode", [conversion.PM, "latest"]) == upstream_pm
    assert rpc(local, "eth_getCode", [USDG, "latest"]) == upstream_quote
    (output / "balances.json").write_text(json.dumps(states, indent=2) + "\n")
    return {
        "core": replay.core,
        "basketId": replay.id,
        "share": replay.token,
        "ledger": replay.ledger,
        "receipts": len(replay.receipts),
        "reverted": sum(row["status"] == 0 for row in replay.receipts),
    }
