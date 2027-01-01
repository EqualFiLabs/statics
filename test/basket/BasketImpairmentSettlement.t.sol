// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC20Errors} from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {BasketImpairmentTestBase} from "../helpers/BasketImpairmentTestBase.sol";

contract BasketImpairmentSettlementTest is BasketImpairmentTestBase {
    function _borrow() private returns (uint256 loanId) {
        (loanId,) = _openCredit(id, 4 ether, alice, alice);
    }

    function testRepaymentWritesOffOnlyImpairedPrincipalAndAllowsExit() public {
        uint256 loanId = _borrow();
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        uint256 residual = baskets.vaultBalance(id, address(bad));
        uint256 reserved = custody.globalReservedByToken(address(bad));
        assetA.mint(alice, loan.principals[0]);
        uint256 healthyBefore = assetA.balanceOf(alice);
        _impair();
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.LoanImpairedPrincipalWrittenOff(loanId, alice, id, address(bad), loan.principals[1]);
        vm.prank(alice);
        lending.repay(loanId, payment);
        assertEq(healthyBefore - assetA.balanceOf(alice), loan.principals[0]);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(id, address(bad)), 0);
        assertEq(baskets.vaultBalance(id, address(bad)), residual);
        assertEq(custody.globalReservedByToken(address(bad)), reserved);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        uint256 shares = IERC20(token).balanceOf(alice);
        vm.prank(alice);
        impairment.redeemImpaired(id, shares, alice, LibPackedAmounts.zeros(2));
        assertEq(IERC20(token).balanceOf(alice), 0);
    }

    function testMissingHealthyRepaymentRollsBackWriteOffAndLocks() public {
        uint256 loanId = _borrow();
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        _impair();
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.startPrank(alice);
        assetA.approve(address(diamond), loan.principals[0] - 1);
        vm.expectRevert(
            abi.encodeWithSelector(
                IERC20Errors.ERC20InsufficientAllowance.selector,
                address(diamond),
                loan.principals[0] - 1,
                loan.principals[0]
            )
        );
        lending.repay(loanId, payment);
        vm.stopPrank();
        assertEq(lending.outstandingPrincipal(id, address(bad)), 0);
        assertEq(lending.loan(loanId).impairedPrincipals[1], loan.principals[1]);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4 ether);
    }

    function testLaterRepaymentFailureRollsBackEarlierPrincipalWriteOff() public {
        uint256 loanId = _borrow();
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        uint256 vault = baskets.vaultBalance(id, address(assetA));
        uint256 reserved = custody.globalReservedByToken(address(assetA));
        // A failed healthy payment leaves the impaired leg available for write-off.
        impairment.markBasketAssetImpaired(id, address(assetA));
        bytes memory payment = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.startPrank(alice);
        bad.approve(address(diamond), loan.principals[1] - 1);
        vm.expectRevert(
            abi.encodeWithSelector(
                IERC20Errors.ERC20InsufficientAllowance.selector,
                address(diamond),
                loan.principals[1] - 1,
                loan.principals[1]
            )
        );
        lending.repay(loanId, payment);
        vm.stopPrank();
        IStaticsLending.LoanView memory unchanged = lending.loan(loanId);
        assertEq(unchanged.principals[0], 0);
        assertEq(unchanged.principals[1], loan.principals[1]);
        assertEq(unchanged.impairedPrincipals[0], loan.principals[0]);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(id, address(bad)), loan.principals[1]);
        assertEq(baskets.vaultBalance(id, address(assetA)), vault);
        assertEq(custody.globalReservedByToken(address(assetA)), reserved);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4 ether);
        bad.mint(alice, loan.principals[1]);
        vm.prank(alice);
        bad.approve(address(diamond), loan.principals[1]);
        _repayCredit(loanId, alice);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), 0);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
    }

    function testRecoveryPreservesTimingAndHealthyPenaltyWithoutImpairedCalls() public {
        uint256 loanId = _borrow();
        uint256 residual = baskets.vaultBalance(id, address(bad));
        uint256 reserved = custody.globalReservedByToken(address(bad));
        IStaticsLending.RecoveryQuote memory original = lending.quoteRecovery(loanId);
        _impair();
        IStaticsLending.RecoveryQuote memory quote = lending.quoteRecovery(loanId);
        assertEq(quote.callerAmounts[0], original.callerAmounts[0]);
        assertEq(quote.protocolAmounts[0], original.protocolAmounts[0]);
        assertEq(quote.callerAmounts[1], 0);
        assertEq(quote.protocolAmounts[1], 0);
        vm.expectRevert(
            abi.encodeWithSelector(LibLoanRecovery.LoanNotRecoverable.selector, loanId, quote.recoverableAt)
        );
        lending.recover(loanId);
        vm.warp(quote.recoverableAt + 1);
        uint256 supply = IERC20(token).totalSupply();
        uint256 beforeHealthy = assetA.balanceOf(bob);
        uint256 holderAmount = quote.protocolAmounts[0] * 4_500 / 10_000;
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.BasketCreditFeeDistributed(
            loanId,
            id,
            address(assetA),
            IStaticsLending.BasketCreditFeeKind.Recovery,
            quote.protocolAmounts[0],
            holderAmount,
            0,
            quote.protocolAmounts[0] - holderAmount
        );
        vm.prank(bob);
        lending.recover(loanId);
        assertEq(assetA.balanceOf(bob) - beforeHealthy, quote.callerAmounts[0]);
        assertEq(holderRewards.basketHolderRewardReserve(id, address(assetA)), holderAmount);
        assertEq(holderRewards.basketHolderRewardReserve(id, address(bad)), 0);
        assertEq(IERC20(token).totalSupply(), supply - quote.burnShares);
        assertEq(lending.outstandingPrincipal(id, address(bad)), 0);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), 0);
        assertEq(baskets.vaultBalance(id, address(bad)), residual);
        assertEq(custody.globalReservedByToken(address(bad)), reserved);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(token).balanceOf(alice), 10 ether - quote.burnShares);
    }

    function testAllImpairedLoanCanCloseWithoutTokenTransfers() public {
        uint256 loanId = _borrow();
        _impair();
        impairment.markBasketAssetImpaired(id, address(assetA));
        vm.prank(bob);
        lending.closeImpaired(loanId);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), 0);
        assertEq(lending.outstandingPrincipal(id, address(bad)), 0);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
    }

    function testClosingOneLoanPreservesOtherLoanPrincipal() public {
        uint256 first = _borrow();
        IStaticsLending.LoanView memory loan = lending.loan(first);
        _mintTestShares(id, 10 ether);
        uint256 second = _borrow();
        _impair();
        _repayCredit(first, alice);
        assertEq(lending.outstandingPrincipal(id, address(assetA)), loan.principals[0]);
        assertEq(lending.outstandingPrincipal(id, address(bad)), 0);
        assertEq(lending.loan(second).impairedPrincipals[1], loan.principals[1]);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4 ether);
    }

    function testHealthyPoolUnwindBurnsPolWithoutTouchingImpairedBacking() public {
        IStaticsBasketLiquidity.CanonicalPoolView memory pool = basketLiquidity.canonicalPool(id, address(assetA));
        IStaticsProtocolPools protocol = IStaticsProtocolPools(address(diamond));
        uint256[] memory positions = protocol.protocolPolPositionIds(pool.poolId);
        assertEq(positions.length, 1);
        uint256 residual = baskets.vaultBalance(id, address(bad));
        uint256 reserved = custody.globalReservedByToken(address(bad));
        uint256 badTreasury = globalRewards.treasuryAccrued(address(bad));
        uint256 supply = IERC20(token).totalSupply();
        _impair();
        protocol.closeProtocolPolPosition(positions[0], 0, 0, block.timestamp + 1 days);
        vm.prank(bob);
        basketLiquidity.unwindBasketLiquidity(id, address(assetA));
        assertLt(IERC20(token).totalSupply(), supply);
        assertEq(baskets.vaultBalance(id, address(bad)), residual);
        assertEq(custody.globalReservedByToken(address(bad)), reserved);
        assertEq(custody.reservedByAccount(LibCustody.basketAccount(id), address(bad)), residual);
        assertEq(globalRewards.treasuryAccrued(address(bad)), badTreasury);
    }
}
