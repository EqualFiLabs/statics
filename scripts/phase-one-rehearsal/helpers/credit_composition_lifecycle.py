"""Receipt-backed flash, user LP and restricted NAV flows on the Phase Two Diamond."""

from copy import copy

from eth_abi import decode, encode

from accounting_outcomes import ASSET_FLASH, BORROW, REWARD_BOOK, TRANSFER_FROM, successful_call
from execution_evidence import calls, read_inside, require
from phase_two_pin import DRAW_TYPE, LOAN_TYPE, QUOTE_BORROW_TYPE, REPAY_SIGNATURE
from phase_two_runtime import BASKET, KEY, LAUNCH, MAX, Q96, RESERVED, UNIT, data, keccak, pack_amounts_hex, selector

BALANCE = "balanceOf(address)(uint256)"
ALLOWANCE = "allowance(address,address)(uint256)"
SUPPLY = "totalSupply()(uint256)"
RESERVE = "globalReservedByToken(address)(uint256)"
OUTSTANDING = "outstandingPrincipal(uint256,address)(uint256)"
VAULT = "vaultBalance(uint256,address)(uint256)"
LOCKED = "lockedBalanceOf(address)(uint256)"
SINGLE_FEE = "singleAssetFlashFeeBps()(uint16)"
SET_FEE = "setSingleAssetFlashFeeBps(uint16)"
FLASH = "flashLoan(uint256,uint256,address,bytes)"
FLASH_QUOTE = "quoteFlashLoan(uint256,uint256)(address[],uint256[],uint256[])"
FLASH_CALLBACK = "onStaticsFlashLoan(address,uint256,address[],uint256[],uint256[],bytes)"
FLASH_SHORTFALL = "ERC20InsufficientBalance(address,uint256,uint256)"
BORROW_QUOTE = "quoteBorrow(address," + DRAW_TYPE + ")(" + QUOTE_BORROW_TYPE + ")"
LOAN = "loan(uint256)(" + LOAN_TYPE + ")"
DEPLOY = "deployBasketArbitrageReceiver()"
CALLBACKS = {
    "begin": "beginBasketArbitrage(uint256,uint256,address)",
    "input": "settleBasketArbitrageInput(address,address,uint256)",
    "output": "settleBasketArbitrageOutput(address,address,uint256)",
    "end": "endBasketArbitrage()",
}
MANDATORY = (
    "composition-basket-create", "composition-basket-mint",
    "composition-flash-fee-denied", "composition-flash-fee-set", "composition-flash-single",
    "composition-flash-liquidity-cap", "composition-flash-basket", "composition-flash-fee-restore",
    "composition-borrow-pool-count", "composition-borrow-and-provide", "composition-borrow-repay",
    "composition-borrow-exit",
    "composition-arbitrage-basket-create", "composition-arbitrage-deploy", "composition-arbitrage-reuse",
    *(f"composition-arbitrage-{operation}-denied" for operation in CALLBACKS),
    "composition-arbitrage-profit-floor", "composition-arbitrage-mint-and-sell",
)


def ceil_bps(amount, bps):
    return (amount * bps + 9_999) // 10_000


def _word(value):
    if isinstance(value, int):
        return f"0x{value:064x}"
    return "0x" + value.lower().removeprefix("0x").zfill(64)


def _events(receipt, emitter, signature, indexed, fields):
    prefix = ["0x" + keccak(signature.encode()).hex(), *map(_word, indexed)]
    return [
        (tuple(log["topics"][1:]), decode(fields, bytes.fromhex(log["data"][2:])))
        for log in receipt["logs"]
        if log["address"].lower() == emitter.lower() and log["topics"][:len(prefix)] == prefix
    ]


def _event(receipt, emitter, signature, indexed=(), fields=()):
    events = _events(receipt, emitter, signature, indexed, fields)
    require(len(events) == 1, "expected one composition event: " + signature)
    return events[0]


def _transfer(receipt, token, sender, receiver, amount):
    observed = _events(receipt, token, "Transfer(address,address,uint256)", (sender, receiver), ("uint256",))
    require(any(words == (amount,) for _, words in observed), "missing exact composition token transfer")


