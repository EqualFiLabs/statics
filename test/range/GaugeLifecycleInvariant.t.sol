// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {IPositionManager} from "@uniswap/v4-periphery/src/interfaces/IPositionManager.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsGaugeIncentives} from "../../src/interfaces/IStaticsGaugeIncentives.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {BatchRewardsFlowTestBase} from "../helpers/BatchRewardsFlowTestBase.sol";
import {CanonicalV4Router} from "../helpers/CanonicalPoolTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {LibGaugeRouting} from "../../src/libraries/LibGaugeRouting.sol";

uint16 constant CREATOR_ALLOCATOR_SHARE = 4_000;

contract GaugeLifecycleHandler is Test {
    using StateLibrary for IPoolManager;

    uint40 private constant COOLDOWN = 4 hours;

    struct Actor {
        address owner;
        uint256 id;
        uint256 stake;
        uint40 nextAllocationAt;
        uint256 allocation;
        uint128 liquidity;
        uint256 posmTokenId;
    }

    struct Funding {
        uint256 lp;
        uint256 allocator;
        uint256 lpPaid;
        uint256 allocatorPaid;
    }

    IStaticsRangeGauge private immutable gauge;
    IStaticsGaugeIncentives private immutable incentives;
    IStaticsGlobalRewards private immutable rewards;
    IPoolManager private immutable manager;
    CanonicalV4Router private immutable router;
    address private immutable posmCustodian;
    IPositionManager private immutable posm;
    PoolId private immutable pool;
    PoolKey private key;
    Actor[2] private actors;
    IERC20[2] private tokens;

    Funding[2] public funding;
    uint256 public reserveFunded;
    uint256 public protocolPaid;
    uint256 public totalStaked;

    constructor(
        address diamond,
        IPoolManager manager_,
        CanonicalV4Router router_,
        address posmCustodian_,
        IPositionManager posm_,
        PoolId pool_,
        PoolKey memory key_,
        IERC20[2] memory tokens_
    ) {
        gauge = IStaticsRangeGauge(diamond);
        incentives = IStaticsGaugeIncentives(diamond);
        rewards = IStaticsGlobalRewards(diamond);
        manager = manager_;
        router = router_;
        posmCustodian = posmCustodian_;
        posm = posm_;
        pool = pool_;
        key = key_;
        tokens = tokens_;

        IERC20(Currency.unwrap(key_.currency0)).approve(address(router_), type(uint256).max);
        IERC20(Currency.unwrap(key_.currency1)).approve(address(router_), type(uint256).max);
        for (uint256 i; i < 2; ++i) {
            tokens_[i].approve(diamond, type(uint256).max);
        }
    }

    function addActor(uint256 index, address owner, uint256 id) external {
        // The fixture has just staked 100 STATICS through createAndStake.
        actors[index] = Actor(owner, id, 100 ether, uint40(block.timestamp) + COOLDOWN, 0, 0, 0);
        totalStaked += 100 ether;
    }

    function provide(uint256 rawActor, uint256 rawLiquidity) external {
        uint256 index = rawActor % 2;
        Actor storage actor = actors[index];
        (PoolId[] memory indexedPools,) = gauge.positionGaugePools(actor.id, 0, 1);
        if (indexedPools.length != 0) return;
        uint128 liquidity = uint128(bound(rawLiquidity, 1 ether, 5 ether));
        vm.prank(actor.owner);
        IStaticsRangeGauge.LiquidityMovement memory minted = gauge.provideLiquidity(
            actor.id,
            IStaticsRangeGauge.ProvideLiquidityParams(
                pool, _lower(index), 100, liquidity, 10 ether, 10 ether, block.timestamp + 1
            )
        );
        actor.liquidity = liquidity;
        actor.posmTokenId = minted.posmTokenId;
    }

    function decrease(uint256 rawActor, uint256 rawLiquidity) external {
        Actor storage actor = actors[rawActor % 2];
        if (actor.liquidity <= 1) return;
        uint128 amount = uint128(bound(rawLiquidity, 1, actor.liquidity - 1));
        vm.prank(actor.owner);
        gauge.decreaseLiquidity(
            actor.id, pool, IStaticsRangeGauge.DecreaseLiquidityParams(amount, 0, 0, block.timestamp + 1)
        );
        actor.liquidity -= amount;
    }

    function exit(uint256 rawActor) external {
        Actor storage actor = actors[rawActor % 2];
        if (actor.liquidity == 0) return;
        // No time passes inside exit. Compare all whole-token entitlements across settlement and principal return.
        IStaticsRangeGauge.PendingRewardsView memory beforeExit = gauge.previewLpRewards(actor.id, pool);
        vm.prank(actor.owner);
        gauge.exitLiquidity(actor.id, pool, 0, 0, block.timestamp + 1);
        IStaticsRangeGauge.LpLegView memory afterExit = gauge.lpLeg(actor.id, pool);
        for (uint256 i; i < beforeExit.slotCount; ++i) {
            assertEq(afterExit.claimable[i], beforeExit.amounts[i]);
        }
        assertEq(gauge.posmBinding(actor.posmTokenId), bytes32(0));
        vm.expectRevert();
        IERC721(address(posm)).ownerOf(actor.posmTokenId);
        actor.liquidity = 0;
        actor.posmTokenId = 0;
    }

    function allocate(uint256 rawActor, uint256 rawAmount) external {
        Actor storage actor = actors[rawActor % 2];
        bool cooling = block.timestamp < actor.nextAllocationAt;
        uint256 amount = bound(rawAmount, 0, cooling ? actor.allocation : actor.stake);
        _setAllocation(actor, amount);
        actor.allocation = amount;
        if (!cooling) actor.nextAllocationAt = uint40(block.timestamp) + COOLDOWN;
    }

    function stake(uint256 rawActor, uint256 rawAmount) external {
        Actor storage actor = actors[rawActor % 2];
        uint256 amount = bound(rawAmount, 1 ether, 15 ether);
        vm.prank(actor.owner);
        rewards.stake(actor.id, amount);
        actor.stake += amount;
        totalStaked += amount;
        actor.nextAllocationAt = uint40(block.timestamp) + COOLDOWN;
    }

    function fundReserve(uint256 rawAmount) external {
        uint256 amount = bound(rawAmount, 1 ether, 1_000 ether);
        uint256 beforeFunding = tokens[0].balanceOf(address(this));
        uint256 received = incentives.fundGaugeReserve(amount);
        uint256 debit = beforeFunding - tokens[0].balanceOf(address(this));
        assertEq(received, debit);
        assertEq(debit, amount);
        reserveFunded += debit;
    }

    function fund(uint256 rawAsset, uint256 rawAmount) external {
        uint256 asset = rawAsset % 2;
        uint256 unit = asset == 0 ? 1 ether : 1e6;
        uint256 amount = bound(rawAmount, unit, 1_000 * unit);
        uint256 beforeFunding = tokens[asset].balanceOf(address(this));
        uint256 received = gauge.fundPoolReward(pool, uint8(asset + 1), amount, 0, CREATOR_ALLOCATOR_SHARE);
        uint256 debit = beforeFunding - tokens[asset].balanceOf(address(this));
        assertEq(received, debit);
        assertEq(debit, amount);
        uint256 allocator = debit * CREATOR_ALLOCATOR_SHARE / 10_000;
        funding[asset].allocator += allocator;
        funding[asset].lp += debit - allocator;
    }

    function claimLp(uint256 rawActor, uint256 rawSlot) external returns (uint256 paid) {
        Actor storage actor = actors[rawActor % 2];
        (PoolId[] memory indexedPools,) = gauge.positionGaugePools(actor.id, 0, 1);
        if (indexedPools.length == 0) return 0;
        uint8 slot = uint8(rawSlot % 3);
        uint8[] memory slots = new uint8[](1);
        slots[0] = slot;
        uint256 asset = slot == 2 ? 1 : 0;
        uint256 beforeClaim = tokens[asset].balanceOf(address(this));
        uint256 otherBefore = tokens[1 - asset].balanceOf(address(this));
        vm.prank(actor.owner);
        uint256[] memory received = gauge.claimLpRewards(actor.id, pool, slots, new uint256[](1), address(this));
        paid = tokens[asset].balanceOf(address(this)) - beforeClaim;
        assertEq(paid, received[0]);
        assertEq(tokens[1 - asset].balanceOf(address(this)), otherBefore);
        if (slot == 0) protocolPaid += paid;
        else funding[asset].lpPaid += paid;
    }

    function claimAllocator(uint256 rawActor, uint256 rawAsset) external returns (uint256 paid) {
        Actor storage actor = actors[rawActor % 2];
        uint256 asset = rawAsset % 2;
        uint8[] memory slots = new uint8[](1);
        slots[0] = uint8(asset + 1);
        uint256 beforeClaim = tokens[asset].balanceOf(address(this));
        uint256 otherBefore = tokens[1 - asset].balanceOf(address(this));
        vm.prank(actor.owner);
        uint256[] memory received =
            incentives.claimGaugeAllocatorRewards(actor.id, pool, slots, new uint256[](1), address(this));
        paid = tokens[asset].balanceOf(address(this)) - beforeClaim;
        assertEq(paid, received[0]);
        assertEq(tokens[1 - asset].balanceOf(address(this)), otherBefore);
        funding[asset].allocatorPaid += paid;
    }

    function swap(uint256 rawDirection, uint256 rawAmount) external {
        bool zeroForOne = rawDirection % 2 == 0;
        uint256 amount = bound(rawAmount, 1e12, 0.2 ether);
        (uint160 beforePrice,,,) = manager.getSlot0(pool);
        uint160 limit = zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1;
        router.swap(key, SwapParams(zeroForOne, -int256(amount), limit));
        (uint160 afterPrice,,,) = manager.getSlot0(pool);
        assertTrue(zeroForOne ? afterPrice < beforePrice : afterPrice > beforePrice);
    }

    function advance(uint256 rawTime) external {
        vm.warp(block.timestamp + bound(rawTime, 1, 2 days));
        incentives.checkpointGaugePool(pool);
    }

    function checkTopologyAndAllocations() external view {
        (, int24 tick,,) = manager.getSlot0(pool);
        uint256 expectedActive;
        uint256 expectedManaged;
        uint256 expectedWeight;
        for (uint256 i; i < 2; ++i) {
            Actor storage actor = actors[i];
            _checkActorAllocation(actor);
            expectedWeight += actor.allocation;
            IStaticsRangeGauge.LpLegView memory leg = gauge.lpLeg(actor.id, pool);
            assertEq(leg.liquidity, actor.liquidity);
            if (actor.liquidity == 0) continue;

            ++expectedManaged;
            if (_lower(i) <= tick && tick < 100) expectedActive += actor.liquidity;
            assertEq(leg.tickLower, _lower(i));
            assertEq(leg.tickUpper, 100);
            assertEq(leg.posmTokenId, actor.posmTokenId);
            assertEq(leg.manager, posmCustodian);
            assertEq(IERC721(address(posm)).ownerOf(actor.posmTokenId), posmCustodian);
            assertEq(posm.getPositionLiquidity(actor.posmTokenId), actor.liquidity);
        }
        IStaticsRangeGauge.GaugePoolView memory state = gauge.gaugePool(pool);
        assertEq(state.managedLegCount, expectedManaged);
        assertEq(state.activeGaugeLiquidity, expectedActive);
        assertEq(incentives.gaugePoolWeight(pool).weight, expectedWeight);
        assertEq(incentives.gaugeReserve().totalAllocatedWeight, expectedWeight);
    }

    function _checkActorAllocation(Actor storage actor) private view {
        (
            uint40 nextAllocationAt,
            uint256 allocated,
            IStaticsGaugeIncentives.AllocationView[] memory active,
            uint256 locked
        ) = incentives.gaugePositionAllocations(actor.id);
        assertEq(rewards.stakePosition(actor.id).stakedBalance, actor.stake);
        assertEq(nextAllocationAt, actor.nextAllocationAt);
        assertEq(allocated, actor.allocation);
        assertEq(locked, actor.allocation);
        assertEq(active.length, actor.allocation == 0 ? 0 : 1);
        if (active.length != 0) assertEq(PoolId.unwrap(active[0].poolId), PoolId.unwrap(pool));
    }

    function _setAllocation(Actor storage actor, uint256 amount) private {
        PoolId[] memory pools = new PoolId[](amount == 0 ? 0 : 1);
        uint256[] memory amounts = new uint256[](pools.length);
        if (amount != 0) {
            pools[0] = pool;
            amounts[0] = amount;
        }
        vm.prank(actor.owner);
        incentives.setGaugeAllocations(actor.id, pools, amounts);
    }

    function _lower(uint256 index) private pure returns (int24) {
        return index == 0 ? int24(-100) : int24(0);
    }
}

