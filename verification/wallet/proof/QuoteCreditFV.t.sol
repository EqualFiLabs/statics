// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {BasketCreditConversionFacet} from "../../src/facets/BasketCreditConversionFacet.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {BasketConversionRequest, BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {StaticsBasketConversionZap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CustodyFVAsset} from "./CustodyFV.t.sol";
import {QuoteManagerFV, ZapHostFV} from "./ZapFV.t.sol";

// Installs one exact-transfer quote constituent. The facet and zap entry
// points and their shared loan and custody libraries are production code.
// Governance and basket-market installation are fixture configuration.
contract QuoteCreditHostFV is ZapHostFV, LendingFacet, BasketCreditConversionFacet {
    function setTerms(bool chargesExtension) external {
        LibBasket.Basket storage b = LibBasket.basketStorage().baskets[0];
        b.ltvBps = 5000;
        b.originationFeeBps = 100;
        b.extensionFeeBps = chargesExtension ? 1000 : 0;
        b.loanDuration = 1 hours;
    }

    function impairQuote() external {
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        bs.baskets[0].status = IStaticsBasket.BasketStatus.ExitOnly;
        bs.impairedAssets[0] = 1;
    }

    function feeBook(address asset) external view returns (uint256) {
        return LibCustody.accountReserved(LibCustody.feeAccount(), asset);
    }
}