def liquidity_draw_amounts(shares, bundles):
    principal = tuple(shares * amount * 9_500 // (UNIT * 10_000) for amount in bundles)
    fees = tuple(ceil_bps(amount, 100) for amount in principal)
    return principal, fees, tuple(amount - fee for amount, fee in zip(principal, fees))


def _trace(run, receipt):
    name = f'execution/{receipt["blockHash"]}-{receipt["transactionHash"]}-trace.json'
    return read_inside(run.root, name)


def _complete_calls(trace, target, sender, signature):
    expected_selector = selector(signature)
    return [
        call for _, call, ancestors_ok in calls(trace)
        if ancestors_ok and not call.get("error") and call.get("type") in ("CALL", "STATICCALL")
        and call.get("to", "").lower() == target.lower() and call.get("from", "").lower() == sender.lower()
        and call.get("input", "")[:10] == expected_selector
    ]


def check_flash_repayment_progress(frame, diamond, actor, basket, quotes, reason):
    """Check the successful callback and exact ordered repayments in a reverted frame."""
    require(len(quotes) >= 2, "basket flash repayment trace needs two or more constituents")
    quotes = [(asset.lower(), principal, fee) for asset, principal, fee in quotes]
    assets, principals, fees = map(list, zip(*quotes))
    callback_data = data(FLASH_CALLBACK, actor, basket, assets, principals, fees, "0x").lower()
    repayment_selector = selector(TRANSFER_FROM).lower()
    progress = [
        call for _, call, _ in calls(frame)
        if call.get("type") == "CALL" and call.get("from", "").lower() == diamond.lower()
        and ((call.get("to", "").lower() == actor.lower()
              and call.get("input", "").lower()[:10] == callback_data[:10])
             or (call.get("to", "").lower() in assets
                 and call.get("input", "").lower()[:10] == repayment_selector))
    ]
    require(len(progress) == len(assets) + 1 and not progress[0].get("error")
            and progress[0]["input"].lower() == callback_data, "basket flash did not complete its repayment callback")
    for index, (call, (asset, principal, fee)) in enumerate(zip(progress[1:], quotes, strict=True)):
        require(call["to"].lower() == asset and call["input"].lower() ==
                data(TRANSFER_FROM, actor, diamond, principal + fee).lower(), "wrong ordered basket flash repayment")
        if index == len(quotes) - 1:
            require(call.get("error") and call.get("output", "").lower() == reason.lower(),
                    "last basket repayment did not fail with the exact shortfall")
        else:
            require(not call.get("error") and call.get("output", "").lower() == _word(1),
                    "earlier basket repayment did not complete successfully")


class CreditComposition:
    def __init__(self, run):
        # These new fixtures exist only inside the retained lifecycle's snapshot.
        # Keep the caller's fixture inventory intact and share its case ledger.
        self.run = copy(run)
        self.run.assets = list(run.assets)
        self.run.pools = dict(run.pools)
        self.run.baskets = list(run.baskets)
        self.run.identities = list(run.identities)
        self.core = run.diamond
        self.actor = run.candidate["actor"]
        self.manager = run.candidate["manager"]
        self.assets = tuple(run.candidate["maxAssets"][:2])
        self.run.assets.extend(self.assets)
        self.fee_account = self.view("feeCustodyAccount()(bytes32)")

    def view(self, signature, *args):
        return self.run.scalar(self.core, signature, *args)

    def num(self, address, signature, *args):
        return int(self.run.scalar(address, signature, *args))

    def balance(self, token, account):
        return self.num(token, BALANCE, account)

    def send(self, label, signature, *args, **kwargs):
        return self.run.send("composition-" + label, self.core, data(signature, *args), **kwargs)

    def create(self, label, name, assets, bundles, seed, mint_fee=0):
        run = self.run
        run.safe(None, list(assets), [data("approve(address,uint256)", self.core, MAX)] * len(assets))
        params = (name, "r" + name, list(assets), list(bundles), [(0, mint_fee)], [(0, 0)],
                  5, 100, 25, 9500, 500, 30 * 86400)
        pools = [(3000, 60, Q96, seed, True)] * len(assets)
        value = int(self.view("creationFee()(uint256)")) + len(assets) * int(self.view("protocolPolActivationFee()(uint256)"))
        payload = data("createBasket(" + BASKET + "," + LAUNCH + ",uint256[],uint256)",
                       params, pools, [1_000 * UNIT] * len(assets), run.deadline())
        receipt = run.safe("composition-" + label, [self.core], [payload], values=[value],
                           case_target=self.core, case_data=payload)
        topics, _ = _event(receipt, self.core, "BasketCreated(uint256,address,address,string,string)",
                           fields=("string", "string"))
        basket, token = int(topics[0], 16), "0x" + topics[1][-40:]
        run.assets.append(token)
        run.baskets.append((basket, token))
        keys = []
        for asset in assets:
            row = self.view("canonicalPool(uint256,address)((bytes32,address,address,address,address,address,uint24,int24,int24))",
                            basket, asset)
            key = (row[3], row[4], int(row[6]), int(row[7]), row[5])
            require(run.pool_id(key).lower() == row[0].lower()
                    and key[4].lower() == run.candidate["basketHook"].lower(), "wrong composition pool binding")
            run.pools[row[0]] = key
            keys.append(key)
        return basket, token, keys

    def mint(self, basket, shares, to, label=None):
        quote = self.view("quoteMint(uint256,uint256)(uint256[])", basket, shares)
        args = (basket, shares, to, pack_amounts_hex(map(int, quote)))
        if label:
            return self.send(label, "mint(uint256,uint256,address,bytes)", *args)
        return self.run.send(None, self.core, data("mint(uint256,uint256,address,bytes)", *args))

    def flash_quote(self, basket, shares):
        assets, amounts, fees = self.run.call(self.core, FLASH_QUOTE, basket, shares)
        return tuple(a.lower() for a in assets), tuple(map(int, amounts)), tuple(map(int, fees))

    def flash_book(self, asset):
        return (
            self.balance(asset, self.core), int(self.view(RESERVE, asset)),
            int(self.view(RESERVED, self.fee_account, asset)),
            int(self.view("treasuryAccrued(address)(uint256)", asset)),
        )

    def execute_flash(self, label, signature, args, quotes, *, prefunded=False):
        run = self.run
        for asset, _, fee in quotes:
            require(self.balance(asset, self.actor) == (fee if prefunded else 0), "unexpected flash actor funding")
            if not prefunded:
                run.send(None, asset, data("transfer(address,uint256)", self.actor, fee))
        before = [self.flash_book(asset) for asset, _, _ in quotes]
        payload = data(signature, *args, self.actor, "0x")
        receipt = run.send(label, self.actor, data("executeFlash(address,bytes)", self.core, payload),
                           case_target=self.core, case_data=payload)
        for (asset, principal, fee), opening in zip(quotes, before):
            _transfer(receipt, asset, self.core, self.actor, principal)
            _transfer(receipt, asset, self.actor, self.core, principal + fee)
            _, accrued = _event(receipt, self.core, "GlobalFeeAccrued(address,uint256,uint256,uint256,uint256)",
                                (asset,), ("uint256",) * 4)
            gross, stakers, treasury, _ = accrued
            require(stakers + treasury == gross == fee, "flash fee event allocation mismatch")
            require(self.flash_book(asset) == tuple(x + y for x, y in zip(opening, (fee, fee, fee, treasury))),
                    "flash repayment does not reconcile with custody")
            require(self.balance(asset, self.actor) == 0 and self.num(asset, ALLOWANCE, self.actor, self.core) == 0,
                    "flash actor retains assets or repayment approval")
        return receipt

    def basket_flash_retry(self, basket, shares, quotes):
        run = self.run
        quotes = [(asset.lower(), principal, fee) for asset, principal, fee in quotes]
        basket_account = self.view("basketCustodyAccount(uint256)(bytes32)", basket)
        require(len(quotes) >= 2 and all(principal > 0 and fee > 0 for _, principal, fee in quotes),
                "basket flash rollback needs positive principals and fees")
        for asset, _, _ in quotes:
            require(self.balance(asset, self.actor) == 0 and self.num(asset, ALLOWANCE, self.actor, self.core) == 0,
                    "basket borrower holds prior funds or approvals")
        for asset, _, fee in quotes[:-1]:
            run.send(None, asset, data("transfer(address,uint256)", self.actor, fee))

        def rollback():
            return dict(basket=basket, assetOrder=[asset for asset, _, _ in quotes], assets={asset: dict(
                principal=principal, fee=fee, custody=self.flash_book(asset),
                backing=(int(self.view(VAULT, basket, asset)), int(self.view(OUTSTANDING, basket, asset)),
                         int(self.view(RESERVED, basket_account, asset))),
                rewards=tuple(map(int, self.view(REWARD_BOOK, asset))) + tuple(int(self.view(signature, asset))
                    for signature in ("outstandingGlobalRewardLiability(address)(uint256)",
                                      "fundedGlobalRewards(address)(uint256)", "unfundedSwapRewards(address)(uint256)")),
                allowance=self.num(asset, ALLOWANCE, self.actor, self.core), borrower=self.balance(asset, self.actor),
            ) for asset, principal, fee in quotes})

        opening = rollback()["assets"]
        require([opening[asset]["borrower"] for asset, _, _ in quotes] == [fee for _, _, fee in quotes[:-1]] + [0],
                "basket borrower funding must cover every fee except the last")
        last, last_principal, last_fee = quotes[-1]
        error = data(FLASH_SHORTFALL, self.actor, last_principal, last_principal + last_fee)
        payload = data(FLASH, basket, shares, self.actor, "0x")
        failed = run.send("accounting-flash-late-repayment", self.actor,
                          data("executeFlash(address,bytes)", self.core, payload), case_target=self.core,
                          case_data=payload, error=error, exact_error=True, rollback_state=rollback,
                          required_calls=(successful_call(self.actor, FLASH_CALLBACK),
                                          successful_call(quotes[0][0], TRANSFER_FROM)))
        frames = [call for _, call, _ in calls(_trace(run, failed))
                  if call.get("type") == "CALL" and call.get("to", "").lower() == self.core.lower()
                  and call.get("from", "").lower() == self.actor.lower()
                  and call.get("input", "").lower() == payload.lower()]
        require(len(frames) == 1 and not failed["logs"], "missing reverted basket flash call or leaked receipt logs")
        check_flash_repayment_progress(frames[0], self.core, self.actor, basket, quotes, error)

        run.send(None, last, data("transfer(address,uint256)", self.actor, last_fee))
        receipt = self.execute_flash("composition-flash-basket", FLASH, (basket, shares), quotes, prefunded=True)
        closing = rollback()["assets"]
        for asset, _, fee in quotes:
            _, (_, stakers, _, index) = _event(receipt, self.core, "GlobalFeeAccrued(address,uint256,uint256,uint256,uint256)",
                                             (asset,), ("uint256",) * 4)
            prior, current = opening[asset], closing[asset]
            require(current["backing"] == prior["backing"], "basket flash retry changed principal backing")
            _, indexed, claimable, liability, _, unfunded = prior["rewards"][4:]
            require(current["rewards"][4:] == (index, indexed + stakers, claimable, liability + fee,
                                               max(liability + fee - unfunded, 0), unfunded),
                    "basket flash retry fee did not reconcile with reward accounting")
        return receipt

    def flash(self, basket, bundles):
        run = self.run
        asset = self.assets[0]
        prior = int(self.view(SINGLE_FEE))
        changed = 17 if prior != 17 else 19
        self.send("flash-fee-denied", SET_FEE, changed,
                  error=data("NotContractOwner(address,address)", run.alice, run.owner))
        receipt = run.govern("composition-flash-fee-set", SET_FEE, changed)
        _, values = _event(receipt, self.core, "SingleAssetFlashFeeBpsUpdated(uint16,uint16)", fields=("uint16", "uint16"))
        require(values == (prior, changed) and int(self.view(SINGLE_FEE)) == changed, "flash fee update mismatch")

        limit = int(self.view("maxFlashLoan(address)(uint256)", asset))
        amount = UNIT + 1
        require(limit == self.balance(asset, self.core) and limit >= amount, "single-asset flash capacity mismatch")
        fee = int(self.view("quoteFlashLoanAsset(address,uint256)(uint256)", asset, amount))
        require(fee == ceil_bps(amount, changed), "single-asset fee rounds incorrectly")
        receipt = self.execute_flash("composition-flash-single", ASSET_FLASH, (asset, amount), [(asset, amount, fee)])
        _, values = _event(receipt, self.core, "AssetFlashLoan(address,address,address,uint256,uint256)",
                           (asset, self.actor, self.actor), ("uint256", "uint256"))
        require(values == (amount, fee), "single-asset flash receipt differs from quote")
        limit = int(self.view("maxFlashLoan(address)(uint256)", asset))

        def rollback():
            return dict(book=self.flash_book(asset), capacity=int(self.view("maxFlashLoan(address)(uint256)", asset)),
                        actor=self.balance(asset, self.actor), payer=self.balance(asset, run.alice),
                        allowance=self.num(asset, ALLOWANCE, self.actor, self.core),
                        vault=self.view(VAULT, basket, asset), principal=self.view(OUTSTANDING, basket, asset))

        run.send("accounting-flash-zero", self.core, data(ASSET_FLASH, asset, 0, self.actor, "0x"),
                 error="InvalidAmount()", exact_error=True, rollback_state=rollback)
        self.send("flash-liquidity-cap", ASSET_FLASH, asset, limit + 1, self.actor, "0x",
                  error=data("InsufficientFlashLiquidity(address,uint256,uint256)", asset, limit + 1, limit),
                  exact_error=True, rollback_state=rollback)
        retry_fee = int(self.view("quoteFlashLoanAsset(address,uint256)(uint256)", asset, limit))
        require(retry_fee == ceil_bps(limit, changed), "maximum-capacity flash fee differs from quote")
        retry = self.execute_flash("accounting-flash-capacity", ASSET_FLASH, (asset, limit), [(asset, limit, retry_fee)])
        _, values = _event(retry, self.core, "AssetFlashLoan(address,address,address,uint256,uint256)",
                           (asset, self.actor, self.actor), ("uint256", "uint256"))
        require(values == (limit, retry_fee), "flash capacity retry did not settle the full quoted principal")

        shares = UNIT + 1
        assets, principals, fees = self.flash_quote(basket, shares)
        require(assets == tuple(a.lower() for a in self.assets) and principals == tuple(b * shares // UNIT for b in bundles)
                and fees == tuple(ceil_bps(p, 5) for p in principals), "basket flash quote mismatch")
        receipt = self.basket_flash_retry(basket, shares, list(zip(assets, principals, fees)))
        _, values = _event(receipt, self.core, "BasketFlashLoan(uint256,address,address,uint256,uint256[],uint256[])",
                           (basket, self.actor, self.actor), ("uint256", "uint256[]", "uint256[]"))
        require(values == (shares, principals, fees), "basket flash receipt differs from quote")
        run.govern("composition-flash-fee-restore", SET_FEE, prior)
        require(int(self.view(SINGLE_FEE)) == prior, "single-asset fee was not restored")

    def check_position(self, manager, nft, key, liquidity):
        require(self.run.scalar(manager, "ownerOf(uint256)(address)", nft).lower() == self.run.bob.lower()
                and self.num(manager, "getPositionLiquidity(uint256)(uint128)", nft) == liquidity,
                "borrowed LP position ownership or liquidity mismatch")
        stored, _ = self.run.call(manager, "getPoolAndPositionInfo(uint256)(" + KEY + ",uint256)", nft)
        require(self.run.pool_id(tuple(stored)) == self.run.pool_id(key), "borrowed LP position uses wrong pool")

    def close_positions(self, manager, ids, keys, initial_liquidity):
        run = self.run
        currencies = tuple(dict.fromkeys(asset for key in keys for asset in key[:2]))
        before = [self.balance(asset, run.bob) for asset in currencies]
        actions = bytearray()
        params = []
        for nft, key in zip(ids, keys):
            actions.extend((0x03, 0x11))  # v4 PositionManager BURN_POSITION and TAKE_PAIR
            params.extend((encode(["uint256", "uint128", "uint128", "bytes"], (nft, 1, 1, b"")),
                           encode(["address", "address", "address"], (*key[:2], run.bob))))
        payload = "0x" + encode(["bytes", "bytes[]"], (bytes(actions), params)).hex()
        receipt = run.send("composition-borrow-exit", manager,
                           data("modifyLiquidities(bytes,uint256)", payload, run.deadline()), sender=run.bob)
        for nft, key, liquidity in zip(ids, keys, initial_liquidity):
            _event(receipt, manager, "Transfer(address,address,uint256)", (run.bob, 0, nft))
            require(self.num(run.state_view, "getLiquidity(bytes32)(uint128)", run.pool_id(key)) == liquidity,
                    "borrowed LP exit did not restore prior pool liquidity")
        require(all(self.balance(asset, run.bob) > amount for asset, amount in zip(currencies, before)),
                "LP exit did not return basket and paired tokens")

    def borrow(self, basket, token, keys, bundles):
        run = self.run
        shares = 20 * UNIT
        principals, fees, net = liquidity_draw_amounts(shares, bundles)
        draw = (basket, False, 0, pack_amounts_hex(principals), shares, "0x")
        quote = self.view(BORROW_QUOTE, run.alice, draw)
        require(tuple(map(str.lower, quote[0])) == tuple(a.lower() for a in self.assets)
                and tuple(tuple(map(int, row)) for row in quote[1:5]) == (principals, fees, net, principals),
                "borrow quote differs from configured basket economics")
        resulting_lock = int(quote[8])
        manager = run.scalar(self.manager, "positionManager()(address)")
        supply = self.num(token, SUPPLY)
        opening_holder = self.balance(token, run.alice)
        opening_lock = self.num(token, LOCKED, run.alice)
        pool_basket_before = self.balance(token, run.pool_manager)
        bob_basket_before = self.balance(token, run.bob)

        def books():
            return [
                (self.balance(asset, self.core), self.balance(asset, run.bob), self.balance(asset, run.pool_manager),
                 int(self.view(VAULT, basket, asset)), int(self.view(OUTSTANDING, basket, asset)))
                for asset in self.assets
            ]

        starting = books()
        initial_liquidity = [
            self.num(run.state_view, "getLiquidity(bytes32)(uint128)", run.pool_id(key)) for key in keys
        ]
        liquidity = 2 * UNIT
        params = [(asset, -887220, 887220, liquidity, 3 * UNIT, 3 * UNIT, run.deadline()) for asset in self.assets]
        def rollback():
            return dict(custody=books(), supply=self.num(token, SUPPLY), locked=self.num(token, LOCKED, run.alice),
                        holder=self.balance(token, run.alice), recipient=self.balance(token, run.bob),
                        liquidity=[self.num(run.state_view, "getLiquidity(bytes32)(uint128)", run.pool_id(key))
                                   for key in keys])

        empty = (*draw[:3], pack_amounts_hex([0] * len(bundles)), *draw[4:])
        run.send("accounting-borrow-zero", self.core, data(BORROW, empty, params, run.bob),
                 error="ZeroDraw()", exact_error=True, rollback_state=rollback)
        self.send("borrow-pool-count", BORROW, draw, params[:1], run.bob,
                  error=data("InvalidPoolCount(uint256,uint256)", 1, len(keys)))
        require(books() == starting and self.num(token, SUPPLY) == supply
                and self.num(token, LOCKED, run.alice) == opening_lock, "rejected borrow changed debt or backing")

        receipt = self.send("borrow-and-provide", BORROW, draw, params, run.bob)
        event = "BorrowedLiquidityProvided(uint256,address,uint256,address,uint256,uint256,uint256[])"
        topics, (recipient, locked_shares, minted, ids) = _event(
            receipt, self.core, event, fields=("address", "uint256", "uint256", "uint256[]"))
        loan = int(topics[0], 16)
        require(list(topics[1:]) == [_word(run.alice), _word(basket)] and recipient == run.bob.lower()
                and locked_shares == resulting_lock and len(ids) == len(keys) and len(set(ids)) == len(ids),
                "borrow event position identities mismatch")
        current_id, borrower, basket_id, maturity, assets, amounts, impaired, _ = self.view(LOAN, loan)
        require(int(current_id) == loan and borrower.lower() == run.alice.lower() and int(basket_id) == basket
                and int(maturity) > 0 and not any(map(int, impaired))
                and tuple(map(str.lower, assets)) == tuple(a.lower() for a in self.assets)
                and tuple(map(int, amounts)) == principals, "live loan differs from quote")
        require(self.num(token, SUPPLY) == supply + minted and self.num(token, LOCKED, run.alice) == resulting_lock
                and self.balance(token, run.alice) == opening_holder, "borrow altered holder shares or supply incorrectly")

        current = books()
        minted_to_pools, basket_refunds = 0, 0
        for i, (asset, key, nft, principal, proceeds, bundle) in enumerate(zip(self.assets, keys, ids, principals, net, bundles)):
            event = "BorrowedLiquidityPositionMinted(uint256,uint256,address,uint256,address,uint256,uint256,uint256,uint256,uint256)"
            _, values = _event(receipt, self.core, event, (loan, basket, asset),
                               ("uint256", "address", "uint256", "uint256", "uint256", "uint256", "uint256"))
            position, owner, provided, spent0, spent1, refund0, refund1 = values
            require(position == nft and owner == run.bob.lower() and provided == liquidity and min(spent0, spent1) > 0,
                    "borrow LP event does not describe the user position")
            basket_paid, asset_paid, basket_refund, asset_refund = values[3:] if key[0].lower() == token else (
                spent1, spent0, refund1, refund0)
            minted_to_pools += basket_paid
            basket_refunds += basket_refund
            self.check_position(manager, nft, key, liquidity)
            require(self.num(run.state_view, "getLiquidity(bytes32)(uint128)", run.pool_id(key)) == initial_liquidity[i] + liquidity,
                    "borrowed liquidity absent from PoolManager")
            mint_input = minted * bundle // UNIT
            old_diamond, old_bob, old_pool, old_vault, old_debt = starting[i]
            require(current[i] == (
                old_diamond - proceeds + mint_input, old_bob + proceeds - mint_input - asset_paid,
                old_pool + asset_paid, old_vault - principal + mint_input, old_debt + principal,
            ) and proceeds - mint_input - asset_paid >= asset_refund
                    and self.balance(asset, self.manager) == 0, "borrowed principal and gross LP payment do not reconcile")
        require(minted_to_pools + basket_refunds == minted
                and self.balance(token, run.pool_manager) == pool_basket_before + minted_to_pools
                and self.balance(token, run.bob) == bob_basket_before + basket_refunds
                and self.balance(token, self.manager) == 0, "borrowed basket shares did not reach user LPs")

        repayment_wallet = [self.balance(asset, run.alice) for asset in self.assets]
        receipt = self.send("borrow-repay", REPAY_SIGNATURE, loan, pack_amounts_hex(principals))
        _event(receipt, self.core, "LoanRepaid(uint256,address,uint256,address)", (loan, run.alice, basket), ("address",))
        require(self.num(token, LOCKED, run.alice) == opening_lock, "repayment did not unlock borrower shares")
        ending = books()
        for i, (asset, principal, nft, key) in enumerate(zip(self.assets, principals, ids, keys)):
            old_diamond, old_bob, old_pool, old_vault, old_debt = current[i]
            require(ending[i] == (old_diamond + principal, old_bob, old_pool, old_vault + principal, old_debt - principal)
                    and self.balance(asset, run.alice) == repayment_wallet[i] - principal,
                    "repayment did not restore backing and clear outstanding debt")
            self.check_position(manager, nft, key, liquidity)
        self.close_positions(manager, ids, keys, initial_liquidity)

    def receiver(self):
        run = self.run
        receipt = self.send("arbitrage-deploy", DEPLOY)

        def returned(result):
            trace = _trace(run, result)
            return decode(["address"], bytes.fromhex(trace["output"][2:]))[0]

        receiver = returned(receipt)
        require(run.code(receiver) != "0x" and run.scalar(receiver, "staticsDiamond()(address)").lower() == self.core.lower()
                and run.scalar(receiver, "poolManager()(address)").lower() == run.pool_manager.lower(),
                "typed arbitrage receiver uses wrong integration")
        reused = self.send("arbitrage-reuse", DEPLOY)
        require(returned(reused) == receiver
                and not any(call.get("type") in ("CREATE", "CREATE2") for _, call, _ in calls(_trace(run, reused))),
                "arbitrage receiver deployment is not idempotent")
        run.identities.append(receiver)
        return receiver

    def arbitrage(self, inner, nested):
        run = self.run
        # Seed at one constituent per basket share while the vector costs 0.4 of each asset.
        # A 0.5-share sale per leg fits well inside both pools and their profit floors.
        assets = (self.assets[0], nested)
        bundles = (4 * UNIT // 10,) * len(assets)
        basket, token, keys = self.create("arbitrage-basket-create", "NestedNav", assets, bundles, 40 * UNIT, UNIT // 100)
        receiver = self.receiver()
        self.mint(inner, UNIT // 5, receiver)
        run.approve(nested, self.core)
        run.approve(assets[0], receiver)
        rejected = ((basket, UNIT, run.bob), (nested, run.bob, 1), (nested, run.bob, 1), ())
        for operation, args in zip(CALLBACKS, rejected):
            self.send("arbitrage-" + operation + "-denied", CALLBACKS[operation], *args,
                      sender=run.bob, error="InvalidArbitrageSettlement()")

        quoted_assets, principal, fees = self.flash_quote(basket, UNIT)
        mint_inputs = tuple(map(int, self.view("quoteMint(uint256,uint256)(uint256[])", basket, UNIT)))
        require(quoted_assets == tuple(a.lower() for a in assets) and mint_inputs[1] > principal[1] > 0,
                "nested arbitrage must require authenticated input")
        signature = "executeMintAndSell(uint256,uint256," + KEY + "[],uint256[],uint256[],uint256)"
        base = (basket, UNIT, keys, [UNIT // 2] * len(keys))

        def books():
            return (
                tuple(self.balance(asset, run.alice) for asset in assets),
                tuple(self.balance(asset, receiver) for asset in (*assets, token)),
                tuple(self.balance(asset, self.core) for asset in assets),
                tuple(int(self.view(RESERVE, asset)) for asset in assets),
                tuple(int(self.view(VAULT, basket, asset)) for asset in assets),
                tuple(self.num(asset, ALLOWANCE, receiver, self.core) for asset in assets),
                self.num(token, SUPPLY),
            )

        before = books()
        require(before[1] == (0, UNIT // 5, 0) and before[5] == (0, 0), "arbitrage starting inventory mismatch")
        impossible_profit = 100 * UNIT
        impossible = data(signature, *base, [impossible_profit] * len(assets), run.deadline())
        profit_error = "MinimumProfitNotMet(address,uint256,uint256)"
        failed = run.send("composition-arbitrage-profit-floor", receiver, impossible, error=profit_error,
                          required_calls=tuple(dict(to=self.core, selector=selector(sig))
                                               for sig in (CALLBACKS["input"], FLASH)))
        require(books() == before, "rejected arbitrage altered custody or receiver inventory")

        minimum = UNIT // 100
        payload = data(signature, *base, [minimum] * len(assets), run.deadline())
        receipt = run.send("composition-arbitrage-mint-and-sell", receiver, payload)
        _, (shares, actual_assets, profits) = _event(
            receipt, receiver, "MintAndSellArbitrageExecuted(address,uint256,uint256,address[],uint256[])",
            (run.alice, basket), ("uint256", "address[]", "uint256[]"))
        require(shares == UNIT and actual_assets == quoted_assets and all(profit >= minimum for profit in profits),
                "arbitrage receipt missing profitable basket execution")
        first_top_up = mint_inputs[0] - principal[0]
        require(_trace(run, failed)["output"].lower()
                == data(profit_error, assets[0], first_top_up + impossible_profit, first_top_up + profits[0]).lower(),
                "profit-floor failure did not report the settled first-asset amount")
        trace = _trace(run, receipt)
        expected = {
            "begin": (basket, UNIT, run.alice),
            "input": (nested, run.alice, mint_inputs[1] - principal[1]),
            "output": (nested, run.alice, mint_inputs[1] - principal[1] + profits[1]),
            "end": (),
        }
        for operation, args in expected.items():
            signature = CALLBACKS[operation]
            matching = _complete_calls(trace, self.core, receiver, signature)
            require([call["input"].lower() for call in matching] == [data(signature, *args).lower()],
                    "arbitrage settlement trace differs from paid input or output: " + operation)
        swaps = _complete_calls(trace, run.pool_manager, receiver, "swap(" + KEY + ",(bool,int256,uint160),bytes)")
        require([run.pool_id(decode([KEY], bytes.fromhex(call["input"][10:330]))[0]) for call in swaps]
                == [run.pool_id(key) for key in keys], "arbitrage did not settle both canonical pools")
        _, flash = _event(receipt, self.core, "BasketFlashLoan(uint256,address,address,uint256,uint256[],uint256[])",
                          (basket, receiver, receiver), ("uint256", "uint256[]", "uint256[]"))
        require(flash == (shares, principal, fees), "arbitrage flash receipt differs from quote")
        _transfer(receipt, nested, run.alice, self.core, mint_inputs[1] - principal[1])
        _transfer(receipt, nested, self.core, run.alice, mint_inputs[1] - principal[1] + profits[1])
        after = books()
        require(after == (
            tuple(balance + profit for balance, profit in zip(before[0], profits)),
            before[1], tuple(balance + amount + fee for balance, amount, fee in zip(before[2], mint_inputs, fees)),
            tuple(reserve + amount + fee for reserve, amount, fee in zip(before[3], mint_inputs, fees)),
            tuple(vault + amount * shares // UNIT for vault, amount in zip(before[4], bundles)),
            before[5], before[6] + shares,
        ), "arbitrage profit, flash fees, or reserved backing does not reconcile")


def run_credit_composition(run):
    lifecycle = CreditComposition(run)
    assets = lifecycle.assets
    bundles = (UNIT, 2 * UNIT)
    lifecycle.run.safe(None, list(assets), [data("transfer(address,uint256)", run.alice, 2_000 * UNIT)] * len(assets))
    for asset in assets:
        run.approve(asset, run.diamond)
    inner, token, keys = lifecycle.create("basket-create", "CreditLp", assets, bundles, 8 * UNIT)
    lifecycle.mint(inner, 100 * UNIT, run.alice, label="basket-mint")
    lifecycle.mint(inner, 200 * UNIT, run.owner)
    lifecycle.flash(inner, bundles)
    lifecycle.borrow(inner, token, keys, bundles)
    lifecycle.arbitrage(inner, token)
