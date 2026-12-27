// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {TransientStateLibrary} from "@uniswap/v4-core/src/libraries/TransientStateLibrary.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {BasketConversionRoute, BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {BasketConversionBounds, BasketConversionStep} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract ConversionCustodyFlowFV is BasketConversionTestBase {
    using TransientStateLibrary for IPoolManager;

    uint256 private constant SHARES = 1 ether;
    uint256 private constant DONATION = 0.25 ether;

    struct Trade {
        Fixture fixture;
        address intermediate;
        bool buying;
        bool routed;
    }

    struct CurrencyBooks {
        uint256 diamond;
        uint256 reserved;
        uint256 backing;
        uint256 fees;
        uint256 manager;
        uint256 payer;
        uint256 receiver;
    }

    struct Snapshot {
        CurrencyBooks[4] currencies;
        bytes32 adapters;
        bytes32 quotePool;
        uint256 supply;
        uint256 payerShares;
        uint256 receiverShares;
        uint256 managerShares;
        uint256 diamondShares;
        uint256 weight;
        uint256 inbound;
        uint256 outbound;
    }

    function test_ZapBuyMultihopCustodyAndLateRollback() public {
        this.checkConversionCustody(true, false);
    }

    function test_ZapSellMultihopCustodyAndLateRollback() public {
        this.checkConversionCustody(false, false);
    }

    function test_RoutedSellMultihopCustodyAndLateRollback() public {
        this.checkConversionCustody(false, true);
    }

    function test_RepeatedRoutedSellsPreserveSettlementState() public {
        this.checkRepeatedRoutedSells();
    }

    function checkRepeatedRoutedSells() external {
        assertEq(msg.sender, address(this));
        Trade memory t = _prepare(false, true);
        BasketConversionRequest memory request = _request(t.fixture, false, true);
        (IERC20 input, address spender) = _approval(t);
        vm.prank(alice);
        assertTrue(input.approve(spender, 2 * SHARES));
        _assertZeroOpeningBudget(t.fixture.token);

        // Traverse two complete unlocks under one finite allowance and in
        // the same transaction. Each sale reconciles its own custody.
        assertGt(_accept(t, request, 1), 1);
        assertEq(input.allowance(alice, spender), SHARES);
        assertGt(_accept(t, request, 1), 1);
        assertEq(input.allowance(alice, spender), 0);
        _checkCallbacks(t, request);
    }

    // Keep the failed trade, retry and terminal transient read in one call frame.
    function checkConversionCustody(bool buying, bool routed) external {
        assertEq(msg.sender, address(this));
        Trade memory t = _prepare(buying, routed);
        BasketConversionRequest memory request = _request(t.fixture, buying, true);
        uint256 total = _measure(t, request);
        (IERC20 input, address spender) = _approval(t);
        vm.prank(alice);
        assertTrue(input.approve(spender, buying ? total : SHARES));

        _assertZeroOpeningBudget(t.fixture.token);
        _rejectLate(t, request, total);
        assertEq(_accept(t, request, total), total);
        assertEq(input.allowance(alice, spender), 0);
        _checkCallbacks(t, request);
    }

    function _assertZeroOpeningBudget(address token) private view {
        (uint256 inbound, uint256 outbound) = IStaticsBasketToken(token).settlementBudgets();
        assertEq(inbound, 0);
        assertEq(outbound, 0);
    }

    function _prepare(bool buying, bool routed) private returns (Trade memory t) {
        t.buying = buying;
        t.routed = routed;
        t.fixture = _fixture(true);
        t.intermediate = address(new MockERC20("Intermediate", "MID", 18));
        _seedUnderlying(t.intermediate, quoteToken);
        _seedUnderlying(address(assetA), t.intermediate);
        _seedUnderlying(address(assetB), t.intermediate);
        _twoHop(t, 0, address(assetA));
        _twoHop(t, 1, address(assetB));
        assertEq(t.fixture.routes[2].pools.length, 0);
        conversionHook.setPreset(t.fixture.poolId, buying, t.fixture.routes);

        BasketConversionRequest memory initial = _request(t.fixture, true, false);
        vm.prank(alice);
        conversionZap.buy(t.fixture.poolId, 4 ether, alice, initial);
        vm.prank(alice);
        assertTrue(IERC20(t.fixture.token).transfer(address(conversionZap), DONATION));
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(t.fixture.token).rewardLedger();
        (,,, uint40 matures) = ledger.walletEligibility(alice);
        vm.warp(matures);
        assertEq(ledger.effectiveEligibleShares(), 4 ether - DONATION);

        address[4] memory assets = _currencies(t);
        for (uint256 i; i < assets.length; ++i) {
            IERC20 token = IERC20(assets[i]);
            assertTrue(token.transfer(address(conversionZap), DONATION));
            assertTrue(token.transfer(address(conversionHook), DONATION));
            assertTrue(token.transfer(address(conversionRouter), DONATION));
            assertTrue(token.transfer(address(diamond), DONATION));
        }
    }

    function _twoHop(Trade memory t, uint256 index, address asset) private pure {
        BasketConversionRoute memory route;
        route.currencies = new address[](3);
        route.currencies[0] = t.fixture.routes[index].currencies[0];
        route.currencies[1] = t.intermediate;
        route.currencies[2] = asset;
        route.pools = new PoolKey[](2);
        route.pools[0] = _key(route.currencies[0], t.intermediate, address(0), 3000, 60);
        route.pools[1] = _key(t.intermediate, asset, address(0), 3000, 60);
        route.hookData = new bytes[](2);
        t.fixture.routes[index] = route;
    }

    function _measure(Trade memory t, BasketConversionRequest memory request) private returns (uint256 total) {
        uint256 checkpoint = vm.snapshotState();
        (IERC20 input, address spender) = _approval(t);
        assertEq(input.allowance(alice, spender), type(uint256).max);
        total = _execute(t, request, 0);
        assertEq(input.allowance(alice, spender), type(uint256).max);
        assertTrue(vm.revertToState(checkpoint));
        uint256[] memory amounts =
            t.buying ? baskets.quoteMint(t.fixture.basketId, SHARES) : baskets.quoteRedeem(t.fixture.basketId, SHARES);
        assertGt(total, amounts[2]);
        for (uint256 i; i < amounts.length; ++i) {
            assertGt(amounts[i], 0);
        }
    }

    function _rejectLate(Trade memory t, BasketConversionRequest memory request, uint256 total) private {
        bytes32 before = _rollbackState(t);
        uint256 original = request.limit;
        if (!t.routed) request.limit = t.buying ? total - 1 : total + 1;
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        _execute(t, request, total + 1);
        assertEq(_rollbackState(t), before);
        assertFalse(pm.isUnlocked());
        assertEq(pm.getNonzeroDeltaCount(), 0);
        request.limit = original;
    }

    function _accept(Trade memory t, BasketConversionRequest memory request, uint256 limit)
        private
        returns (uint256 total)
    {
        address[4] memory assets = _currencies(t);
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(t.fixture.token).rewardLedger();
        Snapshot memory before = _snapshot(t, assets, ledger);
        uint256[] memory amounts =
            t.buying ? baskets.quoteMint(t.fixture.basketId, SHARES) : baskets.quoteRedeem(t.fixture.basketId, SHARES);

        request.limit = limit;
        total = _execute(t, request, limit);
        assertNotEq(_poolBooks(t.fixture.routes[0].pools[0]), before.quotePool);
        assertEq(_adapterBalances(t), before.adapters);
        _assertShareBalances(t, before);
        assertEq(ledger.effectiveEligibleShares(), t.buying ? before.weight : before.weight - SHARES);
        _assertBacking(t.fixture);
        _assertTerminal(t, ledger, assets, before);
        for (uint256 i; i < assets.length; ++i) {
            _assertCurrency(t, assets[i], before.currencies[i], i < amounts.length ? amounts[i] : 0, total);
        }
    }

    function _snapshot(Trade memory t, address[4] memory assets, IStaticsBasketRewardLedger ledger)
        private
        view
        returns (Snapshot memory before)
    {
        for (uint256 i; i < assets.length; ++i) {
            before.currencies[i] = _assetBooks(t, assets[i]);
        }
        before.adapters = _adapterBalances(t);
        before.quotePool = _poolBooks(t.fixture.routes[0].pools[0]);
        IERC20 basket = IERC20(t.fixture.token);
        before.supply = basket.totalSupply();
        before.payerShares = basket.balanceOf(alice);
        before.receiverShares = basket.balanceOf(bob);
        before.managerShares = basket.balanceOf(address(pm));
        before.diamondShares = basket.balanceOf(address(diamond));
        before.weight = ledger.effectiveEligibleShares();
        (before.inbound, before.outbound) = IStaticsBasketToken(t.fixture.token).settlementBudgets();
    }

    function _assertShareBalances(Trade memory t, Snapshot memory before) private view {
        IERC20 basket = IERC20(t.fixture.token);
        assertEq(basket.totalSupply(), t.buying ? before.supply + SHARES : before.supply - SHARES);
        assertEq(basket.balanceOf(alice), t.buying ? before.payerShares : before.payerShares - SHARES);
        assertEq(basket.balanceOf(bob), t.buying ? before.receiverShares + SHARES : before.receiverShares);
        assertEq(basket.balanceOf(address(pm)), before.managerShares);
        assertEq(basket.balanceOf(address(diamond)), before.diamondShares);
    }

    function _assertCurrency(Trade memory t, address asset, CurrencyBooks memory before, uint256 moved, uint256 total)
        private
        view
    {
        CurrencyBooks memory afterTrade = _assetBooks(t, asset);
        uint256 quote = asset == quoteToken ? total : 0;
        assertEq(afterTrade.diamond, t.buying ? before.diamond + moved : before.diamond - moved);
        assertEq(afterTrade.reserved, t.buying ? before.reserved + moved : before.reserved - moved);
        assertEq(afterTrade.diamond - afterTrade.reserved, before.diamond - before.reserved);
        assertEq(
            afterTrade.manager + afterTrade.diamond + afterTrade.receiver + afterTrade.payer,
            before.manager + before.diamond + before.receiver + before.payer
        );
        assertEq(afterTrade.payer, t.buying ? before.payer - quote : before.payer + (t.routed ? quote : 0));
        assertEq(afterTrade.receiver, before.receiver + (!t.buying && !t.routed ? quote : 0));
        uint256 expectedManager = t.buying ? before.manager + quote - moved : before.manager + moved - quote;
        assertEq(afterTrade.manager, expectedManager);
        uint256 principal = t.buying ? afterTrade.backing - before.backing : before.backing - afterTrade.backing;
        if (moved != 0) assertGt(afterTrade.fees, before.fees);
        assertEq(afterTrade.fees - before.fees, t.buying ? moved - principal : principal - moved);
    }

    function _assertTerminal(
        Trade memory t,
        IStaticsBasketRewardLedger ledger,
        address[4] memory assets,
        Snapshot memory before
    ) private view {
        assertFalse(pm.isUnlocked());
        assertEq(pm.getNonzeroDeltaCount(), 0);
        (uint256 inbound, uint256 outbound) = IStaticsBasketToken(t.fixture.token).settlementBudgets();
        // The exact prefund consumes its own inbound grant. The conversion
        // hook issues the sell claim without a second directional grant.
        assertEq(inbound, before.inbound);
        assertEq(outbound, before.outbound);
        address[5] memory excluded =
            [address(pm), address(diamond), address(conversionZap), address(conversionHook), address(conversionRouter)];
        bytes32 empty = keccak256(abi.encode(uint256(0), uint256(0), uint40(0), uint40(0)));
        for (uint256 i; i < excluded.length; ++i) {
            assertTrue(ledger.isExcluded(excluded[i]));
            assertEq(_eligibility(ledger, excluded[i]), empty);
            for (uint256 j; j < assets.length; ++j) {
                assertEq(pm.currencyDelta(excluded[i], Currency.wrap(assets[j])), 0);
                assertEq(pm.balanceOf(excluded[i], uint160(assets[j])), 0);
                if (ledger.isRewardAsset(assets[j])) assertEq(ledger.earned(excluded[i], assets[j]), 0);
            }
            assertEq(pm.currencyDelta(excluded[i], Currency.wrap(t.fixture.token)), 0);
            assertEq(pm.balanceOf(excluded[i], uint160(t.fixture.token)), 0);
        }
    }

    function _checkCallbacks(Trade memory t, BasketConversionRequest memory request) private {
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        vm.prank(address(pm));
        conversionZap.unlockCallback(abi.encode(t.fixture.poolId, t.buying, SHARES, alice, bob, request));
        if (t.routed) {
            bytes memory payload =
                abi.encode(t.fixture.poolId, _sellStep(t, request), SHARES, _routerBounds(request.limit), alice);
            vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
            vm.prank(address(pm));
            conversionRouter.unlockCallback(payload);
        }
        uint256[] memory amounts = baskets.quoteMint(t.fixture.basketId, SHARES);
        address receiver = t.buying ? bob : alice;
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        vm.prank(address(diamond));
        conversionZap.deliverBasketConversion(t.fixture.poolId, t.fixture.basketId, SHARES, receiver, amounts);
    }

    function _rollbackState(Trade memory t) private view returns (bytes32 state) {
        IStaticsBasketToken token = IStaticsBasketToken(t.fixture.token);
        IStaticsBasketRewardLedger ledger = token.rewardLedger();
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        state = keccak256(
            abi.encode(
                _conversionBooks(t.fixture),
                _adapterBalances(t),
                _assetBooks(t, t.intermediate),
                ledger.effectiveEligibleShares(),
                _eligibility(ledger, alice),
                _eligibility(ledger, bob),
                inbound,
                outbound
            )
        );
        address[4] memory assets = _currencies(t);
        for (uint256 i; i < assets.length; ++i) {
            state = keccak256(abi.encode(state, _assetBooks(t, assets[i])));
            if (!ledger.isRewardAsset(assets[i])) continue;
            state = keccak256(abi.encode(state, ledger.earned(alice, assets[i]), ledger.earned(bob, assets[i])));
        }
        state = keccak256(abi.encode(state, IERC20(t.fixture.token).balanceOf(bob)));
    }

    function _assetBooks(Trade memory t, address asset) private view returns (CurrencyBooks memory b) {
        uint256 id = t.fixture.basketId;
        IERC20 token = IERC20(asset);
        b.diamond = token.balanceOf(address(diamond));
        b.reserved = custody.globalReservedByToken(asset);
        b.backing = baskets.vaultBalance(id, asset);
        b.fees = globalRewards.treasuryAccrued(asset);
        if (asset != t.intermediate) b.fees += holderRewards.basketHolderRewardReserve(id, asset);
        b.manager = token.balanceOf(address(pm));
        b.payer = token.balanceOf(alice);
        b.receiver = token.balanceOf(bob);
    }

    function _adapterBalances(Trade memory t) private view returns (bytes32 state) {
        address[3] memory adapters = [address(conversionZap), address(conversionHook), address(conversionRouter)];
        address[4] memory assets = _currencies(t);
        for (uint256 i; i < adapters.length; ++i) {
            for (uint256 j; j <= assets.length; ++j) {
                IERC20 token = IERC20(j < assets.length ? assets[j] : t.fixture.token);
                state = keccak256(
                    abi.encode(
                        state,
                        token.balanceOf(adapters[i]),
                        token.allowance(adapters[i], address(pm)),
                        token.allowance(adapters[i], address(diamond))
                    )
                );
            }
        }
    }

    function _eligibility(IStaticsBasketRewardLedger ledger, address account) private view returns (bytes32) {
        (uint256 mature, uint256 pending, uint40 start, uint40 unlock) = ledger.walletEligibility(account);
        return keccak256(abi.encode(mature, pending, start, unlock));
    }

    function _approval(Trade memory t) private view returns (IERC20, address) {
        return (IERC20(t.buying ? quoteToken : t.fixture.token), t.routed ? address(diamond) : address(conversionZap));
    }

    function _currencies(Trade memory t) private view returns (address[4] memory) {
        return [address(assetA), address(assetB), quoteToken, t.intermediate];
    }

    function _routerBounds(uint256 minimum) private view returns (BasketConversionBounds memory) {
        return BasketConversionBounds(0, minimum, 0, block.timestamp);
    }

    function _sellStep(Trade memory t, BasketConversionRequest memory request)
        private
        pure
        returns (BasketConversionStep[] memory steps)
    {
        steps = new BasketConversionStep[](1);
        steps[0] = _step(t.fixture.key, t.fixture.token, -int256(SHARES), abi.encode(request));
    }

    function _execute(Trade memory t, BasketConversionRequest memory request, uint256 minimum)
        private
        returns (uint256)
    {
        if (t.routed) {
            BasketConversionStep[] memory steps = _sellStep(t, request);
            BasketConversionBounds memory bounds = _routerBounds(minimum);
            vm.prank(alice);
            return uint256(conversionRouter.execute(t.fixture.poolId, steps, SHARES, bounds));
        }
        vm.prank(alice);
        if (t.buying) return conversionZap.buy(t.fixture.poolId, SHARES, bob, request);
        return conversionZap.sell(t.fixture.poolId, SHARES, bob, request);
    }
}
