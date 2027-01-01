// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {SelectiveCreditTestFacet, SelectiveCreditTestTools} from "../helpers/SelectiveCreditTestFacet.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IUnlockCallback} from "@uniswap/v4-core/src/interfaces/callback/IUnlockCallback.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

contract BasketWalletLocksTest is CanonicalPoolTestBase, IUnlockCallback {
    uint256 private basketId;
    StaticsBasketToken private token;

    function setUp() public override {
        super.setUp();
        address deployed;
        (basketId, deployed) = _createDefaultBasket(0, 0);
        token = StaticsBasketToken(deployed);
        uint256[] memory quote = baskets.quoteMint(basketId, 10 ether);
        _fundAndApprove(alice, quote[0], quote[1]);
        vm.prank(alice);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(quote));
    }

    function testOnlyTheDiamondChangesCreditLocks() public {
        vm.startPrank(alice);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketToken.OnlyProtocol.selector, alice));
        token.lockCredit(alice, 1 ether);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketToken.OnlyProtocol.selector, alice));
        token.closeCredit(alice, 1 ether, 0);
        vm.stopPrank();
    }

    function testAuthorizedDistributorAndBurnLeaveAllLockedSharesInTheWallet() public {
        _lock(7 ether);
        basketAdmin.setBasketDistributor(basketId, bob, true);
        vm.prank(alice);
        token.approve(bob, 4 ether);
        vm.prank(bob);
        vm.expectRevert(_insufficient(4 ether, 3 ether));
        token.transferFrom(alice, bob, 4 ether);
        assertEq(token.allowance(alice, bob), 4 ether);

        vm.prank(alice);
        token.transfer(bob, 2 ether);
        vm.prank(address(diamond));
        token.burn(alice, 1 ether);

        assertEq(token.balanceOf(alice), 7 ether);
        assertEq(token.balanceOf(bob), 2 ether);
        assertEq(token.lockedBalanceOf(alice), 7 ether);
        assertEq(token.spendableBalanceOf(alice), 0);
        vm.prank(alice);
        vm.expectRevert(_insufficient(1, 0));
        baskets.redeem(basketId, 1, alice, LibPackedAmounts.zeros(2));
    }

    function testExactProtocolTransferDoesNotSpendLockedShares() public {
        _lock(7 ether);
        vm.expectRevert(_insufficient(4 ether, 3 ether));
        this.transferWithExactTicket(4 ether);

        vm.prank(address(diamond));
        token.closeCredit(alice, 1 ether, 0);
        this.transferWithExactTicket(4 ether);
        assertEq(token.lockedBalanceOf(alice), 6 ether);
        assertEq(token.spendableBalanceOf(alice), 0);
    }

    function transferWithExactTicket(uint256 amount) external {
        // The isolated runner requires authorization and use in the same outer call.
        vm.prank(address(diamond));
        token.authorizeProtocolTransfer(alice, address(diamond), amount);
        vm.prank(alice);
        token.transfer(address(diamond), amount);
    }

    function testPoolSettlementBudgetDoesNotSpendLockedShares() public {
        _lock(7 ether);
        uint256 poolBalanceBefore = token.balanceOf(address(poolManager));
        vm.expectRevert(_insufficient(4 ether, 3 ether));
        poolManager.unlock(abi.encode(4 ether));
        assertEq(token.balanceOf(alice), 10 ether);
        assertEq(token.balanceOf(address(poolManager)), poolBalanceBefore);
    }

    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        require(msg.sender == address(poolManager), "only pool manager");
        uint256 amount = abi.decode(data, (uint256));
        vm.prank(address(diamond));
        token.authorizePoolSettlement(amount, 0);
        vm.prank(alice);
        token.transfer(address(poolManager), amount);
        return "";
    }

    function testSelectiveLoanProtectsLockedSharesAcrossRealDebits() public {
        SelectiveCreditTestFacet credit = SelectiveCreditTestTools.install(address(diamond));
        uint256[] memory gross = new uint256[](2);
        gross[0] = 13.3 ether;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), 7 ether, "");
        vm.prank(alice);
        credit.borrowSelective(draw, alice);
        assertEq(token.lockedBalanceOf(alice), 7 ether);
        assertEq(token.spendableBalanceOf(alice), 3 ether);

        uint256 excessive = 3 ether + 1;
        basketAdmin.setBasketDistributor(basketId, bob, true);
        vm.prank(alice);
        vm.expectRevert(_insufficient(excessive, 3 ether));
        token.transfer(bob, excessive);
        vm.expectRevert(_insufficient(excessive, 3 ether));
        poolManager.unlock(abi.encode(excessive));
        vm.prank(address(diamond));
        vm.expectRevert(_insufficient(excessive, 3 ether));
        token.burn(alice, excessive);
        vm.prank(alice);
        vm.expectRevert(_insufficient(excessive, 3 ether));
        baskets.redeem(basketId, excessive, alice, LibPackedAmounts.zeros(2));

        vm.prank(alice);
        baskets.redeem(basketId, 3 ether, alice, LibPackedAmounts.zeros(2));
        assertEq(token.balanceOf(alice), 7 ether);
        assertEq(token.lockedBalanceOf(alice), 7 ether);
    }

    function testLockAndClosePreserveWarmupAndRecoveryBurnPreservesSiblingLock() public {
        IStaticsBasketRewardLedger ledger = token.rewardLedger();
        (, uint256 pending, uint40 started, uint40 matures) = ledger.walletEligibility(alice);
        assertEq(pending, 10 ether);
        _lock(4 ether);
        _lock(5 ether);

        (uint256 eligible, uint256 currentPending, uint40 currentStart, uint40 currentMaturity) =
            ledger.walletEligibility(alice);
        assertEq(eligible, 0);
        assertEq(currentPending, pending);
        assertEq(currentStart, started);
        assertEq(currentMaturity, matures);
        vm.warp(matures);
        assertEq(ledger.effectiveEligibleShares(), 10 ether);
        vm.prank(address(diamond));
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketToken.InvalidCreditLock.selector, alice, 4 ether, 5 ether));
        token.closeCredit(alice, 4 ether, 5 ether);
        vm.prank(address(diamond));
        token.closeCredit(alice, 4 ether, 3 ether);
        assertEq(ledger.effectiveEligibleShares(), 7 ether);
        assertEq(token.lockedBalanceOf(alice), 5 ether);
        assertEq(token.spendableBalanceOf(alice), 2 ether);
        vm.prank(address(diamond));
        token.closeCredit(alice, 5 ether, 0);
        assertEq(ledger.effectiveEligibleShares(), 7 ether);
        assertEq(token.spendableBalanceOf(alice), 7 ether);
    }

    function testFuzzOnlySpendableSharesCanBeTransferred(uint256 shares) public {
        shares = bound(shares, 1, 10 ether);
        _lock(shares);
        uint256 spendable = 10 ether - shares;
        basketAdmin.setBasketDistributor(basketId, bob, true);
        vm.startPrank(alice);
        vm.expectRevert(_insufficient(spendable + 1, spendable));
        token.transfer(bob, spendable + 1);
        token.transfer(bob, spendable);
        vm.stopPrank();
        assertEq(token.balanceOf(alice), shares);
        assertEq(token.lockedBalanceOf(alice), shares);
    }

    function _lock(uint256 amount) private {
        vm.prank(address(diamond));
        token.lockCredit(alice, amount);
    }

    function _insufficient(uint256 requested, uint256 available) private view returns (bytes memory) {
        return
            abi.encodeWithSelector(
                StaticsBasketToken.InsufficientSpendableBalance.selector, alice, requested, available
            );
    }
}
