"""Exercise the transfer of a funded PositionNFT inside the Phase 2 rehearsal."""

from execution_evidence import require
from phase_two_runtime import POOL, ZERO, data


MANDATORY = {
    "position-sync-owner-index", "position-create-empty-a", "position-create-empty-b",
    "position-operator-approve", "position-safe-transfer", "position-safe-transfer-data",
    "position-operator-revoke", "position-token-approve", "position-live-transfer",
    "position-royalty-max", "position-royalty-zero", "position-royalty-restore",
}

OWNER = "ownerOf(uint256)(address)"
OPERATOR = "isApprovedForAll(address,address)(bool)"
APPROVED = "getApproved(uint256)(address)"
ROYALTY = "positionRoyalty()(address,uint16)"
SET_ROYALTY = "setPositionRoyalty(address,uint16)"
STATE = "positionState(uint256)((bool,uint256,uint256,uint256))"
ALLOCATIONS = "gaugePositionAllocations(uint256)(uint40,uint256,(bytes32,uint256,bytes32)[],uint256)"
LP_LEG = "lpLeg(uint256,bytes32)((address,uint256,int24,int24,uint128,uint256[5],uint256[5],uint256[5]))"
GLOBAL_PAGE = "globalRewardAssetsOfPosition(uint256,uint256,uint256)(address[],uint256)"
ALLOCATOR_PAGE = "positionGaugeAllocatorPools(uint256,uint256,uint256)(bytes32[],uint256)"
RANGE_PAGE = "positionGaugePools(uint256,uint256,uint256)(bytes32[],uint256)"
SALE_PRICE = 10**18


def _members(run, signature, subject, count, normalize):
    members = []
    cursor = 0
    for expected_cursor in range(1, count + 1):
        page, next_cursor = run.call(run.diamond, signature, subject, cursor, 1)
        cursor = int(next_cursor)
        require(len(page) == 1 and cursor == expected_cursor, f"invalid pagination for {signature}")
        members.append(normalize(page[0]))
    page, next_cursor = run.call(run.diamond, signature, subject, cursor, 1)
    require(not page and int(next_cursor) == count, f"invalid terminal page for {signature}")
    require(len(set(members)) == count, f"duplicate pagination entries for {signature}")
    return set(members)


def _owner_positions(run, account):
    count = int(run.scalar(run.diamond, "positionCount(address)(uint256)", account))
    return _members(run, "positionsOfOwner(address,uint256,uint256)(uint256[],uint256)", account, count, int)


