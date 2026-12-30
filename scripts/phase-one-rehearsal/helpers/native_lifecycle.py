"""Exercise native ETH on an isolated General V2 PoolId within the active rehearsal."""
from eth_abi import decode

import accounting_outcomes
import coverage_markets
from execution_evidence import calls, read_inside, require
from lifecycle_outcomes import public_swap_args, public_swap_state, reject
from phase_two_runtime import (
    ALLOCATIONS, DAY, FEE_ACCOUNT, FEES_COLLECTED, GENERAL, KEY, LP_CHANGED, LP_LEG, LP_REWARDS,
    MAX, OWNER, POL_POSITION, POOL, POSITION_STATE, Q96, RESERVED, REVENUE, STAKE_POSITION, UNFUNDED, UNIT, ZERO,
    abi, command, data, event_words, selector, swap_leg_fees, swap_reward,
)

GAUGE = "gaugePool(bytes32)((bool,bool,uint40,int24,uint128,uint64,uint64))"
BOUNDARY = "gaugeBoundary(bytes32,int24)((uint128,int128,uint256[5]))"
WEIGHT = "gaugePoolWeight(bytes32)((uint256,bytes32,bytes32,uint64,uint256,uint256,bool))"
TIMING = "rewardSelectionWithTiming(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40),uint40)"
SUPPLY = "totalSupply()(uint256)"
TREASURY = "treasuryAccrued(address)(uint256)"
OUTSTANDING = "outstandingGlobalRewardLiability(address)(uint256)"
WETH_WRAPPED = "NativeRevenueWrappedToWeth(address,uint256)"
WETH_FUNDED = "SwapRewardFunded(address,uint256,uint256)"
PENDING_POL = "pendingProtocolPol(bytes32,address)(uint256)"
SETTLE_POL = "settleProtocolPoolPol(bytes32,address,uint256)"
POL_SETTLED = "ProtocolPolInventorySettled(bytes32,address,uint256)"
HOOK_POL_SETTLED = "ProtocolPolSettled(bytes32,address,address,uint256)"
CLAIM_TRANSFER = "Transfer(address,address,address,uint256,uint256)"
REBALANCE_LP = "rebalanceLiquidity(uint256,bytes32,(int24,int24,uint128,uint256,uint256,uint256,uint256,uint256))"
REBALANCE_REJECTION = "native-lp-rebalance-underfunded"
REBALANCE_ERROR = "InsufficientAllowance()"
MOVEMENT = "(uint128,uint128,address,address,uint256,uint256,uint256,uint256)"
REBALANCE = (
    "ManagedLiquidityRebalanced(uint256,bytes32,uint256,uint256,address,int24,int24,"
    + MOVEMENT + ",(uint256,uint256,uint256,uint256,uint256,uint256))"
)
OPENED = "ProtocolPolPositionOpened(bytes32,uint256,address,uint256,int24,int24,uint128,uint256,uint256)"
CLOSED = "ProtocolPolPositionClosed(bytes32,uint256,uint256,uint256)"
POL_LIQUIDITY = "((uint256,uint128,uint256,uint256,uint256))"
AGGREGATE = (
    "batchClaimRewardsAggregated((uint256,address[],uint256[])[],"
    "(uint256,bytes32,uint8[],uint256[])[],(uint256,bytes32,uint8[],uint256[])[],address)"
)
NATIVE = (
    "native-pool-create", "native-position", "native-provide", "native-pol-activate", "native-allocate",
    "native-reward-slot", "native-reward-fund", "native-attached-position",
    "native-swap-in-eth", "native-swap-in-statics", "native-swap-out-statics", "native-swap-out-eth",
    "native-lp-fees", "native-lp-increase", "native-lp-decrease", "native-lp-rebalance",
    "native-posm-mint", "native-posm-approve", "native-attach",
    "native-pol-partial-eth", "native-pol-partial-statics",
    "native-pol-between-eth", "native-pol-between-statics",
    "native-pol-settle-eth", "native-pol-settle-statics",
    "native-pol-replay-eth", "native-pol-replay-statics", "native-pol-open", "native-pol-increase",
    "native-pol-swap-eth", "native-pol-swap-statics", "native-pol-harvest", "native-pol-decrease",
    "native-pol-rebalance", "native-pol-close", "native-revenue-settle", "native-creator-claim",
    "native-staker-fund", "native-gauge-checkpoint", "native-deallocate", "native-stop",
    "native-managed-exit", "native-attached-exit", "native-aggregate-claim", "native-reconcile-0",
    "native-reconcile-1", "native-position-close", "native-attached-position-close",
    "native-pol-finalize", "native-statics-creator-claim", "native-treasury-claim", "native-statics-treasury-claim",
)


def native_delta(receipt, before, after):
    return after - before + int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)


def check_statement(statement, position_amounts, payer, receiver, paid, wallet_delta):
    old, new, payer_word, receiver_word, paid0, received0, paid1, received1 = statement
    require((old, new) == position_amounts and (payer_word, receiver_word) == (int(payer, 16), int(receiver, 16))
            and (paid0, paid1) == paid and (received0 - paid0, received1 - paid1) == wallet_delta,
            "native gross liquidity statement does not match funding and wallet movements")


def check_mined_range(words, lower, upper):
    expected = [lower % 2**256, upper % 2**256]
    require(words == expected, "native liquidity receipt has unexpected signed ticks")


