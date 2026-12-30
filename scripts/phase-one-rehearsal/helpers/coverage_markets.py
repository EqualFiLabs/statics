"""Record real observations, POSM recovery, and a reward exit on the retained market."""

from execution_evidence import require
from phase_two_runtime import (
    FEE_ACCOUNT, GAUGE_RESERVE, KEY, LP_LEG, LP_REWARDS, OWNER, POSITION_STATE, RESERVED, UNIT,
    abi, command, data, event_words,
)
from position_lifecycle import _owner_positions

OBSERVATION = "(uint40,int24,uint24,uint8,uint256,int256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256)"
OBSERVATION_CONFIG = "marketObservationConfig(bytes32)((bool,bool,uint32,uint16,uint16,uint64,uint64,uint40,uint256,uint256))"
CANONICAL = "canonicalMarketState(bytes32)((uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256," \
            "uint256,int256,uint40,int24,uint24,uint8,uint8))"
POOL_WEIGHT = "gaugePoolWeight(bytes32)((uint256,bytes32,bytes32,uint64,uint256,uint256,bool))"
PREVIEW = "previewGaugePoolReward(bytes32)(uint256,bool)"
REWARD_CONFIG = "poolRewardConfig(bytes32)((bool,uint8,address[5],uint16[5]))"
TREASURY = "treasuryAccrued(address)(uint256)"
GAUGE_ACCOUNT = "gaugeReserveCustodyAccount()(bytes32)"
GLOBAL_RESERVE = "globalReservedByToken(address)(uint256)"
FORFEIT = "forfeitLpReward(uint256,bytes32,uint8)"
FORFEITED = "LpRewardForfeited(uint256,bytes32,address,uint8,uint256)"
GAUGE_CHECKPOINT = "checkpointGaugeSchedule(uint16)"
REWARD_ACCOUNT = "poolRewardCustodyAccount(bytes32,uint8)(bytes32,bool)"
CLOSABLE = "isPositionClosable(uint256)(bool)"
STREAM = (
    "poolRewardStream(bytes32,uint8)((bool,uint8,address,uint40,uint40,uint40,uint256,uint256,uint256,"
    "uint256,uint256,uint256,uint256,uint256))"
)
BATCH = (
    "batchClaimRewards((uint256,address[],uint256[])[],"
    "(uint256,bytes32,uint8[],uint256[])[],(uint256,bytes32,uint8[],uint256[])[],address)"
)
MARKET_CASES = (
    "coverage-market-observation-config", "coverage-recover-posm", "coverage-forfeit-lp", "coverage-batch-claim",
    "coverage-statics-forfeit-exit", "coverage-statics-forfeit-weth-claim", "coverage-statics-forfeit-lp",
    "coverage-statics-forfeit-close", "coverage-statics-forfeit-before-maturity", "coverage-statics-forfeit-maturity",
)


def configure_observations(run, pool):
    run.govern("coverage-market-observation-config", "setMarketObservationConfig(bytes32,bool,uint32,uint16)",
               pool, True, 60, 8)
    config = run.scalar(run.diamond, OBSERVATION_CONFIG, pool)
    require(config[:2] == [True, True] and (int(config[2]), int(config[4])) == (60, 8)
            and int(config[5]) == int(config[8]) == 0, "observation config did not apply to the new market")


