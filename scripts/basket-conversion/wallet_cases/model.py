"""State model for wallet rewards, basket custody and outstanding credit on a local fork."""

import hashlib
import json
import time
from collections import Counter
from functools import lru_cache

import execution as e
from credit_evidence import CREDIT_FEE_EVENT, CREDIT_FEE_OPERATIONS, FEE_CUSTODY, STAKER_DUST_EVENT
from eth_abi import decode, encode
from eth_utils import keccak
from packed_amounts import pack_amounts
from phase_two_pin import CONVERSION_REQUEST, CREDIT_FEE_VIEW

from .local import ViewRecorder, mined_evidence

U = 10**18
DAY = 86400
RAY = 10**27
MAX = 2**256 - 1
B = "(address,address,uint24,int24,address)"
ET = [
    "bytes32",
    "(" + B + ",(bool,int256,uint160),bytes)[]",
    "uint256",
    "(uint256,uint256,uint256,uint256)",
]
ZT = ["bytes32", "uint256", "address", CONVERSION_REQUEST]


@lru_cache(None)
def topic(sig):
    return "0x" + keccak(text=sig).hex()


@lru_cache(None)
def selector(sig):
    return topic(sig)[:10]


@lru_cache(8000)
def cd(sig, *args):
    types = sig.split("(", 1)[1][:-1]
    return selector(sig) + (encode(types.split(","), args).hex() if types else "")


def words(raw):
    return tuple(int(raw[i : i + 64], 16) for i in range(2, len(raw), 64))


def addr(x):
    return "0x" + x[-40:].lower()


def digest(s):
    return hashlib.sha256(json.dumps(sorted((str(k), v) for k, v in s.items())).encode()).hexdigest()


def wait_local(url, h):
    assert url.startswith("http://127.0.0.1:")
    for i in range(1200):
        r = e.rpc(url, "eth_getTransactionReceipt", [h])
        if r is not None:
            return r
        time.sleep(0.005 if i < 120 else 0.05)
    raise TimeoutError