contract QuoteCreditFV is Test {
    uint256 private constant BASE = 128;
    uint256 private constant DONATION = 9;
    uint256 private constant PAYER_OPENING = 100;
    address private constant BORROWER = address(0xA121);
    address private constant PAYER = address(0xB121);
    QuoteCreditHostFV private host;
    CustodyFVAsset private quote;
    QuoteManagerFV private manager;
    StaticsBasketConversionZap private zap;
    StaticsBasketToken private token;
    PoolId private id;

    function setUp() public {
        vm.warp(100 hours);
        host = new QuoteCreditHostFV();
        quote = new CustodyFVAsset();
        manager = new QuoteManagerFV();
        zap = new StaticsBasketConversionZap(
            IPoolManager(address(manager)), IStaticsBasket(address(host)), address(this)
        );
        (id, token) = host.install(address(quote), address(manager), address(zap), address(this));
        host.setTerms(true);
        quote.mint(address(manager), 1000);
        quote.mint(address(this), BASE + 4 + DONATION);
        quote.approve(address(zap), BASE + 4);
        assert(zap.buy(id, BASE, BORROWER, _request(BASE + 4)) == BASE + 4);
        assert(quote.transfer(address(zap), DONATION));
        quote.mint(PAYER, PAYER_OPENING);
        vm.warp(124 hours);
    }

    function check_QuoteCreditRoundTrip(bool large) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.pathRoundTrip, (large)));
        assert(ok);
    }

    function check_QuoteCreditExtension(bool chargesFee) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.pathExtension, (chargesFee)));
        assert(ok);
    }

    function check_QuoteCreditRepayment(bool impaired) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.pathRepayment, (impaired)));
        assert(ok);
    }

    function pathRoundTrip(bool large) external {
        uint256 shares = large ? 62 : 24;
        uint256 principal = large ? 31 : 12;
        uint256 feeBook = host.feeBook(address(quote));
        uint256 loanId = _borrow(shares, principal);
        vm.prank(PAYER);
        quote.approve(address(zap), principal);
        vm.prank(PAYER);
        assert(host.repayWithQuote(id, loanId, _request(principal)) == principal);
        assert(quote.balanceOf(PAYER) == PAYER_OPENING - principal);
        assert(quote.balanceOf(BORROWER) == principal && token.lockedBalanceOf(BORROWER) == 0);
        assert(quote.allowance(PAYER, address(zap)) == 0);
        assert(host.outstandingPrincipal(0, address(quote)) == 0);
        host.assertBacking(address(quote), BASE - 1);
        assert(host.feeBook(address(quote)) == feeBook + 1);
        _assertInventory();
    }

    function pathExtension(bool chargesFee) external {
        host.setTerms(chargesFee);
        uint256 loanId = _borrow(24, 12);
        uint256 collateral = 23;
        uint256 maturity = host.loan(loanId).maturity;
        uint256 fee = chargesFee ? 2 : 0;
        uint256 openingFeeBook = host.feeBook(address(quote));
        vm.warp(maturity);
        vm.prank(BORROWER);
        quote.approve(address(zap), fee);
        vm.prank(BORROWER);
        assert(host.extendWithQuote(id, loanId, _request(fee)) == fee);
        IStaticsLending.LoanView memory current = host.loan(loanId);
        assert(current.borrower == BORROWER && current.maturity == maturity + 1 hours);
        assert(current.principals[0] == 12 && token.lockedBalanceOf(BORROWER) == collateral);
        assert(host.outstandingPrincipal(0, address(quote)) == 12);
        assert(quote.balanceOf(BORROWER) == 12 - fee && quote.allowance(BORROWER, address(zap)) == 0);
        assert(host.feeBook(address(quote)) == openingFeeBook + fee);
        host.assertBacking(address(quote), BASE - 1 - 12);
        _assertInventory();
    }

    function pathRepayment(bool impaired) external {
        uint256 loanId = _borrow(24, 12);
        uint256 sibling = _borrow(24, 12);
        if (impaired) host.impairQuote();
        uint256 cost = impaired ? 0 : 12;
        vm.prank(PAYER);
        quote.approve(address(zap), cost);
        vm.prank(PAYER);
        assert(host.repayWithQuote(id, loanId, _request(cost)) == cost);
        assert(host.outstandingPrincipal(0, address(quote)) == 12 && host.loan(sibling).principals[0] == 12);
        assert(token.lockedBalanceOf(BORROWER) == 23 && token.lockedBalanceOf(PAYER) == 0);
        assert(quote.balanceOf(PAYER) == PAYER_OPENING - cost);
        host.assertBacking(address(quote), BASE - 2 - 24 + cost);
        _assertInventory();
    }

    function test_SmallRoundTrip() public {
        check_QuoteCreditRoundTrip(false);
    }

    function test_LargeRoundTrip() public {
        check_QuoteCreditRoundTrip(true);
    }

    function test_ExtensionWithFee() public {
        check_QuoteCreditExtension(true);
    }

    function test_ExtensionWithoutFee() public {
        check_QuoteCreditExtension(false);
    }

    function test_HealthyRepaymentPreservesSibling() public {
        check_QuoteCreditRepayment(false);
    }

    function test_ImpairedRepaymentPreservesSibling() public {
        check_QuoteCreditRepayment(true);
    }

    function _borrow(uint256 shares, uint256 principal) private returns (uint256 loanId) {
        uint256 quoteBefore = quote.balanceOf(BORROWER);
        vm.prank(BORROWER);
        (uint256 opened, uint256 received) = host.borrowToQuote(id, shares, _request(principal));
        assert(received == principal && quote.balanceOf(BORROWER) == quoteBefore + principal);
        assert(host.loan(opened).principals[0] == principal);
        _assertInventory();
        return opened;
    }

    function _assertInventory() private view {
        assert(quote.balanceOf(address(zap)) == DONATION && quote.balanceOf(address(manager)) == 1000);
        assert(token.balanceOf(address(zap)) == 0 && token.allowance(BORROWER, address(zap)) == 0);
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        assert(inbound == 0 && outbound == 0);
    }

    function _request(uint256 limit) private view returns (BasketConversionRequest memory request) {
        assert(limit <= type(uint8).max);
        request.limit = limit;
        request.deadline = 1000 hours;
        request.routeLimits = abi.encodePacked(bytes1(0x01), uint8(limit));
        request.routes = new BasketConversionRoute[](1);
        request.routes[0].currencies = new address[](1);
        request.routes[0].currencies[0] = address(quote);
    }
}
