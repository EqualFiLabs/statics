// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.26;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {Test} from "forge-std/Test.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {CustomRevert} from "@uniswap/v4-core/src/libraries/CustomRevert.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {Deployers} from "@uniswap/v4-core/test/utils/Deployers.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {StaticsSwapFeeHook} from "../../src/liquidity/StaticsSwapFeeHook.sol";

contract HookCompatibilityERC20 is ERC20 {
    constructor(string memory name, string memory symbol) ERC20(name, symbol) {}

    function mint(address receiver, uint256 amount) external {
        _mint(receiver, amount);
    }
}

/// @notice Diamond stand-in that records the routed `ProtocolFeeDistribution` per asset. General pools
/// carry no basket-staker share; the hook always carves a fixed 500-bps creator share.
contract HookDiamondMock {
    using SafeERC20 for IERC20;

    error RangeGaugeCallbackRejected(PoolId poolId);

    address public hook;
    bool public stakersEligible = true;
    bool public basketEligible;
    bool public rejectRangeGaugeCallback;
    uint256 public rangeGaugeCallbackCount;
    PoolId public lastRangeGaugeCallbackPoolId;
    BalanceDelta public lastPoolDelta;
    uint256 public lastStaticsFeesPacked;
    uint8 public lastMarketFlags;
    mapping(address asset => bool eligible) public rewardAssetEligible;
    mapping(address asset => uint256 amount) public basketStakerFees;
    mapping(address asset => uint256 amount) public stakerFees;
    mapping(address asset => uint256 amount) public creatorFees;
    mapping(address asset => uint256 amount) public treasuryFees;
    mapping(PoolId poolId => bool quarantined) public swapQuarantined;
    mapping(PoolId poolId => IStaticsSwapFeeHook.PoolKind kind) public poolKind;
    mapping(PoolId poolId => address currency0) public poolCurrency0;
    mapping(PoolId poolId => address currency1) public poolCurrency1;
    mapping(PoolId poolId => bool activated) public polActivated;
    mapping(PoolId poolId => bool overridden) public polOverridden;
    mapping(PoolId poolId => uint16 shareBps) public polShareBps;

    function configureHook(address hook_) external {
        require(hook == address(0));
        hook = hook_;
    }

    function setStakersEligible(bool eligible) external {
        stakersEligible = eligible;
    }

    function setBasketEligible(bool eligible) external {
        basketEligible = eligible;
    }

    function setRewardAssetEligible(address asset, bool eligible) external {
        rewardAssetEligible[asset] = eligible;
    }

    function setRejectRangeGaugeCallback(bool rejected) external {
        rejectRangeGaugeCallback = rejected;
    }

    function afterStaticsPoolSwap(
        PoolId poolId,
        BalanceDelta poolDelta,
        uint256 staticsFeesPacked,
        uint256 staticsStakerFeesPacked,
        uint8 flags
    ) external {
        require(msg.sender == hook, "only hook");
        lastRangeGaugeCallbackPoolId = poolId;
        lastPoolDelta = poolDelta;
        lastStaticsFeesPacked = staticsFeesPacked;
        lastMarketFlags = flags;
        stakerFees[poolCurrency0[poolId]] += uint128(staticsStakerFeesPacked);
        stakerFees[poolCurrency1[poolId]] += uint128(staticsStakerFeesPacked >> 128);
        ++rangeGaugeCallbackCount;
        if (rejectRangeGaugeCallback) revert RangeGaugeCallbackRejected(poolId);
    }

    function canAccrueStakerRewards(address asset) external view returns (bool) {
        return stakersEligible && rewardAssetEligible[asset];
    }

    function canAccrueBasketRewards(PoolId) external view returns (bool) {
        return basketEligible;
    }

    function routeProtocolSwapFees(
        PoolId,
        address asset,
        IStaticsProtocolRevenue.ProtocolFeeDistribution calldata distribution
    ) external {
        require(msg.sender == hook, "only hook");
        uint256 total =
            distribution.basketStaker + distribution.staticsStaker + distribution.creator + distribution.treasury;
        IERC20(asset).safeTransferFrom(msg.sender, address(this), total);
        _recordDistribution(asset, distribution);
    }

    function harvest(PoolKey calldata key)
        external
        returns (
            IStaticsSwapFeeHook.FeeDistribution memory distribution0,
            IStaticsSwapFeeHook.FeeDistribution memory distribution1
        )
    {
        distribution0 = IStaticsSwapFeeHook(hook).settleFeeDistribution(key, key.currency0, address(this));
        distribution1 = IStaticsSwapFeeHook(hook).settleFeeDistribution(key, key.currency1, address(this));
        _recordDistribution(Currency.unwrap(key.currency0), distribution0);
        _recordDistribution(Currency.unwrap(key.currency1), distribution1);
    }

    function _recordDistribution(address asset, IStaticsProtocolRevenue.ProtocolFeeDistribution calldata distribution)
        private
    {
        basketStakerFees[asset] += distribution.basketStaker;
        stakerFees[asset] += distribution.staticsStaker;
        creatorFees[asset] += distribution.creator;
        treasuryFees[asset] += distribution.treasury;
    }

    function _recordDistribution(address asset, IStaticsSwapFeeHook.FeeDistribution memory distribution) private {
        basketStakerFees[asset] += distribution.basketStaker;
        stakerFees[asset] += distribution.staticsStaker;
        creatorFees[asset] += distribution.creator;
        treasuryFees[asset] += distribution.treasury;
    }

    function registerPool(PoolKey calldata key, IStaticsSwapFeeHook.PoolKind kind, address creator)
        external
        returns (PoolId poolId)
    {
        poolId = IStaticsSwapFeeHook(hook).registerPool(key, kind, creator);
        poolKind[poolId] = kind;
        poolCurrency0[poolId] = Currency.unwrap(key.currency0);
        poolCurrency1[poolId] = Currency.unwrap(key.currency1);
    }

    function setPoolFeeRate(PoolId poolId, uint16 inputFeePips, uint16 outputFeePips) external {
        IStaticsSwapFeeHook(hook).setPoolFeeRate(poolId, inputFeePips, outputFeePips);
    }

    function setDefaultFeeRate(uint16 inputFeePips, uint16 outputFeePips) external {
        IStaticsSwapFeeHook(hook).setDefaultFeeRate(inputFeePips, outputFeePips);
    }

    function setGeneralFeeAllocation(IStaticsSwapFeeHook.GeneralFeeAllocation calldata allocation) external {
        IStaticsSwapFeeHook(hook).setGeneralFeeAllocation(allocation);
    }

    function setBasketFeeAllocation(IStaticsSwapFeeHook.BasketFeeAllocation calldata allocation) external {
        IStaticsSwapFeeHook(hook).setBasketFeeAllocation(allocation);
    }

    function setSwapQuarantine(PoolId poolId, bool quarantined) external {
        swapQuarantined[poolId] = quarantined;
    }

    function protocolPoolSwapsBlocked(PoolId poolId) external view returns (bool blocked) {
        return swapQuarantined[PoolId.wrap(bytes32(0))] || swapQuarantined[poolId];
    }

    function protocolPolFundingConfig(PoolId poolId)
        external
        view
        returns (bool activated, bool overridden, uint16 shareBps)
    {
        activated = poolKind[poolId] == IStaticsSwapFeeHook.PoolKind.BasketCanonical || polActivated[poolId];
        return (activated, polOverridden[poolId], polShareBps[poolId]);
    }

    function setPolActivated(PoolId poolId, bool activated) external {
        polActivated[poolId] = activated;
    }

    function setPolOverride(PoolId poolId, uint16 shareBps) external {
        polOverridden[poolId] = true;
        polShareBps[poolId] = shareBps;
    }
}