def _portfolio(run, position_id, pool_id, assets):
    diamond = run.diamond
    stake = run.scalar(diamond, "stakePosition(uint256)((uint256,uint16,uint256,uint256))", position_id)
    require(int(stake[0]) > 0 and int(stake[3]) == len(assets), "position needs stake and both reward opt-ins")
    selected_assets = run.scalar(diamond, "positionRewardAssets(uint256)(address[])", position_id)
    counts = run.scalar(diamond, "positionPortfolioCounts(uint256)((uint256,uint256,uint256))", position_id)
    require(int(counts[0]) == len(assets) and {asset.lower() for asset in selected_assets} == set(assets),
            "position reward asset discovery differs from the pool currencies")
    require(_members(run, GLOBAL_PAGE, position_id, len(assets), str.lower) == set(assets),
            "position reward asset pages differ from the pool currencies")
    page, cursor = run.call(diamond, GLOBAL_PAGE, position_id, len(assets) + 1, 1)
    require(not page and int(cursor) == len(assets), "invalid global reward page past the end")

    selections = []
    for asset in assets:
        require(run.scalar(diamond, "isRewardAssetOptedIn(uint256,address)(bool)", position_id, asset) is True,
                f"position reward opt-in missing for {asset}")
        selected, eligible, weight, pending, pending_weight, _ = run.scalar(
            diamond, "rewardSelection(uint256,address)((bool,uint256,uint256,uint256,uint256,uint40))",
            position_id, asset)
        # Eligibility may mature between blocks, while selected stake and weight must survive.
        total = int(eligible) + int(pending)
        require(selected is True and total > 0, f"position reward selection missing for {asset}")
        selections.append((total, int(weight) + int(pending_weight)))
    pending_global = list(map(int, run.scalar(diamond, "pendingRewards(uint256,address[])(uint256[])",
                                              position_id, assets)))
    require(len(pending_global) == len(assets) and all(amount > 0 for amount in pending_global),
            "position needs positive global rewards in both currencies")

    allocations = run.call(diamond, ALLOCATIONS, position_id)
    active = allocations[2]
    require(int(allocations[1]) > 0 and len(active) == 1 and active[0][0].lower() == pool_id
            and int(active[0][1]) == int(allocations[1]), "position needs a live allocation on its managed pool")
    for signature in (ALLOCATOR_PAGE, RANGE_PAGE):
        require(_members(run, signature, position_id, 1, str.lower) == {pool_id},
                f"position pool missing from {signature}")

    leg = run.scalar(diamond, LP_LEG, position_id, pool_id)
    manager, token_id = leg[:2]
    require(manager.lower() != ZERO and int(token_id) > 0 and int(leg[4]) > 0,
            "position needs positive managed liquidity and an underlying NFT")
    posm = run.scalar(manager, "positionManager()(address)")
    require(run.scalar(posm, OWNER, token_id).lower() == manager.lower(), "managed liquidity NFT custody drift")

    slot_count, reward_assets, lp_amounts = run.scalar(
        diamond, "previewLpRewards(uint256,bytes32)((uint8,address[5],uint256[5]))", position_id, pool_id)
    weth_slots = [slot for slot in range(int(slot_count)) if reward_assets[slot].lower() == run.weth.lower()]
    require(len(weth_slots) == 1, "managed pool WETH reward slot missing")
    slot = weth_slots[0]
    lp_reward = int(lp_amounts[slot])
    allocator, = run.scalar(
        diamond, "previewGaugeAllocatorRewards(uint256,bytes32,uint8[])((uint8,address,uint256,uint256)[])",
        position_id, pool_id, [slot])
    require(int(allocator[0]) == slot and allocator[1].lower() == run.weth.lower()
            and int(allocator[2]) == int(allocations[1]), "allocator preview differs from the WETH allocation")
    allocator_reward = int(allocator[3])
    native_fees = list(map(int, run.call(diamond, "previewNativeLpFees(uint256,bytes32)(uint256,uint256)",
                                         position_id, pool_id)))
    require(lp_reward > 0 and allocator_reward > 0 and sum(native_fees) > 0,
            "position needs positive LP, allocator and native LP fee previews")
    return (stake, selected_assets, selections, pending_global, allocations, leg, posm, native_fees, slot), (
        lp_reward, allocator_reward)


def _check_royalty(run, position_id, receiver, bps):
    current_receiver, current_bps = run.call(run.diamond, ROYALTY)
    quote_receiver, amount = run.call(run.diamond, "royaltyInfo(uint256,uint256)(address,uint256)",
                                      position_id, SALE_PRICE)
    require(current_receiver.lower() == quote_receiver.lower() == receiver.lower()
            and int(current_bps) == bps and int(amount) == SALE_PRICE * bps // 10_000,
            "governed position royalty quote differs from the configured policy")


