// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {RangeGaugeViewFacet} from "../../src/facets/RangeGaugeViewFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketHook} from "../../src/interfaces/IStaticsBasketHook.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {BasketLiquidityLifecycleFacet} from "../../src/facets/BasketLiquidityLifecycleFacet.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

contract BasketLiquidityDecommissionTest is CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    uint256 private basketId;
    address private basketToken;
    address private constituent;
    PoolKey private canonicalKey;

    function setUp() public override {
        super.setUp();
        RangeGaugeViewFacet rangeView = new RangeGaugeViewFacet();
        bytes4[] memory selectors = new bytes4[](1);
        selectors[0] = RangeGaugeViewFacet.gaugePool.selector;
        IDiamondCut.FacetCut[] memory cut = new IDiamondCut.FacetCut[](1);
        cut[0] = IDiamondCut.FacetCut({
            facetAddress: address(rangeView), action: IDiamondCut.FacetCutAction.Add, functionSelectors: selectors
        });
        IDiamondCut(address(diamond)).diamondCut(cut, address(0), "");
        constituent = address(new MockERC20("Constituent", "C", 18));
        (basketId, basketToken) = _createSingleAssetBasket();
        _mintBasket(100 ether);
        IStaticsBasketLiquidity.CanonicalPoolView memory configured =
            basketLiquidity.canonicalPool(basketId, constituent);
        canonicalKey = PoolKey({
            currency0: Currency.wrap(configured.currency0),
            currency1: Currency.wrap(configured.currency1),
            fee: configured.lpFee,
            tickSpacing: configured.tickSpacing,
            hooks: IHooks(configured.hook)
        });
        vm.warp(block.timestamp + 25 hours);
        _seedAndSwap();
        vm.warp(block.timestamp + 1 hours);
    }

    function testExitOnlyReleasesPolAndRoutesItToGlobalTreasury() public {
        uint256 supplyBefore = IERC20(basketToken).totalSupply();
        uint256 vaultBefore = baskets.vaultBalance(basketId, constituent);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(constituent);
        assertEq(IStaticsProtocolPools(address(diamond)).protocolPool(canonicalKey.toId()).activePolPositions, 1);

        governance.decommissionBasket(basketId);
        _closeProtocolPol();
        vm.prank(bob);
        basketLiquidity.unwindBasketLiquidity(basketId, constituent);

        assertTrue(basketLiquidity.basketLiquidityUnwound(basketId, constituent));
        assertTrue(IStaticsSwapFeeHook(address(canonicalKey.hooks)).poolDecommissioned(canonicalKey.toId()));
        assertTrue(IStaticsRangeGauge(address(diamond)).gaugePool(canonicalKey.toId()).stopped);
        assertEq(IStaticsProtocolPools(address(diamond)).protocolPool(canonicalKey.toId()).activePolPositions, 0);
        _assertHookSettlementCleared(canonicalKey.currency0);
        _assertHookSettlementCleared(canonicalKey.currency1);
        assertLt(IERC20(basketToken).totalSupply(), supplyBefore);
        assertLt(baskets.vaultBalance(basketId, constituent), vaultBefore);
        assertGt(globalRewards.treasuryAccrued(constituent), treasuryBefore);
    }

    function testUnwindAccruesCreatorAndTreasuryWithoutMaintenanceTip() public {
        IStaticsProtocolPools(address(diamond))
            .setProtocolPoolMaintenanceConfig(IStaticsProtocolPools.ProtocolPoolMaintenanceConfig(500));
        PoolId poolId = canonicalKey.toId();
        IStaticsBasketHook.FeeDistribution memory pending =
            IStaticsBasketHook(address(canonicalKey.hooks)).pendingFeeDistribution(poolId, Currency.wrap(constituent));
        assertGt(pending.creator, 0);
        assertGt((pending.treasury - pending.holderTreasuryFallback) * 500 / 10_000, 0);

        governance.decommissionBasket(basketId);
        _closeProtocolPol();
        uint256 callerBefore = IERC20(constituent).balanceOf(bob);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(constituent);
        vm.prank(bob);
        basketLiquidity.unwindBasketLiquidity(basketId, constituent);

        assertEq(IERC20(constituent).balanceOf(bob), callerBefore);
        assertEq(IStaticsProtocolRevenue(address(diamond)).creatorRevenue(poolId, constituent), pending.creator);
        assertGe(globalRewards.treasuryAccrued(constituent) - treasuryBefore, pending.treasury);
        _assertHookSettlementCleared(Currency.wrap(constituent));
    }

    function testUnwindRejectsNonConstituentWithExactError() public {
        governance.decommissionBasket(basketId);

        vm.expectRevert(
            abi.encodeWithSelector(IStaticsBasketImpairment.AssetNotInBasket.selector, basketId, address(0))
        );
        basketLiquidity.unwindBasketLiquidity(basketId, address(0));
        assertFalse(basketLiquidity.basketLiquidityUnwound(basketId, constituent));
    }

    function testPoolCannotUnwindEarlyOrSwapAfterDecommission() public {
        vm.expectPartialRevert(BasketLiquidityLifecycleFacet.BasketNotExitOnly.selector);
        basketLiquidity.unwindBasketLiquidity(basketId, constituent);

        governance.decommissionBasket(basketId);
        _closeProtocolPol();
        basketLiquidity.unwindBasketLiquidity(basketId, constituent);
        vm.expectRevert();
        v4Router.swap(
            canonicalKey,
            SwapParams({
                zeroForOne: canonicalKey.currency0 == Currency.wrap(basketToken),
                amountSpecified: -int256(0.0001 ether),
                sqrtPriceLimitX96: canonicalKey.currency0 == Currency.wrap(basketToken)
                    ? TickMath.MIN_SQRT_PRICE + 1
                    : TickMath.MAX_SQRT_PRICE - 1
            })
        );
    }

    function _closeProtocolPol() private {
        IStaticsProtocolPools pools = IStaticsProtocolPools(address(diamond));
        uint256[] memory positionIds = pools.protocolPolPositionIds(canonicalKey.toId());
        assertEq(positionIds.length, 1);
        pools.closeProtocolPolPosition(positionIds[0], 0, 0, block.timestamp + 1 days);
    }

    function _assertHookSettlementCleared(Currency currency) private view {
        PoolId poolId = canonicalKey.toId();
        IStaticsSwapFeeHook hook = IStaticsSwapFeeHook(address(canonicalKey.hooks));
        assertEq(hook.pendingProtocolPol(poolId, currency), 0);
        IStaticsSwapFeeHook.FeeDistribution memory pending = hook.pendingFeeDistribution(poolId, currency);
        assertEq(pending.basketStaker, 0);
        assertEq(pending.staticsStaker, 0);
        assertEq(pending.creator, 0);
        assertEq(pending.treasury, 0);
    }

    function testGovernanceCanUpdateCappedFeeConfiguration() public {
        IStaticsProtocolPools protocolPools = IStaticsProtocolPools(address(diamond));
        bytes32 generalAllocationBefore = keccak256(abi.encode(swapFeeHook.basketFeeAllocation()));
        protocolPools.setDefaultProtocolPoolFeeRate(
            IStaticsProtocolPools.PoolSwapFeeRate({inputFeePips: 40, outputFeePips: 60})
        );
        protocolPools.setBasketFeeAllocation(
            IStaticsProtocolPools.BasketFeeAllocation({
                polShareBps: 6_000, basketStakerShareBps: 0, staticsStakerShareBps: 3_000, treasuryShareBps: 500
            })
        );
        IStaticsProtocolPools.PoolSwapFeeRate memory rate = protocolPools.defaultProtocolPoolFeeRate();
        IStaticsProtocolPools.BasketFeeAllocation memory stored = protocolPools.basketFeeAllocation();
        assertEq(rate.inputFeePips, 40);
        assertEq(rate.outputFeePips, 60);
        assertEq(stored.polShareBps, 6_000);
        assertEq(stored.staticsStakerShareBps, 3_000);
        IStaticsSwapFeeHook hook = IStaticsSwapFeeHook(address(canonicalKey.hooks));
        assertEq(hook.basketFeeAllocation().polShareBps, 6_000);
        assertEq(hook.basketFeeAllocation().staticsStakerShareBps, 3_000);
        assertEq(keccak256(abi.encode(swapFeeHook.basketFeeAllocation())), generalAllocationBefore);

        Currency currency = Currency.wrap(basketToken);
        PoolId poolId = canonicalKey.toId();
        uint256 liabilityBefore = hook.claimLiability(currency);
        uint256 polBefore = hook.pendingProtocolPol(poolId, currency);
        IStaticsSwapFeeHook.FeeDistribution memory distributionBefore = hook.pendingFeeDistribution(poolId, currency);
        _seedAndSwap();
        uint256 charged = hook.claimLiability(currency) - liabilityBefore;
        assertGt(charged, 0);
        uint256 pol = charged * 6_000 / 10_000;
        uint256 creator = charged * 500 / 10_000;
        IStaticsSwapFeeHook.FeeDistribution memory distributionAfter = hook.pendingFeeDistribution(poolId, currency);
        assertEq(hook.pendingProtocolPol(poolId, currency) - polBefore, pol);
        assertEq(distributionAfter.creator - distributionBefore.creator, creator);
        // With no eligible stake, the Statics share also routes to Treasury.
        assertEq(distributionAfter.treasury - distributionBefore.treasury, charged - pol - creator);
        assertEq(distributionAfter.basketStaker - distributionBefore.basketStaker, 0);
        assertEq(distributionAfter.staticsStaker - distributionBefore.staticsStaker, 0);
    }

    function _seedAndSwap() private {
        _approveV4Router(alice, basketToken);
        _approveV4Router(alice, constituent);
        vm.startPrank(alice);
        v4Router.modifyLiquidity(
            canonicalKey,
            ModifyLiquidityParams({tickLower: -120, tickUpper: 120, liquidityDelta: int256(10 ether), salt: bytes32(0)})
        );
        bool basketIsCurrency0 = canonicalKey.currency0 == Currency.wrap(basketToken);
        v4Router.swap(
            canonicalKey,
            SwapParams({
                zeroForOne: basketIsCurrency0,
                amountSpecified: -int256(0.001 ether),
                sqrtPriceLimitX96: basketIsCurrency0 ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            })
        );
        vm.stopPrank();
    }

    function _createSingleAssetBasket() private returns (uint256 createdBasketId, address createdToken) {
        address[] memory assets = new address[](1);
        assets[0] = constituent;
        uint256[] memory bundleAmounts = new uint256[](1);
        bundleAmounts[0] = 1 ether;
        IStaticsBasket.CreateBasketParams memory params = IStaticsBasket.CreateBasketParams({
            name: "Exit Basket",
            symbol: "sEXIT",
            assets: assets,
            bundleAmounts: bundleAmounts,
            mintFeeTiers: new IStaticsBasket.FeeTier[](0),
            redemptionFeeTiers: new IStaticsBasket.FeeTier[](0),
            flashFeeBps: 0,
            originationFeeBps: 0,
            extensionFeeBps: 0,
            ltvBps: 9_500,
            recoveryPenaltyBps: 500,
            loanDuration: 30 days
        });
        (IStaticsBasket.PoolLaunchParams[] memory pools, uint256[] memory maximums) = _fundDefaultLaunch(assets, alice);
        uint256 creationFeeAmount = basketAdmin.creationFee();
        vm.prank(alice);
        return baskets.createBasket{value: creationFeeAmount}(params, pools, maximums, type(uint256).max);
    }

    function _mintBasket(uint256 shares) private {
        uint256[] memory quote = baskets.quoteMint(basketId, shares);
        MockERC20(constituent).mint(alice, quote[0] + 1 ether);
        vm.startPrank(alice);
        IERC20(constituent).approve(address(diamond), quote[0]);
        baskets.mint(basketId, shares, alice, LibPackedAmounts.pack(quote));
        vm.stopPrank();
    }
}
