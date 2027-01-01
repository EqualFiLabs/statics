// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsBasketErrors} from "../../src/interfaces/IStaticsBasketErrors.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20Errors} from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {ReentrancyGuardTransient} from "@openzeppelin/contracts/utils/ReentrancyGuardTransient.sol";
import {IStaticsFlashLoan} from "../../src/interfaces/IStaticsFlashLoan.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {BasketCreationFacet} from "../../src/facets/BasketCreationFacet.sol";
import {FlashLoanFacet} from "../../src/facets/FlashLoanFacet.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {MockFlashBorrower} from "../mocks/MockFlashBorrower.sol";
import {MockERC20, MockFeeOnTransferERC20, MockOutboundFeeERC20, MockReentrantERC20} from "../mocks/MockERC20.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract WalletCreditObserver {
    IStaticsLending private immutable lending;
    uint256 public observedLock;
    bool public observedOpen;

    constructor(IStaticsLending lending_) {
        lending = lending_;
    }

    function observe(StaticsBasketToken token, address borrower, uint256 loanId) external {
        observedLock = token.lockedBalanceOf(borrower);
        observedOpen = false;
        try lending.loan(loanId) returns (IStaticsLending.LoanView memory current) {
            observedOpen = current.borrower == borrower;
        } catch {}
    }
}

