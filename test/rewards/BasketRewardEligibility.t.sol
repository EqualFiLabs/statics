// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract BasketRewardEligibilityTest is StaticsTestBase {
    function testLockedCollateralRemainsEligibleAndOriginationFeeDoesNot() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        uint256 launchSupply = IERC20(token).totalSupply();
        uint256[] memory inputs = baskets.quoteMint(basketId, 10 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(inputs));

        vm.warp(block.timestamp + 25 hours);

        vm.prank(alice);
        lending.borrow(basketId, 5 ether, alice);

        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
        assertEq(_eligibleWalletShares(token), 9.95 ether);
        assertEq(IERC20(token).totalSupply(), launchSupply + 9.95 ether);
    }

    function testRepaymentOnlyUnlocksAndKeepsRewardEligibility() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        uint256[] memory inputs = baskets.quoteMint(basketId, 10 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(inputs));
        vm.warp(block.timestamp + 25 hours);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 5 ether, alice);

        vm.startPrank(alice);
        assetA.approve(address(diamond), principals[0]);
        assetB.approve(address(diamond), principals[1]);
        lending.repay(loanId);
        vm.stopPrank();

        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(_eligibleWalletShares(token), 9.95 ether);
    }

    function testRecoveryRemovesOnlyBurnedSharesAndPreservesEarnedFees() public {
        (uint256 basketId, address token) = _createDefaultBasket(0.25 ether, 0);
        uint256[] memory inputs = baskets.quoteMint(basketId, 10 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 10 ether, alice, LibPackedAmounts.pack(inputs));
        vm.warp(block.timestamp + 25 hours);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 10 ether, alice);

        uint256[] memory bobInputs = baskets.quoteMint(basketId, 1 ether);
        _fundAndApprove(bob, bobInputs[0], bobInputs[1]);
        vm.prank(bob);
        baskets.mint(basketId, 1 ether, bob, LibPackedAmounts.pack(bobInputs));
        uint256 earnedBefore = StaticsBasketToken(token).rewardLedger().earned(alice, address(assetA));
        assertGt(earnedBefore, 0);

        uint256 burnShares = lending.quoteRecovery(loanId).burnShares;
        uint256 eligibleBefore = _eligibleWalletShares(token);
        vm.warp(lending.quoteRecovery(loanId).recoverableAt + 1);
        lending.recover(loanId);

        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 0);
        assertEq(IERC20(token).balanceOf(alice), eligibleBefore - burnShares);
        assertEq(_eligibleWalletShares(token), eligibleBefore - burnShares);
        assertEq(StaticsBasketToken(token).rewardLedger().earned(alice, address(assetA)), earnedBefore);
    }

    function _eligibleWalletShares(address token) private view returns (uint256 eligible) {
        (eligible,,,) = StaticsBasketToken(token).rewardLedger().walletEligibility(alice);
    }
}