def handover(run, position_id, pool_id, key):
    """Move the live position to Bob for the caller to settle later in the same rehearsal."""
    diamond, alice, bob, operator = run.diamond, run.alice, run.bob, run.liquidator
    position_id, pool_id = int(position_id), pool_id.lower()
    assets = [currency.lower() for currency in key[:2]]
    pool = run.scalar(diamond, POOL, pool_id)
    recorded_key = pool[1]
    require(set(assets) == {run.weth.lower(), run.statics.lower()}
            and [currency.lower() for currency in recorded_key[:2]] == assets
            and list(map(int, recorded_key[2:4])) == list(map(int, key[2:4]))
            and recorded_key[4].lower() == key[4].lower(), "position handover pool key mismatch")
    creator_view = "protocolPoolCreator(bytes32)(address)"
    require(run.scalar(diamond, creator_view, pool_id).lower() == alice.lower(), "Alice must create the handover pool")
    require(run.scalar(diamond, OWNER, position_id).lower() == alice.lower(), "Alice must own the funded position")
    require(run.scalar(diamond, "name()(string)") == "Statics Position"
            and run.scalar(diamond, "symbol()(string)") == "STXPOS", "PositionNFT collection identity drift")
    require(run.scalar(diamond, "tokenURI(uint256)(string)", position_id).startswith("data:application/json;base64,"),
            "PositionNFT metadata URI is missing")
    state = run.scalar(diamond, STATE, position_id)
    require(state[0] is True and int(state[2]) > 0, "funded position must have active legs")
    for signature in ("positionInitializing(uint256)(bool)", "isPositionClosable(uint256)(bool)", "locked(uint256)(bool)"):
        require(run.scalar(diamond, signature, position_id) is False, f"unexpected live position state for {signature}")

    alice_positions = _owner_positions(run, alice)
    bob_positions = _owner_positions(run, bob)
    require(position_id in alice_positions and position_id not in bob_positions, "initial position owner index drift")
    run.send("position-sync-owner-index", diamond, data("syncPositionOwnerIndex(uint256)", position_id),
             sender=operator)
    require(_owner_positions(run, alice) == alice_positions, "owner index sync changed Alice's positions")

    fee = int(run.scalar(diamond, "positionCreationFee()(uint256)"))
    empty_positions = []
    for suffix in ("a", "b"):
        empty_id = int(run.scalar(diamond, "nextPositionId()(uint256)"))
        run.send("position-create-empty-" + suffix, diamond, data("createPosition(address)", alice),
                 sender=alice, value=fee)
        require(run.scalar(diamond, OWNER, empty_id).lower() == alice.lower(), "empty position mint owner drift")
        empty_positions.append(empty_id)

    run.send("position-operator-approve", diamond, data("setApprovalForAll(address,bool)", operator, True), sender=alice)
    require(run.scalar(diamond, OPERATOR, alice, operator) is True, "operator-wide position approval missing")
    run.send("position-safe-transfer", diamond, data("safeTransferFrom(address,address,uint256)",
             alice, bob, empty_positions[0]), sender=operator)
    run.send("position-safe-transfer-data", diamond, data("safeTransferFrom(address,address,uint256,bytes)",
             alice, bob, empty_positions[1], "0x73746174696373"), sender=alice)
    require(all(run.scalar(diamond, OWNER, empty_id).lower() == bob.lower() for empty_id in empty_positions),
            "safe-transfer overloads failed to move the empty positions")
    run.send("position-operator-revoke", diamond, data("setApprovalForAll(address,bool)", operator, False), sender=alice)
    require(run.scalar(diamond, OPERATOR, alice, operator) is False, "Alice's position operator approval remains active")

    original_receiver, original_bps = run.call(diamond, ROYALTY)
    run.govern("position-royalty-max", SET_ROYALTY, operator, 1000)
    _check_royalty(run, position_id, operator, 1000)
    run.send("position-token-approve", diamond, data("approve(address,uint256)", operator, position_id), sender=alice)
    require(run.scalar(diamond, APPROVED, position_id).lower() == operator.lower(), "token-specific approval missing")
    before, pending_before = _portfolio(run, position_id, pool_id, assets)
    run.send("position-live-transfer", diamond, data("transferFrom(address,address,uint256)", alice, bob, position_id),
             sender=operator)
    require(run.scalar(diamond, OWNER, position_id).lower() == bob.lower(), "funded PositionNFT did not transfer to Bob")
    require(run.scalar(diamond, APPROVED, position_id).lower() == ZERO
            and run.scalar(diamond, OPERATOR, bob, operator) is False, "transferred position retained operator approval")
    require(_owner_positions(run, alice) == alice_positions - {position_id}
            and _owner_positions(run, bob) == bob_positions | {position_id, *empty_positions},
            "position owner index failed to move funded and empty positions exactly once")
    require(run.scalar(diamond, STATE, position_id) == state, "position state changed across the transfer")
    after, pending_after = _portfolio(run, position_id, pool_id, assets)
    require(after == before, "position stake, allocation, managed liquidity or reward state changed across the transfer")
    require(all(after_amount >= before_amount for before_amount, after_amount in zip(pending_before, pending_after)),
            "position accrued rewards fell across the transfer")
    require(run.scalar(diamond, creator_view, pool_id).lower() == alice.lower(), "position transfer changed pool creator")

    run.govern("position-royalty-zero", SET_ROYALTY, operator, 0)
    _check_royalty(run, position_id, ZERO, 0)
    run.govern("position-royalty-restore", SET_ROYALTY, original_receiver, int(original_bps))
    _check_royalty(run, position_id, original_receiver, int(original_bps))
