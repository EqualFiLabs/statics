// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IWETH9} from "@uniswap/v4-periphery/src/interfaces/external/IWETH9.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {IDiamondLoupe} from "../../src/interfaces/IDiamondLoupe.sol";
import {IStaticsMarketTape} from "../../src/interfaces/IStaticsMarketTape.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {PublicHookUpgradeForkBase} from "../helpers/PublicHookUpgradeForkBase.sol";

contract ImmutablePublicHookUpgradeForkTest is PublicHookUpgradeForkBase {
    function testPinnedCutPreservesAllSixPoolsAndCreatesConnectedRestrictedBasket() public {
        _startEvidence();
        bytes32[6] memory oldViews;
        for (uint256 i; i < 6; ++i) {
            PoolId id = _oldId(i);
            PoolKey memory key = pools.protocolPool(id).key;
            assertEq(address(key.hooks), address(swapFeeHook));
            oldViews[i] = _legacyPoolState(id, key);
        }
        IStaticsProtocolPools.CreatePoolParams memory params = _matchingLegacyPoolParams();
        IStaticsProtocolPools.GeneralPoolQuote memory legacyQuote = pools.quotePool(params);
        assertEq(PoolId.unwrap(legacyQuote.poolId), PoolId.unwrap(_oldId(0)));
        address weth = swapFeeHook.weth();
        uint256 unfunded = globalRewards.unfundedSwapRewards(weth);
        uint256 reserved = custody.globalReservedByToken(weth);
        _upgrade();
        assertEq(globalRewards.unfundedSwapRewards(weth), unfunded);
        assertEq(custody.globalReservedByToken(weth), reserved);
        for (uint256 i; i < 6; ++i) {
            PoolId id = _oldId(i);
            assertEq(_legacyPoolState(id, pools.protocolPool(id).key), oldViews[i]);
            assertFalse(generalHookV2.poolRegistration(id).registered);
        }
        IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
        assertNotEq(PoolId.unwrap(quote.poolId), PoolId.unwrap(legacyQuote.poolId));
        assertNotEq(quote.authorizationDigest, legacyQuote.authorizationDigest);
        assertEq(address(quote.key.hooks), address(generalHookV2));
        _settleHistoricalWeth(unfunded);
        _newGeneralFlow();
        _newBasketFlow();
        _assertIndependentFeeSettings();
        if (bytes(evidenceOutput).length != 0) {
            vm.writeJson(vm.toString(unfunded), evidenceOutput, ".legacyUnfundedWethAtPin");
            vm.writeJson("true", evidenceOutput, ".completed");
        }
    }

    function _settleHistoricalWeth(uint256 unfunded) private {
        address weth = swapFeeHook.weth();
        Currency native = Currency.wrap(address(0));
        Currency wrapped = Currency.wrap(weth);
        IStaticsSwapFeeHook legacy = IStaticsSwapFeeHook(address(swapFeeHook));
        uint256 nativeClaim = legacy.pendingStakerRewards(native);
        uint256 wethClaim = legacy.pendingStakerRewards(wrapped);
        assertGt(unfunded, 0);
        assertEq(nativeClaim + wethClaim, unfunded);

        uint256 reservedBefore = custody.globalReservedByToken(weth);
        uint256 balanceBefore = wrapped.balanceOf(DIAMOND);
        assertEq(globalRewards.settlePublicSwapRewards(weth, type(uint256).max), unfunded);
        assertEq(wrapped.balanceOf(DIAMOND) - balanceBefore, unfunded);
        assertEq(custody.globalReservedByToken(weth) - reservedBefore, unfunded);
        assertEq(globalRewards.unfundedSwapRewards(weth), 0);
        assertEq(legacy.pendingStakerRewards(native), 0);
        assertEq(legacy.pendingStakerRewards(wrapped), 0);
        _assertHookClaim(legacy, native);
        _assertHookClaim(legacy, wrapped);
    }

    function _legacyPoolState(PoolId id, PoolKey memory key) private view returns (bytes32) {
        return keccak256(
            abi.encode(
                pools.protocolPool(id),
                IStaticsMarketTape(DIAMOND).canonicalMarketState(id),
                swapFeeHook.poolRegistration(id),
                swapFeeHook.poolFeeRate(id),
                swapFeeHook.pendingFeeDistribution(id, key.currency0),
                swapFeeHook.pendingFeeDistribution(id, key.currency1),
                swapFeeHook.pendingProtocolPol(id, key.currency0),
                swapFeeHook.pendingProtocolPol(id, key.currency1),
                _claims(key)
            )
        );
    }

    function _matchingLegacyPoolParams() private view returns (IStaticsProtocolPools.CreatePoolParams memory) {
        IStaticsProtocolPools.ProtocolPoolView memory legacy = pools.protocolPool(_oldId(0));
        (uint16 inputFee, uint16 outputFee) = swapFeeHook.defaultFeeRate();
        return IStaticsProtocolPools.CreatePoolParams({
            tokenA: Currency.unwrap(legacy.key.currency0),
            tokenB: Currency.unwrap(legacy.key.currency1),
            lpFee: legacy.key.fee,
            tickSpacing: legacy.key.tickSpacing,
            sqrtPriceBPerAX96: SQRT_PRICE_1_1,
            initialFeeRate: IStaticsProtocolPools.PoolSwapFeeRate(inputFee, outputFee),
            creator: legacy.creator,
            activateManagedPol: false,
            nonce: 0,
            deadline: block.timestamp
        });
    }

    function _assertIndependentFeeSettings() private {
        PoolId legacy = _oldId(0);
        IStaticsProtocolPools.PoolFeeRateView memory before = pools.protocolPoolFeeRate(legacy);
        (uint16 input, uint16 output) = swapFeeHook.defaultFeeRate();
        vm.prank(owner);
        pools.setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(1_750, 1_250));
        IStaticsProtocolPools.PoolSwapFeeRate memory current = pools.defaultProtocolPoolFeeRate();
        assertEq(current.inputFeePips, 1_750);
        assertEq(current.outputFeePips, 1_250);
        (uint16 legacyInput, uint16 legacyOutput) = swapFeeHook.defaultFeeRate();
        assertEq(legacyInput, input);
        assertEq(legacyOutput, output);
        assertEq(keccak256(abi.encode(pools.protocolPoolFeeRate(legacy))), keccak256(abi.encode(before)));

        bytes32 legacyAllocation = keccak256(abi.encode(swapFeeHook.generalFeeAllocation()));
        IStaticsProtocolPools.GeneralFeeAllocation memory next =
            IStaticsProtocolPools.GeneralFeeAllocation(3_000, 3_500, 3_000);
        vm.prank(owner);
        pools.setGeneralFeeAllocation(next);
        assertEq(keccak256(abi.encode(pools.generalFeeAllocation())), keccak256(abi.encode(next)));
        assertEq(keccak256(abi.encode(swapFeeHook.generalFeeAllocation())), legacyAllocation);
    }

    function testApprovedDistributorTransfersPreserveSettlementAfterUpgrade() public {
        _upgrade();
        IERC20 token = IERC20(_newBasketFlow());
        uint256 id = StaticsBasketToken(address(token)).basketId();
        assertFalse(basketAdmin.isBasketDistributor(id, owner));
        assertFalse(basketAdmin.isBasketDistributor(id, DIAMOND));
        assertFalse(basketAdmin.isBasketDistributor(id, bob));
        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(StaticsBasketToken.TransferNotAuthorized.selector, alice, bob, 0.2 ether)
        );
        token.transfer(bob, 0.2 ether);
        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(StaticsBasketToken.TransferNotAuthorized.selector, alice, owner, 0.2 ether)
        );
        token.transfer(owner, 0.2 ether);

        vm.prank(owner);
        basketAdmin.setBasketDistributor(id, bob, true);
        vm.prank(alice);
        assertTrue(token.transfer(bob, 0.2 ether));
        vm.prank(bob);
        assertTrue(token.transfer(alice, 0.1 ether));
        assertEq(token.balanceOf(bob), 0.1 ether);
        vm.prank(owner);
        basketAdmin.setBasketDistributor(id, address(poolManager), true);
        vm.prank(bob);
        vm.expectRevert(StaticsBasketToken.PoolManagerLocked.selector);
        token.transfer(address(poolManager), 1);

        vm.prank(owner);
        basketAdmin.setBasketDistributor(id, bob, false);
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(StaticsBasketToken.TransferNotAuthorized.selector, bob, alice, 0.1 ether)
        );
        token.transfer(alice, 0.1 ether);
        assertEq(IDiamondLoupe(DIAMOND).facetAddress(bytes4(keccak256("morpho()"))), address(0));
    }

    function testPreUpgradeStakeAndBothManagedPositionsRemainLiveAcrossTheCut() public {
        LegacyPosition memory old = _openLegacyStakeAndPosition();
        _upgrade();
        IStaticsRangeGauge gauges = IStaticsRangeGauge(DIAMOND);
        assertEq(globalRewards.stakePosition(old.position).stakedBalance, 10 ether);
        assertEq(globalRewards.unfundedSwapRewards(swapFeeHook.weth()), old.pending);
        assertEq(gauges.lpLeg(old.position, old.poolId).manager, old.manager);
        assertEq(gauges.lpLeg(old.position, old.poolId).posmTokenId, old.posmTokenId);
        assertEq(IStaticsMarketTape(DIAMOND).canonicalMarketState(old.poolId).sequence, old.sequence + 1);

        PoolId next = _provideV2WethLiquidity(old.position);
        (address manager,) = basketLiquidity.liquidityManager();
        assertNotEq(manager, old.manager);
        assertEq(gauges.lpLeg(old.position, next).manager, manager);
        assertGt(gauges.gaugePool(next).activeGaugeLiquidity, 0);
        _tradeAndSettleBothGenerations(old, next);

        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory exited =
            gauges.exitLiquidity(old.position, old.poolId, 0, 0, block.timestamp);
        assertGt(exited.received0, 0);
        assertEq(gauges.lpLeg(old.position, old.poolId).liquidity, 0);
        vm.prank(alice);
        exited = gauges.exitLiquidity(old.position, next, 0, 0, block.timestamp);
        assertGt(exited.received0, 0);
        assertGt(exited.received1, 0);
        assertEq(gauges.lpLeg(old.position, next).liquidity, 0);
        assertEq(gauges.gaugePool(next).activeGaugeLiquidity, 0);
    }

    function _provideV2WethLiquidity(uint256 position) private returns (PoolId id) {
        address weth = swapFeeHook.weth();
        id = _createGeneralMarket(weth, address(assetB), true);
        PoolKey memory key = pools.protocolPool(id).key;
        assetB.mint(alice, 2 ether);
        vm.startPrank(alice);
        IWETH9(weth).deposit{value: 2 ether}();
        IERC20(weth).approve(address(v4Router), 1 ether);
        IERC20(weth).approve(DIAMOND, 1 ether);
        assetB.approve(DIAMOND, 1 ether);
        IStaticsRangeGauge(DIAMOND)
            .provideLiquidity(
                position,
                IStaticsRangeGauge.ProvideLiquidityParams(
                    id,
                    TickMath.minUsableTick(key.tickSpacing),
                    TickMath.maxUsableTick(key.tickSpacing),
                    0.5 ether,
                    1 ether,
                    1 ether,
                    block.timestamp
                )
            );
        vm.stopPrank();
    }

    function _tradeAndSettleBothGenerations(LegacyPosition memory old, PoolId next) private {
        Currency native = Currency.wrap(address(0));
        Currency weth = Currency.wrap(swapFeeHook.weth());
        PoolKey memory oldKey = pools.protocolPool(old.poolId).key;
        PoolKey memory nextKey = pools.protocolPool(next).key;
        _activateLegacyPol(old.poolId);
        _swapInput(oldKey, native, 0.001 ether);
        _swapInput(nextKey, weth, 0.01 ether);
        _swapInput(oldKey, native, 0.001 ether);
        assertEq(IStaticsMarketTape(DIAMOND).canonicalMarketState(old.poolId).sequence, old.sequence + 3);
        assertEq(IStaticsMarketTape(DIAMOND).canonicalMarketState(next).sequence, 1);

        _settleStakerSources(old.pending, weth);
        uint256 balanceBefore = weth.balanceOf(alice);
        uint256 claimed = _claimWeth(old.position);
        assertGt(claimed, 0);
        assertEq(weth.balanceOf(alice) - balanceBefore, claimed);
        _settlePoolRevenue(old.poolId, IStaticsSwapFeeHook(address(swapFeeHook)), native);
        _settlePoolRevenue(next, IStaticsSwapFeeHook(address(generalHookV2)), weth);
        _settlePolInventory(old.poolId, IStaticsSwapFeeHook(address(swapFeeHook)), native);
        _openAndCloseV2Pol(next, nextKey);
    }

    function _activateLegacyPol(PoolId id) private {
        IStaticsProtocolPools.ProtocolPoolView memory pool = pools.protocolPool(id);
        if (pool.polActivated) return;
        uint256 fee = pools.protocolPolActivationFee();
        vm.deal(pool.creator, pool.creator.balance + fee);
        vm.prank(pool.creator);
        pools.activateProtocolPoolPol{value: fee}(id);
    }

    function _swapInput(PoolKey memory key, Currency input, uint256 amount) private {
        bool zeroForOne = key.currency0 == input;
        vm.prank(alice);
        BalanceDelta delta = v4Router.swap{value: input.isAddressZero() ? amount : 0}(
            key,
            SwapParams(
                zeroForOne, -int256(amount), zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
        assertEq(zeroForOne ? delta.amount0() : delta.amount1(), -int256(amount));
        assertGt(zeroForOne ? delta.amount1() : delta.amount0(), 0);
    }

    function _settleStakerSources(uint256 preCutPending, Currency weth) private {
        Currency native = Currency.wrap(address(0));
        address asset = Currency.unwrap(weth);
        uint256 legacy = swapFeeHook.pendingStakerRewards(native) + swapFeeHook.pendingStakerRewards(weth);
        uint256 v2 = generalHookV2.pendingStakerRewards(weth);
        assertGt(legacy, preCutPending);
        assertGt(v2, 0);
        assertEq(globalRewards.unfundedSwapRewards(asset), legacy + v2);
        uint256 reserved = custody.globalReservedByToken(asset);

        assertEq(globalRewards.settlePublicSwapRewards(asset, preCutPending), preCutPending);
        assertEq(swapFeeHook.pendingStakerRewards(native), legacy - preCutPending);
        assertEq(swapFeeHook.pendingStakerRewards(weth), 0);
        assertEq(generalHookV2.pendingStakerRewards(weth), v2);

        uint256 remainingLegacy = legacy - preCutPending;
        assertEq(globalRewards.settlePublicSwapRewards(asset, remainingLegacy), remainingLegacy);
        assertEq(swapFeeHook.pendingStakerRewards(native), 0);
        assertEq(generalHookV2.pendingStakerRewards(weth), v2);

        assertEq(globalRewards.settlePublicSwapRewards(asset, type(uint256).max), v2);
        assertEq(generalHookV2.pendingStakerRewards(weth), 0);
        assertEq(globalRewards.unfundedSwapRewards(asset), 0);
        assertEq(custody.globalReservedByToken(asset) - reserved, legacy + v2);
        assertGe(weth.balanceOf(DIAMOND), custody.globalReservedByToken(asset));
        assertEq(globalRewards.settlePublicSwapRewards(asset, type(uint256).max), 0);
    }

    function _settlePoolRevenue(PoolId id, IStaticsSwapFeeHook hook, Currency currency) private {
        uint256 claim = hook.claimLiability(currency);
        address asset = Currency.unwrap(currency);
        address rewardAsset = currency.isAddressZero() ? hook.weth() : asset;
        uint256 reserved = custody.globalReservedByToken(rewardAsset);
        (uint256 gross, uint256 tip) = pools.settleProtocolPoolRevenue(id, asset);
        assertGt(gross, 0);
        assertEq(hook.claimLiability(currency), claim - gross);
        assertEq(custody.globalReservedByToken(rewardAsset) - reserved, gross - tip);
        _assertHookClaim(hook, currency);
    }

    function _settlePolInventory(PoolId id, IStaticsSwapFeeHook hook, Currency currency)
        private
        returns (uint256 amount)
    {
        address asset = Currency.unwrap(currency);
        bytes32 account = custody.protocolPolCustodyAccount(PoolId.unwrap(id));
        uint256 before = custody.reservedByAccount(account, asset);
        uint256 pending = hook.pendingProtocolPol(id, currency);
        assertGt(pending, 0);
        amount = pools.settleProtocolPoolPol(id, asset, 0);
        assertEq(amount, pending);
        assertEq(custody.reservedByAccount(account, asset) - before, amount);
        assertEq(hook.pendingProtocolPol(id, currency), 0);
        _assertHookClaim(hook, currency);
    }

    function _openAndCloseV2Pol(PoolId id, PoolKey memory key) private {
        IStaticsSwapFeeHook hook = IStaticsSwapFeeHook(address(generalHookV2));
        uint256 amount0 = _settlePolInventory(id, hook, key.currency0);
        uint256 amount1 = _settlePolInventory(id, hook, key.currency1);
        vm.prank(owner);
        uint256 positionId = pools.openProtocolPolPosition(
            IStaticsProtocolPools.ProtocolPolOpenParams(
                id,
                TickMath.minUsableTick(key.tickSpacing),
                TickMath.maxUsableTick(key.tickSpacing),
                uint128(Math.min(amount0, amount1) / 2),
                amount0,
                amount1,
                block.timestamp
            )
        );
        (address manager,) = basketLiquidity.liquidityManager();
        assertEq(pools.protocolPolPosition(positionId).manager, manager);
        assertEq(pools.protocolPool(id).activePolPositions, 1);
        vm.prank(owner);
        pools.closeProtocolPolPosition(positionId, 1, 1, block.timestamp);
        assertFalse(pools.protocolPolPosition(positionId).active);
        assertEq(pools.protocolPool(id).activePolPositions, 0);
    }

    function _assertHookClaim(IStaticsSwapFeeHook hook, Currency currency) private view {
        assertEq(poolManager.balanceOf(address(hook), currency.toId()), hook.claimLiability(currency));
    }
}
