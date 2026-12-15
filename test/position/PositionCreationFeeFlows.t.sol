// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract PositionCreationFeeFlowsTest is StaticsTestBase {
    uint256 internal constant POSITION_FEE = 0.001 ether;

    IStaticsPositionFees internal positionFees;

    function setUp() public override {
        super.setUp();
        positionFees = IStaticsPositionFees(address(diamond));
        positionFees.setPositionCreationFee(POSITION_FEE);
    }

    function test_CreateAndStakePaysOnceAndExistingPositionStakeIsFree() public {
        stakingAsset.mint(alice, 20 ether);
        vm.prank(alice);
        stakingAsset.approve(address(diamond), type(uint256).max);
        address[] memory rewardAssets = new address[](0);
        uint256 treasuryBefore = treasury.balance;

        vm.prank(alice);
        uint256 positionId = globalRewards.createAndStake{value: POSITION_FEE}(10 ether, alice, rewardAssets);

        assertEq(treasury.balance, treasuryBefore + POSITION_FEE);
        vm.prank(alice);
        globalRewards.stake(positionId, 10 ether);
        assertEq(treasury.balance, treasuryBefore + POSITION_FEE);
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).stakedBalance, 20 ether);
    }
}
