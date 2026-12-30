// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {PoolSwapTest} from "@uniswap/v4-core/src/test/PoolSwapTest.sol";
import {PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketExecutionState} from "../../src/interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsBasketMarkets} from "../../src/interfaces/IStaticsBasketMarkets.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {BasketConversionRoute, BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {BasketConversionStep, BasketConversionBounds} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract BasketConversionTest is BasketConversionTestBase {
    using PoolIdLibrary for PoolKey;

    function testRealHookBuyPrefundedSellAndBacking() public {
        this.exerciseRealHookBuyPrefundedSellAndBacking();
    }

    function testZapBuyUsesExecutionStateAndValidatesSharedQuoteOnce() public {
        Fixture memory f = _fixture(true);
        address core = address(diamond);
        vm.mockCallRevert(core, IStaticsBasket.basket.selector, "full basket read");
        vm.expectCall(core, abi.encodeCall(IStaticsBasketExecutionState.basketExecutionState, (f.basketId)), 2);
        vm.expectCall(core, abi.encodeCall(IStaticsBasketSettlement.isBasketToken, (quoteToken)), 1);
        vm.prank(alice);
        assertGt(conversionZap.buy(f.poolId, 5 ether, alice, _request(f, true, false)), 0);
        vm.clearMockedCalls();
        _assertBacking(f);
    }

    function testSingleDirectRouteStillValidatesQuoteCurrency() public {
        address[] memory assets = new address[](1);
        assets[0] = quoteToken;
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        // Exercise the runtime registry check on a route with no pool hops.
        vm.mockCall(
            address(diamond), abi.encodeCall(IStaticsBasketSettlement.isBasketToken, (quoteToken)), abi.encode(true)
        );
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        conversionZap.buy(f.poolId, 5 ether, alice, _request(f, true, false));
    }

    function testThirdPartySellSettlesBasketInputAfterSwap() public {
        this.exerciseThirdPartySellSettlesBasketInputAfterSwap();
    }

    function testRouterPartiallyPrefundedSellNetsOrdinaryPoolBuy() public {
        this.exerciseRouterPartiallyPrefundedSellNetsOrdinaryPoolBuy();
    }

    function testRouterRejectsNegativeFinalBasketDeltaWithPoolInventory() public {
        this.exerciseRouterRejectsNegativeFinalBasketDeltaWithPoolInventory();
    }

    // Each external self-call keeps the unlocks and transient budget checks in a single transaction frame.
    function exerciseRealHookBuyPrefundedSellAndBacking() external {
        require(msg.sender == address(this));
        Fixture memory f = _fixture(false);
        int256 paid = _trade(f, true, 10 ether, false, false);
        assertLt(paid, 0);
        assertEq(IERC20(f.token).balanceOf(alice), 10 ether);
        _assertNoConversionSettlementBudget(f.token);
        _assertBacking(f);
        assertGt(_trade(f, false, 5 ether, true, false), 0);
        _assertNoConversionSettlementBudget(f.token);
        assertEq(IERC20(f.token).balanceOf(alice), 5 ether);
        _assertBacking(f);
    }

    function exerciseThirdPartySellSettlesBasketInputAfterSwap() external {
        require(msg.sender == address(this));
        Fixture memory f = _fixture(true);
        _seedBasketQuotePool(f);
        IERC20 token = IERC20(f.token);
        uint256 shares = 1 ether;
        uint256 walletBasket = token.balanceOf(alice);
        uint256 managerBasket = token.balanceOf(address(pm));
        uint256 walletQuote = IERC20(quoteToken).balanceOf(alice);
        assertGe(managerBasket, shares);

        PoolSwapTest caller = new PoolSwapTest(pm);
        BasketConversionStep memory step = _step(f.key, f.token, -int256(shares), abi.encode(_request(f, false, false)));
        vm.startPrank(alice);
        token.approve(address(caller), shares);
        caller.swap(step.key, step.params, PoolSwapTest.TestSettings(false, false), step.data);
        vm.stopPrank();

        assertEq(token.balanceOf(alice), walletBasket - shares);
        assertEq(token.balanceOf(address(pm)), managerBasket);
        assertEq(token.allowance(alice, address(caller)), 0);
        assertGt(IERC20(quoteToken).balanceOf(alice), walletQuote);
        _assertNoConversionSettlementBudget(f.token);
        _assertBacking(f);
    }

    function exerciseRouterPartiallyPrefundedSellNetsOrdinaryPoolBuy() external {
        require(msg.sender == address(this));
        Fixture memory f = _fixture(true);
        PoolKey memory ordinary = _seedBasketQuotePool(f);
        uint256 walletBasket = IERC20(f.token).balanceOf(alice);
        uint256 walletQuote = IERC20(quoteToken).balanceOf(alice);
        uint256 prefund = 1 ether;
        uint256 ordinaryBuy = 1 ether;
        BasketConversionStep[] memory steps = new BasketConversionStep[](2);
        steps[0] = _step(ordinary, quoteToken, int256(ordinaryBuy), "");
        steps[1] = _step(f.key, f.token, -int256(prefund + ordinaryBuy), abi.encode(_request(f, false, false)));

        vm.prank(alice);
        int256 quoteDelta =
            conversionRouter.execute(f.poolId, steps, prefund, BasketConversionBounds(2 ether, 0, 0, block.timestamp));
        assertLt(quoteDelta, 0);
        assertEq(IERC20(quoteToken).balanceOf(alice), walletQuote - uint256(-quoteDelta));
        assertEq(IERC20(f.token).balanceOf(alice), walletBasket - prefund);
        (uint256 inbound, uint256 outbound) = IStaticsBasketToken(f.token).settlementBudgets();
        assertEq(inbound, 0, "unexpected basket inbound settlement budget");
        // The ordinary pool's exact output nets internally, leaving its outbound budget unused.
        assertEq(outbound, ordinaryBuy);
        _assertBacking(f);
    }

    function exerciseRouterRejectsNegativeFinalBasketDeltaWithPoolInventory() external {
        require(msg.sender == address(this));
        Fixture memory f = _fixture(true);
        _seedBasketQuotePool(f);
        uint256 shares = 2 ether;
        assertGe(IERC20(f.token).balanceOf(address(pm)), shares);
        bytes32 beforeState = _conversionBooks(f);
        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] = _step(f.key, f.token, -int256(shares), abi.encode(_request(f, false, false)));

        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        vm.prank(alice);
        conversionRouter.execute(f.poolId, steps, 1 ether, BasketConversionBounds(0, 0, 0, block.timestamp));

        assertEq(_conversionBooks(f), beforeState);
        _assertNoConversionSettlementBudget(f.token);
        _assertBacking(f);
    }

    function _seedBasketQuotePool(Fixture memory f) private returns (PoolKey memory ordinary) {
        _trade(f, true, 10 ether, false, false);
        ordinary = _key(f.token, quoteToken, address(_localBasketHook), 3000, 10);
        vm.prank(alice);
        liquidityRouter.modifyLiquidity(ordinary, ModifyLiquidityParams(-887270, 887270, 4 ether, bytes32(0)));
    }

    function _assertNoConversionSettlementBudget(address basketToken) private view {
        (uint256 inbound, uint256 outbound) = IStaticsBasketToken(basketToken).settlementBudgets();
        assertEq(inbound, 0, "unexpected basket inbound settlement budget");
        assertEq(outbound, 0, "unexpected basket outbound settlement budget");
    }

    function testLedgerFollowsSettledRouterAndZapBalances() public {
        Fixture memory f = _fixture(false);
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        assertTrue(ledger.isExcluded(address(pm)));
        assertTrue(ledger.isExcluded(address(conversionHook)));
        assertTrue(ledger.isExcluded(address(conversionRouter)));
        assertTrue(ledger.isExcluded(address(conversionZap)));

        _trade(f, true, 10 ether, false, false);
        (, uint256 pending,, uint40 maturity) = ledger.walletEligibility(alice);
        assertEq(pending, 10 ether);
        vm.warp(maturity);

        vm.prank(alice);
        conversionZap.buy(f.poolId, 4 ether, alice, _request(f, true, false));
        assertEq(ledger.effectiveEligibleShares(), 10 ether);
        (uint256 mature, uint256 walletPending,,) = ledger.walletEligibility(alice);
        assertEq(mature, 10 ether);
        assertEq(walletPending, 4 ether);

        _trade(f, false, 5 ether, true, false);
        (mature, walletPending,,) = ledger.walletEligibility(alice);
        assertEq(mature, 9 ether);
        assertEq(walletPending, 0);
        assertEq(IERC20(f.token).balanceOf(alice), 9 ether);
        assertEq(ledger.effectiveEligibleShares(), 9 ether);

        vm.prank(alice);
        conversionZap.sell(f.poolId, 9 ether, alice, _request(f, false, false));
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(IERC20(f.token).balanceOf(alice), 0);
        _assertBacking(f);
    }

    function testSharedHookSeparatesBasketsAndQuotes() public {
        Fixture memory a = _fixture(false);
        Fixture memory b = _fixture(true);
        address otherQuote = address(new MockERC20("Other", "O", 18));
        _seedUnderlying(address(assetA), otherQuote);
        _seedUnderlying(address(assetB), otherQuote);
        _approveQuote(otherQuote);
        Fixture memory c = abi.decode(abi.encode(a), (Fixture));
        c.poolId = conversion.createBasketConversionMarket{value: 1}(a.basketId, otherQuote, 1, block.timestamp);
        c.key = conversion.basketConversionMarket(c.poolId).key;
        c.routes = new BasketConversionRoute[](2);
        c.routes[0] = _route(otherQuote, address(assetA));
        c.routes[1] = _route(otherQuote, address(assetB));
        conversionHook.setPreset(a.poolId, true, a.routes);
        _trade(a, true, 10 ether, false, true);
        _trade(b, true, 7 ether, false, false);
        _trade(c, true, 3 ether, false, false);
        assertEq(IERC20(a.token).balanceOf(alice), 13 ether);
        assertEq(IERC20(b.token).balanceOf(alice), 7 ether);
        assertEq(conversionHook.preset(c.poolId, true).length, 0);
        _trade(b, false, 2 ether, true, false);
        _trade(c, false, 1 ether, true, false);
        _assertBacking(a);
        _assertBacking(b);
    }

    function testZapAndHookHaveIdenticalCostAndBacking() public {
        Fixture memory f = _fixture(true);
        uint256 snapshot = vm.snapshotState();
        uint256 hookCost = uint256(-_trade(f, true, 10 ether, false, false));
        uint256 backing = baskets.vaultBalance(f.basketId, address(assetA));
        assertTrue(vm.revertToState(snapshot));
        vm.prank(alice);
        uint256 zapCost = conversionZap.buy(f.poolId, 10 ether, alice, _request(f, true, false));
        assertEq(zapCost, hookCost);
        assertEq(baskets.vaultBalance(f.basketId, address(assetA)), backing);
        vm.prank(alice);
        assertGt(conversionZap.sell(f.poolId, 10 ether, alice, _request(f, false, false)), 0);
        _assertBacking(f);
    }

    function testRouterFinalBoundsRollBackSwapsAndAllowRetry() public {
        Fixture memory f = _fixture(false);
        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] = _step(f.key, quoteToken, int256(1 ether), abi.encode(_request(f, true, false)));
        for (uint256 i; i < 3; ++i) {
            BasketConversionBounds memory bounds = BasketConversionBounds(1_000_000 ether, 0, 1 ether, block.timestamp);
            if (i == 0) bounds.maxQuoteIn = 0;
            else if (i == 1) bounds.minQuoteOut = 1;
            else bounds.minBasketOut = 1 ether + 1;
            bytes32 beforeState = _conversionBooksWithEligibility(f);
            vm.prank(alice);
            vm.expectRevert(LibBasketConversion.ConversionBound.selector);
            conversionRouter.execute(f.poolId, steps, 0, bounds);
            assertEq(_conversionBooksWithEligibility(f), beforeState, "late buy bound changes financial state");
            _trade(f, true, 1 ether, false, false);
        }
        steps[0] = _step(f.key, f.token, -int256(1 ether), abi.encode(_request(f, false, false)));
        bytes32 beforeSell = _conversionBooksWithEligibility(f);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionRouter.execute(
            f.poolId, steps, 1 ether, BasketConversionBounds(0, type(uint256).max, 0, block.timestamp)
        );
        assertEq(_conversionBooksWithEligibility(f), beforeSell, "late sell bound consumes prefunding");
        _trade(f, false, 1 ether, true, false);
        _assertBacking(f);
    }

    function _conversionBooksWithEligibility(Fixture memory f) private view returns (bytes32) {
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        (uint256 eligible, uint256 pending, uint40 start, uint40 maturity) = ledger.walletEligibility(alice);
        return keccak256(
            abi.encode(_conversionBooks(f), eligible, pending, start, maturity, ledger.effectiveEligibleShares())
        );
    }

    function testHookAndZapUseSameDirectionalPresetAndCallerBounds() public {
        Fixture memory f = _fixture(false);
        conversionHook.setPreset(f.poolId, true, f.routes);
        conversionHook.setPreset(f.poolId, false, f.routes);
        uint256 snapshot = vm.snapshotState();
        int256 callerCost = _trade(f, true, 10 ether, false, false);
        assertTrue(vm.revertToState(snapshot));
        assertEq(_trade(f, true, 10 ether, false, true), callerCost);
        BasketConversionRequest memory r = _request(f, false, true);
        vm.prank(alice);
        assertGt(conversionZap.sell(f.poolId, 1 ether, alice, r), 0);
        r = _request(f, true, true);
        uint256[] memory limits = new uint256[](2);
        limits[1] = r.limit;
        r.routeLimits = LibPackedAmounts.pack(limits);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, r);
    }

    function testSellNeedsPhysicalInventoryAndDiamondAllowance() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 10 ether, false, false);
        uint256 beforeSupply = IERC20(f.token).totalSupply();
        vm.expectRevert();
        _trade(f, false, 1 ether, false, false);
        assertEq(IERC20(f.token).totalSupply(), beforeSupply);
        vm.prank(alice);
        IERC20(f.token).approve(address(diamond), 0);
        vm.expectRevert();
        _trade(f, false, 1 ether, true, false);
        assertEq(IERC20(f.token).totalSupply(), beforeSupply);
    }

    function testZapDistributorRevocationAndAllowancesAreEnforced() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 10 ether, false, false);
        basketAdmin.setBasketDistributor(f.basketId, address(conversionZap), false);
        vm.prank(alice);
        vm.expectRevert();
        conversionZap.sell(f.poolId, 1 ether, alice, _request(f, false, false));
        basketAdmin.setBasketDistributor(f.basketId, address(conversionZap), true);
        vm.prank(alice);
        IERC20(f.token).approve(address(conversionZap), 0);
        vm.prank(alice);
        vm.expectRevert();
        conversionZap.sell(f.poolId, 1 ether, alice, _request(f, false, false));
    }

    function testCannotInitializeEarlyAddLiquidityOrReplayCallbacks() public {
        Fixture memory f = _fixture(false);
        PoolKey memory key = _key(f.token, address(assetA), address(conversionHook), 0, 1);
        vm.expectRevert();
        pm.initialize(key, uint160(1 << 96));
        vm.expectRevert();
        liquidityRouter.modifyLiquidity(f.key, ModifyLiquidityParams(-100, 100, 1 ether, bytes32(0)));
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionZap.unlockCallback("");
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionRouter.unlockCallback("");
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionHook.deliverBasketConversion(f.poolId, f.basketId, 1 ether, alice, new uint256[](2));
        vm.prank(address(diamond));
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionZap.deliverBasketConversion(f.poolId, f.basketId, 1 ether, alice, new uint256[](2));
    }

    function testDeadlinesBoundsAndDustRollback() public {
        Fixture memory f = _fixture(false);
        deal(address(assetA), address(conversionHook), 1 ether);
        deal(address(assetA), address(conversionZap), 1 ether);
        deal(address(assetA), address(diamond), IERC20(address(assetA)).balanceOf(address(diamond)) + 1 ether);
        BasketConversionRequest memory r = _request(f, true, false);
        r.limit = 1;
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionZap.buy(f.poolId, 10 ether, alice, r);
        assertEq(IERC20(f.token).totalSupply(), 0);
        r = _request(f, true, false);
        vm.warp(block.timestamp + 1);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionExpired.selector);
        conversionZap.buy(f.poolId, 10 ether, alice, r);
        _trade(f, true, 10 ether, false, false);
        assertEq(IERC20(address(assetA)).balanceOf(address(conversionHook)), 1 ether);
        vm.prank(alice);
        conversionZap.sell(f.poolId, 1 ether, alice, _request(f, false, false));
        assertEq(IERC20(address(assetA)).balanceOf(address(conversionZap)), 1 ether);
        _assertBacking(f);
    }

    function testRejectRecursiveRoutesAndUnauthorizedPresetChanges() public {
        Fixture memory f = _fixture(false);
        vm.prank(alice);
        vm.expectRevert();
        conversionHook.setPreset(f.poolId, true, f.routes);
        BasketConversionRequest memory r = _request(f, true, false);
        r.routes[0].pools[0].hooks = IHooks(address(conversionHook));
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        conversionZap.buy(f.poolId, 1 ether, alice, r);
        assertEq(IERC20(f.token).totalSupply(), 0);
    }

    function testImpairmentPauseAndMarketRetirementRejectConversion() public {
        Fixture memory f = _fixture(false);
        _trade(f, true, 10 ether, false, false);
        governance.pauseProtocolSwaps();
        vm.expectRevert();
        _trade(f, false, 1 ether, true, false);
        governance.unpauseProtocolSwaps();
        uint256 snapshot = vm.snapshotState();
        conversion.decommissionBasketConversionMarket(f.poolId);
        vm.expectRevert();
        _trade(f, true, 1 ether, false, false);
        vm.expectRevert(LibBasketConversion.ConversionUnavailable.selector);
        _trade(f, false, 1 ether, true, false);
        assertTrue(vm.revertToState(snapshot));
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(f.basketId, address(assetA));
        vm.expectRevert();
        _trade(f, false, 1 ether, true, false);
        vm.prank(alice);
        IStaticsBasketImpairment(address(diamond)).redeemImpaired(f.basketId, 1 ether, alice, LibPackedAmounts.zeros(2));
        assertEq(IERC20(f.token).balanceOf(alice), 9 ether);
    }

    function testConversionIsNotAnAmmAndQuarantineIsPoolLocal() public {
        Fixture memory a = _fixture(false);
        Fixture memory b = _fixture(true);
        assertFalse(IStaticsProtocolPools(address(diamond)).isProtocolPool(a.poolId));
        vm.expectRevert();
        IStaticsProtocolPools(address(diamond)).activateProtocolPoolPol(a.poolId);
        governance.quarantineProtocolPool(a.poolId);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionUnavailable.selector);
        conversionZap.buy(a.poolId, 1 ether, alice, _request(a, true, false));
        assertEq(IERC20(a.token).totalSupply(), 0);
        vm.expectRevert();
        _trade(a, true, 1 ether, false, false);
        _trade(b, true, 1 ether, false, false);
        governance.releaseProtocolPoolQuarantine(a.poolId);
        _trade(a, true, 1 ether, false, false);
    }

    function _arbitrage(bool premium) private {
        Fixture memory f = _fixture(false);
        vm.prank(alice);
        uint256 cost = conversionZap.buy(f.poolId, 1000 ether, alice, _request(f, true, false));
        uint256 price = premium ? cost / 500 : cost / 2000;
        IStaticsBasketMarkets.MarketParams memory p = IStaticsBasketMarkets.MarketParams(
            f.token,
            quoteToken,
            500,
            10,
            uint160(Math.sqrt(Math.mulDiv(price, 1 << 192, 1 ether))),
            1,
            block.timestamp,
            false
        );
        IStaticsBasketMarkets(address(diamond)).createBasketMarket{value: 1}(p);
        PoolKey memory secondary = _key(f.token, quoteToken, address(_localBasketHook), 500, 10);
        vm.prank(alice);
        liquidityRouter.modifyLiquidity(secondary, ModifyLiquidityParams(-887270, 887270, 1 ether, bytes32(0)));
        BasketConversionStep[] memory steps = _arbSteps(f, secondary, premium);
        _assertArbBounds(f, secondary, steps, premium);
        uint256 beforeQuote = IERC20(quoteToken).balanceOf(alice);
        uint256 beforeBasket = IERC20(f.token).balanceOf(alice);
        vm.prank(alice);
        IERC20(quoteToken).approve(address(conversionRouter), 0);
        vm.prank(alice);
        int256 profit = conversionRouter.execute(f.poolId, steps, 0, BasketConversionBounds(0, 1, 0, block.timestamp));
        assertGt(profit, 0);
        assertEq(IERC20(quoteToken).balanceOf(alice) - beforeQuote, uint256(profit));
        assertEq(IERC20(f.token).balanceOf(alice), beforeBasket);
        _assertBacking(f);
    }

    function _arbSteps(Fixture memory f, PoolKey memory secondary, bool premium)
        private
        view
        returns (BasketConversionStep[] memory steps)
    {
        steps = new BasketConversionStep[](2);
        BasketConversionStep memory convert = _step(
            f.key,
            premium ? quoteToken : f.token,
            premium ? int256(1 ether) : -int256(1 ether),
            abi.encode(_request(f, premium, false))
        );
        BasketConversionStep memory market =
            _step(secondary, premium ? f.token : quoteToken, premium ? -int256(1 ether) : int256(1 ether), "");
        steps[0] = premium ? convert : market;
        steps[1] = premium ? market : convert;
    }

    function _assertArbBounds(
        Fixture memory f,
        PoolKey memory secondary,
        BasketConversionStep[] memory steps,
        bool premium
    ) private {
        bytes32 state = keccak256(abi.encode(_conversionBooks(f), _poolBooks(secondary)));
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionRouter.execute(f.poolId, steps, 0, BasketConversionBounds(0, type(uint256).max, 0, block.timestamp));
        assertEq(keccak256(abi.encode(_conversionBooks(f), _poolBooks(secondary))), state);
        // Existing wallet approval must not fund the reverse, loss-making cycle.
        steps = _arbSteps(f, secondary, !premium);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionRouter.execute(f.poolId, steps, 0, BasketConversionBounds(0, 0, 0, block.timestamp));
        assertEq(keccak256(abi.encode(_conversionBooks(f), _poolBooks(secondary))), state);
    }

    function testMintSellArbitrageWithNoQuoteAllowance() public {
        _arbitrage(true);
    }

    function testBuyRedeemArbitrageWithNoQuoteAllowance() public {
        _arbitrage(false);
    }

    function testFuzzRoundTripMaintainsBacking(uint256 shares) public {
        Fixture memory f = _fixture(false);
        shares = bound(shares, 0.01 ether, 1000 ether);
        _trade(f, true, shares, false, false);
        _assertBacking(f);
        _trade(f, false, shares, true, false);
        assertEq(IERC20(f.token).totalSupply(), 0);
        _assertBacking(f);
    }
}