def observations(run, pool):
    config = run.scalar(run.diamond, OBSERVATION_CONFIG, pool)
    require(0 < int(config[5]) <= int(config[3]) <= int(config[4]) == 8 and int(config[8]) == 0,
            "market swaps did not populate the configured observation ring")
    committed = run.scalar(run.diamond, "marketObservation(bytes32,uint64)(" + OBSERVATION + ")", pool, int(config[6]))
    now = int(run.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
    elapsed = now - int(committed[0])
    require(elapsed > 0 and int(committed[0]) == int(config[7])
            and int(committed[4]) > 0 and int(committed[12]) > 0,
            "latest committed observation has no external swap history")
    current, historical = run.scalar(run.diamond, "observeMarket(bytes32,uint32[])(" + OBSERVATION + "[])",
                                     pool, [0, elapsed])
    require(historical == committed, "observation query disagrees with matching history ID")
    canonical = list(map(int, run.scalar(run.diamond, CANONICAL, pool)))
    require(list(map(int, current)) == [
        now, *canonical[11:14], canonical[8], canonical[9] + canonical[11] * (now - canonical[10]), *canonical[:8]
    ] and canonical[6] >= 2, "current observation disagrees with canonical swap history")


def gauge_schedule(run, pool):
    reserve = run.scalar(run.diamond, GAUGE_RESERVE)
    current = int(run.scalar(run.diamond, "currentGaugePeriod()(uint64)"))
    start = int(reserve[5])
    require(reserve[0] is True and start > 0 and current == int(reserve[9]), "gauge current period drift")
    period = "gaugePeriodAt(uint256)(uint64,bool)"
    for timestamp, expected in ((start - 1, (0, False)), (start, (0, True)), (start + 7 * 86400, (1, True)),
                                (int(reserve[7]), (current, True))):
        number, active = run.call(run.diamond, period, timestamp)
        require((int(number), active) == expected, "gauge period boundary does not match its active schedule")
    weight = run.scalar(run.diamond, POOL_WEIGHT, pool)
    amount, eligible = run.call(run.diamond, PREVIEW, pool)
    require(int(weight[0]) > 0 and not weight[-1] and eligible is True and int(amount) == int(weight[5]),
            "gauge preview disagrees with active pool weight")


def reward_config(run, pool, allocator_share):
    reward = run.scalar(run.diamond, REWARD_CONFIG, pool)
    require(run.scalar(run.diamond, "gaugeRewardAssetAllowed(address)(bool)", run.weth) is True
            and reward[0] is True and int(reward[1]) == 2
            and tuple(asset.lower() for asset in reward[2][:2]) == (run.statics.lower(), run.weth.lower())
            and tuple(map(int, reward[3][:2])) == (0, allocator_share), "gauge reward slot bindings drift")


def add_reward_leg(run, pool):
    position = int(run.scalar(run.diamond, "nextPositionId()(uint256)"))
    fee = int(run.scalar(run.diamond, "positionCreationFee()(uint256)"))
    run.send(None, run.diamond, data("createPosition(address)", run.alice), value=fee)
    run.send(None, run.diamond, data(
        "provideLiquidity(uint256,(bytes32,int24,int24,uint128,uint256,uint256,uint256))",
        position, (pool, -1200, 1200, UNIT, UNIT, UNIT, run.deadline())))
    manager = run.scalar(run.diamond, "recordedLiquidityManager(uint256,bytes32)(address)", position, pool)
    require(manager.lower() == run.candidate["manager"].lower(), "supplemental reward leg uses the wrong manager")
    return position


def owner_index(run, wallet):
    ids = _owner_positions(run, wallet)
    return len(ids), sorted(ids)


def close_reward_position(run, label, position):
    diamond, wallet = run.diamond, run.alice
    count, positions = owner_index(run, wallet)
    receipt = run.send(label, diamond, data("closePosition(uint256)", position), sender=wallet)
    count_after, positions_after = owner_index(run, wallet)
    closed_events = list(event_words(receipt, diamond, "PositionClosed(uint256)", [hex(position)], 0))
    require(position in positions and not run.scalar(diamond, POSITION_STATE, position)[0]
            and count_after == count - 1 and set(positions_after) == set(positions) - {position}
            and closed_events == [[]], "reward position close did not reconcile the NFT, owner index and receipt")


def settle_reward_leg(run, pool, position):
    diamond, wallet = run.diamond, run.alice
    count, assets, claimable = run.scalar(diamond, LP_REWARDS, position, pool)
    statics, weth = map(int, claimable[:2])
    require(int(count) == 2 and [asset.lower() for asset in assets[:2]] == [run.statics.lower(), run.weth.lower()]
            and statics > 0 and weth > 0, "supplemental LP rewards did not accrue both funded assets")

    account, assigned = run.call(diamond, REWARD_ACCOUNT, pool, 1)
    require(assigned, "supplemental WETH reward slot custody missing")
    treasury = int(run.scalar(diamond, TREASURY, run.weth))
    reserved = int(run.scalar(diamond, RESERVED, account, run.weth))
    liability = int(run.scalar(diamond, STREAM, pool, 1)[12])
    receipt = run.send("coverage-forfeit-lp", diamond, data(FORFEIT, position, pool, 1))
    forfeited = list(event_words(receipt, diamond, FORFEITED,
                                 [hex(position), pool, run.weth], 2))
    require(forfeited == [[1, weth]] and int(run.scalar(diamond, TREASURY, run.weth)) - treasury == weth
            and reserved - int(run.scalar(diamond, RESERVED, account, run.weth)) == weth
            and liability - int(run.scalar(diamond, STREAM, pool, 1)[12]) == weth
            and int(run.scalar(diamond, LP_REWARDS, position, pool)[2][1]) == 0,
            "forfeited LP reward did not move from claim custody to treasury")

    balance = int(run.scalar(run.statics, "balanceOf(address)(uint256)", wallet))
    run.send("coverage-batch-claim", diamond, data(BATCH, [], [(position, pool, [0], [statics])], [], wallet))
    require(int(run.scalar(run.statics, "balanceOf(address)(uint256)", wallet)) - balance == statics
            and run.scalar(diamond, CLOSABLE, position) is True,
            "batch LP reward did not pay the exact remaining claim and resolve the position")
    close_reward_position(run, "accounting-position-close", position)
    return statics


def settle_protocol_reward_leg(cycle, position):
    run, pool = cycle.run, cycle.pool
    diamond, statics, weth, wallet = run.diamond, run.statics, run.weth, run.alice
    indexed = [hex(position), pool]
    count, assets, amounts = cycle.view(LP_REWARDS, position, pool)
    protocol, other = map(int, amounts[:2])
    require(int(count) == 2 and [asset.lower() for asset in assets[:2]] == [statics.lower(), weth.lower()]
            and min(protocol, other) > 0 and int(cycle.view(LP_LEG, position, pool)[4]) == 0,
            "protocol forfeit requires both funded rewards on a separate exited LP leg")

    before_weth = cycle.balance(weth, wallet)
    receipt = cycle.send("coverage-statics-forfeit-weth-claim",
                         "claimLpRewards(uint256,bytes32,uint8[],uint256[],address)",
                         position, pool, [1], [other], wallet)
    require(cycle.balance(weth, wallet) - before_weth == other
            and list(event_words(receipt, diamond, "LpRewardsClaimed(uint256,bytes32,address,uint8,address,uint256,uint256)",
                                 [*indexed, weth], 4)) == [[1, int(wallet, 16), other, other]]
            and tuple(map(int, cycle.view(LP_REWARDS, position, pool)[2][:2])) == (protocol, 0)
            and cycle.view(CLOSABLE, position) is False,
            "separate LP leg did not retain exactly its funded protocol reward")

    account, assigned = run.call(diamond, REWARD_ACCOUNT, pool, 0)
    require(assigned, "protocol reward slot custody is missing")
    reserve_account = cycle.view(GAUGE_ACCOUNT)
    fee_account = cycle.view(FEE_ACCOUNT)

    def custody():
        return dict(reward=cycle.amount(RESERVED, account, statics),
                    gauge=cycle.amount(RESERVED, reserve_account, statics),
                    fees=cycle.amount(RESERVED, fee_account, statics),
                    total=cycle.amount(GLOBAL_RESERVE, statics), treasury=cycle.amount(TREASURY, statics),
                    treasury_wallet=cycle.balance(statics, cycle.view("treasury()(address)")),
                    diamond=cycle.balance(statics, diamond), wallet=cycle.balance(statics, wallet))

    before = custody()
    reserve = list(map(int, cycle.view(GAUGE_RESERVE)))
    liability = int(cycle.view(STREAM, pool, 0)[12])
    receipt = cycle.send("coverage-statics-forfeit-lp", FORFEIT, position, pool, 0)
    after = custody()
    deferred = list(map(int, cycle.view(GAUGE_RESERVE)))
    # The checkpoint also routes newly emitted STATICS, some of which may be
    # recycled from abstaining allocations. Account for it independently.
    recycled = (deferred[15] - reserve[15]) - (deferred[18] - reserve[18])
    require(reserve[9] == deferred[9] and reserve[8] == deferred[8] == deferred[4]
            and reserve[11] == deferred[11] and recycled >= 0
            and deferred[12] - reserve[12] == reserve[13] - deferred[13] == protocol + recycled,
            "forfeited protocol reward did not leave committed funds and defer to the next period")
    require(list(event_words(receipt, diamond, FORFEITED, [*indexed, statics], 2)) == [[0, protocol]]
            and after == dict(before, reward=before["reward"] - protocol, gauge=before["gauge"] + protocol)
            and liability - int(cycle.view(STREAM, pool, 0)[12]) == protocol
            and int(cycle.view("activeLegCount(uint256)(uint256)", position)) == 0
            and cycle.view(CLOSABLE, position) is True,
            "protocol reward forfeit did not clear liability and return only reserved STATICS to the gauge")

    close_reward_position(run, "coverage-statics-forfeit-close", position)
    return deferred[4], deferred[9], protocol


def checkpoint_protocol_forfeit_maturity(cycle, forfeit):
    run, statics = cycle.run, cycle.run.statics
    cutoff, period, amount = forfeit
    require(cycle.now() < cutoff - 1, "forfeited STATICS maturity boundary already reached")
    maximum = cycle.amount("maxGaugeCatchupPeriods()(uint16)")
    account = cycle.view(GAUGE_ACCOUNT)

    def holdings():
        return (cycle.amount(RESERVED, account, statics), cycle.amount(GLOBAL_RESERVE, statics),
                cycle.balance(statics, run.diamond), cycle.amount(TREASURY, statics))

    def checkpoint(label, timestamp):
        run.rpc("evm_setNextBlockTimestamp", [timestamp])
        receipt = cycle.send(label, GAUGE_CHECKPOINT, maximum, sender=run.liquidator)
        block = run.rpc("eth_getBlockByHash", [receipt["blockHash"], False])
        require(int(block["timestamp"], 16) == timestamp, "forfeit checkpoint missed its boundary timestamp")
        return receipt, list(map(int, cycle.view(GAUGE_RESERVE)))

    starting = holdings()
    _, before = checkpoint("coverage-statics-forfeit-before-maturity", cutoff - 1)
    require(before[9] == period and before[4] == before[8] == cutoff
            and before[12] >= amount > 0 and holdings() == starting,
            "forfeited STATICS did not remain deferred until its maturity boundary")

    receipt, at = checkpoint("coverage-statics-forfeit-maturity", cutoff)
    final_emission = before[14] - before[15]
    recycled = final_emission - (at[18] - before[18])
    available = before[11] + before[12] + recycled
    require(recycled >= 0 and at[4] == at[12] == at[15] == 0 and at[7] == cutoff and at[9] == period + 1
            and at[11] + at[14] == available and at[14] == available * at[1] // 10_000
            and at[13] == before[13] - recycled + at[14] and holdings() == starting
            and list(event_words(receipt, run.diamond, "GaugePeriodStarted(uint64,uint40,uint40,uint16,uint256,uint256)",
                                 [hex(period + 1), hex(cutoff), hex(at[8])], 3)) == [[at[1], at[14], at[16]]],
            "forfeited STATICS did not mature into the next period's funded gauge budget")


def recover_posm(run, pool, key):
    def encode(signature, *args):
        return command("cast", "abi-encode", signature, *map(abi, args))

    diamond, wallet, manager = run.diamond, run.alice, run.candidate["manager"]
    position_manager = run.scalar(manager, "positionManager()(address)")
    permit2 = run.scalar(manager, "permit2()(address)")
    deadline = run.deadline()
    for asset in key[:2]:
        run.approve_permit2(asset, permit2, position_manager, payer=wallet, amount=UNIT, expiry=deadline)
    token_id = int(run.scalar(position_manager, "nextTokenId()(uint256)"))
    mint = encode(f"f({KEY},int24,int24,uint256,uint128,uint128,address,bytes)",
                  key, -1200, 1200, UNIT, UNIT, UNIT, wallet, "0x")
    settle = encode("f(address,address)", *key[:2])
    run.send(None, position_manager, data("modifyLiquidities(bytes,uint256)",
                                         encode("f(bytes,bytes[])", "0x020d", [mint, settle]), deadline))
    owner = lambda: run.scalar(position_manager, OWNER, token_id).lower()
    liquidity = "getPositionLiquidity(uint256)(uint128)"
    binding = "posmBinding(uint256)(bytes32)"
    require(owner() == wallet.lower() and int(run.scalar(position_manager, liquidity, token_id)) == UNIT
            and int(run.scalar(diamond, binding, token_id), 16) == 0, "real raw POSM position was not minted")
    run.send(None, position_manager, data("transferFrom(address,address,uint256)", wallet, manager, token_id))
    require(owner() == manager.lower(), "unbound POSM was not transferred into the manager")
    receipt = run.govern("coverage-recover-posm", "recoverUnboundPosm(address,uint256,address)", manager, token_id, wallet)
    require(owner() == wallet.lower() and int(run.scalar(position_manager, liquidity, token_id)) == UNIT
            and int(run.scalar(diamond, binding, token_id), 16) == 0
            and list(event_words(receipt, diamond, "UnboundPosmRecovered(address,uint256,address)",
                                 [manager, hex(token_id), wallet], 0)) == [[]],
            "Safe recovery did not return the original unbound POSM NFT")

    # Remove the temporary raw liquidity before the retained market starts trading.
    burn = encode("f(uint256,uint128,uint128,bytes)", token_id, 1, 1, "0x")
    take = encode("f(address,address,address)", *key[:2], wallet)
    before = int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool))
    run.send(None, position_manager, data("modifyLiquidities(bytes,uint256)",
                                         encode("f(bytes,bytes[])", "0x0311", [burn, take]), deadline))
    require(int(run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", pool)) == before - UNIT,
            "temporary raw liquidity did not close after recovery")