class WalletModel:
    def fx(self, name):
        return self.fixture["variants"][name]

    def rpc(self, m, *params):
        return e.rpc(self.url, m, list(params))

    def call(self, t, sig, *args):
        return self.views.call(t, cd(sig, *args))

    def num(self, t, sig, *args):
        return int(self.call(t, sig, *args), 16)

    def batch(self, q):
        rows = list(q.items())
        out = {}
        for start in range(0, len(rows), 125):
            group = rows[start : start + 125]
            params, block = self.views.prepare(call for _, call in group)
            responses = self.http.post(
                self.url,
                json=[
                    {"id": i, "jsonrpc": "2.0", "method": "eth_call", "params": request}
                    for i, request in enumerate(params)
                ],
                timeout=120,
            ).json()
            assert len(responses) == len(group)
            by_id = {response["id"]: response for response in responses}
            for i, (key, _) in enumerate(group):
                response = by_id[i]
                assert "result" in response and response["result"] != "0x", (key, response.get("error"))
                self.views.record(params[i], block, response["result"])
                out[key] = words(response["result"])
        assert len(out) == len(rows)
        return out

    def __init__(self, local, fixture, destination, connection):
        self.url = local
        self.fixture = fixture
        self.output = destination
        self.http = connection
        assert self.url.startswith("http://127.0.0.1:") and self.rpc("eth_chainId") == hex(4663)
        self.core, self.share, self.ledger, self.quote, self.holder, self.pool_manager, self.buyer = [
            self.fixture[k].lower()
            for k in ("core", "basket", "rewardLedger", "quote", "holder", "poolManager", "buyer")
        ]
        self.wallets = [self.holder, self.buyer] + ["0x" + format(61696 + i, "040x") for i in range(4)]
        self.assets = [t.lower() for t in self.fixture["assets"]]
        self.reward_assets = self.assets + [self.share]
        assert 1 <= len(self.assets) <= 16
        assert len(set(self.reward_assets)) == len(self.assets) + 1 and self.fixture["basketId"] == 0
        if "hookData" in self.fixture:
            assert len(self.reward_assets) == 17 and self.quote not in self.reward_assets
            self.pool_key = decode(ET, bytes.fromhex(self.fixture["hookData"][10:]))[1][1][0]
            self.pool_id = keccak(encode([B], [self.pool_key]))
            assert "0x" + self.pool_id.hex() == self.fixture["gaugePool"]
        self.market_router = self.fixture["marketRouter"].lower()
        self.views = ViewRecorder(self.output, self.core, lambda method, params: self.rpc(method, *params))
        self.initialize()

    def snapshot(self):
        # Read every balance and book at the same local block.
        q = {
            ("shares",): (self.share, cd("totalSupply()")),
            ("eligible",): (self.ledger, cd("effectiveEligibleShares()")),
            ("creditPolicy",): (self.core, cd(CREDIT_FEE_VIEW)),
        }
        for u in self.wallets:
            q["eligibility", u] = (self.ledger, cd("walletEligibility(address)", u))
            for k, fn in [
                ("balance", "balanceOf"),
                ("locked", "lockedBalanceOf"),
                ("shares", "spendableBalanceOf"),
            ]:
                q[k, u] = (self.share, cd(fn + "(address)", u))
            q["usd", u] = (self.quote, cd("balanceOf(address)", u))
            for a in self.reward_assets:
                q["earn", u, a] = (self.ledger, cd("earned(address,address)", u, a))
                if a != self.share:
                    q["balance", u, a] = (a, cd("balanceOf(address)", u))
        for u in (
            self.pool_manager,
            self.core,
            self.fixture["zap"],
            self.fixture["hook"],
            self.fixture["router"],
        ):
            q["balance", u] = (self.share, cd("balanceOf(address)", u))
        for a in self.reward_assets:
            q["dust", a] = (self.ledger, cd("treasuryDust(address)", a))
            q["index", a] = (self.ledger, cd("rewardIndexState(address)", a))
            q["reward_reserve", a] = (self.core, cd("basketHolderRewardReserve(uint256,address)", 0, a))
            q["physical", a] = (a, cd("balanceOf(address)", self.core))
            q["reserved", a] = (self.core, cd("globalReservedByToken(address)", a))
            q["treasury", a] = (self.core, cd("treasuryAccrued(address)", a))
            if a != self.share:
                q["feeCustody", a] = (self.core, cd("reservedByAccount(bytes32,address)", FEE_CUSTODY, a))
                q["stakerEligible", a] = (self.core, cd("canAccrueStakerRewards(address)", a))
                q["globalBook", a] = (self.core, cd("rewardAsset(address)", a))
                q["principal", a] = (self.core, cd("outstandingPrincipal(uint256,address)", 0, a))
                q["vault", a] = (self.core, cd("vaultBalance(uint256,address)", 0, a))
                q["custody", a] = (self.core, cd("reservedByAccount(bytes32,address)", self.backing, a))
        for i in self.loans:
            q["loan", i] = (self.core, cd("loan(uint256)", i))
        state = {k: v[0] if len(v) == 1 else v for k, v in self.batch(q).items()}
        for asset in self.assets:
            state["globalBook", asset] = state["globalBook", asset][4:7]
        return state

    def initialize(self):
        self.loans = {}
        self.written_off = Counter()
        self.counts = Counter()
        self.errors = Counter()
        self.peaks = Counter()
        self.settle = Counter()
        self.amounts = Counter()
        self.checks = 0
        self.seq = 0
        self.backing = bytes.fromhex(self.call(self.core, "basketCustodyAccount(uint256)", 0)[2:])
        self.state = self.snapshot()
        assert self.state["eligible",] == 0
        self.wallet = {u: self.state["eligibility", u] for u in self.wallets}
        self.owed = {
            (u, a): self.state["earn", u, a] * RAY for u in self.wallets for a in self.reward_assets
        }
        self.indices = {a: self.state["index", a][0] for a in self.reward_assets}
        self.remainders = {a: 0 for a in self.reward_assets}
        self.reserve = {a: self.state["reward_reserve", a] for a in self.reward_assets}
        self.stamp = int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)
        self.check_state(self.state)

    def mature(self, at):
        # A change in eligible supply starts a new denominator for all reward legs.
        for u, (m, p, start, ready) in list(self.wallet.items()):
            if p and at >= ready:
                self.wallet[u] = (m + p, 0, 0, 0)
                self.remainders.update(dict.fromkeys(self.reward_assets, 0))

    def weight(self):
        return sum(w[0] for w in self.wallet.values())

    def move_shares(self, src, dst, n):
        # Spend pending units first. Incoming units dilute only the pending balance's age.
        if n == 0 or src == dst:
            return
        if src in self.wallets:
            m, p, t, b = self.wallet[src]
            removed = max(n - p, 0)
            p = max(p - n, 0)
            assert removed <= m
            self.wallet[src] = (m - removed, p, t if p else 0, b if p else 0)
            if removed:
                self.remainders.update(dict.fromkeys(self.reward_assets, 0))
                if self.weight() == 0:
                    for k in self.owed:
                        self.owed[k] -= self.owed[k] % RAY
        if dst in self.wallets:
            m, p, t, b = self.wallet[dst]
            start = self.stamp - p * min(self.stamp - t, DAY) // (p + n)
            self.wallet[dst] = (m, p + n, start, (start + DAY + 3599) // 3600 * 3600)

    def apply_receipt(self, receipt, op):
        # Apply logs in receipt order, using the eligible weight at each individual credit.
        ev = Counter()
        for row in receipt["logs"]:
            emitter = row["address"].lower()
            t = row["topics"]
            x = words(row["data"])
            if not t:
                continue
            if emitter == self.share and t[0] == topic("Transfer(address,address,uint256)"):
                self.move_shares(addr(t[1]), addr(t[2]), x[0])
            if emitter == self.ledger and t[0] == topic("RewardIndexed(address,uint256,uint256)"):
                a = addr(t[1])
                v, idx = x
                increase, self.remainders[a] = divmod(v * RAY + self.remainders[a], self.weight())
                self.indices[a] += increase
                assert idx == self.indices[a], ("index", op, a, idx, self.indices[a])
                self.reserve[a] += v
                self.amounts["accepted"] += 1
                ev[a] += v
                if op.startswith("settle"):
                    self.settle[a] += v
                for u in self.wallets:
                    self.owed[u, a] += self.wallet[u][0] * increase
            if emitter != self.core:
                continue
            if t[0] == topic("BasketHolderRewardClaimed(uint256,address,address,uint256)"):
                a, u = (addr(t[2]), addr(t[3]))
                v = x[0]
                assert self.owed[u, a] // RAY == v > 0, ("claim", a, u, v, self.owed[u, a])
                self.owed[u, a] -= v * RAY
                self.reserve[a] -= v
                self.amounts["payouts"] += 1
            if t[0] == topic("BasketHolderRewardDustRouted(uint256,address,uint256)"):
                self.reserve[addr(t[2])] -= x[0]
                self.amounts["dust"] += 1
            if t[0] == topic(
                "LoanOriginated(uint256,address,uint256,address,uint256,uint256,uint256,uint256,uint256,uint40)"
            ):
                i = int(t[1], 16)
                owner = addr(t[2])
                _, size, fee, lock, debt, penalty, end = x
                assert (
                    fee == (size + 99) // 100
                    and lock == size - fee
                    and (debt == (lock * 95 + 99) // 100)
                    and (penalty == (debt + 19) // 20)
                    and (end == self.stamp + 30 * DAY)
                )
                assert i not in self.loans
                self.loans[i] = [owner, lock, fee, debt, penalty, end]
            if t[0] == topic("LoanImpairedPrincipalWrittenOff(uint256,uint256,address,uint256)"):
                asset = addr(t[3])
                assert int(t[2], 16) == self.fixture["basketId"]
                principal = self.loans[int(t[1], 16)][3]
                assert x == (self.fixture["bundleAmounts"][self.assets.index(asset)] * principal // U,)
                self.written_off[asset] += x[0]
            if t[0] == topic("LoanExtended(uint256,uint40)"):
                i = int(t[1], 16)
                self.loans[i][-1] += 30 * DAY
                assert self.loans[i][-1] == x[0]
            if t[0] in (
                topic("LoanRepaid(uint256,address,address)"),
                topic("LoanRecovered(uint256,address,address,uint256,uint256)"),
            ):
                i = int(t[1], 16)
                u, lock, fee, debt, penalty, end = self.loans.pop(i)
                assert u == addr(t[2])
                if len(x) == 2:
                    assert x == (debt + penalty, lock - debt - penalty)
        return ev

    def check_state(self, s):
        # Match the independent flow model against custody, balance and loan views.
        supply = s["shares",]
        assert s["eligible",] == self.weight(), ("weight", s["eligible",], self.weight())
        assert supply == sum((v for k, v in s.items() if k[0] == "balance" and len(k) == 2)), (
            "supply",
            supply,
            sum((v for k, v in s.items() if k[0] == "balance" and len(k) == 2)),
        )
        for u in self.wallets:
            assert s["eligibility", u] == self.wallet[u], (
                "maturity",
                u,
                s["eligibility", u],
                self.wallet[u],
            )
            assert s["balance", u] == sum(self.wallet[u][:2]) == s["shares", u] + s["locked", u]
            assert s["locked", u] == sum(entry[1] for entry in self.loans.values() if entry[0] == u)
        for i, (u, lock, fee, debt, penalty, end) in self.loans.items():
            entry = s["loan", i]
            assert entry[1:8] == (int(u, 16), 0, lock, fee, debt, penalty, end)
            assert entry[10] == len(self.assets)
            assert entry[11:11 + len(self.assets)] == tuple(int(a, 16) for a in self.assets)
            assert entry[12 + len(self.assets):] == tuple(b * debt // U for b in self.fixture["bundleAmounts"])
        for a, b in zip(self.assets, self.fixture["bundleAmounts"]):
            assert s["principal", a] == sum(b * entry[3] // U for entry in self.loans.values()), (
                "debt",
                a,
                s["principal", a],
                self.loans,
            )
            assert s["custody", a] == s["vault", a] == (supply * b + U - 1) // U - s["principal", a] - self.written_off[a], (
                "backing",
                a,
                s["vault", a],
                s["principal", a],
                supply,
            )
        for a in self.reward_assets:
            assert s["physical", a] >= s["reserved", a] >= self.reserve[a] + s.get(("vault", a), 0), (
                "solvency",
                a,
                s["physical", a],
                s["reserved", a],
                self.reserve[a],
            )
            assert s["reward_reserve", a] == self.reserve[a], (
                "reserve",
                a,
                s["reward_reserve", a],
                self.reserve[a],
            )
            assert s["index", a][0] == self.indices[a]
            for u in self.wallets:
                assert s["earn", u, a] == self.owed[u, a] // RAY, (
                    "entitlement",
                    u,
                    a,
                    s["earn", u, a],
                    self.owed[u, a] // RAY,
                )
            outstanding = sum(s["earn", u, a] for u in self.wallets) + s["dust", a]
            assert outstanding <= self.reserve[a]
            if self.weight() == 0:
                assert outstanding == self.reserve[a], ("empty", a, outstanding, self.reserve[a])
        self.checks += 1

    def credit_fees(self, payload, receipt, previous, indexed):
        selected = payload[:10]
        kinds = [kind for kind, signatures in enumerate(CREDIT_FEE_OPERATIONS)
                 if selected in set(map(selector, signatures))]
        events = [
            (index, row) for index, row in enumerate(receipt["logs"])
            if row["address"].lower() == self.core and row["topics"][0] == topic(CREDIT_FEE_EVENT)
        ]
        if not kinds:
            assert not events, "unrelated operation credited basket credit fees"
            return None
        kind, = kinds
        allocation = self.state["creditPolicy",]
        assert allocation == previous["creditPolicy",]
        burned = previous["shares",] - self.state["shares",]
        if kind != 1:
            burns = [
                index for index, row in enumerate(receipt["logs"])
                if row["address"].lower() == self.share and row["topics"][0] == topic("Transfer(address,address,uint256)")
                and int(row["topics"][2], 16) == 0 and words(row["data"]) == (burned,)
            ]
            assert len(burns) == 1 and all(index > burns[0] for index, _ in events), "fee precedes collateral burn"
        staker_dust = Counter()
        for log in receipt["logs"]:
            if log["address"].lower() == self.core and log["topics"][0] == topic(STAKER_DUST_EVENT):
                staker_dust[addr(log["topics"][1])] += words(log["data"])[0]
        fee_rows = {}
        holder_weight = self.state["eligible",]
        for asset, bundle in zip(self.assets, self.fixture["bundleAmounts"]):
            backing_removed = (bundle * previous["shares",] + U - 1) // U - (
                bundle * self.state["shares",] + U - 1
            ) // U
            principal = self.state["principal", asset] - previous["principal", asset]
            physical = self.state["physical", asset] - previous["physical", asset]
            vault = self.state["vault", asset] - previous["vault", asset]
            caller = 0
            if kind == 0:
                gross = backing_removed
                assert principal >= 0 and physical == -principal and vault == -gross - principal
            elif kind == 1:
                gross = physical
                assert principal == vault == burned == 0 and gross >= 0
            else:
                penalty = backing_removed + principal
                caller = penalty * 2_000 // 10_000
                gross = penalty - caller
                assert principal <= 0 and physical == -caller and vault == -penalty
            assert gross >= 0
            staker_eligible = bool(self.state["stakerEligible", asset])
            # These fixtures use healthy, unrestricted reward assets for all positive fees.
            holders = gross * allocation[0] // 10_000 if holder_weight else 0
            stakers = gross * allocation[1] // 10_000 if staker_eligible else 0
            treasury = gross - holders - stakers
            books = dict(
                indexed=indexed[asset],
                holderReserve=self.state["reward_reserve", asset] - previous["reward_reserve", asset],
                stakerReserve=self.state["globalBook", asset][1] - previous["globalBook", asset][1],
                treasury=self.state["treasury", asset] - previous["treasury", asset],
                feeCustody=self.state["feeCustody", asset] - previous["feeCustody", asset],
                globalReserved=self.state["reserved", asset] - previous["reserved", asset],
                physical=physical, vault=vault, principal=principal,
            )
            assert (books["indexed"], books["holderReserve"], books["stakerReserve"], books["treasury"],
                    books["feeCustody"], books["globalReserved"]) == (
                holders, holders, stakers - staker_dust[asset], treasury + staker_dust[asset],
                stakers + treasury, physical,
            )
            if kind == 2:
                receiver = receipt["from"].lower()
                assert self.state["balance", receiver, asset] - previous["balance", receiver, asset] == caller
            if gross:
                fee_rows[asset] = dict(gross=gross, holders=holders, stakers=stakers, treasury=treasury,
                                       caller=caller, holderWeight=holder_weight, stakerEligible=staker_eligible,
                                       books=books)
        observed = {}
        for _, event in events:
            _, loan, basket, asset = event["topics"]
            asset = addr(asset)
            assert int(basket, 16) == self.fixture["basketId"] and asset not in observed
            observed[asset] = (int(loan, 16), *words(event["data"]))
        assert set(observed) == set(fee_rows), "credit fee event omits an underlying"
        for asset, fee in fee_rows.items():
            loan_id, operation, gross, holders, stakers, treasury = observed[asset]
            assert (operation, gross, holders, stakers, treasury) == (
                kind, fee["gross"], fee["holders"], fee["stakers"], fee["treasury"],
            )
            fee["loanId"] = loan_id
        return dict(kind=kind, allocation=allocation, assets=fee_rows)

    def send(self, op, u, t, data, err=None, at=None, amount=None):
        target = at or self.stamp + 1
        assert target > self.stamp
        self.rpc("evm_setNextBlockTimestamp", target)
        tx = {"from": u, "to": t, "data": data, "gas": hex(e.CAP)}
        h = self.rpc("eth_sendTransaction", tx)
        r = wait_local(self.url, h)
        block = self.rpc("eth_getBlockByNumber", r["blockNumber"], False)
        self.stamp = int(block["timestamp"], 16)
        mined = mined_evidence(lambda method, params: self.rpc(method, *params), h, tx, r, block)
        assert target == self.stamp
        assert r["from"].lower() == u and r["to"].lower() == t.lower() and (r["transactionHash"] == h)
        self.seq += 1
        ok = int(r["status"], 16)
        reason = ""
        trace = mined["trace"]
        if not ok or err:
            reason = trace.get("output", "")[:10]
            if not (err and not ok and reason == selector(err)):
                failure = {"kind": op, **mined, "expected": err}
                (self.output / "failure.json").write_text(json.dumps(failure, indent=2) + "\n")
                raise AssertionError((self.seq, op, err, reason, trace.get("output", "")[:200], ok))
            assert not r["logs"]
            self.errors[op] += 1
        else:
            self.counts[op] += 1
        prev = self.state
        self.mature(self.stamp)
        ev = self.apply_receipt(r, op)
        self.state = self.snapshot()
        self.check_state(self.state)
        if not ok:
            assert all(
                (self.state[k] == v for k, v in prev.items() if k[0] not in ("eligible", "eligibility", "stakerEligible"))
            ), ("rollback", op)
        if ok and op == "fund":
            assert ev == Counter({amount[0]: amount[1]})
        if ok and op in ("mint", "redeem", "buy", "sell"):
            for a, bundle in zip(self.assets, self.fixture["bundleAmounts"]):
                fee = (bundle * 10**15 + U - 1) // U
                if op in ("sell", "redeem"):
                    fee = min(fee, prev["vault", a] - self.state["vault", a])
                expected = fee * 3 // 4 if self.weight() else 0
                assert ev[a] == expected, (op, a, expected, ev[a])
        if ok and op.startswith("claim"):
            a, users = amount
            for w in set(users):
                key = ("balance", w) if a == self.share else ("balance", w, a)
                assert self.state[key] - prev[key] == prev["earn", w, a], ("payment", w, a)
        gas = int(r["gasUsed"], 16)
        self.peaks[op] = max(self.peaks[op], gas)
        item = {
            "sequence": self.seq,
            "kind": op,
            "when": self.stamp,
            **mined,
            "expected": err,
            "actual": reason,
            "before": digest(prev),
            "after": digest(self.state),
            "openLoans": len(self.loans),
        }
        if ok and t.lower() == self.core:
            credit_fees = self.credit_fees(data, r, prev, ev)
            if credit_fees is not None:
                item["creditFees"] = credit_fees
        (self.output / f"{self.seq:05}.json").write_text(json.dumps(item, separators=(",", ":")))
        self.last_receipt = r
        self.last_item = item
        return trace

    def zap(self, u, buy, size, at=None):
        operation = "buy" if buy else "sell"
        x = self.fx(operation)["zapData"]
        pool, _, _, req = decode(ZT, bytes.fromhex(x[10:]))
        payload = x[:10] + encode(ZT, (pool, size, u, (self.stamp + 200 * DAY, *req[1:]))).hex()
        prev = self.state
        self.send(operation, u, self.fixture["zap"], payload, at=at)
        share_delta = self.state["balance", u] - prev["balance", u]
        usd_delta = self.state["usd", u] - prev["usd", u]
        expected_shares = size if buy else -size
        assert size > 0 and share_delta == expected_shares, (
            f"Zap {operation} changed share balance by {share_delta}, expected {expected_shares}"
        )
        assert usd_delta < 0 if buy else usd_delta > 0, (
            f"Zap {operation} changed USDG balance in the wrong direction ({usd_delta})"
        )

    def direct(self, u, mint, size, err=None, bad=False, at=None):
        quote = self.call(
            self.core, "quoteMint(uint256,uint256)" if mint else "quoteRedeem(uint256,uint256)", 0, size
        )
        vals = list(decode(["uint256[]"], bytes.fromhex(quote[2:]))[0])
        if bad:
            vals[-1] += -1 if mint else 1
        name = "mint" if mint else "redeem"
        prev = self.state
        self.send(
            name,
            u,
            self.core,
            cd(name + "(uint256,uint256,address,bytes)", 0, size, u, pack_amounts(vals)),
            err=err,
            at=at,
        )
        if not err:
            for a, v in zip(self.assets, vals):
                assert self.state["balance", u, a] - prev["balance", u, a] == (-v if mint else v)

    def fund(self, u, a, v, at=None, err=None):
        self.send(
            "fund",
            u,
            self.core,
            cd("fundBasketHolderRewards(uint256,address,uint256)", 0, a, v),
            at=at,
            amount=(a, v),
            err=err,
        )

    def claim(self, u, a, caller=None):
        if caller is None:
            index = 0 if a == self.share else self.assets.index(a) + 1
            self.send(
                "claim-direct",
                u,
                self.core,
                cd("claimBasketHolderRewards(uint256,uint32)", 0, 1 << index),
                amount=(a, [u]),
            )
        else:
            self.send(
                "claim-for",
                caller,
                self.core,
                cd("claimBasketHolderRewardFor(uint256,address,address)", 0, u, a),
                amount=(a, [u]),
            )

    def claim_all(self, a):
        self.send(
            "claim-batch",
            self.wallets[-1],
            self.core,
            cd("claimForMany(uint256,address,address[])", 0, a, tuple(self.wallets + self.wallets[:2])),
            amount=(a, self.wallets),
        )

    def borrow(self, u, n, err=None):
        before = set(self.loans)
        prev = self.state
        self.send("borrow", u, self.core, cd("borrow(uint256,uint256,address)", 0, n, u), err)
        if not err:
            (i,) = set(self.loans) - before
            for a, b in zip(self.assets, self.fixture["bundleAmounts"]):
                assert self.state["balance", u, a] - prev["balance", u, a] == b * self.loans[i][3] // U
            return i

    def repay(self, i, u, err=None):
        prev = self.state
        princ = self.loans[i][3] if i in self.loans else 0
        self.send("repay", u, self.core, cd("repay(uint256)", i), err)
        if not err:
            assert i not in self.loans
            for a, b in zip(self.assets, self.fixture["bundleAmounts"]):
                assert prev["balance", u, a] - self.state["balance", u, a] == b * princ // U

    def extend(self, i, u, err=None, at=None, bad=False):
        pay = decode(
            ["address[]", "uint256[]"],
            bytes.fromhex(self.call(self.core, "quoteExtension(uint256)", i)[2:]),
        )[1]
        if bad:
            pay = (*pay[:-1], pay[-1] - 1)
        self.send("extend", u, self.core, cd("extend(uint256,bytes)", i, pack_amounts(pay)), err, at=at)

    def recover(self, i, u, err=None, at=None):
        prev = self.state
        if i in self.loans:
            _boundary, burn, _returned, _assets, payouts, _protocol = decode(
                ["(uint256,uint256,uint256,address[],uint256[],uint256[])"],
                bytes.fromhex(self.call(self.core, "quoteRecovery(uint256)", i)[2:]),
            )[0]
        self.send("recover", u, self.core, cd("recover(uint256)", i), err, at=at)
        if not err:
            assert i not in self.loans and prev["shares",] - self.state["shares",] == burn
            for a, p in zip(self.assets, payouts):
                assert self.state["balance", u, a] - prev["balance", u, a] == p

    def swap(self, u, sell, n):
        zero = (self.pool_key[0] == self.share) == sell
        sig = "run(" + B + ",uint256,int256,bool,uint160)"
        price_limit = 4295128740 if zero else 1461446703485210103287273052203988822378723970341
        args = encode([B, "uint256", "int256", "bool", "uint160"], [self.pool_key, 0, -n, zero, price_limit])
        operation = "swap-out" if sell else "swap-in"
        prev = self.state
        self.send(operation, u, self.market_router, selector(sig) + args.hex())
        share_delta = self.state["balance", u] - prev["balance", u]
        usd_delta = self.state["usd", u] - prev["usd", u]
        spent, received = (-share_delta, usd_delta) if sell else (-usd_delta, share_delta)
        assert 0 < spent == n, f"{operation} spent {spent} input units, expected {n}"
        assert received > 0, f"{operation} received {received} output units, expected a positive amount"

    def settle_pool(self, a):
        self.send(
            "settle-share" if a == self.share else "settle-usdg",
            self.wallets[-1],
            self.core,
            cd("settleProtocolPoolRevenue(bytes32,address)", self.pool_id, a),
        )

    def system_balances(self):
        t, c = (self.share, self.core)
        z = self.state
        x = {k: z[k, t] for k in ("physical", "treasury", "reserved", "reward_reserve")}
        for fn in (
            "totalCreatorRevenue",
            "fundedGlobalRewards",
            "outstandingGlobalRewardLiability",
            "unfundedSwapRewards",
        ):
            x[fn] = self.num(c, fn + "(address)", t)
        x.update(
            supply=z["shares",],
            pool=z["balance", self.pool_manager],
            core=z["balance", c],
            weight=self.weight(),
        )
        # Funded global rewards include treasury accrual. This fixture has no other global liability.
        assert (
            x["supply"] == x["pool"] + x["core"]
            and x["core"] == x["physical"] == x["reserved"]
            and (x["reward_reserve"] == x["weight"] == 0)
        )
        assert x["reserved"] == x["totalCreatorRevenue"] + x["fundedGlobalRewards"]
        assert x["fundedGlobalRewards"] == x["treasury"] == x["outstandingGlobalRewardLiability"] and (
            not x["unfundedSwapRewards"]
        )
        return x