interface ITestPublicFeeHook is IStaticsSwapFeeHook, IHooks {
    function getHookPermissions() external pure returns (Hooks.Permissions memory permissions);
}

abstract contract StaticsSwapFeeHookBehaviorTest is Test, Deployers {
    using PoolIdLibrary for PoolKey;

    uint16 internal constant INPUT_FEE_PIPS = 25;
    uint16 internal constant OUTPUT_FEE_PIPS = 25;
    uint24 private constant LP_FEE = 3_000;
    int24 private constant TICK_SPACING = 10;
    uint256 private constant MAX_HOOK_RUNTIME_SIZE = 24_320;
    uint160 internal constant REQUIRED_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG;

    HookDiamondMock private diamond;
    ITestPublicFeeHook private hook;
    PoolId private poolId;
    address private creator = makeAddr("creator");

    function setUp() public {
        deployFreshManagerAndRouters();
        deployMintAndApprove2Currencies();
        diamond = new HookDiamondMock();
        hook = ITestPublicFeeHook(_deployHook(address(diamond)));
        diamond.configureHook(address(hook));
        // General allocation: pol 0, staker 9500, treasury 0 keeps fees observable in one bucket.
        diamond.setGeneralFeeAllocation(
            IStaticsSwapFeeHook.GeneralFeeAllocation({
                polShareBps: 0, staticsStakerShareBps: 9_500, treasuryShareBps: 0
            })
        );
        key = _registerInitialize(currency0, currency1, TICK_SPACING);
        poolId = key.toId();
        diamond.setRewardAssetEligible(Currency.unwrap(key.currency0), true);
        diamond.setRewardAssetEligible(Currency.unwrap(key.currency1), true);
    }

    function testMinedAddressEnablesBilateralFeePermissions() public view {
        assertEq(uint160(address(hook)) & Hooks.ALL_HOOK_MASK, REQUIRED_FLAGS);
        Hooks.Permissions memory permissions = hook.getHookPermissions();
        assertTrue(permissions.afterInitialize);
        assertTrue(permissions.beforeSwap);
        assertTrue(permissions.beforeDonate);
        assertEq(hook.staticsDiamond(), address(diamond));
        assertLe(address(hook).code.length, MAX_HOOK_RUNTIME_SIZE);
        (uint16 inputFeePips, uint16 outputFeePips) = hook.defaultFeeRate();
        assertEq(inputFeePips, INPUT_FEE_PIPS);
        assertEq(outputFeePips, OUTPUT_FEE_PIPS);
    }

    function testCallbackFeesRemainFullyBackedByPoolManagerClaims() public {
        swap(key, true, -int256(0.001 ether), "");
        uint256 liability0 = hook.claimLiability(key.currency0);
        uint256 liability1 = hook.claimLiability(key.currency1);
        assertGt(liability0, 0);
        assertGt(liability1, 0);
        assertEq(manager.balanceOf(address(hook), uint256(uint160(Currency.unwrap(key.currency0)))), liability0);
        assertEq(manager.balanceOf(address(hook), uint256(uint160(Currency.unwrap(key.currency1)))), liability1);
    }

    function testActivatedPoolAccruesPolInventoryWithoutSwapTimeManagement() public {
        diamond.setPolActivated(poolId, true);
        diamond.setGeneralFeeAllocation(
            IStaticsSwapFeeHook.GeneralFeeAllocation({
                polShareBps: 9_500, staticsStakerShareBps: 0, treasuryShareBps: 0
            })
        );
        swap(key, true, -int256(0.001 ether), "");

        uint256 pending0 = hook.pendingProtocolPol(poolId, key.currency0);
        uint256 pending1 = hook.pendingProtocolPol(poolId, key.currency1);
        assertGt(pending0, 0);
        assertGt(pending1, 0);
    }

    function testGlobalAllocationChangeCapsExistingPolOverrideWithoutBlockingSwaps() public {
        diamond.setPolActivated(poolId, true);
        diamond.setGeneralFeeAllocation(
            IStaticsSwapFeeHook.GeneralFeeAllocation({
                polShareBps: 9_500, staticsStakerShareBps: 0, treasuryShareBps: 0
            })
        );
        diamond.setPolOverride(poolId, 9_500);

        diamond.setGeneralFeeAllocation(
            IStaticsSwapFeeHook.GeneralFeeAllocation({
                polShareBps: 0, staticsStakerShareBps: 9_000, treasuryShareBps: 500
            })
        );
        swap(key, true, -int256(0.001 ether), "");

        uint256 pendingPol =
            hook.pendingProtocolPol(poolId, key.currency0) + hook.pendingProtocolPol(poolId, key.currency1);
        uint256 crystallizedStaker =
            diamond.stakerFees(Currency.unwrap(key.currency0)) + diamond.stakerFees(Currency.unwrap(key.currency1));
        assertGt(pendingPol, 0);
        assertGt(crystallizedStaker, pendingPol);
    }

    function testSwapInvokesRangeGaugeCallbackForRegisteredPool() public {
        assertEq(diamond.rangeGaugeCallbackCount(), 0);

        swap(key, true, -int256(0.001 ether), "");

        assertEq(diamond.rangeGaugeCallbackCount(), 1);
        assertEq(PoolId.unwrap(diamond.lastRangeGaugeCallbackPoolId()), PoolId.unwrap(poolId));
        assertNotEq(BalanceDelta.unwrap(diamond.lastPoolDelta()), 0);
        assertNotEq(diamond.lastStaticsFeesPacked(), 0);
        assertEq(diamond.lastMarketFlags(), 1);
    }

    function testRangeGaugeCallbackFailureRevertsFeeAndPolState() public {
        uint256 claim0Before = hook.claimLiability(key.currency0);
        uint256 claim1Before = hook.claimLiability(key.currency1);
        diamond.setRejectRangeGaugeCallback(true);

        vm.expectRevert(
            _wrappedHookRevert(
                IHooks.afterSwap.selector,
                abi.encodeWithSelector(HookDiamondMock.RangeGaugeCallbackRejected.selector, poolId)
            )
        );
        swap(key, true, -int256(0.001 ether), "");

        assertEq(hook.claimLiability(key.currency0), claim0Before);
        assertEq(hook.claimLiability(key.currency1), claim1Before);
        assertEq(diamond.rangeGaugeCallbackCount(), 0);
        assertEq(PoolId.unwrap(diamond.lastRangeGaugeCallbackPoolId()), bytes32(0));
    }

    function testOnlyDiamondCanSettleFeeDistribution() public {
        vm.expectRevert(abi.encodeWithSelector(StaticsSwapFeeHook.OnlyStaticsDiamond.selector, address(this)));
        hook.settleFeeDistribution(key, key.currency0, address(this));
    }

    function testGlobalSwapPauseRejectsSwapsUntilDiamondRestoresThem() public {
        PoolId globalQuarantine = PoolId.wrap(bytes32(0));
        diamond.setSwapQuarantine(globalQuarantine, true);
        assertTrue(diamond.swapQuarantined(globalQuarantine));
        vm.expectRevert(
            _wrappedHookRevert(
                IHooks.beforeSwap.selector, abi.encodeWithSelector(StaticsSwapFeeHook.SwapsQuarantined.selector, poolId)
            )
        );
        swap(key, true, -int256(0.001 ether), "");

        diamond.setSwapQuarantine(globalQuarantine, false);
        assertFalse(diamond.swapQuarantined(globalQuarantine));
        swap(key, true, -int256(0.001 ether), "");
    }

    function testPoolQuarantineRejectsOnlySelectedPoolUntilReleased() public {
        PoolKey memory second = _registerInitialize(currency0, currency1, 20);
        diamond.setSwapQuarantine(poolId, true);
        assertTrue(diamond.swapQuarantined(poolId));
        vm.expectRevert(
            _wrappedHookRevert(
                IHooks.beforeSwap.selector, abi.encodeWithSelector(StaticsSwapFeeHook.SwapsQuarantined.selector, poolId)
            )
        );
        swap(key, true, -int256(0.001 ether), "");

        swap(second, true, -int256(0.001 ether), "");
        diamond.setSwapQuarantine(poolId, false);
        swap(key, true, -int256(0.001 ether), "");
    }

    function testRegistrationRejectsOneMillionPips() public {
        uint24 invalidFee = 1_000_000;
        PoolKey memory invalid = _poolKey(currency0, currency1, invalidFee, TICK_SPACING);
        vm.expectRevert(StaticsSwapFeeHook.InvalidNativeLpFee.selector);
        diamond.registerPool(invalid, IStaticsSwapFeeHook.PoolKind.General, address(this));
    }

    function testRegistrationAcceptsHeterogeneousStaticLpFees() public {
        PoolKey memory second = _poolKey(currency0, currency1, 500, TICK_SPACING);
        PoolId secondPoolId = diamond.registerPool(second, IStaticsSwapFeeHook.PoolKind.General, address(this));
        assertNotEq(PoolId.unwrap(secondPoolId), PoolId.unwrap(poolId));
        assertEq(hook.poolRegistration(secondPoolId).registered, true);
    }

    function testGeneralPoolCarvesFixedFiveHundredBpsCreatorShare() public {
        uint256 amountIn = 0.001 ether;
        BalanceDelta delta = swap(key, true, -int256(amountIn), "");
        uint256 netOutput = uint256(uint128(delta.amount1()));
        uint256 inputFee = Math.mulDiv(amountIn, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil);
        uint256 outputFee = _feeFromNet(netOutput, OUTPUT_FEE_PIPS);
        address input = Currency.unwrap(key.currency0);
        address output = Currency.unwrap(key.currency1);
        _routePendingFees();
        assertEq(diamond.creatorFees(input), Math.mulDiv(inputFee, 500, 10_000));
        assertEq(diamond.creatorFees(output), Math.mulDiv(outputFee, 500, 10_000));
        // remaining 9500 configured -> staker bucket in this profile
        assertEq(diamond.stakerFees(input), Math.mulDiv(inputFee, 9_500, 10_000));
        assertEq(diamond.basketStakerFees(input), 0);
    }

    function testGeneralHookPendingAndSettlementKeepFourWordAbi() public {
        diamond.setStakersEligible(false);
        swap(key, true, -int256(0.001 ether), "");
        Currency currency = key.currency0;
        IStaticsSwapFeeHook generalHook = IStaticsSwapFeeHook(address(hook));
        IStaticsSwapFeeHook.FeeDistribution memory pending = generalHook.pendingFeeDistribution(poolId, currency);
        assertGt(pending.creator, 0);
        assertGt(pending.treasury, 0);
        (bool pendingOk, bytes memory pendingData) =
            address(hook).staticcall(abi.encodeCall(IStaticsSwapFeeHook.pendingFeeDistribution, (poolId, currency)));
        assertTrue(pendingOk);
        assertEq(pendingData, abi.encode(pending));

        vm.prank(address(diamond));
        (bool settlementOk, bytes memory settlementData) = address(hook)
            .call(abi.encodeCall(IStaticsSwapFeeHook.settleFeeDistribution, (key, currency, address(diamond))));
        assertTrue(settlementOk);
        assertEq(settlementData, pendingData);
    }

    function testGeneralPoolNeverAccruesBasketStakerShare() public {
        diamond.setBasketEligible(true);
        swap(key, true, -int256(0.001 ether), "");
        assertEq(diamond.basketStakerFees(Currency.unwrap(key.currency0)), 0);
        assertEq(diamond.basketStakerFees(Currency.unwrap(key.currency1)), 0);
    }

    function testExactOutputPreservesRequestedOutputAndGrossesUpFees() public {
        uint256 amountOut = 0.0001 ether;
        BalanceDelta delta = swap(key, true, int256(amountOut), "");
        uint256 specifiedFee = _feeFromNet(amountOut, OUTPUT_FEE_PIPS);
        assertEq(uint256(uint128(delta.amount1())), amountOut);
        assertEq(diamond.lastMarketFlags(), 3);
        assertEq(uint128(diamond.lastStaticsFeesPacked() >> 128), specifiedFee);
        address output = Currency.unwrap(key.currency1);
        _routePendingFees();
        assertEq(diamond.creatorFees(output) + diamond.stakerFees(output) + diamond.treasuryFees(output), specifiedFee);
    }

    function testTwentyFivePipFeesAccrueAndRemainBackedInAllSwapModes() public {
        for (uint256 direction; direction < 2; ++direction) {
            for (uint256 mode; mode < 2; ++mode) {
                bool zeroForOne = direction == 0;
                bool exactInput = mode == 0;
                uint256 specifiedAmount = 0.0001 ether;
                uint256 liability0Before = hook.claimLiability(key.currency0);
                uint256 liability1Before = hook.claimLiability(key.currency1);

                BalanceDelta delta =
                    swap(key, zeroForOne, exactInput ? -int256(specifiedAmount) : int256(specifiedAmount), "");
                uint256 fee0 = uint128(diamond.lastStaticsFeesPacked());
                uint256 fee1 = uint128(diamond.lastStaticsFeesPacked() >> 128);
                uint256 specifiedFee = exactInput
                    ? Math.mulDiv(specifiedAmount, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil)
                    : _feeFromNet(specifiedAmount, OUTPUT_FEE_PIPS);
                bool specifiedCurrencyIs0 = zeroForOne == exactInput;
                assertEq(specifiedCurrencyIs0 ? fee0 : fee1, specifiedFee);
                uint256 unspecifiedFee = specifiedCurrencyIs0 ? fee1 : fee0;
                int128 unspecifiedDelta = specifiedCurrencyIs0 ? delta.amount1() : delta.amount0();
                if (exactInput) {
                    assertEq(unspecifiedFee, _feeFromNet(uint256(uint128(unspecifiedDelta)), OUTPUT_FEE_PIPS));
                } else {
                    uint256 realizedInput = uint256(-int256(unspecifiedDelta));
                    assertEq(unspecifiedFee, Math.mulDiv(realizedInput, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil));
                }
                assertEq(hook.claimLiability(key.currency0) - liability0Before, fee0);
                assertEq(hook.claimLiability(key.currency1) - liability1Before, fee1);
                assertEq(
                    manager.balanceOf(address(hook), uint256(uint160(Currency.unwrap(key.currency0)))),
                    hook.claimLiability(key.currency0)
                );
                assertEq(
                    manager.balanceOf(address(hook), uint256(uint160(Currency.unwrap(key.currency1)))),
                    hook.claimLiability(key.currency1)
                );
                assertEq(diamond.lastMarketFlags(), (zeroForOne ? 1 : 0) | (exactInput ? 0 : 2));
                if (exactInput) assertGt(specifiedCurrencyIs0 ? delta.amount1() : delta.amount0(), 0);
            }
        }
    }

    function testTwentyFivePipFeesRoundUpForSmallSwap() public {
        uint256 specifiedAmount = 1_001;
        assertEq(specifiedAmount * INPUT_FEE_PIPS / 1_000_000, 0);
        swap(key, true, -int256(specifiedAmount), "");
        assertEq(uint128(diamond.lastStaticsFeesPacked()), 1);
        assertEq(hook.claimLiability(key.currency0), 1);
        assertEq(manager.balanceOf(address(hook), uint256(uint160(Currency.unwrap(key.currency0)))), 1);
    }

    function testUnavailableStakerShareFallsBackToTreasury() public {
        diamond.setStakersEligible(false);
        uint256 amountIn = 0.001 ether;
        swap(key, true, -int256(amountIn), "");
        uint256 inputFee = Math.mulDiv(amountIn, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil);
        address input = Currency.unwrap(key.currency0);
        _routePendingFees();
        assertEq(diamond.stakerFees(input), 0);
        // creator still 500, staker (9500) redirected to treasury
        assertEq(diamond.creatorFees(input), Math.mulDiv(inputFee, 500, 10_000));
        assertEq(diamond.treasuryFees(input), inputFee - Math.mulDiv(inputFee, 500, 10_000));
    }

    function testEligibilityDropCannotReallocateCrystallizedStakerShare() public {
        uint256 amountIn = 0.001 ether;
        swap(key, true, -int256(amountIn), "");
        diamond.setStakersEligible(false);

        swap(key, true, -int256(amountIn), "");
        uint256 inputFee = Math.mulDiv(amountIn, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil);
        uint256 crystallized = Math.mulDiv(inputFee, 9_500, 10_000);
        assertEq(diamond.stakerFees(Currency.unwrap(key.currency0)), crystallized);
        diamond.harvest(key);

        uint256 creatorFee = Math.mulDiv(inputFee, 500, 10_000);
        address input = Currency.unwrap(key.currency0);
        assertEq(diamond.stakerFees(input), crystallized);
        assertEq(diamond.creatorFees(input), creatorFee * 2);
        assertEq(diamond.treasuryFees(input), inputFee - creatorFee);
    }

    function testEligibilityDropBeforeHarvestReallocatesBasketShareToPol() public {
        PoolKey memory basketKey =
            _registerInitialize(currency0, currency1, 20, IStaticsSwapFeeHook.PoolKind.BasketCanonical);
        PoolId basketPoolId = basketKey.toId();
        diamond.setBasketFeeAllocation(
            IStaticsSwapFeeHook.BasketFeeAllocation({
                polShareBps: 100, basketStakerShareBps: 9_400, staticsStakerShareBps: 0, treasuryShareBps: 0
            })
        );
        diamond.setBasketEligible(true);
        uint256 amountIn = 0.001 ether;
        swap(basketKey, true, -int256(amountIn), "");
        diamond.setBasketEligible(false);

        diamond.harvest(basketKey);

        uint256 inputFee = Math.mulDiv(amountIn, INPUT_FEE_PIPS, 1_000_000, Math.Rounding.Ceil);
        uint256 basketShare = Math.mulDiv(inputFee, 9_400, 10_000);
        address input = Currency.unwrap(basketKey.currency0);
        assertEq(diamond.basketStakerFees(input), 0);
        assertEq(
            hook.pendingProtocolPol(basketPoolId, basketKey.currency0), basketShare + Math.mulDiv(inputFee, 100, 10_000)
        );
    }

    function testPoolRateOverrideAppliesDistinctRate() public {
        diamond.setPoolFeeRate(poolId, 100, 0);
        IStaticsSwapFeeHook.PoolFeeRate memory rate = hook.poolFeeRate(poolId);
        assertTrue(rate.overridden);
        assertEq(rate.inputFeePips, 100);
        uint256 amountIn = 0.001 ether;
        uint256 before = diamond.creatorFees(Currency.unwrap(key.currency0))
            + diamond.stakerFees(Currency.unwrap(key.currency0)) + diamond.treasuryFees(Currency.unwrap(key.currency0));
        swap(key, true, -int256(amountIn), "");
        _routePendingFees();
        uint256 collected = diamond.creatorFees(Currency.unwrap(key.currency0))
            + diamond.stakerFees(Currency.unwrap(key.currency0)) + diamond.treasuryFees(Currency.unwrap(key.currency0))
            - before;
        assertEq(collected, Math.mulDiv(amountIn, 100, 1_000_000, Math.Rounding.Ceil));
    }

    function testFeeRateAdministrationIsDiamondOnlyAndCapped() public {
        address outsider = makeAddr("outsider");
        vm.prank(outsider);
        vm.expectRevert(abi.encodeWithSelector(StaticsSwapFeeHook.OnlyStaticsDiamond.selector, outsider));
        hook.setDefaultFeeRate(25, 25);

        vm.expectRevert(StaticsSwapFeeHook.InvalidFeeRate.selector);
        diamond.setDefaultFeeRate(10_001, 10_000);
    }

    function testAllocationAdministrationRejectsNon9500ConfigurableShares() public {
        vm.expectRevert(StaticsSwapFeeHook.InvalidAllocation.selector);
        diamond.setGeneralFeeAllocation(
            IStaticsSwapFeeHook.GeneralFeeAllocation({
                polShareBps: 0, staticsStakerShareBps: 9_000, treasuryShareBps: 0
            })
        );
        vm.expectRevert(StaticsSwapFeeHook.InvalidAllocation.selector);
        diamond.setBasketFeeAllocation(
            IStaticsSwapFeeHook.BasketFeeAllocation({
                polShareBps: 1_000, basketStakerShareBps: 3_000, staticsStakerShareBps: 3_000, treasuryShareBps: 1_999
            })
        );
    }

    function testRegistrationAcceptsCreatorLpFeeAndNativeCurrencyAndRejectsInvalidKind() public {
        PoolKey memory creatorFee = _poolKey(currency0, currency1, 1, 20);
        PoolId creatorFeePoolId = diamond.registerPool(creatorFee, IStaticsSwapFeeHook.PoolKind.General, creator);
        assertTrue(hook.poolRegistration(creatorFeePoolId).registered);

        PoolKey memory nativePool = PoolKey({
            currency0: Currency.wrap(address(0)),
            currency1: currency1,
            fee: LP_FEE,
            tickSpacing: 20,
            hooks: IHooks(hook)
        });
        PoolId nativeId = diamond.registerPool(nativePool, IStaticsSwapFeeHook.PoolKind.General, creator);
        assertTrue(hook.poolRegistration(nativeId).registered);

        PoolKey memory ok = _poolKey(currency0, currency1, LP_FEE, 20);
        vm.expectRevert(StaticsSwapFeeHook.InvalidPoolKind.selector);
        diamond.registerPool(ok, IStaticsSwapFeeHook.PoolKind.None, creator);

        vm.expectRevert(StaticsSwapFeeHook.InvalidCreator.selector);
        diamond.registerPool(ok, IStaticsSwapFeeHook.PoolKind.General, address(0));
        assertFalse(hook.poolRegistration(ok.toId()).registered);
    }

    function testRegistrationRecordsKindAndCreator() public view {
        IStaticsSwapFeeHook.PoolRegistration memory registration = hook.poolRegistration(poolId);
        assertTrue(registration.registered);
        assertEq(uint8(registration.kind), uint8(IStaticsSwapFeeHook.PoolKind.General));
        assertEq(registration.creator, creator);
    }

    function testNativePoolDonationsAreForbidden() public {
        vm.expectRevert(
            _wrappedHookRevert(
                IHooks.beforeDonate.selector,
                abi.encodeWithSelector(StaticsSwapFeeHook.CanonicalPoolDonationForbidden.selector)
            )
        );
        donateRouter.donate(key, 1 ether, 0, "");
    }

    function _registerInitialize(Currency first, Currency second, int24 tickSpacing)
        private
        returns (PoolKey memory poolKey)
    {
        return _registerInitialize(first, second, tickSpacing, IStaticsSwapFeeHook.PoolKind.General);
    }

    function _registerInitialize(Currency first, Currency second, int24 tickSpacing, IStaticsSwapFeeHook.PoolKind kind)
        private
        returns (PoolKey memory poolKey)
    {
        poolKey = _poolKey(first, second, LP_FEE, tickSpacing);
        diamond.registerPool(poolKey, kind, creator);
        manager.initialize(poolKey, SQRT_PRICE_1_1);
        modifyLiquidityRouter.modifyLiquidity(poolKey, LIQUIDITY_PARAMS, "");
    }

    function _routePendingFees() private {
        diamond.harvest(key);
    }

    function _poolKey(Currency first, Currency second, uint24 fee, int24 tickSpacing)
        private
        view
        returns (PoolKey memory poolKey)
    {
        (Currency lower, Currency upper) = first < second ? (first, second) : (second, first);
        return PoolKey({currency0: lower, currency1: upper, fee: fee, tickSpacing: tickSpacing, hooks: IHooks(hook)});
    }

    function _deployHook(address diamond_) internal virtual returns (address);

    function _wrappedHookRevert(bytes4 selector, bytes memory reason) private view returns (bytes memory) {
        return abi.encodeWithSelector(
            CustomRevert.WrappedError.selector,
            address(hook),
            selector,
            reason,
            abi.encodeWithSelector(Hooks.HookCallFailed.selector)
        );
    }

    function _feeFromNet(uint256 netAmount, uint256 feeBps) private pure returns (uint256) {
        return Math.mulDiv(netAmount, feeBps, 1_000_000 - feeBps, Math.Rounding.Ceil);
    }
}