def check_rebalance_rejection(frame, *, diamond, manager, statics, sender, token_id, params):
    """Verify the successful old exit precedes the rejected replacement funding call."""
    error = selector(REBALANCE_ERROR)
    require(frame.get("output", "").lower() == error and frame.get("error"),
            "native replacement did not bubble the exact STATICS funding failure")
    relevant = []
    for _, call, _ in calls(frame):
        if call.get("type") != "CALL" or call.get("from", "").lower() != diamond.lower():
            continue
        target, calldata = call["to"].lower(), call.get("input", "").lower()
        if target == manager.lower() and calldata.startswith(selector(accounting_outcomes.MANAGER_EXIT)):
            request, = decode(["(uint256,uint128,uint256,uint256,uint256,address)"], bytes.fromhex(calldata[10:]))
            require(request == (token_id, 0, *params[5:7], params[7], diamond.lower()) and not call.get("error"),
                    "native replacement did not complete the old manager exit")
            movement, = decode(["(uint256,uint128,uint128,uint256,uint256,uint256,uint256,uint256,uint256)"],
                               bytes.fromhex(call["output"][2:]))
            require(movement[0] == token_id and movement[1] > 0 == movement[2] and min(movement[5:7]) > 0,
                    "old manager exit did not return both currencies")
            relevant.append("exit")
        if target == statics.lower() and calldata.startswith(selector(accounting_outcomes.TRANSFER_FROM)):
            transfer = decode(["address", "address", "uint256"], bytes.fromhex(calldata[10:]))
            require(transfer == (sender.lower(), diamond.lower(), params[4]) and call.get("error")
                    and call.get("output", "").lower() == error, "wrong replacement funding transfer failed")
            relevant.append("fund")
    require(relevant == ["exit", "fund"], "replacement funding failure did not follow the old exit")