contract GaugeLifecycleInvariantTest is StdInvariant, BatchRewardsFlowTestBase {
    bytes32 private constant ALLOCATOR_ACCOUNT_DOMAIN = keccak256("statics.custody.account.gauge.bribes.v1");

    GaugeLifecycleHandler private handler;
    MockERC20 private reward;
    PoolId private pool;
    uint256 private aliceId;

    function setUp() public override {
        super.setUp();
        pool = _createRangeGaugePool(alice);
        PoolKey memory key = _poolKey(pool);
        reward = new MockERC20("Gauge Reward", "REWARD", 6);
        _setDirectReward(address(stakingAsset));
        _setDirectReward(address(reward));

        handler = new GaugeLifecycleHandler(
            address(diamond),
            poolManager,
            v4Router,
            address(rangeLiquidityManager),
            rangePositionManager,
            pool,
            key,
            [IERC20(address(stakingAsset)), IERC20(address(reward))]
        );
        // Unmanaged full-range liquidity keeps the market swappable even with zero active gauge liquidity.
        _mintUnmanagedPosition(key, bob);
        MockERC20(Currency.unwrap(key.currency0)).mint(address(handler), 10_000 ether);
        MockERC20(Currency.unwrap(key.currency1)).mint(address(handler), 10_000 ether);
        stakingAsset.mint(address(handler), 1_000_000 ether);
        reward.mint(address(handler), 1_000_000e6);
        aliceId = _prepareActor(0, alice, key);
        _prepareActor(1, bob, key);

        vm.warp(block.timestamp + 4 hours);
        handler.allocate(0, 60 ether);
        handler.allocate(1, 40 ether);
        handler.provide(0, 2 ether);
        handler.provide(1, 3 ether);
        handler.fundReserve(1_000 ether);
        incentives.activateGaugeSchedule();
        handler.fund(0, 80 ether);
        handler.fund(1, 100e6);

        bytes4[] memory selectors = new bytes4[](11);
        selectors[0] = handler.provide.selector;
        selectors[1] = handler.decrease.selector;
        selectors[2] = handler.exit.selector;
        selectors[3] = handler.allocate.selector;
        selectors[4] = handler.stake.selector;
        selectors[5] = handler.fundReserve.selector;
        selectors[6] = handler.fund.selector;
        selectors[7] = handler.claimLp.selector;
        selectors[8] = handler.claimAllocator.selector;
        selectors[9] = handler.swap.selector;
        selectors[10] = handler.advance.selector;
        targetContract(address(handler));
        targetSelector(FuzzSelector(address(handler), selectors));
    }

    /// forge-config: default.invariant.fail-on-revert = true
    function invariantCanonicalLiquidityAndStakedAllocationWeightsAgree() public view {
        handler.checkTopologyAndAllocations();
    }

    /// forge-config: default.invariant.fail-on-revert = true
    function invariantMeasuredFundingRemainsInItsBookOrHasBeenPaid() public view {
        _checkProtocolBook();
        _checkDirectBooks(0, address(stakingAsset));
        _checkDirectBooks(1, address(reward));
        assertEq(
            custody.reservedByAccount(custody.stakingCustodyAccount(), address(stakingAsset)), handler.totalStaked()
        );
        assertEq(stakingAsset.balanceOf(address(diamond)), custody.globalReservedByToken(address(stakingAsset)));
        assertEq(reward.balanceOf(address(diamond)), custody.globalReservedByToken(address(reward)));
    }

    function testCanonicalCrossingsPauseLpRewardsButKeepAllocatorRewardsLive() public {
        handler.advance(1 days);
        // One day of the first seven-day budget, divided by 2/5 LP weight or 60/100 allocator weight.
        assertApproxEqAbs(handler.claimLp(0, 0), uint256(40 ether) * 2 / 35, 2);
        assertApproxEqAbs(handler.claimLp(0, 1), uint256(48 ether) * 2 / 35, 1);
        assertApproxEqAbs(handler.claimAllocator(0, 1), uint256(40e6) * 60 / 700, 1);
        handler.swap(0, 0.1 ether);
        assertEq(rangeGauge.gaugePool(pool).activeGaugeLiquidity, 0);
        uint256 directBeforeIdle = rangeGauge.previewLpRewards(aliceId, pool).amounts[2];
        uint256 protocolBeforeIdle = _lpBacking(0, address(stakingAsset));
        uint256 deferredBeforeIdle = incentives.gaugeReserve().deferred;

        handler.advance(1 days);
        assertEq(rangeGauge.previewLpRewards(aliceId, pool).amounts[2], directBeforeIdle);
        assertEq(_lpBacking(0, address(stakingAsset)), protocolBeforeIdle);
        assertGt(incentives.gaugeReserve().deferred, deferredBeforeIdle);
        assertGt(handler.claimAllocator(0, 1), 0);

        handler.swap(1, 0.12 ether);
        handler.checkTopologyAndAllocations();
        assertGt(rangeGauge.gaugePool(pool).activeGaugeLiquidity, 0);
        uint40 lpFinish = rangeGauge.poolRewardStream(pool, 2).periodFinish;
        uint40 allocatorFinish = incentives.gaugeAllocatorReward(pool, 2).periodFinish;
        handler.fund(1, 30e6 + 1);
        assertEq(rangeGauge.poolRewardStream(pool, 2).periodFinish, lpFinish);
        assertEq(incentives.gaugeAllocatorReward(pool, 2).periodFinish, allocatorFinish);
        handler.advance(1 days);
        assertGt(rangeGauge.previewLpRewards(aliceId, pool).amounts[2], directBeforeIdle);
        invariantMeasuredFundingRemainsInItsBookOrHasBeenPaid();
    }

    function testStakeCooldownPermitsDeallocationAndAllocatorIdleTimeDoesNotEmit() public {
        handler.advance(1 hours);
        handler.stake(0, 10 ether);
        PoolId[] memory pools = new PoolId[](1);
        pools[0] = pool;
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = 70 ether;
        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                LibGaugeRouting.GaugeAllocationIncreaseDuringCooldown.selector, pool, 60 ether, 70 ether
            )
        );
        incentives.setGaugeAllocations(aliceId, pools, amounts);

        handler.allocate(0, 0);
        handler.allocate(1, 0);
        uint256 emitted = incentives.gaugeAllocatorReward(pool, 2).periodEmitted;
        uint256 lpBeforeIdle = rangeGauge.previewLpRewards(aliceId, pool).amounts[2];
        handler.advance(1 days);
        handler.allocate(0, 70 ether);
        assertEq(incentives.gaugeAllocatorReward(pool, 2).periodEmitted, emitted);
        assertGt(rangeGauge.previewLpRewards(aliceId, pool).amounts[2], lpBeforeIdle);
        handler.checkTopologyAndAllocations();
        invariantMeasuredFundingRemainsInItsBookOrHasBeenPaid();
    }

    function testTerminalClaimStubsGateReconciliationAcrossBooks() public {
        handler.advance(1 days);
        handler.decrease(1, 1 ether);
        IStaticsProtocolPools(address(diamond)).beginGeneralPoolDecommission(pool);
        assertGt(globalRewards.treasuryAccrued(address(reward)), 0);
        assertTrue(incentives.gaugeAllocatorReward(pool, 2).terminated);
        assertGt(handler.claimAllocator(0, 1), 0);

        handler.exit(0);
        assertGt(handler.claimLp(0, 2), 0);
        // An unclaimed slot on either exited LP blocks reconciliation of every slot.
        handler.exit(1);
        vm.expectPartialRevert(IStaticsRangeGauge.PoolRewardReconciliationUnavailable.selector);
        rangeGauge.reconcilePoolRewardSurplus(pool, 2);

        for (uint256 actor; actor < 2; ++actor) {
            for (uint256 slot; slot < 3; ++slot) {
                handler.claimLp(actor, slot);
            }
        }
        assertEq(rangeGauge.gaugePool(pool).unresolvedLegCount, 0);
        _reconcileTerminalBooks();
        uint256 treasuryReward = globalRewards.treasuryAccrued(address(reward));
        uint256 treasuryBalance = reward.balanceOf(treasury);
        uint256 treasuryStatics = stakingAsset.balanceOf(treasury);
        assertEq(globalRewards.distributeTreasuryFees(address(reward)), treasuryReward);
        assertEq(reward.balanceOf(treasury) - treasuryBalance, treasuryReward);
        assertEq(stakingAsset.balanceOf(treasury), treasuryStatics);
    }

    function _reconcileTerminalBooks() private {
        address statics = address(stakingAsset);
        uint256 reserveBefore = custody.reservedByAccount(custody.gaugeReserveCustodyAccount(), statics);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(statics);
        uint256 protocolSurplus = _lpBacking(0, statics);
        assertGt(protocolSurplus, 0);
        assertEq(rangeGauge.reconcilePoolRewardSurplus(pool, 0), protocolSurplus);
        assertEq(
            custody.reservedByAccount(custody.gaugeReserveCustodyAccount(), statics), reserveBefore + protocolSurplus
        );
        assertEq(globalRewards.treasuryAccrued(statics), treasuryBefore);
        _checkProtocolBook();

        address secondary = address(reward);
        uint256 treasuryOther = globalRewards.treasuryAccrued(secondary);
        uint256 directSurplus = _lpBacking(2, secondary);
        assertGt(directSurplus, 0);
        assertEq(rangeGauge.reconcilePoolRewardSurplus(pool, 2), directSurplus);
        assertEq(globalRewards.treasuryAccrued(secondary), treasuryOther + directSurplus);
        assertEq(globalRewards.treasuryAccrued(statics), treasuryBefore);
        (uint256 directIn, uint256 allocatorIn, uint256 directPaid, uint256 allocatorPaid) = handler.funding(1);
        uint256 allocatorBacking = custody.reservedByAccount(_allocatorAccount(2), secondary);
        assertEq(
            directPaid + allocatorPaid + allocatorBacking + globalRewards.treasuryAccrued(secondary),
            directIn + allocatorIn
        );
        assertEq(
            custody.reservedByAccount(custody.feeCustodyAccount(), secondary), globalRewards.treasuryAccrued(secondary)
        );
    }

    function _prepareActor(uint256 index, address owner, PoolKey memory key) private returns (uint256 id) {
        id = _stake(owner, new address[](0));
        handler.addActor(index, owner, id);
        _fundAndApprovePoolAssets(key, owner, 100 ether);
        stakingAsset.mint(owner, 10_000 ether);
        vm.prank(owner);
        stakingAsset.approve(address(diamond), type(uint256).max);
    }

    function _setDirectReward(address asset) private {
        uint8 slot = _assignReward(pool, asset);
        vm.prank(alice);
        rangeGauge.setPoolRewardAllocatorShare(pool, slot, CREATOR_ALLOCATOR_SHARE);
    }

    function _checkProtocolBook() private view {
        address asset = address(stakingAsset);
        uint256 protocolBacking = custody.reservedByAccount(custody.gaugeReserveCustodyAccount(), asset);
        protocolBacking += _lpBacking(0, asset);
        IStaticsGaugeIncentives.ReserveView memory reserve = incentives.gaugeReserve();
        assertEq(reserve.available + reserve.deferred + reserve.committed, protocolBacking);
        assertEq(protocolBacking + handler.protocolPaid(), handler.reserveFunded());
    }

    function _checkDirectBooks(uint256 index, address asset) private view {
        uint8 slot = uint8(index + 1);
        (uint256 lpIn, uint256 allocatorIn, uint256 lpPaid, uint256 allocatorPaid) = handler.funding(index);
        uint256 lpBacking = _lpBacking(slot, asset);
        uint256 allocatorBacking = custody.reservedByAccount(_allocatorAccount(slot), asset);
        IStaticsGaugeIncentives.AllocatorRewardView memory stream = incentives.gaugeAllocatorReward(pool, slot);
        assertEq(
            allocatorBacking,
            stream.periodBudget - stream.periodEmitted + stream.indexedLiability + stream.claimLiability
        );
        assertEq(lpBacking + lpPaid, lpIn);
        assertEq(allocatorBacking + allocatorPaid, allocatorIn);
        assertEq(globalRewards.treasuryAccrued(asset), 0);
    }

    function _allocatorAccount(uint8 slot) private view returns (bytes32) {
        return keccak256(abi.encode(ALLOCATOR_ACCOUNT_DOMAIN, PoolId.unwrap(pool), slot));
    }

    function _lpBacking(uint8 slot, address asset) private view returns (uint256 backing) {
        (bytes32 account, bool assigned) = rangeGauge.poolRewardCustodyAccount(pool, slot);
        assertTrue(assigned);
        backing = custody.reservedByAccount(account, asset);
        IStaticsRangeGauge.GaugeRewardStreamView memory stream = rangeGauge.poolRewardStream(pool, slot);
        uint256 scheduled = stream.periodBudget - stream.periodEmitted - stream.periodRecycled;
        assertEq(backing, scheduled + stream.indexedLiability + stream.claimLiability);
    }
}
