"""Mine USDG credit operations on the combined rehearsal fork."""

from copy import copy
from shutil import copyfile

import execution
import requests
from eth_abi import decode, encode
from eth_utils import keccak
from execution_evidence import block, isolated, save
from credit_evidence import (
    CUSTOM_CREDIT_FEE_SPLIT, STAKER_ELIGIBILITY_VIEW, UNAUTHORIZED_SETTER, validate_staker_baseline,
)
from packed_amounts import pack_amounts, unpack_amounts
from phase_two_pin import (
    BORROW_SIGNATURE, CONVERSION_ROUTE, CREDIT_ARGUMENTS, CREDIT_FEE_SETTER, CREDIT_SIGNATURES, DEFAULT_CREDIT_FEE_SPLIT,
    USDG_ALLOWANCE_ERROR, conversion_route_bytes,
)
from phase_two_runtime import Q96, ZERO, data

from . import market
from .local import impersonated
from .model import B, MAX, U, WalletModel, addr, cd, digest, selector, topic, words

SIZES = (1, 2, 4, 8, 12, 16)
EVENTS = ("LoanBorrowedToQuote", "LoanRepaidWithQuote", "LoanExtendedWithQuote")
BOUND = "ConversionBound()"
UNAVAILABLE = "ConversionUnavailable()"
INACTIVE = "BasketNotActive(uint256,uint8)"
EXPIRED = "ConversionExpired()"
SWAP = selector("swap(" + B + ",(bool,int256,uint160),bytes)")
NULL_HASH = bytes(32)
QUOTE_BUNDLE = 10**6
MAX_QUOTE = 1_000 * QUOTE_BUNDLE


def fixture_for(run, size):
    paths, _, _ = market.routes_from_fork(run)
    zero = ([market.USDG], [], [])
    paths = [zero] if size == 1 else paths[:1] + [zero] if size == 2 else paths[:size]
    assets = [path[0][-1] for path in paths]
    bundles = [QUOTE_BUNDLE if asset == market.USDG else market.BUNDLE for asset in assets]
    position = None
    if size == 4:
        run.govern("credit-global-policy-zero", "setNonSwapStakerShareBps(uint16)", 0)
        run.approve(run.statics, run.diamond)
        position = int(run.scalar(run.diamond, "nextPositionId()(uint256)"))
        fee = int(run.scalar(run.diamond, "positionCreationFee()(uint256)"))
        run.send("credit-stake-reward-assets", run.diamond,
                 data("createAndStake(uint256,address,address[])", U, run.alice, assets[:2]), value=fee)
        run.warp(25 * 3600)
    basket, share = market.create_basket(run, assets, bundles)
    _, pool = market.conversion(run, basket, share)
    holder, buyer = run.alice.lower(), market.BUYER
    zap = run.candidate["conversionZap"]
    for label, wallet in (("holder", holder), ("buyer", buyer)):
        run.rpc("anvil_setBalance", [wallet, hex(100 * U)])
        market.fund_quote(run, wallet, 10_000 * QUOTE_BUNDLE)
        run.approve(market.USDG, zap, sender=wallet, amount=10_000 * QUOTE_BUNDLE)
        # The four-asset buyer must fund the later parallel draws after redeeming and recovering twice.
        seed_shares = (32 if wallet == holder else 11) if size == 4 else 10
        shares = seed_shares * U
        purchase = market.zap_data(pool, shares, wallet, market.request(paths, run.deadline(), True), True)
        run.send("credit-seed-" + label, zap, purchase, sender=wallet)
    run.govern("credit-revoke-distributor", "setBasketDistributor(uint256,address,bool)", basket, zap, False)
    eligibility = None
    if size == 4:
        eligibility = [run.scalar(run.diamond, STAKER_ELIGIBILITY_VIEW + "(bool)", asset)
                       for asset in assets]
        eligibility = [{"true": True, "false": False}.get(value, value) for value in eligibility]
        validate_staker_baseline(eligibility)
    return dict(
        core=run.diamond.lower(), basket=share, basketId=basket, rewardLedger=run.reward_ledger(share),
        holder=holder, buyer=buyer, quote=market.USDG, poolManager=run.pool_manager.lower(),
        zap=zap.lower(), hook=run.candidate["conversionHook"].lower(), router=run.candidate["conversionRouter"].lower(),
        marketRouter=run.candidate["router"].lower(), conversionPool=pool,
        assets=assets, bundleAmounts=bundles, routes=paths,
        position=position, stakerEligibility=eligibility,
    )


