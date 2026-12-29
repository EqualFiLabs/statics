// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {CustomRevert} from "@uniswap/v4-core/src/libraries/CustomRevert.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {BasketConversionStep, BasketConversionBounds} from "../../src/liquidity/StaticsBasketConversionRouter.sol";

contract ConversionBoundsFV is BasketConversionTestBase {
    uint256 private constant TRADE_SHARES = 1 ether;

    struct Trade {
        Fixture fixture;
        bool buying;
        bool routed;
    }

    function test_ZapBuyCommittedBoundsAndRollback() public {
        _check(true, false);
    }

    function test_ZapSellCommittedBoundsAndRollback() public {
        _check(false, false);
    }

    function test_RouterHookBuyCommittedBoundsAndRollback() public {
        _check(true, true);
    }

    function test_RouterHookSellCommittedBoundsAndRollback() public {
        _check(false, true);
    }

    function _check(bool buying, bool routed) private {
        address[] memory assets = new address[](2);
        assets[0] = address(assetA);
        assets[1] = quoteToken;
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        assertEq(f.routes[0].pools.length, 1);
        assertEq(f.routes[1].pools.length, 0);
        _trade(f, true, 3 ether, false, false);
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        (,,, uint40 eligibleAt) = ledger.walletEligibility(alice);
        vm.warp(eligibleAt);

        Trade memory trade = Trade(f, buying, routed);
        conversionHook.setPreset(f.poolId, buying, f.routes);
        BasketConversionRequest memory request = _request(f, buying, true);
        (uint256 total, uint256[] memory legs) = _measure(trade, request);
        _approveExact(trade, total);
        _checkStaleCommitment(trade, request);
        _checkAdapterBounds(trade, request, total, legs);
        BasketConversionBounds memory outer = _outerBounds(buying);
        if (routed) _checkRouterBounds(trade, request, total, outer);
        _checkSuccess(trade, request, total, outer);
    }

    function _checkStaleCommitment(Trade memory trade, BasketConversionRequest memory request) private {
        Fixture memory f = trade.fixture;
        // The underlying pool has no hook, so changing its hook data changes the
        // directional route commitment while preserving the trade's quote.
        f.routes[0].hookData[0] = hex"beef";
        conversionHook.setPreset(f.poolId, trade.buying, f.routes);
        bytes32 changed = keccak256(abi.encode(f.routes));
        assertTrue(request.expectedPresetHash != changed);
        bytes32 before = _state(f);
        vm.expectRevert(_adapterError(trade.routed, LibBasketConversion.InvalidConversionPreset.selector));
        _execute(trade, request, _outerBounds(trade.buying));
        assertEq(_state(f), before);
        request.expectedPresetHash = changed;
    }

    function _checkAdapterBounds(
        Trade memory trade,
        BasketConversionRequest memory request,
        uint256 total,
        uint256[] memory legs
    ) private {
        BasketConversionBounds memory outer = _outerBounds(trade.buying);
        bytes memory boundError = _adapterError(trade.routed, LibBasketConversion.ConversionBound.selector);
        bytes32 before = _state(trade.fixture);
        for (uint256 i; i < legs.length; ++i) {
            uint256[] memory limits = new uint256[](2);
            limits[0] = trade.buying ? request.limit : 0;
            limits[1] = limits[0];
            limits[i] = _tighten(legs[i], trade.buying);
            request.routeLimits = LibPackedAmounts.pack(limits);
            vm.expectRevert(boundError);
            _execute(trade, request, outer);
            assertEq(_state(trade.fixture), before);
        }

        // This aggregate fails only after both legs and the mint or redemption.
        request.routeLimits = LibPackedAmounts.pack(legs);
        request.limit = _tighten(total, trade.buying);
        vm.expectRevert(boundError);
        _execute(trade, request, outer);
        assertEq(_state(trade.fixture), before);
        request.limit = total;
    }

    function _checkRouterBounds(
        Trade memory trade,
        BasketConversionRequest memory request,
        uint256 total,
        BasketConversionBounds memory outer
    ) private {
        bytes32 before = _state(trade.fixture);
        // These aggregate checks run after the conversion hook succeeds.
        bytes memory failure = abi.encodeWithSelector(LibBasketConversion.ConversionBound.selector);
        if (trade.buying) outer.maxQuoteIn = total - 1;
        else outer.minQuoteOut = total + 1;
        vm.expectRevert(failure);
        _execute(trade, request, outer);
        assertEq(_state(trade.fixture), before);
        if (trade.buying) {
            outer.maxQuoteIn = total;
            outer.minBasketOut = TRADE_SHARES + 1;
            vm.expectRevert(failure);
            _execute(trade, request, outer);
            assertEq(_state(trade.fixture), before);
            outer.minBasketOut = TRADE_SHARES;
        } else {
            outer.minQuoteOut = total;
        }
    }

    function _checkSuccess(
        Trade memory trade,
        BasketConversionRequest memory request,
        uint256 total,
        BasketConversionBounds memory outer
    ) private {
        IERC20 token = IERC20(trade.fixture.token);
        uint256 supply = token.totalSupply();
        uint256 wallet = token.balanceOf(alice);
        uint256 quote = IERC20(quoteToken).balanceOf(alice);
        int256 delta = _execute(trade, request, outer);
        assertEq(delta, trade.buying ? -int256(total) : int256(total));
        assertEq(token.totalSupply(), trade.buying ? supply + TRADE_SHARES : supply - TRADE_SHARES);
        assertEq(token.balanceOf(alice), trade.buying ? wallet + TRADE_SHARES : wallet - TRADE_SHARES);
        assertEq(IERC20(quoteToken).balanceOf(alice), trade.buying ? quote - total : quote + total);
        _assertBacking(trade.fixture);
        (IERC20 input, address spender) = _approval(trade);
        assertEq(input.allowance(alice, spender), 0);
    }

    function _approveExact(Trade memory trade, uint256 total) private {
        (IERC20 input, address spender) = _approval(trade);
        vm.prank(alice);
        assertTrue(input.approve(spender, trade.buying ? total : TRADE_SHARES));
    }

    function _approval(Trade memory trade) private view returns (IERC20, address) {
        if (!trade.routed) return (IERC20(trade.buying ? quoteToken : trade.fixture.token), address(conversionZap));
        if (trade.buying) return (IERC20(quoteToken), address(conversionRouter));
        return (IERC20(trade.fixture.token), address(diamond));
    }

    function _measure(Trade memory trade, BasketConversionRequest memory request)
        private
        returns (uint256 total, uint256[] memory legs)
    {
        // Restore the exact price, reserves and wallet state after measuring the
        // permissive trade. The direct quote leg establishes the split independently.
        uint256 snapshot = vm.snapshotState();
        int256 delta = _execute(trade, request, _outerBounds(trade.buying));
        total = uint256(trade.buying ? -delta : delta);
        assertTrue(vm.revertToState(snapshot));
        uint256 id = trade.fixture.basketId;
        uint256[] memory amounts =
            trade.buying ? baskets.quoteMint(id, TRADE_SHARES) : baskets.quoteRedeem(id, TRADE_SHARES);
        legs = new uint256[](2);
        legs[1] = amounts[1];
        assertGt(total, legs[1]);
        legs[0] = total - legs[1];
        assertGt(legs[1], 0);
        assertNotEq(legs[0], legs[1]);
    }

    function _execute(Trade memory trade, BasketConversionRequest memory request, BasketConversionBounds memory bounds)
        private
        returns (int256)
    {
        Fixture memory f = trade.fixture;
        if (trade.routed) {
            BasketConversionStep[] memory steps = new BasketConversionStep[](1);
            steps[0] = _step(
                f.key,
                trade.buying ? quoteToken : f.token,
                trade.buying ? int256(TRADE_SHARES) : -int256(TRADE_SHARES),
                abi.encode(request)
            );
            vm.prank(alice);
            return conversionRouter.execute(f.poolId, steps, trade.buying ? 0 : TRADE_SHARES, bounds);
        }
        vm.prank(alice);
        if (trade.buying) return -int256(conversionZap.buy(f.poolId, TRADE_SHARES, alice, request));
        return int256(conversionZap.sell(f.poolId, TRADE_SHARES, alice, request));
    }

    function _state(Fixture memory f) private view returns (bytes32 state) {
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        (uint256 mature, uint256 pending, uint40 start, uint40 maturity) = ledger.walletEligibility(alice);
        state = keccak256(
            abi.encode(_conversionBooks(f), ledger.effectiveEligibleShares(), mature, pending, start, maturity)
        );
        address[] memory assets = baskets.basket(f.basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            state = keccak256(
                abi.encode(
                    state,
                    ledger.earned(alice, assets[i]),
                    holderRewards.basketHolderRewardReserve(f.basketId, assets[i])
                )
            );
        }
    }

    function _outerBounds(bool buying) private view returns (BasketConversionBounds memory) {
        return BasketConversionBounds(1_000_000 ether, 0, buying ? TRADE_SHARES : 0, block.timestamp);
    }

    function _adapterError(bool routed, bytes4 selector) private view returns (bytes memory) {
        if (!routed) return abi.encodeWithSelector(selector);
        return abi.encodeWithSelector(
            CustomRevert.WrappedError.selector,
            address(conversionHook),
            IHooks.beforeSwap.selector,
            abi.encodeWithSelector(selector),
            abi.encodeWithSelector(Hooks.HookCallFailed.selector)
        );
    }

    function _tighten(uint256 limit, bool buying) private pure returns (uint256) {
        return buying ? limit - 1 : limit + 1;
    }
}
