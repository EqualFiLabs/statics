"""Seeded wallet walks and focused boundary scenarios."""

import random

import execution as e
from eth_abi import decode, encode

from .model import DAY, ET, MAX, RT, ZT, B, U, WalletModel, cd, selector


class Scenarios(WalletModel):
    def exercise(self, seed_value, steps):
        for u in self.wallets:
            self.rpc("anvil_impersonateAccount", u)
            self.rpc("anvil_setBalance", u, hex(100 * U))
        for u in self.wallets[2:]:
            self.send(
                "usd-transfer", self.holder, self.quote, cd("transfer(address,uint256)", u, 5000 * 10**6)
            )
        for u in self.wallets:
            for a, to in (
                (self.quote, self.market_router),
                (self.share, self.market_router),
                (self.share, self.core),
                (self.share, self.fixture["zap"]),
                (self.quote, self.fixture["zap"]),
            ):
                if self.num(a, "allowance(address,address)", u, to) < 1000 * U:
                    self.send("approval", u, a, cd("approve(address,uint256)", to, MAX))
            self.zap(u, True, 40 * U)
            self.direct(u, False, 16 * U)
            for a in self.assets:
                self.send("approval", u, a, cd("approve(address,uint256)", self.core, MAX))
        early = min(w[-1] for w in self.wallet.values())
        self.fund(
            self.holder,
            self.assets[0],
            1,
            early - 1,
            "BasketHolderRewardFundingUnavailable(uint256,address)",
        )
        self.fund(self.holder, self.assets[0], 1, early)
        for a in self.reward_assets:
            self.fund(self.buyer, a, 10**12 + 37)
        self.direct(self.buyer, True, U + 111, "MaximumInputExceeded(address,uint256,uint256)", True)
        self.direct(self.buyer, False, U + 11, "MinimumOutputNotMet(address,uint256,uint256)", True)
        self.direct(self.buyer, True, U + 111)
        self.swap(self.buyer, False, 10**6)
        self.swap(self.buyer, True, U // 5)
        self.settle_pool(self.share)
        self.settle_pool(self.quote)
        self.zap(self.buyer, False, U)
        i = self.borrow(self.buyer, 2 * U + 732)
        j = self.borrow(self.buyer, 3 * U + 129)
        self.direct(
            self.buyer,
            False,
            self.state["shares", self.buyer] + 1,
            "InsufficientSpendableBalance(address,uint256,uint256)",
        )
        self.extend(i, self.holder, "UnauthorizedBorrower(uint256,address)")
        self.extend(i, self.buyer, "InsufficientTransferReceived(address,uint256,uint256)", bad=True)
        self.repay(i, self.holder)
        self.repay(i, self.holder, "LoanNotFound(uint256)")
        self.extend(j, self.buyer, at=self.loans[j][-1])
        end = self.loans[j][-1]
        self.extend(j, self.buyer, "LoanExpired(uint256,uint40)", at=end + 1)
        grace = self.num(self.core, "recoveryGracePeriod()")
        self.recover(j, self.holder, "LoanNotRecoverable(uint256,uint256)", at=end + grace)
        self.recover(j, self.holder, at=end + grace + 1)
        self.recover(j, self.holder, "LoanNotFound(uint256)")
        self.claim_all(self.share)
        self.claim_all(self.assets[2])
        return self.walk(seed_value, steps)

    def walk(self, seed, steps):
        rng = random.Random(seed)
        pick = rng.choice

        def ready():
            return [u for u in self.wallets if self.state["shares", u] > 3 * U]

        def jump(seconds):
            # A transfer-free block models idle periods and tests unsynchronized view results.
            self.rpc("evm_setNextBlockTimestamp", self.stamp + seconds)
            self.rpc("evm_mine")
            self.stamp += seconds
            self.mature(self.stamp)
            prev = self.state
            self.state = self.snapshot()
            self.check_state(self.state)
            assert all(
                (prev[k] == v for k, v in self.state.items() if k[0] not in ["eligible", "eligibility"])
            )
            self.counts["idle-block"] += 1

        def boundary():
            candidate = min(
                (b for m, p, t, b in self.wallet.values() if p and b > self.stamp + 2), default=0
            )
            if not candidate:
                self.direct(pick(self.wallets), True, U // 10)
                candidate = min((b for m, p, t, b in self.wallet.values() if p and b > self.stamp + 2))
            for delta in (-1, 0, 1):
                self.fund(self.buyer, pick(self.assets), rng.randrange(1, 10**10), at=candidate + delta)

        for j in range(steps):
            u = pick(self.wallets)
            a = pick(self.reward_assets)
            n = rng.randrange(10**16, 4 * 10**17)
            op = rng.randrange(20)
            if j % 53 == 0:
                boundary()
                continue
            if j % 61 == 1:
                jump(32 * DAY + 1)
                continue
            if j % 43 == 2:
                self.direct(u, True, n, "MaximumInputExceeded(address,uint256,uint256)", True)
                self.direct(u, False, n, "MinimumOutputNotMet(address,uint256,uint256)", True)
                continue
            if j % 79 == 4:
                self.send(
                    "peer",
                    u,
                    self.share,
                    cd("transfer(address,uint256)", pick([v for v in self.wallets if v != u]), 1),
                    "TransferNotAuthorized(address,address,uint256)",
                )
                continue
            if op == 0:
                jump(pick([1, 3599, 3600, 3601, 22 * 3600, DAY - 1, DAY, DAY + 1, 25 * 3600, 7 * DAY]))
            elif op in [1, 2]:
                self.direct(u, op == 1, n)
            elif op in [3, 4]:
                self.zap(u, op == 3, n)
            elif op in [5, 6]:
                self.swap(u, op == 5, n if op == 5 else rng.randrange(10**5, 10**6))
                if j % 2:
                    self.settle_pool(self.share if op == 5 else self.quote)
            elif op in [7, 8]:
                self.fund(u, a, pick([1, 2, 999, 10**9 + 1, 10**12 - 1, 10**13 + 13]))
            elif op in [9, 10]:
                self.claim(u, a, pick(self.wallets) if op == 9 else None)
            elif op == 11:
                self.claim_all(a)
            elif op in [12, 13] and len(self.loans) < 12 and ready():
                self.borrow(pick(ready()), n)
            elif op in [14, 15, 16, 17] and self.loans:
                i = pick(sorted(self.loans))
                owner = self.loans[i][0]
                end = self.loans[i][-1]
                limit = end + self.num(self.core, "recoveryGracePeriod()")
                if op == 14:
                    self.repay(i, pick([w for w in self.wallets if w != owner]))
                elif op == 15:
                    self.extend(i, owner, "LoanExpired(uint256,uint40)" if self.stamp >= end else None)
                elif op == 16:
                    self.recover(
                        i, u, "LoanNotRecoverable(uint256,uint256)" if self.stamp + 1 <= limit else None
                    )
                else:
                    self.direct(
                        owner,
                        False,
                        self.state["shares", owner] + 1,
                        "InsufficientSpendableBalance(address,uint256,uint256)",
                    )
            elif op == 18:
                self.send("sync", u, self.core, cd("syncBasketHolderRewardDust(uint256,address)", 0, a))
            else:
                self.fund(u, self.share, n // 1000)
            for w in self.wallets:
                if self.state["shares", w] < 3 * U:
                    self.zap(w, True, 8 * U)
                if min(self.state["balance", w, x] for x in self.assets) < 2 * 10**15:
                    self.zap(w, True, 10 * U)
                    self.direct(w, False, 8 * U)
        jump(200 * DAY)
        for i in list(self.loans):
            if self.stamp > self.loans[i][-1] + self.num(self.core, "recoveryGracePeriod()"):
                self.recover(i, pick(self.wallets))
            else:
                self.repay(i, self.loans[i][0])
        self.settle_pool(self.quote)
        self.settle_pool(self.share)
        for u in self.wallets:
            if self.state["balance", u]:
                self.direct(u, False, self.state["balance", u])
        assert self.weight() == 0 and all(self.wallet[u][:2] == (0, 0) for u in self.wallets)
        for a in self.reward_assets:
            for _ in range(2):
                self.send(
                    "sync", self.holder, self.core, cd("syncBasketHolderRewardDust(uint256,address)", 0, a)
                )
            self.claim_all(a)
            self.claim_all(a)
            assert self.reserve[a] == 0
        # The payout in basket shares restarts warm-up. Burn those pending units, even below the minimum fee.
        for u in self.wallets:
            if self.state["balance", u]:
                self.direct(u, False, self.state["balance", u])
        assert self.weight() == 0 and all(not self.state["balance", u] for u in self.wallets)
        systems = self.system_balances()
        assert sum(self.reserve.values()) == 0 and self.settle[self.share] > 0
        # New epoch receives no fractional residue.
        self.direct(self.holder, True, U)
        self.fund(self.buyer, self.assets[0], 10**12 + 7, at=self.wallet[self.holder][3])
        self.claim(self.holder, self.assets[0])
        self.direct(self.holder, False, U)
        assert self.weight() == 0 and (not self.loans) and (sum(self.reserve.values()) == 0)
        assert all(v == 0 for v in self.owed.values())
        assert systems == self.system_balances()
        return systems

    def edges(self):
        y, h, c, t = (self.buyer, self.holder, self.core, self.share)
        u = U
        for w in [y, h]:
            self.rpc("anvil_impersonateAccount", w)
            self.rpc("anvil_setBalance", w, hex(50 * u))

        def convert(mode, path, shares, expect="", late=False, expired=False):
            raw = self.fx(mode)["hookData" if path == "router" else "zapData"]
            deadline = self.stamp + (0 if expired else 1)
            buy = mode == "buy"
            if path == "router":
                pool, steps, _pre, bounds = decode(ET, bytes.fromhex(raw[10:]))
                key, params, data = steps[0]
                req = decode([RT], data)[0]
                data = encode([RT], [(deadline, *req[1:])])
                step = (key, (params[0], shares if buy else -shares, params[2]), data)
                bounds = (
                    1 if late else 10**12,
                    0 if buy else MAX if late else 1,
                    shares if buy else 0,
                    deadline,
                )
                payload = raw[:10] + encode(ET, (pool, [step], 0 if buy else shares, bounds)).hex()
            else:
                pool, _, _, r = decode(ZT, bytes.fromhex(raw[10:]))
                payload = (
                    raw[:10]
                    + encode(
                        ZT, (pool, shares, y, (deadline, (1 if buy else MAX) if late else r[1], *r[2:]))
                    ).hex()
                )
            before = self.state
            receipt = self.send(path + "-" + mode, y, self.fixture[path], payload, expect or None)
            if expect:
                if late:
                    trace = self.rpc(
                        "debug_traceTransaction", receipt["transactionHash"], {"tracer": "callTracer"}
                    )
                    swaps = [
                        entry
                        for entry in e.trace_calls(trace)
                        if entry.get("to", "").lower() == self.pool_manager
                        and entry.get("input", "").startswith(self.swap_selector)
                    ]
                    assert len(swaps) == (17 if path == "router" else 16), len(swaps)
                    print("late", path, mode, len(swaps))
                return
            assert self.state["balance", y] - before["balance", y] == (shares if buy else -shares)
            assert (
                self.state["usd", y] < before["usd", y] if buy else self.state["usd", y] > before["usd", y]
            )

        self.swap_selector = selector("swap(" + B + ",(bool,int256,uint160),bytes)")
        for path in ("router", "zap"):
            for side in ("buy", "sell"):
                convert(side, path, u, "ConversionExpired()", expired=True)
            convert("buy", path, 10 * u)
        for a in self.assets:
            self.send("approve", y, a, cd("approve(address,uint256)", c, MAX))
        self.direct(y, False, 5 * u)
        i = self.borrow(y, 3 * u + 391)
        j = self.borrow(y, 4 * u + 17)
        self.borrow(y, 1, "InvalidShares()")
        self.borrow(y, 100, "InvalidShares()")
        self.borrow(y, 1000, "ZeroPrincipal()")
        self.send(
            "unowned-close",
            h,
            t,
            cd("closeCredit(address,uint256,uint256)", y, 1, 1),
            "OnlyProtocol(address)",
        )
        self.send("unowned-burn", h, t, cd("burn(address,uint256)", y, 1), "OnlyProtocol(address)")
        for path in ("router", "zap"):
            convert(
                "sell",
                path,
                self.state["shares", y] + 1,
                "InsufficientSpendableBalance(address,uint256,uint256)",
            )
        for path in ("router", "zap"):
            for mode in ["buy", "sell"]:
                convert(mode, path, u, "ConversionBound()", late=True)
            convert("sell", path, u)
        self.direct(y, False, self.state["shares", y])
        assert self.state["shares", y] == 0 and self.state["locked", y] == self.state["balance", y] > 0
        early = self.wallet[y][3]
        assert early > self.stamp + 2
        a = self.assets[0]

        def bound(t):
            if self.wallet[h][3] and t < self.wallet[h][3] and (self.weight() == 0):
                return "BasketHolderRewardFundingUnavailable(uint256,address)"

        self.fund(y, a, 10**11, early - 1, bound(early - 1))
        before = self.state["earn", y, a]
        assert before == 0
        self.fund(y, a, 10**11, early)
        assert self.state["earn", y, a] > 0 and self.wallet[y][0] == self.state["locked", y]
        self.fund(y, a, 10**11, early + 1)
        self.claim(y, a, h)
        self.claim(y, a, h)
        self.repay(i, y)
        assert self.state["locked", y] == self.loans[j][1]
        # Repayment remains valid during the recovery grace window.
        end = self.loans[j][5]
        grace = self.num(c, "recoveryGracePeriod()")
        self.recover(j, h, "LoanNotRecoverable(uint256,uint256)", at=end + grace - 1)
        self.repay(j, y)
        self.recover(j, h, "LoanNotFound(uint256)")
        # Tiny mints may consume more in fees than they return. Compare exact quotes.
        for value in [1, 999, 1000, 1001, 10**15 - 1, 10**15, 10**15 + 1]:
            self.direct(y, True, value)
            self.direct(y, False, value)
        assert not self.loans

    def rounding(self):
        y = self.buyer
        self.rpc("anvil_impersonateAccount", y)
        self.rpc("anvil_setBalance", y, hex(50 * U))
        self.zap(y, True, 10 * U)
        self.direct(y, False, 3 * U)
        for a in self.assets:
            self.send("approve", y, a, cd("approve(address,uint256)", self.core, MAX))
        assert set(self.fixture["bundleAmounts"]) == {10**15}
        fee = 10**15
        cases = []
        for eligible in (False, True):
            if eligible:
                self.fund(y, self.assets[0], 10**12, at=max(x[-1] for x in self.wallet.values()))
            for residue in (0, 1, 499, 999):
                for delta in [-1, 0, 1]:
                    align = (residue - self.state["shares",]) % 1000
                    if align:
                        self.direct(y, True, align)
                    start = self.state["shares",]
                    assert start % 1000 == residue and bool(self.weight()) == eligible
                    first = fee + (residue or 1000)
                    shares = first + delta
                    expected = 1 if delta >= 0 else 0

                    quote = self.call(self.core, "quoteRedeem(uint256,uint256)", 0, shares)
                    amounts = decode(["uint256[]"], bytes.fromhex(quote[2:]))[0]
                    assert amounts == (expected,) * len(self.assets)
                    self.direct(y, False, shares, "MinimumOutputNotMet(address,uint256,uint256)", True)
                    assert self.state["shares",] == start
                    before = self.state
                    self.direct(y, False, shares)
                    assert self.state["shares",] == start - shares
                    for a in self.assets:
                        assert self.state["balance", y, a] - before["balance", y, a] == expected
                        assert before["vault", a] - self.state["vault", a] == 10**12 + expected
                        assert self.state["reward_reserve", a] - before["reward_reserve", a] == (
                            75 * 10**10 if eligible else 0
                        )
                        assert self.state["treasury", a] - before["treasury", a] == (
                            25 * 10**10 if eligible else 10**12
                        )
                    cases.append([eligible, residue, shares, expected])
        assert len(cases) == 24