class NativeLifecycle:
    def __init__(self, run):
        self.run = run
        self.owner, self.weth, self.statics = run.alice, run.weth, run.statics
        self.manager = run.candidate["manager"]
        self.hook = run.candidate["generalHookV2"]
        self.router = run.candidate["router"]
        self.key = (ZERO, self.statics, 3000, 120, self.hook)
        self.pool = run.pool_id(self.key)
        self.assets = (ZERO, self.statics)
        self.posm = run.call(self.manager, "positionManager()(address)")[0]
        self.pol_account = self.view("protocolPolCustodyAccount(bytes32)(bytes32)", self.pool)
        self.eth_accounts = (run.diamond, self.manager, self.posm, self.router)
        self.initial_eth = tuple(self.balance(ZERO, account) for account in self.eth_accounts)
        self.swap_receipts = []

    def view(self, signature, *args):
        return self.run.call(self.run.diamond, signature, *args)[0]

    def send(self, label, signature, *args, target=None, value=0):
        return self.run.send(label, target or self.run.diamond, data(signature, *args),
                             sender=self.owner, value=value)

    def balance(self, token, account):
        if token == ZERO:
            return int(self.run.rpc("eth_getBalance", [account, "latest"]), 16)
        return int(self.run.call(token, "balanceOf(address)(uint256)", account)[0])

    def balances(self, account):
        return tuple(self.balance(token, account) for token in self.assets)

    def supply(self):
        return int(self.run.call(self.weth, SUPPLY)[0])

    def event(self, receipt, signature, indexed, length, emitter=None):
        matches = list(event_words(receipt, emitter or self.run.diamond, signature, indexed, length))
        require(len(matches) == 1, "native lifecycle expected one " + signature)
        return matches[0]

    def wallet_delta(self, receipt, before):
        after = self.balances(self.owner)
        return native_delta(receipt, before[0], after[0]), after[1] - before[1]

    def boundary(self, tick, gross, net):
        got_gross, got_net, _ = self.view(BOUNDARY, self.pool, tick)
        require((int(got_gross), int(got_net)) == (gross, net), "native gauge boundary drift")

    def leg(self, position, lower, upper, liquidity):
        manager, token_id, got_lower, got_upper, got_liquidity, *_ = self.view(LP_LEG, position, self.pool)
        require(manager.lower() == self.manager.lower()
                and tuple(map(int, (got_lower, got_upper, got_liquidity))) == (lower, upper, liquidity)
                and self.run.call(self.posm, OWNER, token_id)[0].lower() == self.manager.lower()
                and int(self.run.call(self.posm, "getPositionLiquidity(uint256)(uint128)", token_id)[0]) == liquidity
                and int(self.view("posmBinding(uint256)(bytes32)", token_id), 16) != 0,
                "native managed leg and upstream POSM custody disagree")
        return int(token_id)

    def new_position(self, label):
        position = int(self.view("nextPositionId()(uint256)"))
        self.send(label, "createPosition(address)", self.owner, value=int(self.view("positionCreationFee()(uint256)")))
        require(self.view(OWNER, position).lower() == self.owner.lower(), "native PositionNFT owner drift")
        return position

    def open(self):
        run = self.run
        fee = int(self.view("poolCreationFee()(uint256)"))
        require(fee > 0 and self.pool not in run.pools, "native pool must have a separate permissionless PoolId")
        params = (*self.key[:4], Q96, (500, 500), self.owner, False, 9402, run.deadline())
        self.send("native-pool-create", f"createPool({GENERAL},bytes)", params, "0x", value=fee)
        pool = self.view(POOL, self.pool)
        require(tuple(str(value).lower() for value in pool[1]) == tuple(str(value).lower() for value in self.key)
                and int(pool[2]) == 2 and pool[6].lower() == self.owner.lower(),
                "native General V2 pool registration drift")

        run.approve(self.statics, run.diamond)
        run.approve(self.statics, self.router)
        self.position = self.new_position("native-position")
        initial, maximum = 100 * UNIT, 9 * UNIT
        before = self.balances(self.owner)
        receipt = self.send("native-provide", "provideLiquidity(uint256,(bytes32,int24,int24,uint128,uint256,uint256,uint256))",
                            self.position, (self.pool, -1200, 1200, initial, maximum, maximum, run.deadline()),
                            value=maximum)
        self.token_id = self.leg(self.position, -1200, 1200, initial)
        indexed = [hex(self.position), self.pool, hex(self.token_id)]
        event = self.event(receipt, "ManagedLiquidityProvided(uint256,bytes32,uint256,address,int24,int24," + MOVEMENT + ")",
                           indexed, 11)
        delta = self.wallet_delta(receipt, before)
        require(event[0] == int(self.manager, 16), "native LP provision receipt has the wrong manager")
        check_mined_range(event[1:3], -1200, 1200)
        check_statement(event[3:], (0, initial), self.owner, self.owner, (maximum, maximum), delta)
        require(all(-maximum < amount < 0 for amount in delta),
                "native LP funding or refund disagrees with the mined statement")
        self.boundary(-1200, initial, initial)
        self.boundary(1200, initial, -initial)

        self.send("native-pol-activate", "activateProtocolPoolPol(bytes32)", self.pool,
                  value=int(self.view("protocolPolActivationFee()(uint256)")))
        self.stake_position = run.legacy_position
        selection, start = run.call(run.diamond, TIMING, self.stake_position, self.weth)
        stake = int(self.view(STAKE_POSITION, self.stake_position)[0])
        require(selection[0] and int(selection[1]) == stake > 0 and int(selection[2]) > 0
                and int(selection[3]) == int(start) == 0, "native WETH selection did not mature")
        next_allocation, _, allocations, _ = run.call(run.diamond, ALLOCATIONS, self.stake_position)
        require(not allocations, "native rehearsal requires the unallocated legacy stake")
        now = int(run.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        if now < int(next_allocation):
            run.warp(int(next_allocation) - now)
        self.send("native-allocate", "setGaugeAllocations(uint256,bytes32[],uint256[])",
                  self.stake_position, [self.pool], [stake])
        weight, stored_version, current_version, _, _, _, stale = self.view(WEIGHT, self.pool)
        require(int(weight) == stake and stored_version == current_version and not stale, "native gauge allocation drift")

        self.send("native-reward-slot", "appendPoolRewardAsset(bytes32,address)", self.pool, self.weth)
        self.send(None, "deposit()", target=self.weth, value=UNIT)
        allowance_sig = "allowance(address,address)(uint256)"
        allowance = int(run.call(self.weth, allowance_sig, self.owner, run.diamond)[0])
        if allowance < UNIT:
            run.approve(self.weth, run.diamond, amount=UNIT)
        duration = int(self.view("gaugeRewardDuration()(uint40)"))
        self.send("native-reward-fund", "fundPoolReward(bytes32,uint8,uint256,uint40,uint16)", self.pool, 1, UNIT, duration, 0)
        if int(run.call(self.weth, allowance_sig, self.owner, run.diamond)[0]) != allowance:
            run.approve(self.weth, run.diamond, amount=allowance)

    def staker_entitlement(self):
        return int(self.view("pendingRewards(uint256,address[])(uint256[])", self.stake_position, [self.weth])[0])

    def staker_source(self):
        source = self.run.reward_source_state(self.hook, ZERO)
        require(source["claims"] == source["liability"] >= source["pending"],
                "native hook staker claims are not backed by ERC-6909")
        return source

    def start_staker_accrual(self):
        require(int(self.view(UNFUNDED, self.weth)) == self.staker_source()["pending"] == 0,
                "native staker accrual requires an empty WETH funding queue and ETH source")
        self.staker_baseline = self.staker_entitlement()
        self.staker_liability = int(self.view(OUTSTANDING, self.weth))

    def confirm_staker_accrual(self):
        earned = swap_reward(self.swap_receipts, self.hook, self.pool, ZERO)
        require(earned > 0 and self.staker_source()["pending"] == earned == int(self.view(UNFUNDED, self.weth))
                and int(self.view(OUTSTANDING, self.weth)) - self.staker_liability == earned,
                "native swap fee receipts do not match the WETH reward liability")
        self.staker_earned = self.staker_entitlement() - self.staker_baseline
        require(0 < self.staker_earned <= earned, "native swap fees did not increase the legacy staker WETH entitlement")
        self.native_staker_fees = earned

    def swap(self, label, direction, amount):
        before, supply = self.balances(self.owner), self.supply()
        limit = 4295128740 if direction else 1461446703485210103287273052203988822378723970341
        value = UNIT if direction else 0
        receipt = self.send(label, f"run({KEY},uint256,int256,bool,uint160)",
                            self.key, 0, amount, direction, limit, target=self.router, value=value)
        eth, statics = self.wallet_delta(receipt, before)
        spent, received = (-eth, statics) if direction else (-statics, eth)
        require(spent > 0 and received > 0 and (spent == -amount if amount < 0 else received == amount)
                and self.supply() == supply, "native swap did not realize its amount with deferred wrapping")
        self.swap_receipts.append(receipt)
        return receipt

    def check_rebalance_funding(self, params):
        run = self.run
        token_id = self.token_id
        cap = params[4]
        allowance = lambda: int(run.scalar(self.statics, accounting_outcomes.ALLOWANCE, self.owner, run.diamond))
        previous = allowance()
        require(previous >= cap > 1 and self.balance(self.statics, self.owner) >= cap,
                "native rebalance requires a funded payer with an existing approval")
        accounts = [run.call(run.diamond, coverage_markets.REWARD_ACCOUNT, self.pool, slot) for slot in (0, 1)]
        require(all(assigned for _, assigned in accounts), "native reward accounts are not assigned")

        def state():
            next_token = run.scalar(self.posm, "nextTokenId()(uint256)")
            bindings = "posmBinding(uint256)(bytes32)"
            tokens = (self.statics, self.weth)
            return dict(
                leg=self.view(LP_LEG, self.position, self.pool),
                binding=self.view(bindings, token_id),
                posmOwner=run.scalar(self.posm, OWNER, token_id),
                posmLiquidity=run.scalar(self.posm, "getPositionLiquidity(uint256)(uint128)", token_id),
                nextPosm=next_token, nextBinding=self.view(bindings, next_token),
                position=self.view(POSITION_STATE, self.position),
                positionOwner=self.view(OWNER, self.position),
                pool=(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool),
                      run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.pool)),
                weight=self.view(WEIGHT, self.pool), gauge=self.view(GAUGE, self.pool),
                boundaries=[self.view(BOUNDARY, self.pool, tick) for tick in (-1800, -1200, 1200, 1800)],
                streams=[self.view(coverage_markets.STREAM, self.pool, slot) for slot in (0, 1)],
                rewardCustody=[self.view(RESERVED, account, token) for (account, _), token in zip(accounts, tokens)],
                holdings=[self.balances(account) for account in (*self.eth_accounts, run.pool_manager)],
                wallet=[self.balance(token, self.owner) for token in tokens],
                approvals=accounting_outcomes.position_approvals(run, self.manager, self.posm, self.assets,
                                                                 token_id, payer=self.owner))

        run.approve(self.statics, run.diamond, amount=cap - 1)
        require(allowance() == cap - 1, "replacement fixture approval did not land one wei below the cap")
        native_before = self.balance(ZERO, self.owner)
        receipt = run.send(REBALANCE_REJECTION, run.diamond, data(REBALANCE_LP, self.position, self.pool, params),
                           sender=self.owner, value=params[3], error=REBALANCE_ERROR, exact_error=True,
                           rollback_state=state, required_calls=[
                               accounting_outcomes.successful_call(self.manager, accounting_outcomes.MANAGER_EXIT)])
        require(native_delta(receipt, native_before, self.balance(ZERO, self.owner)) == 0
                and not receipt["logs"], "failed native replacement retained value or logs")
        frame = read_inside(run.root, f'execution/{receipt["blockHash"]}-{receipt["transactionHash"]}-trace.json')
        check_rebalance_rejection(frame, diamond=run.diamond, manager=self.manager, statics=self.statics,
                                  sender=self.owner, token_id=token_id, params=params)
        run.approve(self.statics, run.diamond, amount=previous)
        require(allowance() == previous, "replacement fixture approval was not restored")

    def managed(self):
        run = self.run
        for label, direction, amount in (
            ("native-swap-in-eth", True, -UNIT // 2), ("native-swap-in-statics", False, -UNIT // 2),
            ("native-swap-out-statics", True, UNIT // 10), ("native-swap-out-eth", False, UNIT // 10),
        ):
            self.swap(label, direction, amount)

        indexed = [hex(self.position), self.pool, hex(self.token_id)]
        before = self.balances(self.owner)
        receipt = self.send("native-lp-fees", "collectNativeFees(uint256,bytes32,uint256,uint256,uint256)",
                            self.position, self.pool, 1, 1, run.deadline())
        recipient, eth, statics = self.event(receipt, FEES_COLLECTED, indexed, 3)
        require(recipient == int(self.owner, 16) and eth > 0 and statics > 0
                and self.wallet_delta(receipt, before) == (eth, statics), "native LP fees did not reach the wallet")

        for action, old, new, cap in (("increase", 100, 101, UNIT), ("decrease", 101, 100, 0)):
            before = self.balances(self.owner)
            receipt = self.send(f"native-lp-{action}", f"{action}Liquidity(uint256,bytes32,(uint128,uint256,uint256,uint256))",
                                self.position, self.pool, (UNIT, cap, cap, run.deadline()), value=cap)
            statement = self.event(receipt, LP_CHANGED, indexed, 8)
            delta = self.wallet_delta(receipt, before)
            check_statement(statement, (old * UNIT, new * UNIT), self.owner if cap else ZERO,
                            self.owner, (cap, cap), delta)
            require(all(-cap < value < 0 if cap else value > 0 for value in delta),
                    "native LP liquidity change did not reconcile")
            require(self.leg(self.position, -1200, 1200, new * UNIT) == self.token_id, "native LP change replaced the POSM")

        params = (-1800, 1800, 10 * UNIT, UNIT, UNIT, 0, 0, run.deadline())
        self.check_rebalance_funding(params)
        before = self.balances(self.owner)
        receipt = self.send("native-lp-rebalance", REBALANCE_LP, self.position, self.pool, params, value=UNIT)
        new_id = self.leg(self.position, -1800, 1800, 10 * UNIT)
        words = self.event(receipt, REBALANCE, indexed, 18)
        delta = self.wallet_delta(receipt, before)
        check_mined_range(words[2:4], -1800, 1800)
        check_statement(words[4:12], (100 * UNIT, 10 * UNIT), self.owner, self.owner, (UNIT, UNIT), delta)
        require(new_id != self.token_id and words[:2] == [new_id, int(self.manager, 16)]
                and int(self.view("posmBinding(uint256)(bytes32)", self.token_id), 16) == 0
                and delta == (words[12] - words[14] + words[15], words[13] - words[16] + words[17])
                and all(value > 0 for value in delta), "native rebalance did not return recycled principal")
        self.token_id = new_id
        self.boundary(-1200, 0, 0)
        self.boundary(-1800, 10 * UNIT, 10 * UNIT)

    def attach(self):
        def encode(signature, *args):
            return command("cast", "abi-encode", signature, *map(abi, args))

        run = self.run
        permit2 = run.call(self.manager, "permit2()(address)")[0]
        maximum = UNIT
        run.approve_permit2(self.statics, permit2, self.posm, payer=self.owner,
                            amount=maximum, expiry=run.deadline())
        token_id = int(run.call(self.posm, "nextTokenId()(uint256)")[0])
        actions = "0x02121214"  # MINT_POSITION, CLOSE_CURRENCY twice, SWEEP
        plan = encode("f(bytes,bytes[])", actions, [
            encode(f"f({KEY},int24,int24,uint256,uint128,uint128,address,bytes)",
                   self.key, 600, 1200, UNIT, maximum, maximum, self.owner, "0x"),
            encode("f(address)", ZERO), encode("f(address)", self.statics), encode("f(address,address)", ZERO, self.owner),
        ])
        before, pool_eth = self.balances(self.owner), self.balance(ZERO, run.pool_manager)
        receipt = self.send("native-posm-mint", "modifyLiquidities(bytes,uint256)", plan, run.deadline(),
                            target=self.posm, value=maximum)
        eth, statics = self.wallet_delta(receipt, before)
        require(-maximum < eth < 0 and statics == 0 and self.balance(ZERO, run.pool_manager) - pool_eth == -eth
                and run.call(self.posm, OWNER, token_id)[0].lower() == self.owner.lower(),
                "native external POSM did not mint from refunded ETH to the wallet")
        self.send("native-posm-approve", "approve(address,uint256)", self.manager, token_id, target=self.posm)
        active = int(self.view(GAUGE, self.pool)[4])
        receipt = self.send("native-attach", "attachLiquidity(uint256,bytes32,uint256)", self.attached, self.pool, token_id)
        terms = self.event(receipt, "ManagedLiquidityAttached(uint256,bytes32,uint256,address,int24,int24,uint128)",
                           [hex(self.attached), self.pool, hex(token_id)], 4)
        check_mined_range(terms[1:3], 600, 1200)
        require(terms[0] == int(self.manager, 16) and terms[3] == UNIT,
                "native attachment receipt has the wrong manager or liquidity")
        require(self.leg(self.attached, 600, 1200, UNIT) == token_id
                and active > 0 and int(self.view(GAUGE, self.pool)[4]) == active,
                "native out-of-range POSM attachment changed active weight")
        self.attached_token_id = token_id
        self.boundary(600, UNIT, UNIT)

    def reserves(self):
        return tuple(int(self.view(RESERVED, self.pol_account, asset)) for asset in self.assets)

    def pol_custody(self):
        return self.reserves(), self.balances(self.run.diamond)

    def check_pol_custody(self, before, delta):
        expected = tuple(tuple(old + change for old, change in zip(pair, delta)) for pair in before)
        require(self.pol_custody() == expected, "native POL reservation and Diamond balance did not reconcile")

    def pending_pol(self):
        return tuple(int(self.run.scalar(self.hook, PENDING_POL, self.pool, asset)) for asset in self.assets)

    def pol_settlement_state(self):
        run = self.run
        books = [run.reward_source_state(self.hook, asset) for asset in self.assets]
        inventory, diamond = self.pol_custody()
        return dict(
            pending=self.pending_pol(), inventory=inventory, diamond=diamond,
            manager=self.balances(run.pool_manager),
            reserved=tuple(int(self.view(accounting_outcomes.GLOBAL_RESERVE, asset)) for asset in self.assets),
            claim=tuple(book["claims"] for book in books), liability=tuple(book["liability"] for book in books),
            weth_supply=self.supply(),
        )

    def settle_pol_currency(self, label, index, maximum, expected):
        run, asset = self.run, self.assets[index]
        before = self.pol_settlement_state()
        pending = before["pending"][index]
        require(expected == (min(pending, maximum) if maximum else pending),
                "expected POL credit does not match pending inventory and the requested cap")
        receipt = self.send(label, SETTLE_POL, self.pool, asset, maximum)
        after = self.pol_settlement_state()
        amount = self.event(receipt, POL_SETTLED, [self.pool, asset], 1)
        require(amount == [expected], "Diamond POL settlement amount differs from the expected currency credit")
        hook = list(event_words(receipt, self.hook, HOOK_POL_SETTLED, [self.pool, asset, run.diamond], 1))
        claim = list(event_words(receipt, run.pool_manager, CLAIM_TRANSFER,
                                 [self.hook, ZERO, asset], 2))
        require(hook == ([[expected]] if expected else [])
                and claim == ([[int(self.hook, 16), expected]] if expected else []),
                "POL settlement receipt did not redeem the exact currency claim")
        if asset != ZERO:
            transfer = list(event_words(receipt, asset, "Transfer(address,address,uint256)",
                                        [run.pool_manager, run.diamond], 1))
            require(transfer == ([[expected]] if expected else []), "ERC20 POL inventory transfer drifted")
        for field, sign in (("pending", -1), ("inventory", 1), ("diamond", 1), ("manager", -1),
                            ("reserved", 1), ("claim", -1), ("liability", -1)):
            expected_delta = tuple(sign * expected if i == index else 0 for i in range(len(self.assets)))
            require(tuple(new - old for old, new in zip(before[field], after[field])) == expected_delta,
                    f"{label} did not reconcile both currencies of {field}")
        require(before["claim"] == before["liability"] and after["claim"] == after["liability"]
                and before["weth_supply"] == after["weth_supply"], "POL settlement changed claim backing or WETH supply")

    def settle_pol_inventory(self):
        suffixes = ("eth", "statics")
        original = self.pending_pol()
        caps = tuple(pending // 2 for pending in original)
        require(all(0 < cap < pending for cap, pending in zip(caps, original)),
                "both native pool currencies need positive POL inventory for a partial settlement")
        for i, suffix in enumerate(suffixes):
            self.settle_pol_currency(f"native-pol-partial-{suffix}", i, caps[i], caps[i])
        remainder = tuple(pending - cap for pending, cap in zip(original, caps))
        require(self.pending_pol() == remainder, "partial POL settlement did not leave both remainders")

        receipts = [self.swap(f"native-pol-between-{suffix}", i == 0, -UNIT // 10)
                    for i, suffix in enumerate(suffixes)]
        accrued = tuple(sum(words[2] for words in swap_leg_fees(receipts, self.hook, self.pool, asset))
                        for asset in self.assets)
        full = tuple(pending + added for pending, added in zip(remainder, accrued))
        require(min(accrued) > 0 and self.pending_pol() == full,
                "trading after partial POL settlement did not accrue exact additional inventory")
        for i, suffix in enumerate(suffixes):
            self.settle_pol_currency(f"native-pol-settle-{suffix}", i, 0, full[i])
        for i, suffix in enumerate(suffixes):
            self.settle_pol_currency(f"native-pol-replay-{suffix}", i, 0, 0)

    def pol_leg(self, position, lower, upper, liquidity):
        _, pool, manager, token_id, tick_lower, tick_upper, amount, active = self.view(POL_POSITION, position)
        require(pool.lower() == self.pool.lower() and manager.lower() == self.manager.lower() and active
                and tuple(map(int, (tick_lower, tick_upper, amount))) == (lower, upper, liquidity)
                and self.run.call(self.posm, OWNER, token_id)[0].lower() == self.manager.lower()
                and int(self.run.call(self.posm, "getPositionLiquidity(uint256)(uint128)", token_id)[0]) == liquidity,
                "native POL leg and upstream POSM custody disagree")
        return int(token_id)

    def pol(self):
        run = self.run
        self.settle_pol_inventory()

        ids_sig = "protocolPolPositionIds(bytes32)(uint256[])"
        liquidity = 10**14
        before = self.pol_custody()
        receipt = run.govern("native-pol-open", "openProtocolPolPosition((bytes32,int24,int24,uint128,uint256,uint256,uint256))",
                             (self.pool, -600, 600, liquidity, *before[0], run.deadline()))
        position, = map(int, self.view(ids_sig, self.pool))
        token_id = self.pol_leg(position, -600, 600, liquidity)
        indexed = [self.pool, hex(position)]
        opened = self.event(receipt, OPENED, [*indexed, self.manager], 6)
        self.check_pol_custody(before, tuple(-value for value in opened[-2:]))
        check_mined_range(opened[1:3], -600, 600)
        require(opened[0] == token_id and opened[3] == liquidity and all(value > 0 for value in opened[-2:]),
                "native POL open receipt disagrees with custody, liquidity or funding")

        before = self.pol_custody()
        receipt = run.govern("native-pol-increase", "increaseProtocolPolPosition" + POL_LIQUIDITY,
                             (position, liquidity, *before[0], run.deadline()))
        added, spent0, spent1 = self.event(receipt, "ProtocolPolPositionIncreased(bytes32,uint256,uint128,uint256,uint256)",
                                          indexed, 3)
        self.check_pol_custody(before, (-spent0, -spent1))
        require(added == liquidity and spent0 > 0 and spent1 > 0
                and self.pol_leg(position, -600, 600, 2 * liquidity) == token_id, "native POL increase drift")

        self.swap("native-pol-swap-eth", True, -UNIT // 10)
        self.swap("native-pol-swap-statics", False, -UNIT // 10)
        self.confirm_staker_accrual()
        reserves, supply = self.reserves(), self.supply()
        treasury = tuple(int(self.view(TREASURY, token)) for token in (self.weth, self.statics))
        receipt = run.govern("native-pol-harvest", "collectProtocolPolFees(uint256,uint256)", position, run.deadline())
        eth, statics = self.event(receipt, "ProtocolPolFeesCollected(bytes32,uint256,uint256,uint256)", indexed, 2)
        require(eth > 0 and statics > 0 and self.reserves() == reserves and self.supply() == supply + eth
                and tuple(int(self.view(TREASURY, token)) for token in (self.weth, self.statics))
                == (treasury[0] + eth, treasury[1] + statics), "native POL harvest did not wrap fees while preserving principal")

        before = self.pol_custody()
        receipt = run.govern("native-pol-decrease", "decreaseProtocolPolPosition" + POL_LIQUIDITY,
                             (position, liquidity, 0, 0, run.deadline()))
        removed, received0, received1 = self.event(
            receipt, "ProtocolPolPositionDecreased(bytes32,uint256,uint128,uint256,uint256)", indexed, 3)
        self.check_pol_custody(before, (received0, received1))
        require(removed == liquidity and received0 > 0 and received1 > 0
                and self.pol_leg(position, -600, 600, liquidity) == token_id, "native POL decrease drift")

        before = self.pol_custody()
        amount0 = accounting_outcomes.in_range_currency0(self, liquidity, deposit=True)
        require(1 < amount0 <= before[0][0], "funded native POL replacement needs a positive ETH maximum")
        closes, deadline = [(position, 0, 0)], run.deadline()

        def state():
            return dict(inventory=self.pol_custody(), ids=self.view(ids_sig, self.pool),
                        position=self.view(POL_POSITION, position),
                        posmOwner=run.scalar(self.posm, OWNER, token_id),
                        posmLiquidity=run.scalar(self.posm, "getPositionLiquidity(uint256)(uint128)", token_id),
                        binding=self.view("posmBinding(uint256)(bytes32)", token_id),
                        poolLiquidity=run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool),
                        approvals=accounting_outcomes.position_approvals(run, self.manager, self.posm, self.assets, token_id),
                        holdings=[self.balances(account) for account in (self.manager, self.posm, run.pool_manager)],
                        wethSupply=self.supply(), treasury=[int(self.view(TREASURY, asset)) for asset in (self.weth, self.statics)])

        failed_open = (-1200, 1200, liquidity, amount0 - 1, before[0][1])
        accounting_outcomes.reject(run, "accounting-pol-replacement-max",
            ((self.pool, closes, [failed_open], *before[0], deadline),), (amount0 - 1, amount0), state,
            required_calls=[accounting_outcomes.successful_call(self.manager, accounting_outcomes.MANAGER_EXIT)])
        receipt = run.govern("native-pol-rebalance", accounting_outcomes.REBALANCE_POL,
                             (self.pool, closes, [(-1200, 1200, liquidity, *before[0])], *before[0], deadline))
        ids = list(map(int, self.view(ids_sig, self.pool)))
        require(len(ids) == 2 and ids[0] == position and not self.view(POL_POSITION, position)[7]
                and int(self.view("posmBinding(uint256)(bytes32)", token_id), 16) == 0, "native POL old leg did not retire")
        replacement = ids[1]
        replacement_token = self.pol_leg(replacement, -1200, 1200, liquidity)
        returned = self.event(receipt, CLOSED, indexed, 2)
        opened = self.event(receipt, OPENED, [self.pool, hex(replacement), self.manager], 6)
        check_mined_range(opened[1:3], -1200, 1200)
        require(opened[0] == replacement_token and opened[3] == liquidity and opened[-2] == amount0
                and all(value > 0 for value in (*returned, *opened[-2:])),
                "native POL replacement receipt disagrees with custody, liquidity or funding")
        self.check_pol_custody(before, tuple(receipt_amount - debit for receipt_amount, debit in zip(returned, opened[-2:])))

        before = self.pol_custody()
        receipt = run.govern("native-pol-close", "closeProtocolPolPosition(uint256,uint256,uint256,uint256)",
                             replacement, 0, 0, run.deadline())
        self.check_pol_custody(before, self.event(receipt, CLOSED, [self.pool, hex(replacement)], 2))
        require(not self.view(POL_POSITION, replacement)[7] and all(value > 0 for value in self.reserves()),
                "native POL close did not retain redeemed inventory")

    def settle_rewards(self):
        run = self.run
        creator = "creatorRevenue(bytes32,address)(uint256)"
        distribution = tuple(map(int, run.call(self.hook, REVENUE, self.pool, ZERO)[0]))
        supply = self.supply()
        self.send("native-revenue-settle", "settleProtocolPoolRevenue(bytes32,address)", self.pool, ZERO)
        credit = int(self.view(creator, self.pool, self.weth))
        require(credit == distribution[2] > 0 and self.supply() == supply + sum(distribution),
                "native revenue settlement did not materialize the ETH distribution")
        before = self.balance(self.weth, self.owner)
        self.send("native-creator-claim", "claimCreatorRevenue(bytes32,address,address,uint256)",
                  self.pool, self.weth, self.owner, credit)
        require(self.balance(self.weth, self.owner) - before == credit
                and int(self.view(creator, self.pool, self.weth)) == 0, "native creator credit did not pay in WETH")

        self.fund_staker_rewards()

    def fund_staker_rewards(self):
        run = self.run
        pending = self.native_staker_fees
        source = self.staker_source()
        require(source["pending"] == int(self.view(UNFUNDED, self.weth)) == pending > 0,
                "native staker attribution changed before funding")
        reserves, supply = self.reserves(), self.supply()
        fee_account = self.view(FEE_ACCOUNT)
        entitlement = self.staker_entitlement()
        require(entitlement == self.staker_baseline + self.staker_earned,
                "legacy staker WETH entitlement changed before funding")

        def custody():
            return (self.balance(self.weth, run.diamond),
                    int(self.view("globalReservedByToken(address)(uint256)", self.weth)),
                    int(self.view(RESERVED, fee_account, self.weth)))

        before = custody()
        receipt = self.send("native-staker-fund", "settlePublicSwapRewards(address,uint256)", self.weth, MAX)
        wrapped, = self.event(receipt, WETH_WRAPPED, [self.weth], 1)
        funded, remaining = self.event(receipt, WETH_FUNDED, [self.weth], 2)
        settled = self.staker_source()
        require(settled["pending"] == remaining == int(self.view(UNFUNDED, self.weth)) == 0
                and source["claims"] - settled["claims"] == pending
                and self.supply() - supply == wrapped == funded == pending
                and custody() == tuple(amount + pending for amount in before)
                and self.staker_entitlement() == entitlement and self.reserves() == reserves,
                "native staker funding does not reconcile the ETH source, WETH custody, and staker entitlement")

    def exit(self, label, position, token_id, liquidity):
        before = self.balances(self.owner)
        receipt = self.send(label, "exitLiquidity(uint256,bytes32,uint256,uint256,uint256)",
                            position, self.pool, 1, 0, self.run.deadline())
        statement = self.event(receipt, "ManagedLiquidityExited(uint256,bytes32,uint256," + MOVEMENT + ")",
                               [hex(position), self.pool, hex(token_id)], 8)
        delta = self.wallet_delta(receipt, before)
        check_statement(statement, (liquidity, 0), ZERO, self.owner, (0, 0), delta)
        require(delta[0] > 0
                and int(self.view("posmBinding(uint256)(bytes32)", token_id), 16) == 0,
                "native exit did not pay ETH and release underlying custody")

    def reject_retired_swap(self):
        run = self.run
        accounts = (*self.eth_accounts, run.pool_manager)

        def state():
            return {
                **public_swap_state(run, self.key, self.pool, self.owner),
                "nativeCustody": tuple(self.balance(ZERO, account) for account in accounts),
                "wethSupply": self.supply(),
                "nativePol": self.reserves()[0],
                "position": self.view(LP_LEG, self.position, self.pool),
            }

        native_before = self.balance(ZERO, self.owner)
        receipt = reject(run, "policy-native-retired-swap-denied",
                         public_swap_args(self.key, True, -UNIT // 2), (), state,
                         target=self.router, sender=self.owner, value=UNIT, hook=self.hook)
        require(native_delta(receipt, native_before, self.balance(ZERO, self.owner)) == 0,
                "retired native swap debited ETH beyond transaction gas")

    def finish_gauge(self):
        run = self.run
        run.warp(DAY)
        self.send("native-gauge-checkpoint", "checkpointGaugePool(bytes32)", self.pool)
        self.send("native-deallocate", "setGaugeAllocations(uint256,bytes32[],uint256[])", self.stake_position, [], [])
        require(int(self.view(WEIGHT, self.pool)[0]) == 0, "native gauge did not release allocated weight")
        run.govern("native-stop", "beginGeneralPoolDecommission(bytes32)", self.pool)
        self.reject_retired_swap()
        self.exit("native-managed-exit", self.position, self.token_id, 10 * UNIT)
        self.exit("native-attached-exit", self.attached, self.attached_token_id, UNIT)

        tokens = (self.statics, self.weth)
        global_reward = self.staker_entitlement()
        require(global_reward == self.staker_baseline + self.staker_earned > 0,
                "native staker entitlement changed before the aggregate claim")
        batch = []
        expected = [0, global_reward]
        for position in (self.position, self.attached):
            count, assets, amounts = self.view(LP_REWARDS, position, self.pool)
            amounts = list(map(int, amounts[:2]))
            if position == self.position:
                require(all(amount > 0 for amount in amounts), "native LP STATICS and WETH rewards must both accrue")
            if any(amounts):
                require(int(count) == 2 and tuple(asset.lower() for asset in assets[:2])
                        == tuple(token.lower() for token in tokens), "native LP reward slots drifted")
                batch.append((position, self.pool, [0, 1], amounts))
                expected = [prior + amount for prior, amount in zip(expected, amounts)]
        before = [self.balance(token, self.owner) for token in tokens]
        receipt = self.send("native-aggregate-claim", AGGREGATE,
                            [(self.stake_position, [self.weth], [global_reward])], batch, [], self.owner)
        for token, prior, amount in zip(tokens, before, expected):
            paid, = self.event(receipt, "AggregatedRewardPaid(address,address,uint256)", [self.owner, token], 1)
            require(paid == amount == self.balance(token, self.owner) - prior, "native aggregate payout drifted")

        for slot, token in enumerate(tokens):
            self.send(f"native-reconcile-{slot}", "reconcilePoolRewardSurplus(bytes32,uint8)", self.pool, slot)
            account, assigned = run.call(run.diamond, "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)", self.pool, slot)
            require(assigned and int(self.view(RESERVED, account, token)) == 0, "native gauge reward custody remained")
        for label, position in (("native-position-close", self.position), ("native-attached-position-close", self.attached)):
            require(int(self.view("activeLegCount(uint256)(uint256)", position)) == 0, "native exit left a PositionNFT leg")
            self.send(label, "closePosition(uint256)", position)

    def finish(self):
        run = self.run
        pending_native = int(run.call(self.hook, PENDING_POL, self.pool, ZERO)[0])
        principal = self.reserves()[0] + pending_native
        distribution = sum(map(int, run.call(self.hook, REVENUE, self.pool, ZERO)[0]))
        supply = self.supply()
        run.govern("native-pol-finalize", "finalizeGeneralPoolDecommission(bytes32)", self.pool)
        require(self.reserves() == (0, 0) and self.supply() == supply + principal + distribution,
                "native pool finalization did not wrap and retire the ETH reservation")
        creator = "creatorRevenue(bytes32,address)(uint256)"
        statics_credit = int(self.view(creator, self.pool, self.statics))
        before = self.balance(self.statics, self.owner)
        self.send("native-statics-creator-claim", "claimCreatorRevenue(bytes32,address,address,uint256)",
                  self.pool, self.statics, self.owner, statics_credit)
        require(self.balance(self.statics, self.owner) - before == statics_credit > 0,
                "native pool STATICS creator credit did not reach the wallet")
        treasury = self.view("treasury()(address)")
        for label, token in (("native-treasury-claim", self.weth), ("native-statics-treasury-claim", self.statics)):
            amount = int(self.view(TREASURY, token))
            before = self.balance(token, treasury)
            self.send(label, "distributeTreasuryFees(address)", token)
            require(self.balance(token, treasury) - before == amount > 0 and int(self.view(TREASURY, token)) == 0,
                    "native pool Treasury credit did not reach the wallet")
            require(int(self.view(creator, self.pool, token)) == 0, "native pool retained creator credit")
        require(all(int(run.call(self.hook, PENDING_POL, self.pool, asset)[0]) == 0 for asset in self.assets),
                "native pool retained unsettled POL fees")
        require(tuple(self.balance(ZERO, account) for account in self.eth_accounts) == self.initial_eth
                and int(run.call(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool)[0]) == 0,
                "native lifecycle left ETH in transit or pool liquidity")
        for asset in (*self.assets, self.weth):
            require(int(self.view("globalReservedByToken(address)(uint256)", asset)) <= self.balance(asset, run.diamond),
                    "native lifecycle left insolvent Diamond custody")


def exercise(run):
    cycle = NativeLifecycle(run)
    cycle.open()
    # PositionNFT creation fees enter the WETH reward book before the swap baseline.
    cycle.attached = cycle.new_position("native-attached-position")
    cycle.start_staker_accrual()
    cycle.managed()
    cycle.attach()
    cycle.pol()
    cycle.settle_rewards()
    cycle.finish_gauge()
    cycle.finish()
