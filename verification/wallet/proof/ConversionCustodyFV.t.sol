// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {BasketConversionRequest, BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {StaticsBasketConversionZap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CustodyFVAsset} from "./CustodyFV.t.sol";
import {QuoteManagerFV, ZapHostFV} from "./ZapFV.t.sol";

/// @dev Exercises the production zap and facets with one direct-quote constituent.
/// The fixture models exact manager transfers with no dependence on market prices.
contract ConversionCustodyFV is Test {
    uint256 private constant OPEN = 100 hours;
    uint256 private constant BASE = 128;
    uint256 private constant FEE = 4;
    uint256 private constant DONATION = 9;
    address private constant HOLDER = address(0xA111);
    address private constant TRADER = address(0xB111);
    address private constant RECEIVER = address(0xC111);
    address private constant ROUTER = address(0x42042);

    CustodyFVAsset private quote;
    ZapHostFV private host;
    StaticsBasketConversionZap private zap;
    QuoteManagerFV private manager;
    StaticsBasketToken private token;
    PoolId private id;

    function setUp() public {
        vm.warp(OPEN);
        quote = new CustodyFVAsset();
        host = new ZapHostFV();
        manager = new QuoteManagerFV();
        zap = new StaticsBasketConversionZap(
            IPoolManager(address(manager)), IStaticsBasket(address(host)), address(this)
        );
        (id, token) = host.install(address(quote), address(manager), address(zap), address(this));
        quote.mint(address(manager), 1000);
        quote.mint(address(this), 1000 + BASE + FEE + DONATION);
        quote.approve(address(zap), BASE + FEE);
        assert(zap.buy(id, BASE, HOLDER, _request(BASE + FEE)) == BASE + FEE);
        assert(quote.transfer(address(zap), DONATION));
        vm.warp(OPEN + 24 hours);
    }

    function check_CompactRoundTrip(bool large) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_CompactRoundTrip, (large ? 64 : 32)));
        assert(reached);
    }

    function check_CompactLateFailureAndRetry(bool buying) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_CompactLateFailureAndRetry, (buying)));
        assert(reached);
    }

    function path_CompactRoundTrip(uint256 shares) external {
        _buy(shares);
        _sell(shares);
        _terminalRoundTrip(shares);
    }

    function path_CompactLateFailureAndRetry(bool buying) external {
        uint256 shares = 64;
        if (buying) {
            uint256 exactCost = shares + FEE;
            quote.approve(address(zap), exactCost);
            BasketConversionRequest memory request = _request(exactCost);
            request.limit = exactCost - 1;
            (bool ok, bytes memory result) = address(zap).call(abi.encodeCall(zap.buy, (id, shares, TRADER, request)));
            _assertBound(ok, result);
            _assertEndpoint(0, 0, BASE + FEE);
            assert(quote.balanceOf(address(this)) == 1000);
            assert(quote.allowance(address(this), address(zap)) == exactCost);
            assert(token.allowance(TRADER, address(zap)) == 0);
        } else {
            _buy(shares);
            vm.prank(TRADER);
            token.approve(address(zap), shares);
            BasketConversionRequest memory request = _request(shares - FEE);
            request.limit = shares - FEE + 1;
            vm.prank(TRADER);
            (bool ok, bytes memory result) =
                address(zap).call(abi.encodeCall(zap.sell, (id, shares, RECEIVER, request)));
            _assertBound(ok, result);
            _assertBought(shares);
            assert(token.allowance(TRADER, address(zap)) == shares);
        }

        if (buying) _buy(shares);
        _sell(shares);
        _terminalRoundTrip(shares);
    }

    function testReachabilityCompactSmallRoundTrip() public {
        check_CompactRoundTrip(false);
    }

    function testReachabilityCompactLargeRoundTrip() public {
        check_CompactRoundTrip(true);
    }

    function testReachabilityCompactLateBuyFailureAndRetry() public {
        check_CompactLateFailureAndRetry(true);
    }

    function testReachabilityCompactLateSellFailureAndRetry() public {
        check_CompactLateFailureAndRetry(false);
    }

    function _buy(uint256 shares) private {
        uint256 cost = shares + FEE;
        quote.approve(address(zap), cost);
        assert(zap.buy(id, shares, TRADER, _request(cost)) == cost);
        _assertBought(shares);
    }

    function _sell(uint256 shares) private {
        vm.prank(TRADER);
        token.approve(address(zap), shares);
        vm.prank(TRADER);
        assert(zap.sell(id, shares, RECEIVER, _request(shares - FEE)) == shares - FEE);
        assert(token.allowance(TRADER, address(zap)) == 0);
        assert(quote.balanceOf(RECEIVER) == shares - FEE && quote.balanceOf(TRADER) == 0);
        assert(quote.balanceOf(address(this)) + quote.balanceOf(RECEIVER) + 2 * FEE == 1000);
    }

    function _assertBought(uint256 shares) private view {
        _assertEndpoint(shares, FEE / 2, BASE + shares + 2 * FEE);
        assert(quote.allowance(address(this), address(zap)) == 0);
        assert(quote.balanceOf(address(this)) + shares + FEE == 1000);
        assert(quote.balanceOf(RECEIVER) == 0);
        (uint256 mature, uint256 pending,,) = token.rewardLedger().walletEligibility(TRADER);
        assert(mature == 0 && pending == shares);
    }

    function _terminalRoundTrip(uint256 shares) private {
        _assertEndpoint(0, FEE, BASE + 3 * FEE);
        (uint256 mature, uint256 pending,,) = token.rewardLedger().walletEligibility(TRADER);
        assert(mature == 0 && pending == 0);
        assert(host.claimBasketHolderRewardFor(0, HOLDER, address(quote)) == FEE);
        assert(quote.balanceOf(HOLDER) == FEE);
        _assertEndpoint(0, 0, BASE + 2 * FEE);
        _rejectReplayedCallbacks(shares);
        _assertEndpoint(0, 0, BASE + 2 * FEE);
    }

    function _rejectReplayedCallbacks(uint256 shares) private {
        bytes memory data = abi.encode(id, false, shares, TRADER, RECEIVER, _request(shares - FEE));
        vm.prank(address(manager));
        (bool authorized, bytes memory reason) = address(zap).call(abi.encodeCall(zap.unlockCallback, (data)));
        assert(!authorized && bytes4(reason) == LibBasketConversion.UnauthorizedConversionCallback.selector);

        uint256[] memory amounts = new uint256[](1);
        amounts[0] = shares + FEE;
        vm.prank(address(host));
        (authorized, reason) =
            address(zap).call(abi.encodeCall(zap.deliverBasketConversion, (id, 0, shares, TRADER, amounts)));
        assert(!authorized && bytes4(reason) == LibBasketConversion.UnauthorizedConversionCallback.selector);
    }

    function _assertEndpoint(uint256 traderShares, uint256 holderRewards, uint256 diamondQuote) private view {
        assert(token.totalSupply() == BASE + traderShares);
        assert(token.balanceOf(HOLDER) == BASE && token.balanceOf(TRADER) == traderShares);
        assert(token.balanceOf(address(zap)) == 0 && token.balanceOf(address(manager)) == 0);
        assert(token.balanceOf(address(host)) == 0 && token.balanceOf(ROUTER) == 0);
        assert(quote.balanceOf(address(zap)) == DONATION && quote.balanceOf(address(manager)) == 1000);
        assert(quote.balanceOf(address(host)) == diamondQuote && quote.balanceOf(ROUTER) == 0);
        assert(
            quote.allowance(address(zap), address(host)) == 0 && quote.allowance(address(zap), address(manager)) == 0
        );
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        assert(inbound == 0 && outbound == 0);
        host.assertBacking(address(quote), BASE + traderShares);
        assert(host.basketHolderRewardReserve(0, address(quote)) == holderRewards);
        assert(host.basketHolderEarned(0, HOLDER, address(quote)) == holderRewards);
        IStaticsBasketRewardLedger ledger = token.rewardLedger();
        assert(ledger.effectiveEligibleShares() == BASE);
        assert(ledger.isExcluded(address(zap)) && ledger.isExcluded(address(manager)));
        assert(ledger.isExcluded(address(host)) && ledger.isExcluded(ROUTER));
        assert(ledger.isExcluded(address(this)));
    }

    function _request(uint256 limit) private view returns (BasketConversionRequest memory request) {
        assert(limit <= type(uint8).max);
        request.limit = limit;
        request.deadline = OPEN + 48 hours;
        request.routeLimits = abi.encodePacked(bytes1(0x01), uint8(limit));
        request.routes = new BasketConversionRoute[](1);
        request.routes[0].currencies = new address[](1);
        request.routes[0].currencies[0] = address(quote);
    }

    function _assertBound(bool ok, bytes memory result) private pure {
        assert(!ok && bytes4(result) == LibBasketConversion.ConversionBound.selector);
    }
}
