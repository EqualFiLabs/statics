// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {CustomRevert} from "@uniswap/v4-core/src/libraries/CustomRevert.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {PoolSwapTest} from "@uniswap/v4-core/src/test/PoolSwapTest.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {
    BasketConversionRoute,
    BasketConversionRequest,
    IStaticsBasketConversionRoutes
} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketConversionZap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {BasketConversionStep, BasketConversionBounds} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";

contract BasketConversionCompactTest is BasketConversionTestBase {
    function testChangedPresetRejectsStaleBuyAndExecutesNewRoutes() public {
        Fixture memory f = _fixture(true);
        BasketConversionRequest memory request = _request(f, true, true);
        vm.expectEmit(true, true, false, true, address(conversionHook));
        emit IStaticsBasketConversionRoutes.BasketConversionPresetSet(f.poolId, true, request.expectedPresetHash);
        conversionHook.setPreset(f.poolId, true, f.routes);
        assertEq(keccak256(abi.encode(conversionHook.preset(f.poolId, true))), request.expectedPresetHash);
        assertEq(f.routes[2].pools.length, 0);

        vm.prank(alice);
        assertGt(conversionZap.buy(f.poolId, 1 ether, alice, request), 0);
        _rerouteFirstConstituent(f);
        conversionHook.setPreset(f.poolId, true, f.routes);
        uint256 quoteBefore = IERC20(quoteToken).balanceOf(alice);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionPreset.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.InvalidConversionPreset.selector));
        _routerTrade(f, true, request);
        assertEq(IERC20(quoteToken).balanceOf(alice), quoteBefore);
        assertEq(IERC20(f.token).balanceOf(alice), 1 ether);

        request.expectedPresetHash = keccak256(abi.encode(f.routes));
        assertLt(_routerTrade(f, true, request), 0);
        vm.prank(alice);
        assertGt(conversionZap.buy(f.poolId, 1 ether, alice, request), 0);
        assertEq(IERC20(f.token).balanceOf(alice), 3 ether);
        _assertBacking(f);
    }

    function testPresetLookupUsesPoolAndDirectionAndRejectsClearedPreset() public {
        Fixture memory first = _fixture(false);
        Fixture memory second = _fixture(false);
        conversionHook.setPreset(first.poolId, true, first.routes);
        BasketConversionRequest memory request = _request(first, true, true);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionPreset.selector);
        conversionZap.buy(second.poolId, 1 ether, alice, request);

        _trade(first, true, 2 ether, false, true);
        request = _request(first, false, true);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionPreset.selector);
        conversionZap.sell(first.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.InvalidConversionPreset.selector));
        _routerTrade(first, false, request);
        assertEq(IERC20(first.token).balanceOf(alice), 2 ether);

        conversionHook.setPreset(first.poolId, false, first.routes);
        assertGt(_routerTrade(first, false, request), 0);
        conversionHook.setPreset(first.poolId, false, new BasketConversionRoute[](0));
        request.expectedPresetHash = keccak256(abi.encode(new BasketConversionRoute[](0)));
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionPreset.selector);
        conversionZap.sell(first.poolId, 1 ether, alice, request);
        assertEq(IERC20(first.token).balanceOf(alice), 1 ether);
        _assertBacking(first);
    }

    function testRejectsMixedAndEmptyRouting() public {
        Fixture memory f = _fixture(false);
        conversionHook.setPreset(f.poolId, true, f.routes);
        BasketConversionRequest memory request = _request(f, true, false);
        request.expectedPresetHash = keccak256(abi.encode(f.routes));
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.InvalidConversionRoute.selector));
        _routerTrade(f, true, request);

        request.routes = new BasketConversionRoute[](0);
        request.expectedPresetHash = 0;
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.InvalidConversionRoute.selector));
        _routerTrade(f, true, request);
        assertEq(IERC20(f.token).totalSupply(), 0);
    }

    function testMalformedLimitsRejectBeforePrefundOrCustodyOnBothAdapters() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 2 ether, false, false);
        uint256 quoteBefore = IERC20(quoteToken).balanceOf(alice);
        BasketConversionRequest memory request = _request(f, false, false);
        bytes[3] memory malformed = [bytes(hex"0100"), bytes(hex"000000"), bytes(hex"0200010002")];
        vm.expectCall(
            address(f.token), abi.encodeCall(IERC20.transferFrom, (alice, address(conversionZap), 1 ether)), 0
        );
        for (uint256 i; i < malformed.length; ++i) {
            request.routeLimits = malformed[i];
            vm.prank(alice);
            vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
            conversionZap.sell(f.poolId, 1 ether, alice, request);

            vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
            _routerTrade(f, false, request);
            vm.prank(alice);
            vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
            conversionZap.buy(f.poolId, 1 ether, alice, request);
            vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
            _routerTrade(f, true, request);
        }
        assertEq(IERC20(f.token).balanceOf(alice), 2 ether);
        assertEq(IERC20(quoteToken).balanceOf(alice), quoteBefore);
        _assertBacking(f);
    }

    function testHookIndependentlyRejectsMalformedLimits() public {
        Fixture memory f = _fixture(false);
        PoolSwapTest caller = new PoolSwapTest(pm);
        BasketConversionRequest memory request = _request(f, true, false);
        request.routeLimits = hex"0200000000";
        BasketConversionStep memory step = _step(f.key, quoteToken, int256(1 ether), abi.encode(request));
        vm.expectRevert(_wrappedHookError(LibPackedAmounts.InvalidPackedAmounts.selector));
        caller.swap(step.key, step.params, PoolSwapTest.TestSettings(false, false), step.data);
        assertEq(IERC20(f.token).totalSupply(), 0);
    }

    struct LegacyConversionRequest {
        uint256 deadline;
        uint256 limit;
        uint256[] routeLimits;
        bool preset;
        BasketConversionRoute[] routes;
    }

    function testCompactZapReplacesArraySelectors() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 2 ether, false, false);
        assertEq(StaticsBasketConversionZap.buy.selector, bytes4(0xc80e0f33));
        assertEq(StaticsBasketConversionZap.sell.selector, bytes4(0x41c646ef));

        uint256[] memory limits = new uint256[](2);
        limits[0] = 1_000_000 ether;
        limits[1] = limits[0];
        LegacyConversionRequest memory request =
            LegacyConversionRequest(block.timestamp, limits[0], limits, false, f.routes);
        vm.startPrank(alice);
        (bool oldBuy, bytes memory buyError) =
            address(conversionZap).call(abi.encodeWithSelector(bytes4(0x6c968232), f.poolId, 1 ether, alice, request));
        request.limit = 0;
        request.routeLimits = new uint256[](2);
        (bool oldSell, bytes memory sellError) =
            address(conversionZap).call(abi.encodeWithSelector(bytes4(0xaddee68a), f.poolId, 1 ether, alice, request));
        vm.stopPrank();
        assertFalse(oldBuy);
        assertFalse(oldSell);
        assertEq(buyError.length, 0);
        assertEq(sellError.length, 0);
    }

    function testSecondConstituentBoundsApplyWithPermissiveAggregateLimit() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 2 ether, false, false);
        uint256 before = IERC20(quoteToken).balanceOf(alice);
        uint256[] memory limits = new uint256[](2);
        BasketConversionRequest memory request = _request(f, true, false);
        limits[0] = request.limit;
        request.routeLimits = LibPackedAmounts.pack(limits);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.ConversionBound.selector));
        _routerTrade(f, true, request);

        request.limit = 0;
        limits[0] = 0;
        limits[1] = type(uint256).max;
        request.routeLimits = LibPackedAmounts.pack(limits);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionZap.sell(f.poolId, 1 ether, alice, request);
        vm.expectRevert(_wrappedHookError(LibBasketConversion.ConversionBound.selector));
        _routerTrade(f, false, request);
        assertEq(IERC20(quoteToken).balanceOf(alice), before);
        assertEq(IERC20(f.token).balanceOf(alice), 2 ether);
        _assertBacking(f);
    }

    function _rerouteFirstConstituent(Fixture memory f) private {
        _seedUnderlying(address(assetA), address(assetB));
        f.routes[0].currencies = new address[](3);
        f.routes[0].currencies[0] = quoteToken;
        f.routes[0].currencies[1] = address(assetB);
        f.routes[0].currencies[2] = address(assetA);
        f.routes[0].pools = new PoolKey[](2);
        f.routes[0].pools[0] = _key(quoteToken, address(assetB), address(0), 3000, 60);
        f.routes[0].pools[1] = _key(address(assetA), address(assetB), address(0), 3000, 60);
        f.routes[0].hookData = new bytes[](2);
    }

    function _wrappedHookError(bytes4 selector) private view returns (bytes memory) {
        return abi.encodeWithSelector(
            CustomRevert.WrappedError.selector,
            address(conversionHook),
            IHooks.beforeSwap.selector,
            abi.encodeWithSelector(selector),
            abi.encodeWithSelector(Hooks.HookCallFailed.selector)
        );
    }

    function _routerTrade(Fixture memory f, bool buying, BasketConversionRequest memory request)
        private
        returns (int256)
    {
        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] = _step(
            f.key, buying ? quoteToken : f.token, buying ? int256(1 ether) : -int256(1 ether), abi.encode(request)
        );
        BasketConversionBounds memory bounds =
            BasketConversionBounds(1_000_000 ether, 0, buying ? 1 ether : 0, block.timestamp);
        vm.prank(alice);
        return conversionRouter.execute(f.poolId, steps, buying ? 0 : 1 ether, bounds);
    }
}
