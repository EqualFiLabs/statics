// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLending} from "../../src/libraries/LibLending.sol";
import {IStaticsBasketErrors} from "../../src/interfaces/IStaticsBasketErrors.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {TransientStateLibrary} from "@uniswap/v4-core/src/libraries/TransientStateLibrary.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {LibBasketCreditMarket} from "../../src/libraries/LibBasketCreditMarket.sol";
import {IStaticsBasketCreditConversion} from "../../src/interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsBasketCreditZap} from "../../src/interfaces/IStaticsBasketCreditZap.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {BasketConversionRoute, BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {LibGovernance} from "../../src/libraries/LibGovernance.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20, MockRevertingERC20, MockSenderExtraFeeERC20} from "../mocks/MockERC20.sol";

contract BasketCreditConversionTest is BasketConversionTestBase {
    using TransientStateLibrary for IPoolManager;

    IStaticsBasketCreditConversion private credit;
    address private payer;

    function setUp() public override {
        super.setUp();
        credit = IStaticsBasketCreditConversion(address(diamond));
        payer = makeAddr("credit payer");
    }

    function testSelectiveZeroHopDrawIncreaseExtendAndPartialRepayment() public {
        Fixture memory f = _fundedFixture(true);
        uint256 gross = 0.01 ether;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(f.basketId, false, 0, _singleAmount(3, 2, gross), 100 ether, "");
        BasketConversionRequest memory sell = _selectiveRequest(f, 2, false);
        sell.limit = 0.0099 ether;
        vm.prank(alice);
        (uint256 loanId, uint256 quoteOut) = credit.borrowToQuote(f.poolId, draw, sell);
        assertEq(loanId, 0);
        assertEq(quoteOut, sell.limit);
        uint40 maturity = lending.loan(loanId).maturity;
        draw.increase = true;
        draw.loanId = loanId;
        vm.prank(alice);
        (uint256 extendedId, uint256 secondOut) = credit.borrowToQuote(f.poolId, draw, sell);
        assertEq(extendedId, loanId);
        assertEq(secondOut, quoteOut);
        assertEq(lending.loan(loanId).maturity, maturity);
        assertEq(lending.outstandingPrincipal(f.basketId, quoteToken), 2 * gross);
        assertEq(lending.outstandingPrincipal(f.basketId, address(assetA)), 0);
        _checkSelectivePayments(f, loanId, gross, maturity);
        _assertCreditBacking(f);
    }

    function testZapDrawRejectsMalformedGrossAmounts() public {
        Fixture memory f = _fundedFixture(true);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(f.basketId, false, 0, hex"01", 100 ether, "");
        BasketConversionRequest memory sell = _selectiveRequest(f, 2, false);
        vm.prank(alice);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        credit.borrowToQuote(f.poolId, draw, sell);
        _assertLoanClosed(0);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
    }

    function _checkSelectivePayments(Fixture memory f, uint256 loanId, uint256 gross, uint40 maturity) private {
        _approvePayer(quoteToken, payer, 1 ether);
        BasketConversionRequest memory buy = _selectiveRequest(f, 2, true);
        vm.prank(payer);
        assertEq(credit.repayWithQuote(f.poolId, loanId, _singleAmount(3, 2, gross / 2), buy), gross / 2);
        uint256 remaining = 2 * gross - gross / 2;
        assertEq(lending.outstandingPrincipal(f.basketId, quoteToken), remaining);
        assertGt(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
        vm.prank(alice);
        assertGt(credit.extendWithQuote(f.poolId, loanId, buy), 0);
        assertGt(lending.loan(loanId).maturity, maturity);
        vm.prank(payer);
        assertEq(credit.repayWithQuote(f.poolId, loanId, _singleAmount(3, 2, remaining), buy), remaining);
        _assertLoanClosed(loanId);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
    }

    function testSelectiveRouteUsesAnUnselectedHealthyIntermediateAndRollsBackSkippedLimitFailure() public {
        _seedUnderlying(address(assetB), address(assetA));
        Fixture memory f = _fundedFixture(true);
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(f.basketId, false, 0, _singleAmount(3, 1, 0.01 ether), 100 ether, "");
        BasketConversionRequest memory sell = _selectiveRequest(f, 1, false);
        sell.routes[1] = _twoHops(quoteToken, address(assetA), address(assetB));
        sell.routeLimits = _singleAmount(3, 0, 1);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        credit.borrowToQuote(f.poolId, draw, sell);
        assertEq(lending.outstandingPrincipal(f.basketId, address(assetB)), 0);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);

        sell.routeLimits = LibPackedAmounts.zeros(3);
        vm.prank(alice);
        (uint256 loanId, uint256 amount) = credit.borrowToQuote(f.poolId, draw, sell);
        assertEq(loanId, 0);
        assertGt(amount, 0);
        assertEq(lending.outstandingPrincipal(f.basketId, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(f.basketId, address(assetB)), 0.01 ether);
        _assertCreditBacking(f);
    }

    function _selectiveRequest(Fixture memory f, uint256 selected, bool buying)
        private
        view
        returns (BasketConversionRequest memory request)
    {
        request = _request(f, buying, false);
        uint256 length = f.routes.length;
        request.routes = new BasketConversionRoute[](length);
        request.routes[selected] = f.routes[selected];
        request.routeLimits = _singleAmount(length, selected, request.limit);
    }

    function _singleAmount(uint256 length, uint256 index, uint256 amount) private pure returns (bytes memory) {
        uint256[] memory amounts = new uint256[](length);
        amounts[index] = amount;
        return LibPackedAmounts.pack(amounts);
    }

    function testBorrowExtendAndThirdPartyRepayWithQuoteConstituent() public {
        Fixture memory f = _fundedFixture(true);
        basketAdmin.setBasketDistributor(f.basketId, address(conversionZap), false);
        vm.startPrank(alice);
        IERC20(f.token).approve(address(conversionZap), 0);
        IERC20(f.token).approve(address(diamond), 0);
        IERC20(quoteToken).approve(address(conversionZap), 0);
        vm.stopPrank();

        IStaticsLending.BorrowQuote memory quoted = lending.quoteBorrow(alice, _conversionDraw(f, 10 ether));
        uint256 aliceBefore = IERC20(quoteToken).balanceOf(alice);
        vm.prank(alice);
        (uint256 loanId, uint256 received) =
            credit.borrowToQuote(f.poolId, _conversionDraw(f, 10 ether), _request(f, false, false));
        assertGt(received, quoted.net[2]);
        assertEq(IERC20(quoteToken).balanceOf(alice) - aliceBefore, received);
        IStaticsLending.LoanView memory loanBefore = lending.loan(loanId);
        assertEq(loanBefore.principals, quoted.principals);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), quoted.resultingLockedShares);
        _assertCreditBacking(f);

        _extendAndCheck(f, loanId, loanBefore);
        _thirdPartyRepay(f, loanId, quoted.principals[2]);
        _assertCreditBacking(f);
    }

    function _extendAndCheck(Fixture memory f, uint256 loanId, IStaticsLending.LoanView memory loanBefore) private {
        _approvePayer(quoteToken, alice, 1 ether);
        (address[] memory assets, uint256[] memory fees) = lending.quoteExtension(loanId);
        uint256[] memory vaultBefore = _vaults(f, assets);
        uint256 aliceBefore = IERC20(quoteToken).balanceOf(alice);
        vm.prank(alice);
        uint256 extensionCost = credit.extendWithQuote(f.poolId, loanId, _request(f, true, false));
        assertGt(extensionCost, fees[2]);
        assertEq(aliceBefore - IERC20(quoteToken).balanceOf(alice), extensionCost);
        assertEq(IERC20(quoteToken).allowance(alice, address(conversionZap)), 1 ether - extensionCost);
        assertEq(_vaults(f, assets), vaultBefore);
        IStaticsLending.LoanView memory loanAfter = lending.loan(loanId);
        assertEq(loanAfter.maturity, loanBefore.maturity + 30 days);
        assertEq(loanAfter.principals, loanBefore.principals);
    }

    function _thirdPartyRepay(Fixture memory f, uint256 loanId, uint256 quotePrincipal) private {
        _approvePayer(quoteToken, payer, 1 ether);
        uint256 payerBefore = IERC20(quoteToken).balanceOf(payer);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        uint256 repaid = credit.repayWithQuote(f.poolId, loanId, payment, _request(f, true, false));
        assertGt(repaid, quotePrincipal);
        assertEq(payerBefore - IERC20(quoteToken).balanceOf(payer), repaid);
        assertEq(IERC20(quoteToken).allowance(payer, address(conversionZap)), 1 ether - repaid);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(f.token).balanceOf(payer), 0);
        _assertLoanClosed(loanId);
    }

    function testFuzzBorrowQuoteRepayDirectAndRepayQuoteFromDifferentWallet(uint256 shares) public {
        Fixture memory f = _fundedFixture(true);
        shares = bound(shares, 1e15, 15 ether);
        vm.prank(alice);
        (uint256 first,) = credit.borrowToQuote(f.poolId, _conversionDraw(f, shares), _request(f, false, false));
        vm.prank(alice);
        (uint256 second,) = lending.borrow(_conversionDraw(f, shares), alice);
        IStaticsLending.LoanView memory secondBefore = lending.loan(second);
        uint256 remainingLocked = lending.quoteRecovery(second).burnShares;
        uint256 exact = (secondBefore.principals[0] * 10_000 + 9_499) / 9_500;
        remainingLocked = (exact * 1_000 > remainingLocked) ? exact * 1_000 : remainingLocked;
        _payDirect(first, payer);
        _assertLoanClosed(first);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), remainingLocked);
        assertEq(keccak256(abi.encode(lending.loan(second))), keccak256(abi.encode(secondBefore)));
        _approvePayer(quoteToken, payer, 1 ether);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(second).principals);
        vm.prank(payer);
        credit.repayWithQuote(f.poolId, second, payment, _request(f, true, false));
        _assertLoanClosed(second);
        _assertCreditBacking(f);
    }

    function testQuoteOnlyBasketExactLimitsAndZapFloat() public {
        address[] memory assets = new address[](1);
        assets[0] = quoteToken;
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        _mintShares(f);
        MockERC20(quoteToken).mint(address(conversionZap), 1 ether);
        IStaticsLending.BorrowQuote memory terms = lending.quoteBorrow(alice, _conversionDraw(f, 15 ether));
        uint256 expected = terms.net[0];
        BasketConversionRequest memory sell = _request(f, false, false);
        sell.limit = expected;
        sell.routeLimits = _uniformRouteLimits(1, expected);
        vm.prank(alice);
        (uint256 loanId, uint256 received) = credit.borrowToQuote(f.poolId, _conversionDraw(f, 15 ether), sell);
        assertEq(received, expected);
        assertEq(IERC20(quoteToken).balanceOf(address(conversionZap)), 1 ether);
        uint256 expectedFee;
        {
            (, uint256[] memory fees) = lending.quoteExtension(loanId);
            expectedFee = fees[0];
        }
        BasketConversionRequest memory buy = _request(f, true, false);
        buy.limit = expectedFee;
        buy.routeLimits = _uniformRouteLimits(1, expectedFee);
        _approvePayer(quoteToken, alice, terms.principals[0] + expectedFee);
        uint256 managerBalance = IERC20(quoteToken).balanceOf(address(pm));
        vm.prank(alice);
        assertEq(credit.extendWithQuote(f.poolId, loanId, buy), expectedFee);
        buy.limit = terms.principals[0];
        buy.routeLimits = _uniformRouteLimits(1, terms.principals[0]);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(alice);
        assertEq(credit.repayWithQuote(f.poolId, loanId, payment, buy), terms.principals[0]);
        assertEq(IERC20(quoteToken).balanceOf(address(pm)), managerBalance);
        assertEq(IERC20(quoteToken).balanceOf(address(conversionZap)), 1 ether);
        assertEq(IERC20(quoteToken).allowance(alice, address(conversionZap)), 0);
        _assertCreditBacking(f);
    }

    function testBoundsFailuresPreserveLoanBalancesAndPoolStates() public {
        Fixture memory f = _fundedFixture(true);
        BasketConversionRequest memory sell = _request(f, false, false);
        sell.limit = type(uint256).max;
        bytes32 beforeBooks = _conversionBooks(f);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        credit.borrowToQuote(f.poolId, _conversionDraw(f, 10 ether), sell);
        assertEq(_conversionBooks(f), beforeBooks);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);

        vm.prank(alice);
        (uint256 loanId,) = credit.borrowToQuote(f.poolId, _conversionDraw(f, 10 ether), _request(f, false, false));
        IStaticsLending.LoanView memory stored = lending.loan(loanId);
        _approvePayer(quoteToken, payer, 1 ether);

        BasketConversionRequest memory buy = _request(f, true, false);
        buy.routeLimits = LibPackedAmounts.zeros(f.routes.length);
        beforeBooks = _conversionBooks(f);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        assertEq(_conversionBooks(f), beforeBooks);
        assertEq(keccak256(abi.encode(lending.loan(loanId))), keccak256(abi.encode(stored)));

        buy = _request(f, true, false);
        buy.limit = 0;
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        credit.extendWithQuote(f.poolId, loanId, buy);
        assertEq(_conversionBooks(f), beforeBooks);
        assertEq(keccak256(abi.encode(lending.loan(loanId))), keccak256(abi.encode(stored)));
        _assertCreditBacking(f);
    }

    function testInsufficientRouteLiquidityRollsBackBeforeLoanClose() public {
        Fixture memory f = _fundedFixture(false);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        BasketConversionRequest memory buy = _request(f, true, false);
        PoolKey memory emptyPool = _key(quoteToken, address(assetA), address(0), 500, 10);
        pm.initialize(emptyPool, uint160(1 << 96));
        buy.routes[0].pools[0] = emptyPool;

        bytes32 beforeBooks = _conversionBooks(f);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        assertEq(_conversionBooks(f), beforeBooks);
        assertGt(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);

        _payDirect(loanId, payer);
        _assertLoanClosed(loanId);
    }

    function testQuoteBorrowAndExtensionSplitConstituentRevenue() public {
        Fixture memory f = _fundedFixture(true);
        address[] memory rewardAssets = new address[](1);
        rewardAssets[0] = address(assetA);
        stakingAsset.mint(bob, 1 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 1 ether);
        uint256 positionId = globalRewards.createAndStake(1 ether, bob, rewardAssets);
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);

        uint256 holderBefore = holderRewards.basketHolderRewardReserve(f.basketId, address(assetA));
        uint256 treasuryBefore = globalRewards.treasuryAccrued(address(assetA));
        vm.prank(alice);
        (uint256 loanId,) = credit.borrowToQuote(f.poolId, _conversionDraw(f, 5 ether), _request(f, false, false));
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, address(assetA)) - holderBefore, 0.000021375 ether);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, 0.00000475 ether);
        assertEq(globalRewards.pendingRewards(positionId, rewardAssets)[0], 0.000021375 ether);

        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        holderBefore = holderRewards.basketHolderRewardReserve(f.basketId, address(assetA));
        treasuryBefore = globalRewards.treasuryAccrued(address(assetA));
        vm.prank(alice);
        credit.extendWithQuote(f.poolId, loanId, _request(f, true, false));
        uint256 rewardShare = fees[0] * 4_500 / 10_000;
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, address(assetA)) - holderBefore, rewardShare);
        assertEq(globalRewards.pendingRewards(positionId, rewardAssets)[0], 0.000021375 ether + rewardShare);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, fees[0] - 2 * rewardShare);
        _assertCreditBacking(f);
    }

    function testQuoteExtensionCreditsTreasuryAndKeepsBasketReservation() public {
        Fixture memory f = _fundedFixture(true);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        (address[] memory assets, uint256[] memory fees) = lending.quoteExtension(loanId);
        address asset = assets[0];
        uint256 treasuryBefore = globalRewards.treasuryAccrued(asset);
        bytes32 vaultAccount = custody.basketCustodyAccount(f.basketId);
        uint256 reservedBefore = custody.reservedByAccount(vaultAccount, asset);
        vm.prank(alice);
        credit.extendWithQuote(f.poolId, loanId, _request(f, true, false));
        assertEq(globalRewards.treasuryAccrued(asset), treasuryBefore + fees[0]);
        assertEq(custody.reservedByAccount(vaultAccount, asset), reservedBefore);
        _assertCreditBacking(f);
    }

    function testMarketMismatchPauseRetirementAndDirectExit() public {
        Fixture memory f = _fundedFixture(false);
        Fixture memory sibling = _fixture(false);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        BasketConversionRequest memory buy = _request(f, true, false);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                LibBasketCreditMarket.CreditMarketMismatch.selector, sibling.poolId, f.basketId, sibling.basketId
            )
        );
        credit.repayWithQuote(sibling.poolId, loanId, payment, buy);

        governance.pauseProtocolSwaps();
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionUnavailable.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        governance.unpauseProtocolSwaps();
        conversion.decommissionBasketConversionMarket(f.poolId);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionUnavailable.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        _payDirect(loanId, payer);
        _assertLoanClosed(loanId);
        _assertCreditBacking(f);
    }

    function testQuarantinedAndExpiredLoanCanRepayButCannotExtend() public {
        Fixture memory f = _fundedFixture(false);
        _approvePayer(quoteToken, payer, 1 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        governance.setGuardian(address(this));
        governance.quarantineBasket(f.basketId);
        uint40 maturity = lending.loan(loanId).maturity;
        vm.warp(uint256(maturity) + 1);
        BasketConversionRequest memory buy = _request(f, true, false);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanExpired.selector, loanId, maturity));
        credit.extendWithQuote(f.poolId, loanId, buy);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        _assertLoanClosed(loanId);
        _assertCreditBacking(f);
    }

    function testExtensionAuthorizationDeadlineAndPause() public {
        Fixture memory f = _fundedFixture(false);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        BasketConversionRequest memory buy = _request(f, true, false);
        vm.prank(payer);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, loanId, payer));
        credit.extendWithQuote(f.poolId, loanId, buy);

        vm.warp(block.timestamp + 1);
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.ConversionExpired.selector);
        credit.extendWithQuote(f.poolId, loanId, buy);
        buy.deadline = block.timestamp;
        governance.pause(LibGovernance.PAUSE_EXTEND);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(IStaticsBasketErrors.ActionPaused.selector, LibGovernance.PAUSE_EXTEND));
        credit.extendWithQuote(f.poolId, loanId, buy);
    }

    function testImpairmentUsesHealthyLegAndRejectsImpairedIntermediate() public {
        MockRevertingERC20 impaired = new MockRevertingERC20();
        _seedUnderlying(address(impaired), quoteToken);
        _seedUnderlying(address(assetA), address(impaired));
        address[] memory assets = new address[](2);
        assets[0] = address(impaired);
        assets[1] = address(assetA);
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        _mintShares(f);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(f.basketId, address(impaired));
        impaired.setTransfersRevert(true);
        uint256 impairedVault = baskets.vaultBalance(f.basketId, address(impaired));
        uint256 impairedBalance = impaired.balanceOf(address(diamond));
        _approvePayer(quoteToken, payer, 1 ether);

        BasketConversionRequest memory buy = _request(f, true, false);
        uint256[] memory limits = new uint256[](2);
        limits[1] = 1 ether;
        buy.routeLimits = LibPackedAmounts.pack(limits);
        buy.routes[0] = BasketConversionRoute(new address[](0), new PoolKey[](0), new bytes[](0));
        buy.routes[1] = _twoHops(quoteToken, address(impaired), address(assetA));
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);

        buy.routes[1] = _route(quoteToken, address(assetA));
        vm.prank(payer);
        assertGt(credit.repayWithQuote(f.poolId, loanId, payment, buy), 0);
        assertEq(impaired.balanceOf(address(diamond)), impairedBalance);
        assertEq(baskets.vaultBalance(f.basketId, address(impaired)), impairedVault);
        assertEq(lending.outstandingPrincipal(f.basketId, address(impaired)), 0);
        _assertLoanClosed(loanId);
        _assertCreditBacking(f);
    }

    function testImpairedQuoteCannotBuyHealthyPrincipal() public {
        Fixture memory f = _fundedFixture(true);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(f.basketId, quoteToken);
        BasketConversionRequest memory buy = _request(f, true, false);
        uint256[] memory limits = new uint256[](3);
        limits[0] = 1 ether;
        limits[1] = 1 ether;
        buy.routeLimits = LibPackedAmounts.pack(limits);
        buy.routes[2] = BasketConversionRoute(new address[](0), new PoolKey[](0), new bytes[](0));
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.InvalidConversionRoute.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, buy);
        _payDirect(loanId, payer);
        _assertLoanClosed(loanId);
        _assertCreditBacking(f);
    }

    function testAllImpairedLoanClosesWithoutQuoteApprovalOrTransfer() public {
        address[] memory assets = new address[](1);
        assets[0] = quoteToken;
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        _mintShares(f);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(f.basketId, quoteToken);

        vm.prank(payer);
        lending.closeImpaired(loanId);
        _assertLoanClosed(loanId);
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
    }

    function testQuoteDebitMustBeExactEvenWithPreexistingZapInventory() public {
        MockSenderExtraFeeERC20 taxedQuote = new MockSenderExtraFeeERC20();
        address quote = address(taxedQuote);
        _seedUnderlying(address(assetA), quote);
        _approveQuote(quote);
        address[] memory assets = new address[](1);
        assets[0] = address(assetA);
        Fixture memory f = _fixtureAssets(assets, quote);
        _mintShares(f);
        taxedQuote.mint(address(conversionZap), 1 ether);

        taxedQuote.setTaxedSender(address(pm));
        vm.prank(alice);
        vm.expectRevert(LibBasketConversion.InexactConversionTransfer.selector);
        credit.borrowToQuote(f.poolId, _conversionDraw(f, 5 ether), _request(f, false, false));
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);

        taxedQuote.setTaxedSender(payer);
        _approvePayer(quote, payer, 1 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(_conversionDraw(f, 5 ether), alice);
        uint256 beforePayer = taxedQuote.balanceOf(payer);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.InexactConversionTransfer.selector);
        credit.repayWithQuote(f.poolId, loanId, payment, _request(f, true, false));
        assertEq(taxedQuote.balanceOf(payer), beforePayer);
        assertEq(taxedQuote.balanceOf(address(conversionZap)), 1 ether);
        assertGt(StaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
        _assertCreditBacking(f);
    }

    function testMultiHopDirectionalPresetsAndRecovery() public {
        Fixture memory f = _fundedFixture(false);
        address intermediate = address(new MockERC20("Intermediate", "I", 18));
        _seedUnderlying(intermediate, quoteToken);
        _seedUnderlying(address(assetA), intermediate);
        f.routes[0] = _twoHops(quoteToken, intermediate, address(assetA));
        conversionHook.setPreset(f.poolId, false, f.routes);
        conversionHook.setPreset(f.poolId, true, f.routes);
        vm.prank(alice);
        (uint256 expired,) = credit.borrowToQuote(f.poolId, _conversionDraw(f, 5 ether), _request(f, false, true));
        vm.prank(alice);
        (uint256 repaid,) = credit.borrowToQuote(f.poolId, _conversionDraw(f, 5 ether), _request(f, false, true));
        vm.prank(alice);
        credit.extendWithQuote(f.poolId, repaid, _request(f, true, true));
        vm.warp(lending.quoteRecovery(expired).recoverableAt + 1);
        vm.prank(payer);
        lending.recover(expired);
        _assertLoanClosed(expired);
        _approvePayer(quoteToken, payer, 1 ether);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(repaid).principals);
        vm.prank(payer);
        credit.repayWithQuote(f.poolId, repaid, payment, _request(f, true, true));
        _assertLoanClosed(repaid);
        assertEq(pm.currencyDelta(address(conversionZap), Currency.wrap(intermediate)), 0);
        _assertCreditBacking(f);
    }

    function testCreditZapRequiresDiamondCaller() public {
        IStaticsBasketCreditZap.Sale memory sale;
        IStaticsBasketCreditZap.Purchase memory purchase;
        BasketConversionRequest memory request;
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionZap.sellPrincipal(sale, request);
        vm.prank(payer);
        vm.expectRevert(LibBasketConversion.UnauthorizedConversionCallback.selector);
        conversionZap.buyCredit(purchase, request);
    }

    function testCreditAcrossOneTwoFourEightTwelveAndSixteenAssets() public {
        uint256[6] memory counts = [uint256(1), 2, 4, 8, 12, 16];
        for (uint256 i; i < counts.length; ++i) {
            uint256 snapshot = vm.snapshotState();
            _testSize(counts[i]);
            assertTrue(vm.revertToState(snapshot));
        }
    }

    function _testSize(uint256 count) private {
        address[] memory assets = new address[](count);
        assets[0] = quoteToken;
        for (uint256 i = 1; i < count; ++i) {
            assets[i] = address(new MockERC20("Constituent", "C", 18));
            _seedUnderlying(assets[i], quoteToken);
        }
        Fixture memory f = _fixtureAssets(assets, quoteToken);
        _mintShares(f);
        vm.prank(alice);
        (uint256 loanId, uint256 received) =
            credit.borrowToQuote(f.poolId, _conversionDraw(f, 5 ether), _request(f, false, false));
        assertGt(received, 0);
        vm.prank(alice);
        assertGt(credit.extendWithQuote(f.poolId, loanId, _request(f, true, false)), 0);
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(alice);
        assertGt(credit.repayWithQuote(f.poolId, loanId, payment, _request(f, true, false)), 0);
        _assertLoanClosed(loanId);
        _assertCreditBacking(f);
    }

    function _twoHops(address quote, address intermediate, address asset)
        private
        pure
        returns (BasketConversionRoute memory route)
    {
        route.currencies = new address[](3);
        route.currencies[0] = quote;
        route.currencies[1] = intermediate;
        route.currencies[2] = asset;
        route.pools = new PoolKey[](2);
        route.pools[0] = _key(quote, intermediate, address(0), 3000, 60);
        route.pools[1] = _key(intermediate, asset, address(0), 3000, 60);
        route.hookData = new bytes[](2);
    }

    function _fundedFixture(bool quoteConstituent) private returns (Fixture memory f) {
        f = _fixture(quoteConstituent);
        _mintShares(f);
    }

    function _mintShares(Fixture memory f) private {
        vm.prank(alice);
        conversionZap.buy(f.poolId, 100 ether, alice, _request(f, true, false));
    }

    function _approvePayer(address quote, address account, uint256 amount) private {
        MockERC20(quote).mint(account, amount);
        vm.prank(account);
        IERC20(quote).approve(address(conversionZap), amount);
    }

    function _payDirect(uint256 loanId, address account) private {
        IStaticsLending.LoanView memory current = lending.loan(loanId);
        for (uint256 i; i < current.assets.length; ++i) {
            address asset = current.assets[i];
            if (IStaticsBasketImpairment(address(diamond)).isBasketAssetImpaired(current.basketId, asset)) continue;
            MockERC20(asset).mint(account, current.principals[i]);
            vm.prank(account);
            IERC20(asset).approve(address(diamond), current.principals[i]);
        }
        vm.prank(account);
        lending.repay(loanId, LibPackedAmounts.pack(current.principals));
    }

    function _vaults(Fixture memory f, address[] memory assets) private view returns (uint256[] memory vaults) {
        vaults = new uint256[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            vaults[i] = baskets.vaultBalance(f.basketId, assets[i]);
        }
    }

    function _assertLoanClosed(uint256 loanId) private {
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, loanId));
        lending.loan(loanId);
    }

    function _assertCreditBacking(Fixture memory f) private view {
        address[] memory assets = baskets.basket(f.basketId).assets;
        uint256[] memory bundles = baskets.basket(f.basketId).bundleAmounts;
        uint256 supply = IERC20(f.token).totalSupply();
        IStaticsCustody custody = IStaticsCustody(address(diamond));
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            if (!IStaticsBasketImpairment(address(diamond)).isBasketAssetImpaired(f.basketId, asset)) {
                uint256 vault = baskets.vaultBalance(f.basketId, asset);
                uint256 principal = lending.outstandingPrincipal(f.basketId, asset);
                uint256 entitlement = lending.walletCredit(f.basketId, alice).entitlement[i];
                uint256 receivable = principal > entitlement ? principal - entitlement : 0;
                assertEq(vault + receivable, (supply * bundles[i] + 1 ether - 1) / 1 ether);
            }
            assertEq(pm.currencyDelta(address(conversionZap), Currency.wrap(asset)), 0);
            assertGe(IERC20(asset).balanceOf(address(diamond)), custody.globalReservedByToken(asset));
        }
        assertEq(pm.currencyDelta(address(conversionZap), Currency.wrap(quoteToken)), 0);
        assertEq(IERC20(f.token).balanceOf(address(conversionZap)), 0);
    }
}
