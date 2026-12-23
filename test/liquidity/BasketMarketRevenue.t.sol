// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Vm} from "forge-std/Vm.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {BalanceDelta, toBalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketHook} from "../../src/interfaces/IStaticsBasketHook.sol";
import {IStaticsBasketMarkets} from "../../src/interfaces/IStaticsBasketMarkets.sol";
import {IStaticsBasketPreparation} from "../../src/interfaces/IStaticsBasketPreparation.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {ProtocolRevenueFacet} from "../../src/facets/ProtocolRevenueFacet.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";
import {ProtocolPolFacet} from "../../src/facets/ProtocolPolFacet.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

/// @dev Full Diamond launches, real V4 swaps and funded claims; no synthetic reward balances.
contract BasketMarketRevenueTest is CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    address private creator = makeAddr("market creator");
    uint256 private constant ACTIVATION_FEE = 0.025 ether;
    IStaticsProtocolPools private pools;
    IStaticsProtocolRevenue private revenue;
    StaticsBasketHook private hook;
    address[2] private tokens;
    PoolKey private key;
    PoolId private poolId;
    uint256 private globalPosition;

    function setUp() public override {
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
        revenue = IStaticsProtocolRevenue(address(diamond));
        hook = _localBasketHook;
        vm.deal(bob, 100 ether);
        vm.deal(creator, 100 ether);
        pools.setPoolCreationFee(1 ether);
        pools.setProtocolPolActivationFee(ACTIVATION_FEE);
    }

    function testBilateralRewardsWithBasketZeroAsCurrencyZero() public {
        _market(true, 3);
        pools.setProtocolPoolFeeRate(poolId, IStaticsProtocolPools.PoolSwapFeeRate(251, 713));
        _globalStake();
        _exerciseAndClaim();
    }

    function testBilateralRewardsWithBasketZeroAsCurrencyOne() public {
        _market(false, 3);
        _globalStake();
        _exerciseAndClaim();
    }

    function testNestedCanonicalPoolRewardsEachTokenInsteadOfTheParentConstituentBook() public {
        _market(true, 3);
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets[0] = tokens[0];
        IStaticsBasket.PoolLaunchParams[] memory launch = _defaultPoolLaunchParams(2);
        for (uint256 i; i < 2; ++i) {
            launch[i].pairedAssetAmount = 0;
            launch[i].activateManagedPol = false;
        }
        uint256 fee = basketAdmin.creationFee();
        vm.prank(creator);
        (uint256 parent, address parentToken) =
            baskets.createBasket{value: fee}(params, launch, new uint256[](2), type(uint256).max);
        _fundAndApprove(alice, 20 ether, 20 ether);
        uint256[] memory quote = baskets.quoteMint(parent, 4 ether);
        vm.startPrank(alice);
        IERC20(tokens[0]).approve(address(diamond), type(uint256).max);
        baskets.mint(parent, 4 ether, alice, LibPackedAmounts.pack(quote));
        IERC20(parentToken).approve(address(v4Router), type(uint256).max);
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);
        poolId = basketLiquidity.canonicalPool(parent, tokens[0]).poolId;
        key = pools.protocolPool(poolId).key;
        vm.prank(alice);
        v4Router.modifyLiquidity(
            key,
            ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), int256(0.1 ether), bytes32(0))
        );
        _fourSwaps();
        uint256 childFee = hook.pendingFeeDistribution(poolId, Currency.wrap(tokens[0])).basketStaker;
        uint256 parentFee = hook.pendingFeeDistribution(poolId, Currency.wrap(parentToken)).basketStaker;
        assertGt(childFee, 0);
        assertGt(parentFee, 0);
        pools.settleProtocolPoolRevenue(poolId, tokens[0]);
        pools.settleProtocolPoolRevenue(poolId, parentToken);
        assertEq(holderRewards.basketHolderRewardReserve(0, tokens[0]), childFee);
        // The parent can earn its constituent in other flows, but this pool's child-token fee belongs to the child.
        assertEq(holderRewards.basketHolderRewardReserve(parent, tokens[0]), 0);
        assertEq(holderRewards.basketHolderRewardReserve(parent, parentToken), parentFee);
        uint256 beforeChild = IERC20(tokens[0]).balanceOf(alice);
        uint256 beforeParent = IERC20(parentToken).balanceOf(alice);
        vm.startPrank(alice);
        uint256 childPaid = holderRewards.claimBasketHolderReward(0, tokens[0]);
        uint256 parentPaid = holderRewards.claimBasketHolderReward(parent, parentToken);
        vm.stopPrank();
        assertApproxEqAbs(childPaid, childFee, 1);
        assertApproxEqAbs(parentPaid, parentFee, 1);
        assertEq(IERC20(tokens[0]).balanceOf(alice) - beforeChild, childPaid);
        assertEq(IERC20(parentToken).balanceOf(alice) - beforeParent, parentPaid);
        assertGe(IERC20(tokens[0]).balanceOf(address(diamond)), custody.globalReservedByToken(tokens[0]));
    }

    function testEachBasketEligibilityFallsBackIndependentlyWithAndWithoutPol() public {
        pools.setProtocolPoolMaintenanceConfig(IStaticsProtocolPools.ProtocolPoolMaintenanceConfig(500));
        for (uint256 flags; flags < 8; ++flags) {
            uint256 snapshot = vm.snapshotState();
            _market(true, flags);
            _fourSwaps();
            for (uint256 i; i < 2; ++i) {
                Currency currency = Currency.wrap(tokens[i]);
                IStaticsBasketHook.FeeDistribution memory pending = hook.pendingFeeDistribution(poolId, currency);
                bool eligible = flags & (1 << i) != 0;
                bool pol = flags & 4 != 0;
                assertEq(pending.basketStaker > 0, eligible);
                assertEq(hook.pendingProtocolPol(poolId, currency) > 0, pol);
                uint256 charged = hook.claimLiability(currency);
                assertEq(
                    charged,
                    pending.basketStaker + pending.creator + pending.treasury
                        + hook.pendingProtocolPol(poolId, currency)
                );
                // Each leg rounds separately; rounding tolerance is bounded by the four swaps.
                assertApproxEqAbs(pending.creator, charged * 500 / 10_000, 4);
                assertApproxEqAbs(pending.basketStaker, eligible ? charged * 3000 / 10_000 : 0, 4);
                assertApproxEqAbs(hook.pendingProtocolPol(poolId, currency), pol ? charged * 1500 / 10_000 : 0, 8);
                if (flags == 0 && i == 0) _assertBasketHookSettlementAbi(currency, pending);
                uint256 otherReserve = holderRewards.basketHolderRewardReserve(1 - i, tokens[1 - i]);
                _settleAndCheckTip(currency, pending);
                assertEq(holderRewards.basketHolderRewardReserve(i, tokens[i]), pending.basketStaker);
                assertEq(holderRewards.basketHolderRewardReserve(1 - i, tokens[1 - i]), otherReserve);
            }
            assertTrue(vm.revertToStateAndDelete(snapshot));
        }
    }

    function _assertBasketHookSettlementAbi(Currency currency, IStaticsBasketHook.FeeDistribution memory pending)
        private
    {
        assertGt(pending.holderTreasuryFallback, 0);
        assertGt(pending.treasury, pending.holderTreasuryFallback);
        IStaticsBasketHook basketHook = IStaticsBasketHook(address(hook));
        assertEq(abi.encode(basketHook.pendingFeeDistribution(poolId, currency)), abi.encode(pending));

        uint256 snapshot = vm.snapshotState();
        // Check the hook return values before Diamond accounting, then restore the pending claims.
        vm.prank(address(diamond));
        (IStaticsSwapFeeHook.FeeDistribution memory settled, uint256 fallbackAmount) =
            basketHook.settleFeeDistribution(key, currency, address(diamond));
        assertEq(abi.encode(settled, fallbackAmount), abi.encode(pending));
        assertTrue(vm.revertToStateAndDelete(snapshot));
    }

    function _settleAndCheckTip(Currency currency, IStaticsBasketHook.FeeDistribution memory pending) private {
        (, uint256 tip) = pools.settleProtocolPoolRevenue(poolId, Currency.unwrap(currency));
        assertEq(tip, (pending.treasury - pending.holderTreasuryFallback) * 500 / 10_000);
    }

    function testPoolCreatorControlsPaidActivationInsteadOfEitherBasketCreator() public {
        _market(true, 0);
        for (uint256 i; i < 2; ++i) {
            address caller = i == 0 ? alice : bob;
            vm.prank(caller);
            vm.expectRevert(abi.encodeWithSelector(ProtocolPolFacet.OnlyPoolCreator.selector, caller, creator));
            pools.activateProtocolPoolPol{value: ACTIVATION_FEE}(poolId);
        }
        uint256 beforeBalance = treasury.balance;
        vm.prank(creator);
        pools.activateProtocolPoolPol{value: ACTIVATION_FEE}(poolId);
        assertEq(treasury.balance - beforeBalance, ACTIVATION_FEE);
        assertTrue(pools.protocolPool(poolId).polActivated);
        assertEq(pools.protocolPoolCreator(basketLiquidity.canonicalPool(0, address(assetA)).poolId), alice);
        assertEq(pools.protocolPoolCreator(basketLiquidity.canonicalPool(1, address(assetA)).poolId), bob);
    }

    function _market(bool basketZeroLow, uint256 flags) private {
        _launch(alice, true, true);
        _launch(bob, false, basketZeroLow);
        assertEq(tokens[0] < tokens[1], basketZeroLow);
        _fundAndApprove(alice, 1000 ether, 1000 ether);
        for (uint256 i; i < 2; ++i) {
            if (flags & (1 << i) != 0) _mintTradeShares(i);
        }
        vm.warp(block.timestamp + 25 hours);
        for (uint256 i; i < 2; ++i) {
            if (flags & (1 << i) == 0) _mintTradeShares(i);
        }
        key = PoolKey(
            Currency.wrap(basketZeroLow ? tokens[0] : tokens[1]),
            Currency.wrap(basketZeroLow ? tokens[1] : tokens[0]),
            3000,
            10,
            _localBasketHook
        );
        poolId = key.toId();
        IStaticsBasketMarkets.MarketParams memory params = IStaticsBasketMarkets.MarketParams(
            tokens[0], tokens[1], 3000, 10, 1 << 96, 1 ether, type(uint256).max, flags & 4 != 0
        );
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsBasketMarkets.BasketMarketCreated(poolId, creator, address(hook), basketZeroLow ? 0 : 1);
        vm.prank(creator);
        PoolId created = IStaticsBasketMarkets(address(diamond))
        .createBasketMarket{value: 1 ether + (flags & 4 != 0 ? ACTIVATION_FEE : 0)}(
            params
        );
        assertEq(PoolId.unwrap(created), PoolId.unwrap(poolId));
        assertEq(pools.protocolPoolCreator(poolId), creator);
        assertEq(_localBasketHook.poolRegistration(poolId).creator, creator);
        vm.prank(alice);
        v4Router.modifyLiquidity(
            key,
            ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), int256(10 ether), bytes32(0))
        );
        IStaticsBasketSettlement settlement = IStaticsBasketSettlement(address(diamond));
        for (uint256 i; i < 2; ++i) {
            assertEq(settlement.canAccrueBasketCurrencyRewards(poolId, tokens[i], 1), flags & (1 << i) != 0);
        }
        assertFalse(settlement.canAccrueBasketCurrencyRewards(poolId, address(assetA), 1));
        assertFalse(settlement.canAccrueBasketCurrencyRewards(PoolId.wrap(bytes32(uint256(123))), tokens[0], 1));
    }

    function _mintTradeShares(uint256 basketId) private {
        uint256[] memory quote = baskets.quoteMint(basketId, 100 ether);
        vm.startPrank(alice);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(quote));
        IERC20(tokens[basketId]).approve(address(v4Router), type(uint256).max);
        vm.stopPrank();
    }

    function _launch(address owner, bool first, bool basketZeroLow) private {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        IStaticsBasket.PoolLaunchParams[] memory launch = _defaultPoolLaunchParams(2);
        for (uint256 i; i < 2; ++i) {
            launch[i].pairedAssetAmount = 0;
            launch[i].activateManagedPol = false;
        }
        uint256[] memory maximums = new uint256[](2);
        uint256 fee = basketAdmin.creationFee();
        if (first) {
            vm.prank(owner);
            (uint256 id, address token) = baskets.createBasket{value: fee}(params, launch, maximums, type(uint256).max);
            assertEq(id, 0);
            tokens[0] = token;
        } else {
            IStaticsBasketPreparation prep = IStaticsBasketPreparation(address(diamond));
            bytes32 hash = prep.basketCreationConfigurationHash(params, launch, maximums, type(uint256).max);
            uint256 nonce;
            for (; nonce < 256; ++nonce) {
                (address predicted,) =
                    _localBasketFactory.predict(_localBasketFactory.preparedSaltFor(owner, hash, nonce));
                if ((tokens[0] < predicted) == basketZeroLow) break;
            }
            assertLt(nonce, 256);
            vm.startPrank(owner);
            (bytes32 preparation, uint256 id, address token) =
                prep.prepareBasketToken(params, launch, maximums, type(uint256).max, nonce);
            baskets.createBasketPrepared{value: fee}(params, launch, maximums, type(uint256).max, preparation);
            vm.stopPrank();
            assertEq(id, 1);
            tokens[1] = token;
        }
    }

    function _globalStake() private {
        stakingAsset.mint(bob, 10 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 10 ether);
        globalPosition = globalRewards.createAndStake(10 ether, bob, _rewardAssets());
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);
    }

    function _fourSwaps() private {
        StaticsBasketHook.PoolFeeRate memory rate = hook.poolFeeRate(poolId);
        for (uint256 i; i < 4; ++i) {
            _assertBilateralFees(i % 2 == 0, i < 2 ? -int256(0.1 ether) : int256(0.05 ether), rate);
        }
    }

    function _assertBilateralFees(bool zeroForOne, int256 amount, StaticsBasketHook.PoolFeeRate memory rate) private {
        bool exactInput = amount < 0;
        bool specifiedCurrencyIs0 = zeroForOne == exactInput;
        Currency specified = specifiedCurrencyIs0 ? key.currency0 : key.currency1;
        Currency unspecified = specifiedCurrencyIs0 ? key.currency1 : key.currency0;
        uint256 beforeSpecified = hook.claimLiability(specified);
        uint256 beforeUnspecified = hook.claimLiability(unspecified);

        vm.recordLogs();
        vm.prank(alice);
        v4Router.swap(
            key, SwapParams(zeroForOne, amount, zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1)
        );
        // The PoolManager logs the swap delta before applying the afterSwap fee.
        BalanceDelta delta = _poolSwapDelta(vm.getRecordedLogs());

        uint256 expectedSpecified = exactInput
            ? _fee(uint256(-amount), rate.inputFeePips, true)
            : _fee(uint256(amount), rate.outputFeePips, false);
        int256 rawOtherLeg = specifiedCurrencyIs0 ? delta.amount1() : delta.amount0();
        uint256 expectedUnspecified = exactInput
            ? _fee(uint256(rawOtherLeg), rate.outputFeePips, true)
            : _fee(uint256(-rawOtherLeg), rate.inputFeePips, false);
        assertGt(expectedSpecified, 0);
        assertGt(expectedUnspecified, 0);
        assertEq(hook.claimLiability(specified) - beforeSpecified, expectedSpecified);
        assertEq(hook.claimLiability(unspecified) - beforeUnspecified, expectedUnspecified);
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
        revert("missing pool swap event");
    }

    function _fee(uint256 amount, uint256 feePips, bool exactInput) private pure returns (uint256) {
        uint256 denominator = exactInput ? 1_000_000 : 1_000_000 - feePips;
        return (amount * feePips + denominator - 1) / denominator;
    }

    function _exerciseAndClaim() private {
        _fourSwaps();
        uint256[] memory earnedGlobal = globalRewards.pendingRewards(globalPosition, _rewardAssets());
        for (uint256 i; i < 2; ++i) {
            Currency currency = Currency.wrap(tokens[i]);
            IStaticsBasketHook.FeeDistribution memory pending = hook.pendingFeeDistribution(poolId, currency);
            uint256 global = hook.pendingStakerRewards(currency);
            assertGt(pending.basketStaker, 0);
            assertGt(global, 0);
            assertEq(hook.claimLiability(currency), pending.basketStaker + pending.creator + pending.treasury + global);
            uint256 otherReserve = holderRewards.basketHolderRewardReserve(1 - i, tokens[1 - i]);
            pools.settleProtocolPoolRevenue(poolId, tokens[i]);
            assertEq(holderRewards.basketHolderRewardReserve(i, tokens[i]), pending.basketStaker);
            assertEq(holderRewards.basketHolderRewardReserve(1 - i, tokens[1 - i]), otherReserve);
            // A repeated settlement must not credit either index again.
            pools.settleProtocolPoolRevenue(poolId, tokens[i]);
            assertEq(holderRewards.basketHolderRewardReserve(i, tokens[i]), pending.basketStaker);
            assertEq(globalRewards.settlePublicSwapRewards(tokens[i], type(uint256).max), global);
            assertEq(hook.claimLiability(currency), 0);
            assertEq(globalRewards.unfundedSwapRewards(tokens[i]), 0);
            for (uint256 j; j < 2; ++j) {
                address caller = j == 0 ? alice : bob;
                vm.prank(caller);
                vm.expectRevert(abi.encodeWithSelector(ProtocolRevenueFacet.OnlyPoolCreator.selector, caller, creator));
                revenue.claimCreatorRevenue(poolId, tokens[i], caller, 0);
            }
            uint256 beforeBalance = IERC20(tokens[i]).balanceOf(creator);
            vm.prank(creator);
            revenue.claimCreatorRevenue(poolId, tokens[i], creator, pending.creator);
            assertEq(IERC20(tokens[i]).balanceOf(creator) - beforeBalance, pending.creator);
            beforeBalance = IERC20(tokens[i]).balanceOf(alice);
            vm.prank(alice);
            uint256 paid = holderRewards.claimBasketHolderReward(i, tokens[i]);
            assertApproxEqAbs(paid, pending.basketStaker, 1);
            assertEq(IERC20(tokens[i]).balanceOf(alice) - beforeBalance, paid);
            assertGe(IERC20(tokens[i]).balanceOf(address(diamond)), custody.globalReservedByToken(tokens[i]));
        }
        assertEq(globalRewards.pendingRewards(globalPosition, _rewardAssets()), earnedGlobal);
        uint256 before0 = IERC20(tokens[0]).balanceOf(bob);
        uint256 before1 = IERC20(tokens[1]).balanceOf(bob);
        vm.prank(bob);
        uint256[] memory paidGlobal = globalRewards.claimRewards(globalPosition, _rewardAssets(), bob, new uint256[](2));
        assertEq(paidGlobal, earnedGlobal);
        assertEq(IERC20(tokens[0]).balanceOf(bob) - before0, paidGlobal[0]);
        assertEq(IERC20(tokens[1]).balanceOf(bob) - before1, paidGlobal[1]);
    }

    function _rewardAssets() private view returns (address[] memory assets) {
        assets = new address[](2);
        assets[0] = tokens[0];
        assets[1] = tokens[1];
    }
}