contract StaticsSwapFeeHookTest is StaticsSwapFeeHookBehaviorTest {
    function test_OriginalGeneralHookSolc826RuntimeRemainsPinned() public view {
        bytes memory runtime = vm.getDeployedCode("src/liquidity/StaticsSwapFeeHook.sol:StaticsSwapFeeHook:0.8.26");
        assertEq(runtime.length, 17_154);
        // Check the executable including the immutable placeholders, followed by the IPFS trailer.
        bytes32 executableHash;
        bytes10 ipfsPrefix;
        assembly ("memory-safe") {
            let executable := add(runtime, 0x20)
            executableHash := keccak256(executable, 17101)
            ipfsPrefix := mload(add(executable, 17101))
        }
        assertEq(executableHash, 0x030433a34a5e8c7e2965254a416f012d4b1444f099ed49b06c45f73b87689d37);
        assertEq(bytes32(ipfsPrefix), bytes32(hex"a2646970667358221220"));
    }

    function _deployHook(address diamond_) internal override returns (address deployed) {
        bytes memory constructorArgs = abi.encode(manager, diamond_, INPUT_FEE_PIPS, OUTPUT_FEE_PIPS, address(1));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), REQUIRED_FLAGS, type(StaticsSwapFeeHook).creationCode, constructorArgs);
        deployed =
            address(new StaticsSwapFeeHook{salt: salt}(manager, diamond_, INPUT_FEE_PIPS, OUTPUT_FEE_PIPS, address(1)));
        assertEq(deployed, expected);
    }
}

contract StaticsSwapFeeHookV2Test is StaticsSwapFeeHookBehaviorTest {
    string private constant V2_ARTIFACT = "src/liquidity/StaticsSwapFeeHookV2.sol:StaticsSwapFeeHookV2:0.8.33";

    function _deployHook(address diamond_) internal override returns (address deployed) {
        bytes memory constructorArgs = abi.encode(manager, diamond_, INPUT_FEE_PIPS, OUTPUT_FEE_PIPS, address(1));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), REQUIRED_FLAGS, vm.getCode(V2_ARTIFACT), constructorArgs);
        deployed = vm.deployCode(V2_ARTIFACT, constructorArgs, salt);
        assertEq(deployed, expected);
    }
}