contract LendingAndFlashTest is StaticsTestBase {
    function testOriginationFeeBurnsWalletSharesAndLoanAppliesLtv() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        uint256 launchSupply = IERC20(token).totalSupply();
        uint256 launchVault = baskets.vaultBalance(basketId, address(assetA));
        _mintWalletShares(basketId, alice, 10 ether);

        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 5 ether, alice);

        IStaticsLending.LoanView memory opened = lending.loan(loanId);
        assertEq(opened.borrower, alice);
        assertEq(opened.feeShares, 0.05 ether);
        assertEq(opened.collateralShares, 4.95 ether);
        assertEq(principals[0], 9.405 ether);
        assertEq(principals[1], 23.5125 ether);
        assertEq(IERC20(token).balanceOf(alice), 9.95 ether);
        assertEq(IERC20(token).totalSupply(), launchSupply + 9.95 ether);
        assertEq(baskets.vaultBalance(basketId, address(assetA)), launchVault + 10.495 ether);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 0.1 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 9.405 ether);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
        assertEq(StaticsBasketToken(token).spendableBalanceOf(alice), 5 ether);
    }

    function testAnyWalletCanRepayExactPrincipalAndUnlockBorrowerCollateral() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        uint256 launchVault = baskets.vaultBalance(basketId, address(assetA));
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 5 ether, alice);

        _fundAndApprove(bob, principals[0], principals[1]);
        vm.prank(bob);
        lending.repay(loanId);

        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(StaticsBasketToken(token).spendableBalanceOf(alice), 9.95 ether);
        assertEq(IERC20(token).balanceOf(alice), 9.95 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 0);
        assertEq(baskets.vaultBalance(basketId, address(assetA)), launchVault + 19.9 ether);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanNotFound.selector, loanId));
        lending.repay(loanId);
    }

    struct ExtensionSnapshot {
        uint256 lockedBefore;
        address[] assets;
        uint256[] quotedFees;
        uint256 supplyBefore;
        uint256 vaultBefore;
        uint256 walletBalanceBefore;
        uint256 principalBefore;
        uint256 maturityBefore;
    }

    function testExtensionChargesStoredUnderlyingPrincipalsAndPreservesBasketState() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        ExtensionSnapshot memory snap = _prepareExtension(basketId, loanId, token);

        vm.startPrank(alice);
        assetA.approve(address(diamond), snap.quotedFees[0]);
        assetB.approve(address(diamond), snap.quotedFees[1]);
        uint256[] memory received = lending.extend(loanId, LibPackedAmounts.pack(snap.quotedFees));
        vm.stopPrank();

        _assertExtensionOutcome(basketId, loanId, token, received, snap);
    }

    function _prepareExtension(uint256 basketId, uint256 loanId, address token)
        private
        returns (ExtensionSnapshot memory snap)
    {
        snap.lockedBefore = StaticsBasketToken(token).lockedBalanceOf(alice);
        (snap.assets, snap.quotedFees) = lending.quoteExtension(loanId);
        assetA.mint(alice, snap.quotedFees[0]);
        assetB.mint(alice, snap.quotedFees[1]);
        snap.supplyBefore = IERC20(token).totalSupply();
        snap.vaultBefore = baskets.vaultBalance(basketId, address(assetA));
        snap.walletBalanceBefore = IERC20(token).balanceOf(alice);
        snap.principalBefore = lending.loan(loanId).principals[0];
        snap.maturityBefore = lending.loan(loanId).maturity;
    }

    function _assertExtensionOutcome(
        uint256 basketId,
        uint256 loanId,
        address token,
        uint256[] memory received,
        ExtensionSnapshot memory snap
    ) private view {
        IStaticsLending.LoanView memory afterLoan = lending.loan(loanId);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), snap.lockedBefore);
        assertEq(snap.assets[0], address(assetA));
        assertEq(snap.assets[1], address(assetB));
        assertEq(snap.quotedFees[0], 0.0235125 ether);
        assertEq(snap.quotedFees[1], 0.05878125 ether);
        assertEq(received, snap.quotedFees);
        assertEq(afterLoan.maturity, snap.maturityBefore + 30 days);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 0.1235125 ether);
        assertEq(IERC20(token).totalSupply(), snap.supplyBefore);
        assertEq(baskets.vaultBalance(basketId, address(assetA)), snap.vaultBefore);
        assertEq(IERC20(token).balanceOf(alice), snap.walletBalanceBefore);
        assertEq(lending.loan(loanId).principals[0], snap.principalBefore);
    }

    function testExtensionCreditsMeasuredTaxedReceiptAsRevenue() public {
        MockFeeOnTransferERC20 taxed = new MockFeeOnTransferERC20();
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(1 ether, 0);
        params.assets[0] = address(taxed);
        (uint256 basketId,) = _launchBasketWithMinimalSeed(params, alice, 1 ether);

        taxed.mint(alice, 100 ether);
        assetB.mint(alice, 100 ether);
        vm.startPrank(alice);
        taxed.approve(address(diamond), type(uint256).max);
        assetB.approve(address(diamond), type(uint256).max);
        uint256[] memory mintInputs = baskets.quoteMint(basketId, 10 ether);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(mintInputs));
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        (, uint256[] memory requiredFees) = lending.quoteExtension(loanId);
        uint256[] memory grossAmounts = new uint256[](2);
        grossAmounts[0] = Math.mulDiv(requiredFees[0], 100, 99, Math.Rounding.Ceil);
        grossAmounts[1] = requiredFees[1] + 1;
        vm.warp(block.timestamp + 25 hours);
        taxed.mint(alice, grossAmounts[0]);
        assetB.mint(alice, grossAmounts[1]);
        uint256 revenueABefore = globalRewards.treasuryAccrued(address(taxed));
        uint256 revenueBBefore = globalRewards.treasuryAccrued(address(assetB));
        uint256[] memory received = lending.extend(loanId, LibPackedAmounts.pack(grossAmounts));
        vm.stopPrank();

        assertGe(received[0], requiredFees[0]);
        assertEq(received[0], grossAmounts[0] * 99 / 100);
        assertEq(received[1], grossAmounts[1]);
        uint256 holderAmountA = received[0] * 4_500 / 10_000;
        uint256 holderAmountB = received[1] * 4_500 / 10_000;
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(taxed)), holderAmountA);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetB)), holderAmountB);
        assertEq(globalRewards.treasuryAccrued(address(taxed)), revenueABefore + received[0] - holderAmountA);
        assertEq(globalRewards.treasuryAccrued(address(assetB)), revenueBBefore + received[1] - holderAmountB);
        assertEq(custody.globalReservedByToken(address(taxed)), taxed.balanceOf(address(diamond)));
    }

    function testExtensionUnderpaymentRevertsWithoutAdvancingMaturity() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        (, uint256[] memory requiredFees) = lending.quoteExtension(loanId);
        uint40 maturityBefore = lending.loan(loanId).maturity;
        uint256 revenueBefore = globalRewards.treasuryAccrued(address(assetA));
        requiredFees[0] -= 1;
        assetA.mint(alice, requiredFees[0]);
        assetB.mint(alice, requiredFees[1]);

        vm.startPrank(alice);
        assetA.approve(address(diamond), requiredFees[0]);
        assetB.approve(address(diamond), requiredFees[1]);
        vm.expectRevert();
        lending.extend(loanId, LibPackedAmounts.pack(requiredFees));
        vm.stopPrank();

        assertEq(lending.loan(loanId).maturity, maturityBefore);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), revenueBefore);
    }

    function testExtensionRejectsMalformedFeeVector() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);

        vm.prank(alice);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        lending.extend(loanId, hex"0100");
    }

    function testExpiredAndPausedLoansCannotExtend() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        (, uint256[] memory fees) = lending.quoteExtension(loanId);

        vm.prank(guardian);
        governance.pause(1 << 2);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(IStaticsBasketErrors.ActionPaused.selector, 1 << 2));
        lending.extend(loanId, LibPackedAmounts.pack(fees));

        governance.unpause(1 << 2);
        IStaticsLending.LoanView memory opened = lending.loan(loanId);
        vm.warp(uint256(opened.maturity) + 1);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanExpired.selector, loanId, opened.maturity));
        lending.extend(loanId, LibPackedAmounts.pack(fees));
    }

    function testExtensionRevenueRemainsBasketScopedForSharedAssets() public {
        (uint256 firstBasket,) = _createDefaultBasket(0, 0);
        (uint256 secondBasket, address secondToken) = _createDefaultBasket(0, 0);
        _mintShares(secondBasket, secondToken, bob, 1 ether);
        _mintWalletShares(firstBasket, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(firstBasket, 5 ether, alice);
        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        assetA.mint(alice, fees[0]);
        assetB.mint(alice, fees[1]);
        uint256 secondRevenueBefore = globalRewards.treasuryAccrued(address(assetA));
        bytes32 firstAccount = custody.basketCustodyAccount(firstBasket);
        bytes32 secondAccount = custody.basketCustodyAccount(secondBasket);
        uint256 firstReservedBefore = custody.reservedByAccount(firstAccount, address(assetA));
        uint256 secondReservedBefore = custody.reservedByAccount(secondAccount, address(assetA));

        vm.startPrank(alice);
        assetA.approve(address(diamond), fees[0]);
        assetB.approve(address(diamond), fees[1]);
        lending.extend(loanId, LibPackedAmounts.pack(fees));
        vm.stopPrank();

        assertEq(globalRewards.treasuryAccrued(address(assetA)), secondRevenueBefore + fees[0]);
        assertEq(custody.reservedByAccount(firstAccount, address(assetA)), firstReservedBefore);
        assertEq(custody.reservedByAccount(secondAccount, address(assetA)), secondReservedBefore);
        assertEq(custody.globalReservedByToken(address(assetA)), assetA.balanceOf(address(diamond)));
    }

    struct LowLtvRecovery {
        uint256 basketId;
        address token;
        uint256 launchSupply;
        uint256 launchVault;
        uint256 launchBasketReserved;
        uint256 loanId;
        uint256 stakingPositionId;
        address[] rewardAssets;
    }

    function testRecoveryBurnsDebtPlusPenaltyAndUnlocksLowLtvRemainder() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.ltvBps = 2_000;
        params.recoveryPenaltyBps = 500;
        LowLtvRecovery memory scenario = _setupLowLtvRecovery(params);

        IStaticsLending.BorrowQuote memory borrowQuote = lending.quoteBorrow(scenario.basketId, 100 ether);
        assertEq(borrowQuote.debtShares, 20 ether);
        assertEq(borrowQuote.penaltyShares, 1 ether);
        IStaticsLending.RecoveryQuote memory recoveryQuote = lending.quoteRecovery(scenario.loanId);
        assertEq(recoveryQuote.burnShares, 21 ether);
        assertEq(recoveryQuote.unlockedShares, 79 ether);
        assertEq(recoveryQuote.callerAmounts[0], 0.4 ether);
        assertEq(recoveryQuote.protocolAmounts[0], 1.6 ether);

        vm.warp(recoveryQuote.recoverableAt);
        uint256 lockBeforeFailedRecovery = StaticsBasketToken(scenario.token).lockedBalanceOf(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                LendingFacet.LoanNotRecoverable.selector, scenario.loanId, recoveryQuote.recoverableAt
            )
        );
        lending.recover(scenario.loanId);
        assertEq(StaticsBasketToken(scenario.token).lockedBalanceOf(alice), lockBeforeFailedRecovery);
        vm.warp(block.timestamp + 1);
        vm.prank(bob);
        lending.recover(scenario.loanId);

        _assertLowLtvRecoveryOutcome(scenario);
    }

    function _setupLowLtvRecovery(IStaticsBasket.CreateBasketParams memory params)
        private
        returns (LowLtvRecovery memory scenario)
    {
        (scenario.basketId, scenario.token) = _launchBasket(params, alice, 1 ether);
        scenario.launchSupply = IERC20(scenario.token).totalSupply();
        scenario.launchVault = baskets.vaultBalance(scenario.basketId, address(assetA));
        scenario.launchBasketReserved =
            custody.reservedByAccount(custody.basketCustodyAccount(scenario.basketId), address(assetA));
        _mintWalletShares(scenario.basketId, alice, 100 ether);
        vm.prank(alice);
        (scenario.loanId,) = lending.borrow(scenario.basketId, 100 ether, alice);
        scenario.rewardAssets = new address[](2);
        scenario.rewardAssets[0] = address(assetA);
        scenario.rewardAssets[1] = address(assetB);
        stakingAsset.mint(alice, 100 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 100 ether);
        scenario.stakingPositionId = globalRewards.createAndStake(100 ether, alice, scenario.rewardAssets);
        vm.stopPrank();
    }

    function _assertLowLtvRecoveryOutcome(LowLtvRecovery memory scenario) private {
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanNotFound.selector, scenario.loanId));
        lending.recover(scenario.loanId);
        assertEq(StaticsBasketToken(scenario.token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(scenario.token).totalSupply(), scenario.launchSupply + 79 ether);
        assertEq(IERC20(scenario.token).balanceOf(alice), 79 ether);
        assertEq(assetA.balanceOf(bob), 0.4 ether);
        vm.prank(alice);
        uint256[] memory pending = globalRewards.pendingRewards(scenario.stakingPositionId, scenario.rewardAssets);
        assertEq(pending[0], 0.72 ether);
        assertEq(holderRewards.basketHolderRewardReserve(scenario.basketId, address(assetA)), 0.72 ether);
        assertGt(holderRewards.basketHolderEarned(scenario.basketId, alice, address(assetA)), 0);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 0.16 ether);
        assertEq(lending.outstandingPrincipal(scenario.basketId, address(assetA)), 0);
        assertEq(baskets.vaultBalance(scenario.basketId, address(assetA)), scenario.launchVault + 158 ether);
        assertEq(
            custody.reservedByAccount(custody.basketCustodyAccount(scenario.basketId), address(assetA)),
            scenario.launchBasketReserved + 158 ether
        );
    }

    function testRecoveryAtMaximumLtvLeavesConfiguredResidualCollateral() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.ltvBps = 9_500;
        params.recoveryPenaltyBps = 500;
        (uint256 basketId, address token) = _launchBasket(params, alice, 1 ether);
        uint256 launchSupply = IERC20(token).totalSupply();
        _mintWalletShares(basketId, alice, 100 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 100 ether, alice);

        IStaticsLending.RecoveryQuote memory quoted = lending.quoteRecovery(loanId);
        assertEq(quoted.burnShares, 99.75 ether);
        assertEq(quoted.unlockedShares, 0.25 ether);
        vm.warp(quoted.recoverableAt + 1);
        lending.recover(loanId);

        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(token).totalSupply(), launchSupply + 0.25 ether);
        assertEq(IERC20(token).balanceOf(alice), 0.25 ether);
    }

    function testFuzzRecoveryBurnsOnlyDebtAndConfiguredPenalty(
        uint256 rawLtvBps,
        uint256 rawPenaltyBps,
        uint256 rawShares
    ) public {
        uint256 ltvBps = bound(rawLtvBps, 1, 9_500);
        uint256 penaltyBps = bound(rawPenaltyBps, 0, 500);
        uint256 shares = bound(rawShares, 1e12, 100 ether);
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.ltvBps = uint16(ltvBps);
        params.recoveryPenaltyBps = uint16(penaltyBps);
        (uint256 basketId, address token) = _launchBasket(params, alice, 1 ether);
        uint256 launchSupply = IERC20(token).totalSupply();
        _mintWalletShares(basketId, alice, shares);

        IStaticsLending.BorrowQuote memory borrowQuote = lending.quoteBorrow(basketId, shares);
        assertEq(borrowQuote.debtShares, Math.mulDiv(shares, ltvBps, 10_000, Math.Rounding.Ceil));
        assertEq(borrowQuote.penaltyShares, Math.mulDiv(borrowQuote.debtShares, penaltyBps, 10_000, Math.Rounding.Ceil));
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, shares, alice);
        IStaticsLending.RecoveryQuote memory recoveryQuote = lending.quoteRecovery(loanId);
        assertEq(recoveryQuote.burnShares, borrowQuote.debtShares + borrowQuote.penaltyShares);
        assertEq(recoveryQuote.unlockedShares, shares - recoveryQuote.burnShares);

        vm.warp(recoveryQuote.recoverableAt + 1);
        lending.recover(loanId);

        assertEq(IERC20(token).balanceOf(alice), recoveryQuote.unlockedShares);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(token).totalSupply(), launchSupply + recoveryQuote.unlockedShares);
    }

    function testRecoveryPreservesBackingAfterInterveningSupplyChanges() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.ltvBps = 2_000;
        params.recoveryPenaltyBps = 500;
        (uint256 basketId, address token) = _launchBasket(params, alice, 1 ether);
        uint256 launchSupply = IERC20(token).totalSupply();
        uint256 launchVaultA = baskets.vaultBalance(basketId, address(assetA));
        uint256 launchVaultB = baskets.vaultBalance(basketId, address(assetB));
        _mintWalletShares(basketId, alice, 100 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 100 ether, alice);

        _mintShares(basketId, token, bob, 37 ether);
        vm.startPrank(bob);
        IERC20(token).approve(address(diamond), 11 ether);
        uint256[] memory minimums = new uint256[](2);
        baskets.redeem(basketId, 11 ether, bob, LibPackedAmounts.pack(minimums));
        vm.stopPrank();

        IStaticsLending.RecoveryQuote memory recoveryQuote = lending.quoteRecovery(loanId);
        assertEq(recoveryQuote.burnShares, 21 ether);
        assertEq(recoveryQuote.unlockedShares, 79 ether);
        assertEq(recoveryQuote.callerAmounts[0], 0.4 ether);
        assertEq(recoveryQuote.protocolAmounts[0], 1.6 ether);

        vm.warp(recoveryQuote.recoverableAt + 1);
        vm.prank(bob);
        lending.recover(loanId);

        assertEq(IERC20(token).totalSupply(), launchSupply + 105 ether);
        assertEq(baskets.vaultBalance(basketId, address(assetA)), launchVaultA + 210 ether);
        assertEq(baskets.vaultBalance(basketId, address(assetB)), launchVaultB + 525 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(basketId, address(assetB)), 0);
    }

    function testOnlyBorrowerCanExtendEvenWhenAnotherWalletReceivedThePrincipal() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, bob);
        uint40 maturity = lending.loan(loanId).maturity;
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, loanId, bob));
        lending.extend(loanId, LibPackedAmounts.zeros(2));
        assertEq(lending.loan(loanId).maturity, maturity);

        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        _fundAndApprove(alice, fees[0], fees[1]);
        vm.prank(alice);
        lending.extend(loanId, LibPackedAmounts.pack(fees));
        assertEq(lending.loan(loanId).borrower, alice);
        assertEq(lending.loan(loanId).maturity, uint256(maturity) + 30 days);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(bob), 0);
    }

    function testMultipleTranchesLockAndRepayIndependently() public {
        (uint256 basketId, address basketToken) = _createDefaultBasket(0, 0);
        StaticsBasketToken token = StaticsBasketToken(basketToken);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.startPrank(alice);
        (uint256 firstLoan, uint256[] memory firstPrincipal) = lending.borrow(basketId, 3 ether, alice);
        (uint256 secondLoan,) = lending.borrow(basketId, 4 ether, alice);
        vm.stopPrank();

        assertEq(token.lockedBalanceOf(alice), 6.93 ether);
        assertEq(token.spendableBalanceOf(alice), 3 ether);
        vm.prank(alice);
        vm.expectPartialRevert(StaticsBasketToken.InsufficientSpendableBalance.selector);
        lending.borrow(basketId, 3 ether + 1, alice);
        assertEq(token.lockedBalanceOf(alice), 6.93 ether);

        _fundAndApprove(bob, firstPrincipal[0], firstPrincipal[1]);
        vm.prank(bob);
        lending.repay(firstLoan);
        assertEq(token.lockedBalanceOf(alice), 3.96 ether);
        assertEq(lending.loan(secondLoan).collateralShares, 3.96 ether);
    }

    function testWalletRedeemsSpendableSharesAndExitsAfterRepayment() public {
        (uint256 basketId, address basketToken) = _createDefaultBasket(0, 0);
        StaticsBasketToken token = StaticsBasketToken(basketToken);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 4 ether, alice);

        uint256 spendable = token.spendableBalanceOf(alice);
        uint256 locked = token.lockedBalanceOf(alice);
        vm.prank(alice);
        baskets.redeem(basketId, spendable, alice, LibPackedAmounts.zeros(2));
        assertEq(token.balanceOf(alice), locked);
        vm.prank(alice);
        vm.expectPartialRevert(StaticsBasketToken.InsufficientSpendableBalance.selector);
        baskets.redeem(basketId, 1, alice, LibPackedAmounts.zeros(2));

        _fundAndApprove(bob, principals[0], principals[1]);
        vm.prank(bob);
        lending.repay(loanId);
        vm.prank(alice);
        baskets.redeem(basketId, locked, alice, LibPackedAmounts.zeros(2));
        assertEq(token.balanceOf(alice), 0);
        assertEq(token.lockedBalanceOf(alice), 0);
    }

    function testLoanCallbacksObserveWalletLockUntilRepaymentCompletes() public {
        (uint256 basketId, MockReentrantERC20 reentrant, address basketToken) = _createReentrantFlashBasket();
        _mintReentrantBasketSupply(basketId, basketToken, reentrant, 10 ether);
        StaticsBasketToken token = StaticsBasketToken(basketToken);
        WalletCreditObserver observer = new WalletCreditObserver(lending);

        // The default first loan ID is observable during the outgoing principal transfer.
        bytes memory observation = abi.encodeCall(WalletCreditObserver.observe, (token, alice, uint256(0)));
        reentrant.setCallback(address(diamond), address(observer), observation);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 1 ether, alice);
        assertEq(loanId, 0);
        assertEq(observer.observedLock(), lending.loan(loanId).collateralShares);
        assertTrue(observer.observedOpen());

        reentrant.setCallback(alice, address(observer), observation);
        vm.startPrank(alice);
        reentrant.approve(address(diamond), principals[0]);
        assetB.approve(address(diamond), principals[1]);
        lending.repay(loanId);
        vm.stopPrank();

        assertEq(observer.observedLock(), 0.99 ether);
        assertTrue(observer.observedOpen());
        assertEq(token.lockedBalanceOf(alice), 0);
    }

    function testRecoveryCallbackObservesClosedLoanBeforePenaltyPayout() public {
        (uint256 basketId, MockReentrantERC20 reentrant, address basketToken) = _createReentrantFlashBasket();
        _mintReentrantBasketSupply(basketId, basketToken, reentrant, 10 ether);
        StaticsBasketToken token = StaticsBasketToken(basketToken);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 1 ether, alice);
        WalletCreditObserver observer = new WalletCreditObserver(lending);
        // Record a live observation to ensure the payout callback must update it.
        observer.observe(token, alice, loanId);
        assertTrue(observer.observedOpen());
        reentrant.setCallback(
            address(diamond), address(observer), abi.encodeCall(WalletCreditObserver.observe, (token, alice, loanId))
        );

        vm.warp(lending.quoteRecovery(loanId).recoverableAt + 1);
        vm.prank(bob);
        lending.recover(loanId);

        assertFalse(observer.observedOpen());
        assertEq(observer.observedLock(), 0);
    }

    function testRecoveringOneTrancheLeavesSiblingDebtAndCollateralIntact() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.startPrank(alice);
        (uint256 firstLoan,) = lending.borrow(basketId, 3 ether, alice);
        (uint256 secondLoan, uint256[] memory secondPrincipal) = lending.borrow(basketId, 4 ether, alice);
        vm.stopPrank();

        vm.warp(lending.quoteRecovery(firstLoan).recoverableAt + 1);
        vm.prank(bob);
        lending.recover(firstLoan);

        assertEq(lending.loan(secondLoan).borrower, alice);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 3.96 ether);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), secondPrincipal[0]);
        assertEq(lending.outstandingPrincipal(basketId, address(assetB)), secondPrincipal[1]);
    }

    function testLockedSharesDoNotEarnPrimaryFeesDuringWarmup() public {
        (uint256 basketId, address token) = _createDefaultBasket(0.1 ether, 0);
        uint256 launchTreasury = globalRewards.treasuryAccrued(address(assetA));
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(alice);
        lending.borrow(basketId, 5 ether, alice);
        _mintShares(basketId, token, bob, 1 ether);

        assertEq(globalRewards.treasuryAccrued(address(assetA)), launchTreasury + 0.5 ether);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
    }

    function testBasketMayConfigureLowerLtv() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.ltvBps = 5_000;
        (uint256 basketId,) = _launchBasket(params, alice, 1 ether);
        IStaticsLending.BorrowQuote memory quoted = lending.quoteBorrow(basketId, 1 ether);

        assertEq(baskets.basket(basketId).ltvBps, 5_000);
        assertEq(quoted.assets[0], address(assetA));
        assertEq(quoted.principals[0], 1 ether);
        assertEq(quoted.principals[1], 2.5 ether);
    }

    function testBasketCannotConfigureLtvAboveImmutableMaximum() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.ltvBps = 9_501;
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(BasketCreationFacet.LtvExceedsMaximum.selector, 9_501));
        baskets.createBasket{value: 1 ether}(
            params,
            _defaultPoolLaunchParams(params.assets.length),
            _defaultLaunchMaximums(params.assets.length),
            type(uint256).max
        );
    }

    function testRecursiveLoopConvergesBelowTwentyTimesPrincipal() public {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.originationFeeBps = 0;
        params.extensionFeeBps = 0;
        params.ltvBps = 9_500;
        (uint256 basketId, address token) = _launchBasket(params, alice, 1 ether);
        _mintWalletShares(basketId, alice, 1 ether);

        uint256 layerShares = 1 ether;
        uint256 totalDeposited = layerShares;
        uint256 debtEquivalentShares;
        for (uint256 i; i < 24; ++i) {
            vm.prank(alice);
            (, uint256[] memory principals) = lending.borrow(basketId, layerShares, alice);
            uint256 nextLayer = principals[0] / 2;
            assertApproxEqAbs(principals[1], nextLayer * 5, 10);
            uint256[] memory maximums = baskets.quoteMint(basketId, nextLayer);
            vm.prank(alice);
            baskets.mint(basketId, nextLayer, alice, LibPackedAmounts.pack(maximums));
            debtEquivalentShares += nextLayer;
            totalDeposited += nextLayer;
            layerShares = nextLayer;
        }

        assertLt(totalDeposited, 20 ether);
        assertLt(debtEquivalentShares, 19 ether);
        assertEq(IERC20(token).balanceOf(alice), totalDeposited);
    }

    function testFlashLoanUsesOnlyUnderlyingLiquidityAndRoutesFees() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (address[] memory assets, uint256[] memory amounts, uint256[] memory fees) =
            flashLoans.quoteFlashLoan(basketId, 2 ether);
        assetA.mint(address(receiver), fees[0]);
        assetB.mint(address(receiver), fees[1]);
        uint256 vaultBefore = baskets.vaultBalance(basketId, assets[0]);

        receiver.execute(basketId, 2 ether, bytes("arb"));

        assertEq(baskets.vaultBalance(basketId, assets[0]), vaultBefore);
        assertEq(amounts[0], 4 ether);
        assertEq(fees[0], 0.002 ether);
        assertEq(globalRewards.treasuryAccrued(assets[0]), fees[0]);
    }

    struct TaxReceiptSnapshot {
        uint256 supply;
        bytes32 basketAccount;
        uint256 vault;
        uint256 basketReserved;
        uint256 globalReserved;
        uint256 treasury;
        uint256 diamondBalance;
    }

    function testFlashRepaymentRejectsDirectionalTaxReceipt() public {
        MockOutboundFeeERC20 taxed = new MockOutboundFeeERC20();
        taxed.setTaxedSender(makeAddr("inactive taxed sender"));
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets[0] = address(taxed);
        params.flashFeeBps = 200;
        (uint256 basketId, address token) = _launchBasket(params, alice, basketAdmin.creationFee());

        {
            uint256[] memory initialMaximums = baskets.quoteMint(basketId, 10 ether);
            taxed.mint(alice, initialMaximums[0]);
            assetB.mint(alice, initialMaximums[1]);
            vm.startPrank(alice);
            taxed.approve(address(diamond), initialMaximums[0]);
            assetB.approve(address(diamond), initialMaximums[1]);
            baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(initialMaximums));
            vm.stopPrank();
        }
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        uint256[] memory fees;
        {
            address[] memory assets;
            (assets,, fees) = flashLoans.quoteFlashLoan(basketId, 1 ether);
            taxed.mint(address(receiver), fees[0]);
            assetB.mint(address(receiver), fees[1]);
            assertEq(assets[0], address(taxed));
        }
        taxed.setTaxedSender(address(receiver));

        TaxReceiptSnapshot memory snapshot;
        snapshot.supply = IERC20(token).totalSupply();
        snapshot.basketAccount = custody.basketCustodyAccount(basketId);
        snapshot.vault = baskets.vaultBalance(basketId, address(taxed));
        snapshot.basketReserved = custody.reservedByAccount(snapshot.basketAccount, address(taxed));
        snapshot.globalReserved = custody.globalReservedByToken(address(taxed));
        snapshot.treasury = globalRewards.treasuryAccrued(address(taxed));
        snapshot.diamondBalance = taxed.balanceOf(address(diamond));

        vm.expectPartialRevert(FlashLoanFacet.IncompatibleFlashAsset.selector);
        receiver.execute(basketId, 1 ether, bytes("directional repayment tax"));

        assertEq(baskets.vaultBalance(basketId, address(taxed)), snapshot.vault);
        assertEq(custody.reservedByAccount(snapshot.basketAccount, address(taxed)), snapshot.basketReserved);
        assertEq(custody.globalReservedByToken(address(taxed)), snapshot.globalReserved);
        assertEq(globalRewards.treasuryAccrued(address(taxed)), snapshot.treasury);
        assertEq(taxed.balanceOf(address(diamond)), snapshot.diamondBalance);
        assertEq(IERC20(token).totalSupply(), snapshot.supply);
    }

    function testFlashLoanRevertsAtomicallyWhenReceiverDoesNotRepay() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        receiver.setRepay(false);
        uint256 vaultBefore = baskets.vaultBalance(basketId, address(assetA));
        vm.expectRevert();
        receiver.execute(basketId, 1 ether, bytes(""));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), vaultBefore);
    }

    struct FlashRepaymentSnapshot {
        uint256 vault;
        uint256 basketReserved;
        uint256 globalReserved;
        uint256 feeReserved;
        uint256 treasury;
        uint256 diamondBalance;
        uint256 borrowerBalance;
        uint256 allowance;
        uint256 unreserved;
    }

    function testFlashLoanRollsBackFirstCollectionWhenFinalAssetIsShortAndRetries() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        uint256 supply = IERC20(token).totalSupply();
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (address[] memory assets, uint256[] memory amounts, uint256[] memory fees) =
            flashLoans.quoteFlashLoan(basketId, 1 ether);
        assertEq(assets.length, 2);
        assertGt(fees[0], 1);
        assertGt(fees[1], 1);
        MockERC20(assets[0]).mint(address(receiver), fees[0]);
        MockERC20(assets[1]).mint(address(receiver), fees[1] - 1);

        FlashRepaymentSnapshot[] memory before = new FlashRepaymentSnapshot[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            // Finite, nonzero allowances must survive the callback's reverted approvals.
            receiver.approveProtocol(assets[i], fees[i] / 2);
            before[i] = _flashRepaymentSnapshot(basketId, assets[i], address(receiver));
        }

        vm.expectCall(
            assets[0], abi.encodeCall(IERC20.transferFrom, (address(receiver), address(diamond), amounts[0] + fees[0]))
        );
        uint256 finalRepayment = amounts[1] + fees[1];
        vm.expectRevert(
            abi.encodeWithSelector(
                IERC20Errors.ERC20InsufficientBalance.selector, address(receiver), finalRepayment - 1, finalRepayment
            ),
            assets[1]
        );
        receiver.execute(basketId, 1 ether, "");
        assertEq(IERC20(token).totalSupply(), supply);
        for (uint256 i; i < assets.length; ++i) {
            FlashRepaymentSnapshot memory afterFailure = _flashRepaymentSnapshot(basketId, assets[i], address(receiver));
            assertEq(abi.encode(afterFailure), abi.encode(before[i]), "repayment rollback");
        }

        MockERC20(assets[1]).mint(address(receiver), 1);
        receiver.execute(basketId, 1 ether, "");
        assertEq(IERC20(token).totalSupply(), supply);
        for (uint256 i; i < assets.length; ++i) {
            FlashRepaymentSnapshot memory afterRetry = _flashRepaymentSnapshot(basketId, assets[i], address(receiver));
            assertEq(afterRetry.vault, before[i].vault);
            assertEq(afterRetry.basketReserved, before[i].basketReserved);
            assertEq(afterRetry.unreserved, before[i].unreserved);
            assertEq(afterRetry.globalReserved, before[i].globalReserved + fees[i]);
            assertEq(afterRetry.feeReserved, before[i].feeReserved + fees[i]);
            assertEq(afterRetry.treasury, before[i].treasury + fees[i]);
            assertEq(afterRetry.diamondBalance, before[i].diamondBalance + fees[i]);
            assertEq(afterRetry.borrowerBalance, 0);
            assertEq(afterRetry.allowance, 0);
        }
    }

    function _flashRepaymentSnapshot(uint256 basketId, address asset, address borrower)
        private
        view
        returns (FlashRepaymentSnapshot memory state)
    {
        state.vault = baskets.vaultBalance(basketId, asset);
        state.basketReserved = custody.reservedByAccount(custody.basketCustodyAccount(basketId), asset);
        state.globalReserved = custody.globalReservedByToken(asset);
        state.feeReserved = custody.reservedByAccount(custody.feeCustodyAccount(), asset);
        state.treasury = globalRewards.treasuryAccrued(asset);
        state.diamondBalance = IERC20(asset).balanceOf(address(diamond));
        state.borrowerBalance = IERC20(asset).balanceOf(borrower);
        state.allowance = IERC20(asset).allowance(borrower, address(diamond));
        state.unreserved = custody.unreservedBalance(asset);
    }

    function testFlashCallbackCanMintThroughOrdinaryBasketEntrypoint() public {
        (uint256 basketId, address token) = _createDefaultBasket(0.01 ether, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (,, uint256[] memory fees) = flashLoans.quoteFlashLoan(basketId, 1 ether);
        uint256[] memory maximums = baskets.quoteMint(basketId, 1 ether);
        assetA.mint(address(receiver), maximums[0] + fees[0]);
        assetB.mint(address(receiver), maximums[1] + fees[1]);
        receiver.approveProtocol(address(assetA), type(uint256).max);
        receiver.approveProtocol(address(assetB), type(uint256).max);
        receiver.setReentryData(
            abi.encodeCall(IStaticsBasket.mint, (basketId, 1 ether, address(receiver), LibPackedAmounts.pack(maximums)))
        );

        receiver.execute(basketId, 1 ether, bytes(""));

        assertTrue(receiver.reentrySucceeded());
        assertEq(IERC20(token).balanceOf(address(receiver)), 1 ether);
    }

    function testFlashCallbackCanRedeemThroughOrdinaryBasketEntrypoint() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        uint256[] memory receiverBacking = baskets.quoteMint(basketId, 1 ether);
        _fundAndApprove(alice, receiverBacking[0], receiverBacking[1]);
        vm.prank(alice);
        baskets.mint(basketId, 1 ether, address(receiver), LibPackedAmounts.pack(receiverBacking));
        receiver.setReentryData(
            abi.encodeCall(IStaticsBasket.redeem, (basketId, 1 ether, address(receiver), LibPackedAmounts.zeros(2)))
        );

        receiver.execute(basketId, 1 ether, bytes(""));

        assertTrue(receiver.reentrySucceeded());
        assertEq(IERC20(token).balanceOf(address(receiver)), 0);
        assertGt(assetA.balanceOf(address(receiver)), 0);
        assertGt(assetB.balanceOf(address(receiver)), 0);
    }

    function testFlashDeficitDoesNotExposeLoanedSurplusAsUnreserved() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        uint256 donatedSurplus = 3 ether;
        uint256 amount = 4 ether;
        assetA.mint(address(diamond), donatedSurplus);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        uint256 fee = flashLoans.quoteFlashLoanAsset(address(assetA), amount);
        assetA.mint(address(receiver), fee);
        receiver.setReentryData(abi.encodeCall(IStaticsCustody.unreservedBalance, (address(assetA))));

        receiver.executeAsset(address(assetA), amount, bytes("surplus isolation"));

        assertTrue(receiver.reentrySucceeded());
        assertEq(abi.decode(receiver.reentryResult(), (uint256)), 0);
        assertEq(custody.unreservedBalance(address(assetA)), donatedSurplus);
        assertEq(assetA.balanceOf(address(diamond)), custody.globalReservedByToken(address(assetA)) + donatedSurplus);
    }

    function testFlashCallbackCannotNestFlashLoan() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (,, uint256[] memory fees) = flashLoans.quoteFlashLoan(basketId, 1 ether);
        assetA.mint(address(receiver), fees[0]);
        assetB.mint(address(receiver), fees[1]);
        receiver.setReentryData(
            abi.encodeCall(IStaticsFlashLoan.flashLoan, (basketId, 1 ether, address(receiver), bytes("nested")))
        );

        receiver.execute(basketId, 1 ether, bytes("outer"));

        assertFalse(receiver.reentrySucceeded());
        assertEq(bytes4(receiver.reentryResult()), ReentrancyGuardTransient.ReentrancyGuardReentrantCall.selector);
    }

    function testFlashCallbackCannotNestFlashLoanAgainstSiblingBasket() public {
        (uint256 firstBasketId, address firstToken) = _createDefaultBasket(0, 0);
        (uint256 secondBasketId, address secondToken) = _createDefaultBasket(0, 0);
        _mintShares(firstBasketId, firstToken, alice, 10 ether);
        _mintShares(secondBasketId, secondToken, bob, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (,, uint256[] memory fees) = flashLoans.quoteFlashLoan(firstBasketId, 1 ether);
        assetA.mint(address(receiver), fees[0]);
        assetB.mint(address(receiver), fees[1]);
        bytes32 secondAccount = custody.basketCustodyAccount(secondBasketId);
        uint256 secondVaultBefore = baskets.vaultBalance(secondBasketId, address(assetA));
        uint256 secondReservedBefore = custody.reservedByAccount(secondAccount, address(assetA));
        receiver.setReentryData(
            abi.encodeCall(
                IStaticsFlashLoan.flashLoan, (secondBasketId, 1 ether, address(receiver), bytes("nested sibling"))
            )
        );

        receiver.execute(firstBasketId, 1 ether, bytes("outer"));

        assertFalse(receiver.reentrySucceeded());
        assertEq(bytes4(receiver.reentryResult()), ReentrancyGuardTransient.ReentrancyGuardReentrantCall.selector);
        assertEq(baskets.vaultBalance(secondBasketId, address(assetA)), secondVaultBefore);
        assertEq(custody.reservedByAccount(secondAccount, address(assetA)), secondReservedBefore);
    }

    function testInvalidFlashCallbackRevertsAllCustodyAndVaultChanges() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintShares(basketId, token, alice, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        bytes32 account = custody.basketCustodyAccount(basketId);
        uint256 vaultBefore = baskets.vaultBalance(basketId, address(assetA));
        uint256 accountBefore = custody.reservedByAccount(account, address(assetA));
        uint256 globalBefore = custody.globalReservedByToken(address(assetA));
        uint256 balanceBefore = assetA.balanceOf(address(diamond));
        receiver.setCallbackResult(bytes32(uint256(1)));

        vm.expectRevert();
        receiver.execute(basketId, 1 ether, bytes("invalid callback"));

        assertEq(baskets.vaultBalance(basketId, address(assetA)), vaultBefore);
        assertEq(custody.reservedByAccount(account, address(assetA)), accountBefore);
        assertEq(custody.globalReservedByToken(address(assetA)), globalBefore);
        assertEq(assetA.balanceOf(address(diamond)), balanceBefore);
    }

    function testFlashDisbursementTokenHookCannotEnterPersistentValuePath() public {
        (uint256 basketId, MockReentrantERC20 reentrant, address token) = _createReentrantFlashBasket();
        _mintReentrantBasketSupply(basketId, token, reentrant, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (,, uint256[] memory fees) = flashLoans.quoteFlashLoan(basketId, 1 ether);
        reentrant.mint(address(receiver), fees[0]);
        assetB.mint(address(receiver), fees[1]);
        reentrant.setCallback(
            address(diamond),
            address(diamond),
            abi.encodeCall(IStaticsGlobalRewards.distributeTreasuryFees, (address(reentrant)))
        );

        receiver.execute(basketId, 1 ether, bytes("outbound hook"));

        assertFalse(reentrant.reentrySucceeded());
        assertEq(bytes4(reentrant.reentryResult()), ReentrancyGuard.ReentrancyGuardReentrantCall.selector);
    }

    function testFlashRepaymentTokenHookCannotEnterPersistentValuePath() public {
        (uint256 basketId, MockReentrantERC20 reentrant, address token) = _createReentrantFlashBasket();
        _mintReentrantBasketSupply(basketId, token, reentrant, 10 ether);
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        (,, uint256[] memory fees) = flashLoans.quoteFlashLoan(basketId, 1 ether);
        reentrant.mint(address(receiver), fees[0]);
        assetB.mint(address(receiver), fees[1]);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(address(reentrant));
        reentrant.setCallback(
            address(receiver),
            address(diamond),
            abi.encodeCall(IStaticsGlobalRewards.distributeTreasuryFees, (address(reentrant)))
        );

        receiver.execute(basketId, 1 ether, bytes("repayment hook"));

        assertFalse(reentrant.reentrySucceeded());
        assertEq(bytes4(reentrant.reentryResult()), ReentrancyGuard.ReentrancyGuardReentrantCall.selector);
        assertEq(globalRewards.treasuryAccrued(address(reentrant)), treasuryBefore + fees[0]);
    }

    function testOutboundTaxCannotReduceFlashPrincipalOrBasketBacking() public {
        MockOutboundFeeERC20 taxed = new MockOutboundFeeERC20();
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets[0] = address(taxed);
        params.flashFeeBps = 0;
        (uint256 basketId, address token) = _launchBasket(params, alice, 1 ether);
        uint256 launchSupply = IERC20(token).totalSupply();
        taxed.mint(alice, 21 ether);
        assetB.mint(alice, 50 ether);
        vm.startPrank(alice);
        taxed.approve(address(diamond), type(uint256).max);
        assetB.approve(address(diamond), type(uint256).max);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(baskets.quoteMint(basketId, 10 ether)));
        vm.stopPrank();
        MockFlashBorrower receiver = new MockFlashBorrower(address(diamond));
        taxed.setTaxedSender(address(diamond));
        bytes32 account = custody.basketCustodyAccount(basketId);
        uint256 vaultBefore = baskets.vaultBalance(basketId, address(taxed));
        uint256 reservedBefore = custody.reservedByAccount(account, address(taxed));
        uint256 diamondBefore = taxed.balanceOf(address(diamond));

        vm.expectPartialRevert(FlashLoanFacet.IncompatibleFlashAsset.selector);
        receiver.execute(basketId, 1 ether, bytes("taxed disbursement"));

        assertEq(baskets.vaultBalance(basketId, address(taxed)), vaultBefore);
        assertEq(custody.reservedByAccount(account, address(taxed)), reservedBefore);
        assertEq(taxed.balanceOf(address(diamond)), diamondBefore);
        assertEq(taxed.balanceOf(address(receiver)), 0);
        assertEq(IERC20(token).totalSupply(), launchSupply + 10 ether);
    }

    function testLiquidityInterfacesAreDiscoverable() public view {
        assertTrue(IERC165(address(diamond)).supportsInterface(type(IStaticsLending).interfaceId));
        assertTrue(IERC165(address(diamond)).supportsInterface(type(IStaticsFlashLoan).interfaceId));
    }

    function testGuardianCanPauseBorrowWithoutBlockingRepay() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 10 ether);
        vm.prank(guardian);
        governance.pause(1 << 1);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(IStaticsBasketErrors.ActionPaused.selector, 1 << 1));
        lending.borrow(basketId, 1 ether, alice);
    }

    function testFuzzBorrowRepayUsesStoredExactPrincipals(uint256 rawSharesIn) public {
        uint256 sharesIn = bound(rawSharesIn, 1e12, 10 ether);
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 20 ether);

        vm.startPrank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, sharesIn, alice);
        assetA.approve(address(diamond), principals[0]);
        assetB.approve(address(diamond), principals[1]);
        lending.repay(loanId);
        vm.stopPrank();

        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.LoanNotFound.selector, loanId));
        lending.loan(loanId);
        assertEq(lending.outstandingPrincipal(basketId, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(basketId, address(assetB)), 0);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(StaticsBasketToken(token).spendableBalanceOf(alice), IERC20(token).balanceOf(alice));
    }

    function testFuzzExtensionQuotesStoredPrincipalsWithUpwardRounding(uint256 rawSharesIn) public {
        uint256 sharesIn = bound(rawSharesIn, 1e12, 10 ether);
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintWalletShares(basketId, alice, 20 ether);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, sharesIn, alice);
        (, uint256[] memory fees) = lending.quoteExtension(loanId);

        assertEq(fees[0], Math.mulDiv(principals[0], 25, 10_000, Math.Rounding.Ceil));
        assertEq(fees[1], Math.mulDiv(principals[1], 25, 10_000, Math.Rounding.Ceil));
        assetA.mint(alice, fees[0]);
        assetB.mint(alice, fees[1]);
        vm.startPrank(alice);
        assetA.approve(address(diamond), fees[0]);
        assetB.approve(address(diamond), fees[1]);
        uint256[] memory received = lending.extend(loanId, LibPackedAmounts.pack(fees));
        vm.stopPrank();

        assertEq(received, fees);
        assertEq(lending.loan(loanId).principals, principals);
    }

    function testSplitOriginationFeesCarryConstituentRemainders() public {
        MockERC20 lowDecimal = new MockERC20("Low Decimal", "LOW", 0);
        address[] memory assets = new address[](2);
        assets[0] = address(assetA);
        assets[1] = address(lowDecimal);
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = 1 ether;
        amounts[1] = 2;
        IStaticsBasket.CreateBasketParams memory params = IStaticsBasket.CreateBasketParams({
            name: "Low Decimal Basket",
            symbol: "sLOW",
            assets: assets,
            bundleAmounts: amounts,
            mintFeeTiers: _singleFeeTier(0),
            redemptionFeeTiers: _singleFeeTier(0),
            flashFeeBps: 0,
            originationFeeBps: 100,
            extensionFeeBps: 0,
            ltvBps: 9_500,
            recoveryPenaltyBps: 500,
            loanDuration: 30 days
        });
        (uint256 basketId,) = _launchBasket(params, alice, 1 ether);
        vm.startPrank(alice);
        assetA.mint(alice, 100 ether);
        lowDecimal.mint(alice, 200);
        assetA.approve(address(diamond), type(uint256).max);
        lowDecimal.approve(address(diamond), type(uint256).max);
        uint256[] memory mintInputs = baskets.quoteMint(basketId, 100 ether);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(mintInputs));
        for (uint256 i; i < 100; ++i) {
            (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 1 ether, alice);
            assetA.approve(address(diamond), principals[0]);
            lowDecimal.approve(address(diamond), principals[1]);
            lending.repay(loanId);
        }
        vm.stopPrank();

        assertEq(globalRewards.treasuryAccrued(address(lowDecimal)), 2);
    }

    function _mintWalletShares(uint256 basketId, address user, uint256 shares) private {
        uint256[] memory quote = baskets.quoteMint(basketId, shares);
        _fundAndApprove(user, quote[0], quote[1]);
        vm.prank(user);
        baskets.mint(basketId, shares, user, LibPackedAmounts.pack(quote));
    }

    function _createReentrantFlashBasket()
        private
        returns (uint256 basketId, MockReentrantERC20 reentrant, address token)
    {
        reentrant = new MockReentrantERC20();
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0.01 ether, 0);
        params.assets[0] = address(reentrant);
        (basketId, token) = _launchBasket(params, alice, 1 ether);
    }

    function _mintReentrantBasketSupply(uint256 basketId, address token, MockReentrantERC20 reentrant, uint256 shares)
        private
    {
        uint256[] memory maximums = baskets.quoteMint(basketId, shares);
        reentrant.mint(alice, maximums[0]);
        assetB.mint(alice, maximums[1]);
        vm.startPrank(alice);
        reentrant.approve(address(diamond), type(uint256).max);
        assetB.approve(address(diamond), type(uint256).max);
        baskets.mint(basketId, shares, alice, LibPackedAmounts.pack(maximums));
        vm.stopPrank();
        assertEq(IERC20(token).balanceOf(alice), shares);
    }

    function _mintShares(uint256 basketId, address token, address user, uint256 shares) private {
        _mintWalletShares(basketId, user, shares);
        assertEq(IERC20(token).balanceOf(user), shares);
    }
}
