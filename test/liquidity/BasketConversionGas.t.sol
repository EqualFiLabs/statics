// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsBasketCreditConversion} from "../../src/interfaces/IStaticsBasketCreditConversion.sol";
import {BasketConversionRequest, BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {BasketConversionStep, BasketConversionBounds} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";

/// @dev Run with `forge test --offline --match-path test/liquidity/BasketConversionGas.t.sol -vv`.
/// Measurements bracket the wallet call, excluding scenario setup and verification.
contract BasketConversionGasTest is BasketConversionTestBase {
    uint256 private constant SHARES = 5 ether;
    PoolId private poolId;
    uint256 private basketId;
    PoolKey private key;
    address private basketToken;
    IStaticsBasketCreditConversion private credit;
    uint256 private activeLoanId;
    uint256 private activeLoanMaturity;
    uint256 private startingShares;

    function setUp() public override {
        super.setUp();
        // Two v4 swap routes and one zero-hop quote constituent.
        Fixture memory f = _fixture(true);
        poolId = f.poolId;
        basketId = f.basketId;
        key = f.key;
        basketToken = f.token;
        credit = IStaticsBasketCreditConversion(address(diamond));
        vm.startPrank(alice);
        conversionZap.buy(f.poolId, 100 ether, alice, _request(f, true, false));
        (activeLoanId,) = lending.borrow(_conversionDraw(f, 10 ether), alice);
        vm.stopPrank();
        startingShares = IERC20(f.token).balanceOf(alice);
        activeLoanMaturity = lending.loan(activeLoanId).maturity;
    }

    function testGasZapBuy() public {
        Fixture memory f = _scenario();
        BasketConversionRequest memory request = _request(f, true, false);
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        uint256 spent = conversionZap.buy(f.poolId, SHARES, alice, request);
        emit log_named_uint("zap buy", beforeCall - gasleft());
        assertGt(spent, 0);
        assertEq(IERC20(f.token).balanceOf(alice), startingShares + SHARES);
    }

    function testGasZapSell() public {
        Fixture memory f = _scenario();
        BasketConversionRequest memory request = _request(f, false, false);
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        uint256 received = conversionZap.sell(f.poolId, SHARES, alice, request);
        emit log_named_uint("zap sell", beforeCall - gasleft());
        assertGt(received, 0);
        assertEq(IERC20(f.token).balanceOf(alice), startingShares - SHARES);
    }

    function testGasRouterBuy() public {
        _measureRouter(true);
    }

    function testGasRouterPrefundedSell() public {
        _measureRouter(false);
    }

    function _measureRouter(bool buying) private {
        Fixture memory f = _scenario();
        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] = _step(
            f.key,
            buying ? quoteToken : f.token,
            buying ? int256(SHARES) : -int256(SHARES),
            abi.encode(_request(f, buying, false))
        );
        BasketConversionBounds memory bounds =
            BasketConversionBounds(1_000_000 ether, 0, buying ? SHARES : 0, block.timestamp);
        uint256 prefund = buying ? 0 : SHARES;
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        int256 quoteDelta = conversionRouter.execute(f.poolId, steps, prefund, bounds);
        uint256 used = beforeCall - gasleft();
        emit log_named_uint(buying ? "router buy" : "router prefunded sell", used);
        if (buying) {
            assertLt(quoteDelta, 0);
            assertEq(IERC20(f.token).balanceOf(alice), startingShares + SHARES);
        } else {
            assertGt(quoteDelta, 0);
            assertEq(IERC20(f.token).balanceOf(alice), startingShares - SHARES);
        }
    }

    function testGasBorrowToQuote() public {
        Fixture memory f = _scenario();
        BasketConversionRequest memory request = _request(f, false, false);
        IStaticsLending.Draw memory draw = _conversionDraw(f, SHARES);
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        (uint256 id, uint256 received) = credit.borrowToQuote(f.poolId, draw, request);
        emit log_named_uint("borrow to quote", beforeCall - gasleft());
        assertGt(received, 0);
        assertEq(lending.loan(id).borrower, alice);
    }

    function testGasRepayWithQuote() public {
        Fixture memory f = _scenario();
        BasketConversionRequest memory request = _request(f, true, false);
        uint256 id = activeLoanId;
        bytes memory payment = LibPackedAmounts.pack(lending.loan(id).principals);
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        uint256 spent = credit.repayWithQuote(f.poolId, id, payment, request);
        emit log_named_uint("repay with quote", beforeCall - gasleft());
        assertGt(spent, 0);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
    }

    function testGasExtendWithQuote() public {
        Fixture memory f = _scenario();
        BasketConversionRequest memory request = _request(f, true, false);
        uint256 id = activeLoanId;
        vm.prank(alice);
        uint256 beforeCall = gasleft();
        uint256 spent = credit.extendWithQuote(f.poolId, id, request);
        emit log_named_uint("extend with quote", beforeCall - gasleft());
        assertGt(spent, 0);
        assertGt(lending.loan(id).maturity, activeLoanMaturity);
    }

    function _scenario() private view returns (Fixture memory f) {
        f.poolId = poolId;
        f.basketId = basketId;
        f.key = key;
        f.token = basketToken;
        f.routes = new BasketConversionRoute[](3);
        f.routes[0] = _route(quoteToken, address(assetA));
        f.routes[1] = _route(quoteToken, address(assetB));
        f.routes[2] = _route(quoteToken, quoteToken);
    }
}
