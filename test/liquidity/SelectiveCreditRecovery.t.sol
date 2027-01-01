// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {LibBasketCreditQuote} from "../../src/libraries/LibBasketCreditQuote.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20, MockRevertingERC20} from "../mocks/MockERC20.sol";

contract SelectiveCreditRecoveryTest is StaticsTestBase {
    IStaticsLending private credit;
    StaticsBasketToken private token;
    uint256 private basketId;
    uint256 private ethLoan;
    uint256 private usdgLoan;
    MockERC20 private link;

    function setUp() public override {
        super.setUp();
        assetB = new MockRevertingERC20();
        link = new MockERC20("Third constituent", "LINK", 18);
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets = new address[](3);
        params.assets[0] = address(assetA);
        params.assets[1] = address(assetB);
        params.assets[2] = address(link);
        params.bundleAmounts = _amounts(1 ether, 1_000e6, 10 ether);
        params.ltvBps = 8_000;
        params.recoveryPenaltyBps = 2_500;
        params.originationFeeBps = 0;
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](3);
        for (uint256 i; i < pools.length; ++i) {
            pools[i] = IStaticsBasket.PoolLaunchParams(3_000, 10, uint160(1 << 96), 0, false);
        }
        uint256 fee = basketAdmin.creationFee();
        vm.prank(alice);
        address tokenAddress;
        (basketId, tokenAddress) = baskets.createBasket{value: fee}(params, pools, new uint256[](3), block.timestamp);
        token = StaticsBasketToken(tokenAddress);
        credit = lending;

        uint256[] memory inputs = baskets.quoteMint(basketId, 100 ether);
        for (uint256 i; i < inputs.length; ++i) {
            MockERC20 asset = MockERC20(params.assets[i]);
            asset.mint(alice, inputs[i]);
            vm.prank(alice);
            asset.approve(address(diamond), inputs[i]);
        }
        vm.prank(alice);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(inputs));

        ethLoan = _borrow(64 ether, 0);
        usdgLoan = _borrow(0, 40_000e6);
        assertEq(token.lockedBalanceOf(alice), 80 ether);
        _assertBooks();
        vm.warp(credit.quoteRecovery(ethLoan).recoverableAt + 1);
    }

    function testEthThenUsdgBurnsEightyThenZeroAndPreservesResiduals() public {
        _recover(ethLoan, 80 ether);
        _assertAfterEthRecovery();
        _recover(usdgLoan, 0);
        _assertFinalDefaults();
    }

    function testUsdgThenEthBurnsFiftyThenThirtyAndPreservesResiduals() public {
        _recover(usdgLoan, 50 ether);
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.requiredLockedShares, 30 ether);
        assertEq(wallet.entitlement, _amounts(50 ether, 0, 500 ether));
        _recover(ethLoan, 30 ether);
        _assertFinalDefaults();
    }

    function testExternalRepaymentAfterEthRecoveryFreesEntireRemainingUsdgEntitlement() public {
        _recoverEthAndClaimFree();
        vm.prank(alice);
        assetB.approve(address(diamond), 40_000e6);
        vm.prank(alice);
        credit.repay(usdgLoan, LibPackedAmounts.pack(_amounts(0, 40_000e6, 0)));
        _assertBooks();
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 50_000e6);
        _claim(address(assetB), 50_000e6);
        _assertBooks();
    }

    function testDrawAgainstReleasedBackingAndRepaymentReconcileTheSameReserve() public {
        _recover(ethLoan, 80 ether);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            basketId,
            false,
            0,
            LibPackedAmounts.pack(_amounts(0, 8_000e6, 0)),
            0,
            LibPackedAmounts.pack(_amounts(0, 10_000e6, 0))
        );

        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanPrincipalChanged(2, alice, basketId, address(assetB), 0, 8_000e6);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.ReleasedBackingChanged(
            basketId, alice, address(assetB), 80_000e6, 80_000e6, 40_000e6, 32_000e6
        );
        vm.prank(alice);
        (uint256 loanId,) = credit.borrow(draw, alice);
        _assertBooks();
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.freeBacking[1], 20_000e6);
        assertEq(wallet.requiredLockedShares, credit.requiredCreditLock(basketId, alice));
        assertEq(wallet.spendableShares + wallet.requiredLockedShares, token.balanceOf(alice));

        vm.prank(alice);
        assetB.approve(address(diamond), 8_000e6);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanPrincipalChanged(loanId, alice, basketId, address(assetB), 8_000e6, 0);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.ReleasedBackingChanged(
            basketId, alice, address(assetB), 80_000e6, 80_000e6, 32_000e6, 40_000e6
        );
        vm.prank(alice);
        credit.repay(loanId, draw.gross);
        _assertBooks();
        _assertAfterEthRecovery();
    }

    function testOffsetAfterEthRecoveryFreesOnlyUnusedUsdgCash() public {
        _recoverEthAndClaimFree();
        uint256 beforeBalance = assetB.balanceOf(alice);
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, usdgLoan, bob));
        credit.offset(usdgLoan, LibPackedAmounts.pack(_amounts(0, 40_000e6, 0)));
        vm.prank(alice);
        credit.offset(usdgLoan, LibPackedAmounts.pack(_amounts(0, 40_000e6, 0)));
        assertEq(assetB.balanceOf(alice), beforeBalance);
        _assertBooks();
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 10_000e6);
        _claim(address(assetB), 10_000e6);
        _assertBooks();
    }

    function testSecondRecoveryAfterClaimUsesOnlyPenaltyCash() public {
        _recoverEthAndClaimFree();
        uint256 callerBefore = assetB.balanceOf(bob);
        _recover(usdgLoan, 0);
        assertEq(assetB.balanceOf(bob) - callerBefore, 2_000e6);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 0);
        assertEq(token.totalSupply(), 20 ether);
    }

    function testImpairmentFreezesCashInsteadOfTheEntireHistoricalEntitlement() public {
        _recover(ethLoan, 80 ether);
        _assertAfterEthRecovery();
        MockRevertingERC20(address(assetB)).setTransfersRevert(true);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, address(assetB));
        uint256 supply = token.totalSupply();
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.entitlement[1], 80_000e6);
        assertEq(wallet.frozenBacking[1], 40_000e6);
        assertEq(wallet.freeBacking[1], 0);
        assertEq(wallet.principals[1], 0);
        assertEq(credit.outstandingPrincipal(basketId, address(assetB)), 0);
        assertEq(credit.loan(usdgLoan).impairedPrincipals[1], 40_000e6);
        vm.prank(bob);
        credit.closeImpaired(usdgLoan);
        assertEq(token.totalSupply(), supply);
        assertEq(credit.walletCredit(basketId, alice).frozenBacking[1], 40_000e6);
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), address(assetB)), 40_000e6);
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, usdgLoan));
        credit.closeImpaired(usdgLoan);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibBasketCreditQuote.ImpairedCreditAsset.selector, address(assetB)));
        credit.claimReleased(basketId, address(assetB), 1);
        _claim(address(link), 800 ether);
    }

    function testHealthyRepaymentClearsMixedLoanInExitOnlyMode() public {
        uint40 maturity = credit.loan(usdgLoan).maturity;
        vm.warp(maturity - 1);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            basketId, true, usdgLoan, LibPackedAmounts.pack(_amounts(4 ether, 0, 0)), 100 ether, ""
        );
        vm.prank(alice);
        credit.borrow(draw, alice);
        MockRevertingERC20(address(assetB)).setTransfersRevert(true);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, address(assetB));

        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanHasHealthyPrincipal.selector, usdgLoan));
        credit.closeImpaired(usdgLoan);
        vm.prank(alice);
        vm.expectPartialRevert(LibBasket.BasketNotActive.selector);
        credit.borrow(draw, alice);
        vm.prank(alice);
        vm.expectPartialRevert(LibBasket.BasketNotActive.selector);
        credit.extend(usdgLoan, LibPackedAmounts.zeros(3));
        vm.prank(alice);
        vm.expectPartialRevert(LibBasket.BasketNotActive.selector);
        baskets.mint(basketId, 1 ether, alice, LibPackedAmounts.zeros(3));

        vm.prank(alice);
        assetA.approve(address(diamond), 4 ether);
        vm.prank(alice);
        credit.repay(usdgLoan, LibPackedAmounts.pack(_amounts(4 ether, 0, 0)));
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, usdgLoan));
        credit.loan(usdgLoan);
        assertEq(lending.outstandingPrincipal(basketId, address(assetB)), 0);
        assertEq(credit.loan(ethLoan).principals[0], 64 ether);
        assertEq(credit.loan(ethLoan).maturity, maturity);
        assertEq(token.lockedBalanceOf(alice), 80 ether);
    }

    function testFullyImpairedLoanMayCloseBeforeMaturityWithoutPenaltyOrBurn() public {
        vm.warp(credit.loan(ethLoan).maturity - 1);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, address(assetA));
        vm.prank(bob);
        credit.closeImpaired(ethLoan);
        assertEq(token.totalSupply(), 100 ether);
        assertEq(token.lockedBalanceOf(alice), 50 ether);
        assertEq(credit.loan(usdgLoan).principals[1], 40_000e6);
        assertEq(assetA.balanceOf(bob), 0);
    }

    function testAnyoneCanRefreshAnImpairedLockAndRepeatTheCall() public {
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, address(assetA));
        assertEq(token.lockedBalanceOf(alice), 80 ether);
        assertEq(credit.requiredCreditLock(basketId, alice), 50 ether);
        assertEq(token.spendableBalanceOf(alice), 50 ether);
        vm.startPrank(bob);
        assertEq(credit.syncCreditLock(basketId, alice), 50 ether);
        assertEq(credit.syncCreditLock(basketId, alice), 50 ether);
        vm.stopPrank();
        assertEq(token.lockedBalanceOf(alice), 50 ether);
        assertEq(token.totalSupply(), 100 ether);
        assertEq(assetA.balanceOf(bob), 0);
        assertEq(assetB.balanceOf(bob), 0);
    }

    function testImpairedRedemptionUsesAutomaticRefreshWithoutCallingTheMarkedAsset() public {
        IStaticsBasketImpairment impairment = IStaticsBasketImpairment(address(diamond));
        impairment.markBasketAssetImpaired(basketId, address(assetA));
        vm.mockCallRevert(address(assetA), abi.encodeWithSelector(IERC20.balanceOf.selector), hex"aa");
        vm.mockCallRevert(address(assetA), abi.encodeWithSelector(IERC20.transfer.selector), hex"aa");
        basketAdmin.setBasketDistributor(basketId, bob, true);
        bytes memory insufficient = abi.encodeWithSelector(
            StaticsBasketToken.InsufficientSpendableBalance.selector, alice, 50 ether + 1, 50 ether
        );

        vm.prank(alice);
        vm.expectRevert(insufficient);
        token.transfer(bob, 50 ether + 1);
        assertEq(token.lockedBalanceOf(alice), 80 ether);
        vm.prank(alice);
        vm.expectRevert(insufficient);
        impairment.redeemImpaired(basketId, 50 ether + 1, alice, LibPackedAmounts.zeros(3));

        vm.prank(alice);
        uint256[] memory received = impairment.redeemImpaired(basketId, 50 ether, alice, LibPackedAmounts.zeros(3));
        assertEq(received, _amounts(0, 50_000e6, 500 ether));
        assertEq(token.lockedBalanceOf(alice), 50 ether);
        assertEq(token.balanceOf(alice), 50 ether);
        assertEq(credit.loan(usdgLoan).principals[1], 40_000e6);
    }

    function testLaterHealthyRecoveryCannotAddToFrozenCash() public {
        vm.warp(credit.loan(ethLoan).maturity - 1);
        uint256 laterEth = _borrow(8 ether, 0);
        vm.warp(credit.quoteRecovery(ethLoan).recoverableAt + 1);
        _recover(ethLoan, 80 ether);
        assertEq(token.lockedBalanceOf(alice), 10 ether);
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, address(assetB));
        MockRevertingERC20(address(assetB)).setTransfersRevert(true);
        vm.mockCallRevert(address(assetB), abi.encodeWithSelector(IERC20.balanceOf.selector), hex"aa");
        credit.closeImpaired(usdgLoan);
        assertEq(credit.walletCredit(basketId, alice).frozenBacking[1], 40_000e6);
        vm.warp(credit.quoteRecovery(laterEth).recoverableAt + 1);
        credit.recover(laterEth);
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.entitlement[1], 80_000e6);
        assertEq(wallet.frozenBacking[1], 40_000e6);
        assertEq(wallet.freeBacking[1], 0);
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), address(assetB)), 40_000e6);
        assertEq(token.totalSupply(), 10 ether);
    }

    function testBlockedClaimLeavesHealthyClaimAvailableAndPreservesTheFailedEntitlement() public {
        _recover(ethLoan, 80 ether);
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(LibLoanSettlement.InsufficientReleasedBacking.selector, address(assetB), 1, 0)
        );
        credit.claimReleased(basketId, address(assetB), 1);
        MockRevertingERC20(address(assetB)).setTransfersRevert(true);
        vm.prank(alice);
        vm.expectRevert(MockRevertingERC20.TransferBlocked.selector);
        credit.claimReleased(basketId, address(assetB), 30_000e6);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 30_000e6);
        _claim(address(link), 800 ether);
        assertEq(credit.walletCredit(basketId, alice).freeBacking[1], 30_000e6);
    }

    function testActualFullRedemptionLeavesRecoveryClaimsAvailableAtZeroSupply() public {
        _recover(ethLoan, 80 ether);
        _recover(usdgLoan, 0);
        vm.prank(alice);
        baskets.redeem(basketId, 20 ether, alice, LibPackedAmounts.zeros(3));
        assertEq(token.totalSupply(), 0);
        _assertBooks();
        _claim(address(assetB), 30_000e6);
        _claim(address(link), 800 ether);
        _assertBooks();
    }

    function _recoverEthAndClaimFree() private {
        _recover(ethLoan, 80 ether);
        _assertAfterEthRecovery();
        _claim(address(assetB), 30_000e6);
        _claim(address(link), 800 ether);
        _assertBooks();
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), address(assetB)), 10_000e6);
    }

    function _assertAfterEthRecovery() private view {
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.freeBacking, _amounts(0, 30_000e6, 800 ether));
        assertEq(wallet.committedBacking, _amounts(0, 50_000e6, 0));
        assertEq(wallet.entitlement, _amounts(0, 80_000e6, 800 ether));
        assertEq(wallet.requiredLockedShares, 0);
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), address(assetB)), 40_000e6);
        assertEq(credit.loan(usdgLoan).principals[1], 40_000e6);
    }

    function _assertFinalDefaults() private view {
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        assertEq(wallet.principals, _amounts(0, 0, 0));
        assertEq(wallet.freeBacking, _amounts(0, 30_000e6, 800 ether));
        assertEq(wallet.requiredLockedShares, 0);
        assertEq(wallet.recordedLockedShares, 0);
        assertEq(token.totalSupply(), 20 ether);
        assertEq(assetA.balanceOf(bob), 3.2 ether);
        assertEq(assetB.balanceOf(bob), 2_000e6);
    }

    function _assertBooks() private view {
        IStaticsLending.WalletCredit memory wallet = credit.walletCredit(basketId, alice);
        uint256[] memory bundle = _amounts(1 ether, 1_000e6, 10 ether);
        for (uint256 i; i < bundle.length; ++i) {
            address asset = wallet.assets[i];
            uint256 principal = wallet.principals[i];
            uint256 entitlement = wallet.entitlement[i];
            uint256 receivable = principal > entitlement ? principal - entitlement : 0;
            uint256 reserve = entitlement > principal ? entitlement - principal : 0;
            assertEq(
                baskets.vaultBalance(basketId, asset) + receivable,
                LibBasket.backingAtSupply(bundle[i], token.totalSupply())
            );
            assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), asset), reserve);
            assertEq(MockERC20(asset).balanceOf(address(diamond)), custody.globalReservedByToken(asset));
        }
    }

    function _claim(address asset, uint256 amount) private {
        uint256 balance = MockERC20(asset).balanceOf(alice);
        vm.prank(alice);
        credit.claimReleased(basketId, asset, amount);
        assertEq(MockERC20(asset).balanceOf(alice) - balance, amount);
    }

    function _recover(uint256 loanId, uint256 burn) private {
        uint256 supply = token.totalSupply();
        assertEq(credit.quoteRecovery(loanId).burnShares, burn);
        vm.prank(bob);
        credit.recover(loanId);
        assertEq(token.totalSupply(), supply - burn);
        _assertBooks();
    }

    function _borrow(uint256 eth, uint256 usdg) private returns (uint256 id) {
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(_amounts(eth, usdg, 0)), 100 ether, "");
        vm.prank(alice);
        (id,) = credit.borrow(draw, alice);
    }

    function _amounts(uint256 eth, uint256 usdg, uint256 third) private pure returns (uint256[] memory amounts) {
        amounts = new uint256[](3);
        amounts[0] = eth;
        amounts[1] = usdg;
        amounts[2] = third;
    }
}