def swap_keys(trace, manager):
    return [
        decode([B], bytes.fromhex(call["input"][10:330]))[0]
        for call in execution.trace_calls(trace)
        if call.get("to", "").lower() == manager and call.get("input", "")[:10] == SWAP
    ]


class CreditScenarios(WalletModel):
    def __init__(self, run, fixture, destination, connection):
        self.run = run
        self.effects = {}
        self.swap_pools = {}
        self.preset_routes = {}
        super().__init__(run.url, fixture, destination, connection)
        self.bind_pools(fixture["routes"])

    def bind_pools(self, paths):
        for _, keys, _ in paths:
            for key in keys:
                self.swap_pools[key] = bytes.fromhex(self.run.pool_id(key)[2:])

    def synchronize(self):
        self.stamp = int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)
        self.mature(self.stamp)
        self.state = self.snapshot()
        self.check_state(self.state)

    def financial(self):
        q = {}
        for token in set(self.assets + [self.quote, self.share]):
            for account in (self.fixture["zap"], self.fixture["hook"], self.fixture["router"], self.pool_manager):
                q["balance", token, account] = (token, cd("balanceOf(address)", account))
        for actor in (self.holder, self.buyer):
            for spender in (self.core, self.fixture["zap"]):
                for token in (self.quote, self.share):
                    q["allowance", actor, token, spender] = (token, cd("allowance(address,address)", actor, spender))
        for pool in self.swap_pools.values():
            q["slot0", "0x" + pool.hex()] = (self.run.state_view, cd("getSlot0(bytes32)", pool))
        return self.batch(q)

    def configure(self, label, signature, *args):
        self.run.govern(label, signature, *args)
        self.synchronize()

    def set_preset(self, buying, paths):
        pool = self.fixture["conversionPool"]
        payload = data("setPreset(bytes32,bool," + CONVERSION_ROUTE + "[])", pool, buying, paths)
        hook = self.fixture["hook"]
        self.run.safe("credit-preset-buy" if buying else "credit-preset-sell", [hook], [payload],
                      case_target=hook, case_data=payload)
        self.synchronize()
        encoded = encode([CONVERSION_ROUTE + "[]"], [conversion_route_bytes(paths)])
        query = selector("preset(bytes32,bool)") + encode(["bytes32", "bool"], [bytes.fromhex(pool[2:]), buying]).hex()
        assert bytes.fromhex(self.views.call(hook, query)[2:]) == encoded
        self.preset_routes[buying] = paths
        return keccak(encoded)

    def approve_assets(self, actor, spender):
        for asset in self.assets:
            self.send("approve", actor, asset, cd("approve(address,uint256)", spender, MAX))

    def initialize_pool(self, key, label, liquidity=0):
        self.send(label + "-initialize", self.holder, self.pool_manager,
                  data("initialize(" + B + ",uint160)", key, Q96))
        if liquidity:
            for token in key[:2]:
                self.send("approve-market", self.holder, token, cd("approve(address,uint256)", self.market_router, MAX))
            self.send(label + "-seed", self.holder, self.market_router, data(market.RUN, key, 1, liquidity, True, 0))
        value = self.num(self.run.state_view, "getLiquidity(bytes32)", bytes.fromhex(self.run.pool_id(key)[2:]))
        assert value == liquidity

    def credit(self, label, operation, actor, value, *, paths=None, limit=None, limits=None, preset=NULL_HASH,
               error=None, swaps=None, expired=False, at=None, gross=None, loan_id=None, payments=None, caps=b"",
               max_lock=MAX):
        buying = operation != 0
        pool = self.fixture["conversionPool"]
        routes = self.fixture["routes"] if paths is None else paths
        self.bind_pools(routes)
        pool_arg = bytes.fromhex(pool[2:])
        if operation == 0:
            draw = self.draw(value, loan_id=loan_id, gross=gross, caps=caps, max_lock=max_lock)
            prefix = (pool_arg, draw)
            selected = unpack_amounts(draw[3], len(self.assets))
        elif operation == 1:
            selected = self.healthy_amounts(value) if payments is None else payments
            prefix = (pool_arg, value, pack_amounts(selected))
        else:
            selected = self.healthy_amounts(value)
            prefix = (pool_arg, value)
        limit = (MAX_QUOTE if buying else 1) if limit is None else limit
        if limits is None:
            limits = [MAX_QUOTE if buying and amount else 0 for amount in selected]
        routes = [route if amount else ([], [], []) for route, amount in zip(routes, selected)]
        deadline = self.stamp if expired else (at or self.stamp + 1) + 3600
        request = (deadline, limit, pack_amounts(limits), preset, () if preset != NULL_HASH else conversion_route_bytes(routes))
        args = (*prefix, request)
        payload = selector(CREDIT_SIGNATURES[operation]) + encode(CREDIT_ARGUMENTS[operation], args).hex()
        before = self.state
        books = self.financial()
        open_before = {loan_id: tuple(loan) for loan_id, loan in self.loans.items()}
        trace = self.send(label, actor, self.core, payload, error, at=at)
        after = self.financial()
        actual_swaps = swap_keys(trace, self.pool_manager)
        if swaps is not None:
            assert actual_swaps == swaps, (label, actual_swaps, swaps)
        result = dict(operation=operation, actor=actor, transactionHash=self.last_receipt["transactionHash"],
                      poolSwaps=[self.run.pool_id(key) for key in actual_swaps])
        self.effects[label] = result
        if error:
            assert books == after, ("pool, zap or allowance rollback", label)
            assert open_before == {loan_id: tuple(loan) for loan_id, loan in self.loans.items()}
            def invariant(state):
                return digest({key: value for key, value in state.items() if key[0] not in ("eligible", "eligibility", "stakerEligible")})

            result.update(error=self.last_item["expected"], bookBefore=self.book_rows(books),
                          bookAfter=self.book_rows(after), financialBefore=invariant(before),
                          financialAfter=invariant(self.state))
            return None
        return self.settlement(operation, actor, value if operation else loan_id, selected,
                               limit, routes, preset, before, books, after, open_before,
                               trace, actual_swaps, result)

    def settlement(self, operation, actor, value, selected, limit, routes, preset, before, books, after, open_before,
                   trace, actual_swaps, result):
        buying = operation != 0
        if operation == 0 and value is None:
            (loan_id,) = self.loans.keys() - open_before.keys()
        else:
            loan_id = value
        assert all(tuple(self.loans[i]) == loan for i, loan in open_before.items() if i != loan_id)
        paid = (before["usd", actor] - self.state["usd", actor]) * (1 if buying else -1)
        assert paid > 0 and (paid <= limit if buying else paid >= limit)
        allowance = ("allowance", actor, self.quote, self.fixture["zap"])
        assert books[allowance][0] - after[allowance][0] == (paid if buying else 0)
        assert all(books[key] == after[key] == (0,) for key in books if key[0] == "balance"
                   and key[2] != self.pool_manager), "stranded adapter assets"
        assert all(books[key] == after[key] == (0,) for key in books if key[0] == "allowance"
                   and key[2] == self.share), "credit used a share allowance"
        logs = [log for log in self.last_receipt["logs"] if log["address"].lower() == self.core
                and log["topics"][0] == topic(EVENTS[operation] + "(uint256,bytes32,address,address,uint256)")]
        assert len(logs) == 1
        log = logs[0]
        assert int(log["topics"][1], 16) == loan_id and log["topics"][2] == self.fixture["conversionPool"]
        assert addr(log["topics"][3]) == actor and words(log["data"]) == (int(self.quote, 16), paid)
        assert words(trace["output"]) == ((paid,) if buying else (loan_id, paid))
        assert self.state["shares",] == before["shares",]
        for token in self.assets:
            quote_delta = (-1 if buying else 1) * paid if token == self.quote else 0
            assert self.state["balance", actor, token] - before["balance", actor, token] == quote_delta
        uses_preset = preset != NULL_HASH
        actual_paths = self.preset_routes[buying] if uses_preset else routes
        skipped = [asset for asset, amount in zip(self.assets, selected) if not amount]
        expected_keys = [key for asset, (_, keys, _) in zip(self.assets, actual_paths)
                         if asset not in skipped for key in reversed(keys)]
        assert actual_swaps == expected_keys, (actual_swaps, expected_keys)
        owner = self.loans[loan_id][0] if operation == 0 else open_before[loan_id][0]
        prior = before["locked", owner]
        final = self.state["locked", owner]
        assert final >= prior if operation == 0 else final <= prior if operation == 1 else final == prior
        loan_before = before.get(("loan", loan_id))
        loan_after = self.state.get(("loan", loan_id))
        if operation == 0:
            old = loan_before[5] if loan_before else (0,) * len(self.assets)
            assert tuple(p + d for p, d in zip(old, selected)) == loan_after[5]
            assert loan_before is None or loan_before[3] == loan_after[3]
        if operation == 1:
            remaining = tuple(p - d for p, d in zip(loan_before[5], selected))
            assert (loan_after[5] if loan_after else (0,) * len(self.assets)) == remaining
        if operation == 2:
            assert loan_before[:3] == loan_after[:3] and loan_before[4:7] == loan_after[4:7]
            assert loan_after[3] > loan_before[3]
            assert all(before["vault", asset] == self.state["vault", asset] for asset in self.assets)
        result.update(loanId=loan_id, borrower=owner, amount=paid, quoteBefore=before["usd", actor],
                      quoteAfter=self.state["usd", actor], collateral=abs(final - prior),
                      allowanceBefore=books[allowance][0], allowanceAfter=after[allowance][0],
                      lockedBefore=prior, lockedAfter=final, selected=list(selected),
                      maturityBefore=loan_before[3] if loan_before else None,
                      maturityAfter=loan_after[3] if loan_after else None, preset=uses_preset, skippedAssets=skipped)
        return loan_id

    @staticmethod
    def book_rows(book):
        return [[list(key), list(value)] for key, value in sorted(book.items())]

    def lifecycle(self, size):
        y, h = self.buyer, self.holder
        assert self.state["creditPolicy",] == DEFAULT_CREDIT_FEE_SPLIT
        if size == 4:
            assert self.num(self.core, "nonSwapStakerShareBps()") == 0
            assert [bool(self.state["stakerEligible", asset]) for asset in self.assets] == self.fixture["stakerEligibility"]
        pending = self.wallet[y][1]
        assert pending > 0 and self.wallet[y][0] == 0
        i = self.credit("quote-borrow", 0, y, 3 * U)
        assert self.wallet[y][1] == pending and self.wallet[y][0] == 0
        locked = self.state["locked", y]
        assert pending >= locked > 0
        j = self.borrow(y, 2 * U)
        self.credit("quote-extend", 2, y, i, at=self.wallet[y][3])
        assert self.wallet[y][0] >= self.state["locked", y] > 0
        self.credit("third-party-repay", 1, h, j)
        assert self.state["locked", y] == locked and self.state["locked", h] == 0
        self.approve_assets(y, self.core)
        self.direct(y, False, 3 * U)
        if size == 4:
            self.extend(i, y)
        self.repay(i, y)
        assert not self.loans
        if size == 4:
            self.cover_edges()
        if size == 2:
            self.retire()

    def cover_edges(self):
        y, h = self.buyer, self.holder
        assets, paths = self.assets, self.fixture["routes"]
        self.direct(h, False, 20 * U)
        self.approve_assets(h, self.core)
        bridge = market.pool_key(assets[0], assets[1], 2257, 10, ZERO)
        self.initialize_pool(bridge, "credit-bridge", 10**16)
        deep = list(paths)
        deep[1] = ([self.quote, assets[0], assets[1]], [paths[0][1][0], bridge], ["0x", "0x"])
        presets = {buying: self.set_preset(buying, deep) for buying in (False, True)}
        keys = [keys[0] for _, keys, _ in paths]
        self.credit("stale-preset", 0, y, U, preset=keccak(b"stale"), error="InvalidConversionPreset()", swaps=[])
        self.credit("expired-borrow", 0, y, U, expired=True, error=EXPIRED, swaps=[])
        self.credit("aggregate-borrow-bound", 0, y, U, limit=MAX, error=BOUND, swaps=keys)
        self.credit("route-borrow-bound", 0, y, U, limits=[0, 0, 0, MAX], error=BOUND, swaps=keys)
        i = self.credit("preset-borrow", 0, y, 2 * U, preset=presets[False])
        self.send("credit-policy-not-owner", y, self.core, cd(CREDIT_FEE_SETTER, *CUSTOM_CREDIT_FEE_SPLIT),
                  UNAUTHORIZED_SETTER)
        self.configure("credit-policy-change", CREDIT_FEE_SETTER, *CUSTOM_CREDIT_FEE_SPLIT)
        assert self.state["creditPolicy",] == CUSTOM_CREDIT_FEE_SPLIT and self.num(self.core, "nonSwapStakerShareBps()") == 0
        j = self.credit("overlapping-borrow", 0, y, 2 * U)
        self.configure("credit-policy-restore", CREDIT_FEE_SETTER, *DEFAULT_CREDIT_FEE_SPLIT)
        assert self.state["creditPolicy",] == DEFAULT_CREDIT_FEE_SPLIT
        self.credit("third-party-extension", 2, h, i, error="UnauthorizedBorrower(uint256,address)", swaps=[])
        self.credit("expired-extend", 2, y, i, expired=True, error=EXPIRED, swaps=[])
        self.credit("expired-repay", 1, h, i, expired=True, error=EXPIRED, swaps=[])
        self.send("clear-quote-allowance", h, self.quote,
                  cd("approve(address,uint256)", self.fixture["zap"], 0))
        self.credit("quote-allowance", 1, h, i, error=USDG_ALLOWANCE_ERROR, swaps=keys)
        self.send("set-quote-allowance", h, self.quote,
                  cd("approve(address,uint256)", self.fixture["zap"], MAX_QUOTE))
        self.credit("aggregate-repay-bound", 1, h, i, limit=0, error=BOUND, swaps=keys)
        self.credit("route-extend-bound", 2, y, i, limits=[MAX_QUOTE, MAX_QUOTE, MAX_QUOTE, 0], error=BOUND, swaps=keys)
        empty_key = market.pool_key(self.quote, assets[-1], 2249, 10, ZERO)
        self.initialize_pool(empty_key, "credit-empty")
        empty = [*paths[:-1], ([self.quote, assets[-1]], [empty_key], ["0x"])]
        self.credit("insufficient-liquidity", 1, h, i, paths=empty, error=BOUND,
                    swaps=[*keys[:-1], empty_key])
        self.credit("preset-extend", 2, y, i, preset=presets[True])
        self.fund(h, assets[0], 10**12)
        assert self.state["earn", y, assets[0]] > 0 and self.state["locked", y] > 0
        self.claim(y, assets[0])
        self.credit("preset-repay", 1, h, i, preset=presets[True])
        end = self.loans[j][-1]
        self.credit("expired-loan-extend", 2, y, j, error="LoanExpired(uint256,uint40)", at=end + 1, swaps=[])
        grace = self.num(self.core, "recoveryGracePeriod()")
        self.recover(j, h, at=end + grace + 1)
        self.claim_staker(h, assets[0])
        self.selective_history()
        self.restrictions()

    def claim_staker(self, holder, asset):
        position = self.fixture["position"]
        assets = (asset,)
        pending, = decode(["uint256[]"], bytes.fromhex(
            self.call(self.core, "pendingRewards(uint256,address[])", position, assets)[2:],
        ))[0]
        assert pending > 0
        before = self.state["balance", holder, asset]
        self.send("credit-staker-claim", holder, self.core,
                  cd("claimRewards(uint256,address[],address,uint256[])", position, assets, holder, (pending,)))
        assert self.state["balance", holder, asset] - before == pending
        assert decode(["uint256[]"], bytes.fromhex(
            self.call(self.core, "pendingRewards(uint256,address[])", position, assets)[2:],
        ))[0] == (0,)

    def _selected_draw(self, borrower, amounts, caps=b""):
        start = set(self.loans)
        self.send("selective-direct-borrow", borrower, self.core,
                  cd(BORROW_SIGNATURE, self.draw(0, gross=amounts, caps=caps), borrower))
        (loan,) = set(self.loans) - start
        return loan

    def _claim_free(self, borrower):
        for asset, available in zip(self.assets, self.state["walletCredit", borrower][9]):
            if available:
                before = self.state["balance", borrower, asset]
                self.send("selective-claim-released", borrower, self.core,
                          cd("claimReleased(uint256,address,uint256)", self.basket_id, asset, available))
                assert self.state["balance", borrower, asset] - before == available

    def selective_history(self):
        """Reconcile equivalent two-ID histories under both recovery orders at one fork state."""
        buyer, holder = self.buyer, self.holder
        self._claim_free(buyer)
        self._claim_free(holder)
        bundle = self.fixture["bundleAmounts"]
        first = [2 * bundle[0], 0, 0, 0]
        second = [0, bundle[1], 0, 0]
        increment = [bundle[0], 0, 0, 0]
        left_a = self.credit("selective-borrow", 0, buyer, 0, gross=first)
        assert self.credit("selective-increase", 0, buyer, 0, gross=increment, loan_id=left_a) == left_a
        assert self.credit("selective-repay-partial", 1, holder, left_a, payments=increment) == left_a
        left_b = self._selected_draw(buyer, second)
        right_a = self._selected_draw(holder, first)
        right_b = self._selected_draw(holder, second)
        assert self.loans[left_a][1] == self.loans[right_a][1]
        assert self.loans[left_b][1] == self.loans[right_b][1]
        assert self.state["locked", buyer] == self.state["locked", holder]
        assert self.num(self.core, "requiredCreditLock(uint256,address)", self.basket_id, buyer) == self.state["locked", buyer]
        executable = max(loan[2] for loan in self.loans.values()) + self.num(self.core, "recoveryGracePeriod()") + 1

        def burn(loan, caller, label, at=None):
            supply = self.state["shares",]
            self.recover(loan, caller, at=at, label=label)
            return supply - self.state["shares",]

        left_first = burn(left_a, holder, "selective-recover-a-first", executable)
        assert 0 < left_first and self.state["locked", buyer] == 0
        free = self.state["walletCredit", buyer][9]
        assert free[2] > 0
        selected = [0, 0, bundle[2] // 10, 0]
        self.credit("selective-stale-backing-consent", 0, buyer, 0, gross=selected, max_lock=0,
                    error="ReleasedBackingLimitExceeded(address,uint256,uint256)", swaps=[])
        left_second = burn(left_b, holder, "selective-recover-b-second")
        right_first = burn(right_b, buyer, "selective-recover-b-first")
        right_second = burn(right_a, buyer, "selective-recover-a-second")
        assert left_second == 0 and 0 < right_first < left_first and right_second > 0
        assert left_first + left_second == right_first + right_second
        assert self.state["walletCredit", buyer][5:] == self.state["walletCredit", holder][5:]

        cap = self.state["walletCredit", buyer][9][2]
        approved = self._selected_draw(buyer, selected, caps=pack_amounts([0, 0, cap, 0]))
        assert self.state["locked", buyer] == 0 and self.state["walletCredit", buyer][9][2] < cap
        self.send("selective-offset", buyer, self.core, cd("offset(uint256,bytes)", approved, pack_amounts(selected)))
        assert approved not in self.loans and self.state["locked", buyer] == 0
        self._claim_free(buyer)
        self._claim_free(holder)

    def restrictions(self):
        y, h = self.buyer, self.holder
        assets, paths = self.assets, self.fixture["routes"]
        i = self.borrow(y, U)
        j = self.borrow(y, U)
        k = self.borrow(y, U)
        self.configure("credit-swaps-pause", "pauseProtocolSwaps()")
        self.credit("paused-borrow", 0, y, U, error=UNAVAILABLE, swaps=[])
        self.credit("paused-extend", 2, y, i, error=UNAVAILABLE, swaps=[])
        self.credit("paused-repay", 1, h, i, error=UNAVAILABLE, swaps=[])
        self.repay(i, y)
        self.configure("credit-swaps-unpause", "unpauseProtocolSwaps()")
        self.configure("credit-guardian", "setGuardian(address)", self.run.owner)
        self.configure("credit-quarantine", "quarantineBasket(uint256)", self.basket_id)
        self.credit("quarantined-borrow", 0, y, U, error=INACTIVE, swaps=[])
        self.credit("quarantined-extend", 2, y, j, error=INACTIVE, swaps=[])
        self.credit("quarantined-repay", 1, h, j)
        self.configure("credit-release-quarantine", "releaseBasketQuarantine(uint256)", self.basket_id)
        direct_id = self.borrow(y, U)
        impaired_id = self._selected_draw(y, [0, 0, 0, self.fixture["bundleAmounts"][-1]])
        self.configure("credit-exit-only", "decommissionBasket(uint256)", self.basket_id)
        self.credit("exit-only-borrow", 0, y, U, error=INACTIVE, swaps=[])
        self.credit("exit-only-extend", 2, y, k, error=INACTIVE, swaps=[])
        self.credit("exit-only-repay", 1, h, k)
        self.configure("credit-impair", "markBasketAssetImpaired(uint256,address)", self.basket_id, assets[-1])
        assert self.state["walletCredit", y][0] > self.state["walletCredit", y][1]
        self.send("selective-sync-credit", h, self.core, cd("syncCreditLock(uint256,address)", self.basket_id, y))
        assert self.state["walletCredit", y][0] == self.state["walletCredit", y][1]
        before = self.state["shares",]
        self.send("selective-close-impaired", h, self.core, cd("closeImpaired(uint256)", impaired_id))
        assert impaired_id not in self.loans and self.state["shares",] == before
        self.credit("impaired-borrow", 0, y, U, error=INACTIVE, swaps=[])
        self.credit("impaired-extend", 2, y, direct_id, error=INACTIVE, swaps=[])
        self.credit("impaired-repay", 1, h, direct_id, paths=[*paths[:-1], ([], [], [])],
                    limits=[MAX_QUOTE, MAX_QUOTE, MAX_QUOTE, 0])
        assert self.written_off[assets[-1]] > 0

    def retire(self):
        y = self.buyer
        i = self.borrow(y, U)
        self.configure("credit-retire-market", "decommissionBasketConversionMarket(bytes32)",
                       self.fixture["conversionPool"])
        for label, operation, value in (("borrow", 0, U), ("extend", 2, i), ("repay", 1, i)):
            self.credit("retired-" + label, operation, y, value, error=UNAVAILABLE, swaps=[])
        self.repay(i, y)


def run_cases(run, output):
    """Use disposable snapshots of the combined, already-upgraded deployed Diamond."""
    assert run.url.startswith("http://127.0.0.1:") and run.rpc("eth_chainId", []) == hex(4663)
    assert "upgrade-cut" in run.required and execution.read(run.url, run.diamond, "basketCount()") == 0
    output.mkdir()
    for size in SIZES:
        directory = output / f"credit-{size}"
        directory.mkdir()
        staged = copy(run)
        staged.root = directory / "setup"
        staged.root.mkdir()
        staged.required, staged.done = {}, set()
        copyfile(run.root / "chain-gas-policy.json", staged.root / "chain-gas-policy.json")
        print(f"[phase-two] credit case {size} assets", flush=True)
        with isolated(run) as start:
            fixture = fixture_for(staged, size)
            opened = block(run)
            with requests.Session() as http, impersonated(staged, (fixture["holder"], fixture["buyer"])):
                http.trust_env = False
                model = CreditScenarios(staged, fixture, directory, http)
                model.lifecycle(size)
                assert not model.loans
                end = block(run)
            save(directory / "summary.json", dict(
                core=run.diamond.lower(), fixture=fixture, startBlock=start, openedBlock=opened, endBlock=end,
                receipts=model.seq, reverted=sum(model.errors.values()), effects=model.effects,
                maxGas=model.peaks, checks=model.checks, openLoans=len(model.loans),
            ))
        assert block(run) == start
