// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {BalanceDelta, toBalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {Vm} from "forge-std/Vm.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketHook} from "../../src/interfaces/IStaticsBasketHook.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

contract SettlementFlowFV is CanonicalPoolTestBase {
    uint16 private constant INPUT_RATE = 251;
    uint16 private constant OUTPUT_RATE = 713;
    uint16 private constant TIP_RATE = 1_937;
    uint16 private constant HOLDER_RATE = 2_849;
    uint16 private constant STAKER_RATE = 1_771;
    uint16 private constant EFFECTIVE_POL_RATE = 4_880;

    address private immutable trader = makeAddr("settlement liquidity provider");
    address private immutable keeper = makeAddr("settlement keeper");
    IStaticsProtocolPools private pools;
    IStaticsProtocolRevenue private revenue;
    IStaticsBasketRewardLedger private ledger;
    uint256 private basketId;
    address private token;
    PoolId private poolId;
    PoolKey private key;

    function setUp() public override {
        vm.warp(100 hours);
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
        revenue = IStaticsProtocolRevenue(address(diamond));
    }

    function test_PricedClaimsSurviveHolderMaturityUntilPaidInBasketToken() public {
        _launch(0);
        _mint(alice, 20 ether);

        address[] memory rewardAssets = new address[](1);
        rewardAssets[0] = token;
        stakingAsset.mint(bob, 1 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 1 ether);
        uint256 stake = globalRewards.createAndStake(1 ether, bob, rewardAssets);
        vm.stopPrank();

        vm.warp(124 hours);
        _openMarket(true);
        uint256 expectedHolder;
        uint256 expectedGlobal;
        {
            uint256 first = _pricedSwap(true);
            uint256 second = _pricedSwap(false);
            expectedHolder = _slice(first, HOLDER_RATE) + _slice(second, HOLDER_RATE);
            expectedGlobal = _slice(first, STAKER_RATE) + _slice(second, STAKER_RATE);
            _assertSplit(first, second, expectedHolder, expectedGlobal);
        }
        uint256 globalEarned = globalRewards.pendingRewards(stake, rewardAssets)[0];
        assertGt(globalEarned, 0);
        assertEq(globalRewards.unfundedSwapRewards(token), expectedGlobal);
        assertEq(holderRewards.basketHolderEarned(basketId, bob, token), 0);

        _mint(bob, 10 ether);
        vm.warp(148 hours);
        assertEq(globalRewards.pendingRewards(stake, rewardAssets)[0], globalEarned);
        assertEq(holderRewards.basketHolderEarned(basketId, bob, token), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, token), 0);

        pools.setBasketFeeAllocation(IStaticsProtocolPools.BasketFeeAllocation(0, 0, 0, 9_500));
        _settleDistribution(token, true);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, token), expectedHolder);
        _payBasketTokenRecipients();
        assertEq(globalRewards.settlePublicSwapRewards(token, type(uint256).max), expectedGlobal);
        assertEq(globalRewards.unfundedSwapRewards(token), 0);
        assertEq(globalRewards.pendingRewards(stake, rewardAssets)[0], globalEarned);

        uint256 pol = _localBasketHook.pendingProtocolPol(poolId, Currency.wrap(token));
        assertGt(pol, 0);
        assertEq(pools.settleProtocolPoolPol(poolId, token, 0), pol);
        _assertClaimBalance(token, 0);
        assertEq(IERC20(token).balanceOf(address(diamond)), custody.globalReservedByToken(token));
        assertTrue(ledger.isExcluded(address(diamond)));
        assertTrue(ledger.isExcluded(address(poolManager)));
    }

    function test_DelayedCollectionFallsBackWhenEligibilityDisappears() public {
        _launch(0);
        _mint(alice, 1 ether);
        vm.warp(124 hours);
        _openMarket(false);
        _pricedSwap(true);
        assertGt(_pending(token).basketStaker, 0);
        vm.prank(alice);
        baskets.redeem(basketId, 1 ether, alice, LibPackedAmounts.zeros(2));
        assertEq(ledger.effectiveEligibleShares(), 0);
        _settleDistribution(token, false);
        _mint(bob, 1 ether);
        vm.warp(148 hours);
        assertEq(holderRewards.basketHolderEarned(basketId, bob, token), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, token), 0);
    }

    function test_DelayedCollectionFallsBackWhenCapacityShrinks() public {
        _launch(0);
        _mint(alice, 1);
        _mint(bob, 1);
        vm.warp(124 hours);
        _openMarket(false);
        _pricedSwap(true);

        address currency = address(assetA);
        uint256 pending = _pending(currency).basketStaker;
        assertGt(pending, 4);
        assertEq(ledger.effectiveEligibleShares(), 2);
        // Fund near the index bound while the pending swap allocation still fits.
        uint256 funded = 2 * (type(uint256).max / 1e27) - pending - 1;
        assetA.mint(trader, funded);
        vm.prank(trader);
        assertEq(holderRewards.fundBasketHolderRewards(basketId, currency, funded), funded);
        assertTrue(ledger.canAccrueReserved(currency, pending));

        vm.prank(alice);
        baskets.redeem(basketId, 1, alice, LibPackedAmounts.zeros(2));
        assertEq(ledger.effectiveEligibleShares(), 1);
        assertTrue(ledger.canAccrueReserved(currency, 1));
        assertFalse(ledger.canAccrueReserved(currency, pending));
        uint256 earnedBefore = holderRewards.basketHolderEarned(basketId, bob, currency);
        assertGt(earnedBefore, 0);
        _settleDistribution(currency, false);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, currency), funded);
        assertEq(holderRewards.basketHolderEarned(basketId, bob, currency), earnedBefore);
    }

    function test_RedemptionFeeAboveProceedsCapsAtBacking() public {
        // The configured fee is worth two share units, and Alice redeems one.
        _launch(2);
        _mint(alice, 1);
        vm.warp(124 hours);
        uint256[] memory quote = baskets.quoteRedeem(basketId, 1);
        assertEq(quote, new uint256[](2));
        _assertPrimaryFee(address(assetA), 2, 0);
        _assertPrimaryFee(address(assetB), 5, 0);

        uint256[] memory minimums = new uint256[](2);
        minimums[1] = 1;
        vm.expectRevert(
            abi.encodeWithSelector(BasketRedemptionFacet.MinimumOutputNotMet.selector, address(assetB), 0, 1)
        );
        vm.prank(alice);
        baskets.redeem(basketId, 1, alice, LibPackedAmounts.pack(minimums));
        assertEq(IERC20(token).balanceOf(alice), 1);
        _assertPrimaryFee(address(assetA), 2, 0);
        _assertPrimaryFee(address(assetB), 5, 0);

        vm.prank(alice);
        assertEq(baskets.redeem(basketId, 1, alice, LibPackedAmounts.zeros(2)), quote);
        assertEq(IERC20(token).totalSupply(), 0);
        _assertPrimaryFee(address(assetA), 0, 2);
        _assertPrimaryFee(address(assetB), 0, 5);
    }

    function _launch(uint256 redemptionFee) private {
        IStaticsBasket.PoolLaunchParams[] memory launch = _defaultPoolLaunchParams(2);
        for (uint256 i; i < launch.length; ++i) {
            launch[i].pairedAssetAmount = 0;
            launch[i].activateManagedPol = false;
        }
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, redemptionFee);
        uint256 fee = basketAdmin.creationFee();
        vm.prank(alice);
        (basketId, token) = baskets.createBasket{value: fee}(params, launch, new uint256[](2), type(uint256).max);
        ledger = IStaticsBasketToken(token).rewardLedger();
        poolId = basketLiquidity.canonicalPool(basketId, address(assetA)).poolId;
        key = pools.protocolPool(poolId).key;
    }

    function _mint(address account, uint256 shares) private {
        uint256[] memory quote = baskets.quoteMint(basketId, shares);
        _fundAndApprove(account, quote[0], quote[1]);
        vm.prank(account);
        baskets.mint(basketId, shares, account, LibPackedAmounts.pack(quote));
    }

    function _openMarket(bool pol) private {
        if (pol) {
            pools.setProtocolPolActivationFee(0);
            vm.prank(alice);
            pools.activateProtocolPoolPol(poolId);
            pools.setBasketFeeAllocation(IStaticsProtocolPools.BasketFeeAllocation(6_000, 500, 500, 2_500));
            pools.setProtocolPoolPolShare(poolId, 8_000);
        }
        pools.setBasketFeeAllocation(IStaticsProtocolPools.BasketFeeAllocation(1_701, HOLDER_RATE, STAKER_RATE, 3_179));
        pools.setProtocolPoolFeeRate(poolId, IStaticsProtocolPools.PoolSwapFeeRate(INPUT_RATE, OUTPUT_RATE));
        pools.setProtocolPoolMaintenanceConfig(IStaticsProtocolPools.ProtocolPoolMaintenanceConfig(TIP_RATE));
        _mint(trader, 50 ether);
        assetA.mint(trader, 50 ether);
        vm.startPrank(trader);
        IERC20(token).approve(address(v4Router), type(uint256).max);
        assetA.approve(address(v4Router), type(uint256).max);
        v4Router.modifyLiquidity(
            key,
            ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), int256(10 ether), bytes32(0))
        );
        vm.stopPrank();
    }

    function _pricedSwap(bool exactInput) private returns (uint256 tokenCharge) {
        bool tokenIs0 = Currency.unwrap(key.currency0) == token;
        bool zeroForOne = exactInput == tokenIs0;
        uint256 amount = 0.1 ether + 121;
        uint256 previousToken = _localBasketHook.claimLiability(Currency.wrap(token));
        uint256 previousAsset = _localBasketHook.claimLiability(Currency.wrap(address(assetA)));
        vm.recordLogs();
        vm.prank(trader);
        BalanceDelta userDelta = v4Router.swap(
            key,
            SwapParams(
                zeroForOne,
                exactInput ? -int256(amount) : int256(amount),
                zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
        BalanceDelta raw = _poolSwapDelta(vm.getRecordedLogs());
        tokenCharge = _fee(amount, exactInput ? INPUT_RATE : OUTPUT_RATE, exactInput);
        uint256 otherCharge = _assertSwapDeltas(raw, userDelta, tokenIs0, exactInput, amount, tokenCharge);
        _assertClaimBalance(token, previousToken + tokenCharge);
        _assertClaimBalance(address(assetA), previousAsset + otherCharge);
    }

    function _assertSwapDeltas(
        BalanceDelta raw,
        BalanceDelta userDelta,
        bool tokenIs0,
        bool exactInput,
        uint256 amount,
        uint256 tokenCharge
    ) private pure returns (uint256 otherCharge) {
        int256 rawToken = tokenIs0 ? raw.amount0() : raw.amount1();
        int256 userToken = tokenIs0 ? userDelta.amount0() : userDelta.amount1();
        int256 rawAsset = tokenIs0 ? raw.amount1() : raw.amount0();
        int256 userAsset = tokenIs0 ? userDelta.amount1() : userDelta.amount0();

        otherCharge =
            _fee(uint256(exactInput ? rawAsset : -rawAsset), exactInput ? OUTPUT_RATE : INPUT_RATE, exactInput);
        assertEq(userToken, exactInput ? -int256(amount) : int256(amount));
        assertEq(rawToken - userToken, int256(tokenCharge));
        assertEq(rawAsset - userAsset, int256(otherCharge));
    }

    function _poolSwapDelta(Vm.Log[] memory logs) private view returns (BalanceDelta) {
        for (uint256 i; i < logs.length; ++i) {
            if (
                logs[i].emitter == address(poolManager) && logs[i].topics[0] == IPoolManager.Swap.selector
                    && logs[i].topics[1] == PoolId.unwrap(poolId)
            ) {
                (int128 amount0, int128 amount1,,,,) =
                    abi.decode(logs[i].data, (int128, int128, uint160, uint128, int24, uint24));
                return toBalanceDelta(amount0, amount1);
            }
        }
        revert("missing pool swap");
    }

    function _assertSplit(uint256 first, uint256 second, uint256 holder, uint256 staker) private view {
        IStaticsBasketHook.FeeDistribution memory distribution = _pending(token);
        uint256 pol = _slice(first, EFFECTIVE_POL_RATE) + _slice(second, EFFECTIVE_POL_RATE);
        uint256 creator = _slice(first, 500) + _slice(second, 500);
        assertGt(holder, 0);
        assertGt(staker, 0);
        assertEq(distribution.basketStaker, holder);
        assertEq(distribution.staticsStaker, 0);
        assertEq(distribution.creator, creator);
        assertEq(distribution.treasury, first + second - holder - staker - pol - creator);
        assertEq(distribution.holderTreasuryFallback, 0);
        assertEq(_localBasketHook.pendingProtocolPol(poolId, Currency.wrap(token)), pol);
        assertEq(_localBasketHook.pendingStakerRewards(Currency.wrap(token)), staker);
    }

    function _settleDistribution(address asset, bool keepHolder) private {
        IStaticsBasketHook.FeeDistribution memory p = _pending(asset);
        uint256 gross = p.creator + p.treasury + p.basketStaker;
        uint256 tip = _slice(p.treasury - p.holderTreasuryFallback, TIP_RATE);
        uint256 remaining = _localBasketHook.claimLiability(Currency.wrap(asset)) - gross;
        uint256 beforeManager = IERC20(asset).balanceOf(address(poolManager));
        uint256 beforeKeeper = IERC20(asset).balanceOf(keeper);
        uint256 beforeTreasury = globalRewards.treasuryAccrued(asset);
        assertGt(gross, 0);
        if (!keepHolder) assertGt(tip, 0);
        assertGt(p.basketStaker, 0);
        assertEq(p.staticsStaker, 0);
        vm.prank(keeper);
        (uint256 received, uint256 callerTip) = pools.settleProtocolPoolRevenue(poolId, asset);
        assertEq(received, gross);
        assertEq(callerTip, tip);
        assertEq(beforeManager - IERC20(asset).balanceOf(address(poolManager)), gross);
        assertEq(IERC20(asset).balanceOf(keeper) - beforeKeeper, tip);
        _assertClaimBalance(asset, remaining);
        assertEq(revenue.creatorRevenue(poolId, asset), p.creator);
        assertEq(
            globalRewards.treasuryAccrued(asset) - beforeTreasury, p.treasury - tip + (keepHolder ? 0 : p.basketStaker)
        );
        (received, callerTip) = pools.settleProtocolPoolRevenue(poolId, asset);
        assertEq(received + callerTip, 0);
        assertEq(IERC20(asset).balanceOf(address(diamond)), custody.globalReservedByToken(asset));
    }

    function _payBasketTokenRecipients() private {
        uint256 reserve = holderRewards.basketHolderRewardReserve(basketId, token);
        uint256 earned = holderRewards.basketHolderEarned(basketId, bob, token);
        uint256 beforeHolder = IERC20(token).balanceOf(bob);
        (uint256 mature, uint256 pending,,) = ledger.walletEligibility(bob);
        assertGt(earned, 0);
        vm.prank(keeper);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, bob, token), earned);
        assertEq(IERC20(token).balanceOf(bob) - beforeHolder, earned);
        (uint256 matureAfter, uint256 pendingAfter,,) = ledger.walletEligibility(bob);
        assertEq(matureAfter, mature);
        assertEq(pendingAfter - pending, earned);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, token), reserve - earned);

        uint256 creatorFee = revenue.creatorRevenue(poolId, token);
        uint256 beforeCreator = IERC20(token).balanceOf(alice);
        vm.prank(alice);
        (, uint256 received) = revenue.claimCreatorRevenue(poolId, token, alice, creatorFee);
        assertEq(received, creatorFee);
        assertEq(IERC20(token).balanceOf(alice) - beforeCreator, creatorFee);

        uint256 treasuryFee = globalRewards.treasuryAccrued(token);
        uint256 beforeTreasury = IERC20(token).balanceOf(treasury);
        assertEq(globalRewards.distributeTreasuryFees(token), treasuryFee);
        assertEq(IERC20(token).balanceOf(treasury) - beforeTreasury, treasuryFee);
    }

    function _assertPrimaryFee(address asset, uint256 backing, uint256 fee) private view {
        assertEq(baskets.vaultBalance(basketId, asset), backing);
        assertEq(custody.reservedByAccount(custody.basketCustodyAccount(basketId), asset), backing);
        assertEq(globalRewards.treasuryAccrued(asset), fee);
        assertEq(custody.reservedByAccount(custody.feeCustodyAccount(), asset), fee);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 0);
        assertEq(IERC20(asset).balanceOf(address(diamond)), backing + fee);
        assertEq(IERC20(asset).balanceOf(alice), 0);
    }

    function _assertClaimBalance(address asset, uint256 expected) private view {
        assertEq(_localBasketHook.claimLiability(Currency.wrap(asset)), expected);
        assertEq(poolManager.balanceOf(address(_localBasketHook), uint160(asset)), expected);
    }

    function _pending(address asset) private view returns (IStaticsBasketHook.FeeDistribution memory) {
        return _localBasketHook.pendingFeeDistribution(poolId, Currency.wrap(asset));
    }

    function _fee(uint256 amount, uint256 rate, bool exactInput) private pure returns (uint256) {
        uint256 denominator = exactInput ? 1_000_000 : 1_000_000 - rate;
        return (amount * rate + denominator - 1) / denominator;
    }

    function _slice(uint256 amount, uint256 rate) private pure returns (uint256) {
        return amount * rate / 10_000;
    }
}
