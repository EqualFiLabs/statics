// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {IERC721Errors} from "@openzeppelin/contracts/interfaces/draft-IERC6093.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {IStaticsPosition, IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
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

    function test_CreateAndStakeRollsBackPaidCreationWhenLaterRewardIsRestricted() public {
        uint256 amount = 10 ether;
        stakingAsset.mint(alice, amount);
        vm.prank(alice);
        stakingAsset.approve(address(diamond), amount);
        address[] memory rewards = new address[](2);
        rewards[0] = address(assetA);
        rewards[1] = address(assetB);
        IStaticsRewardPolicy policy = IStaticsRewardPolicy(address(diamond));
        policy.addRewardRestriction(rewards[1]);

        IStaticsPosition positions = IStaticsPosition(address(diamond));
        uint256 nextId = positions.nextPositionId();
        uint256 payerEth = alice.balance;
        uint256 treasuryEth = treasury.balance;
        uint256 diamondEth = address(diamond).balance;

        vm.expectRevert(abi.encodeWithSelector(LibGlobalRewards.RewardAssetRestricted.selector, rewards[1]));
        vm.prank(alice);
        globalRewards.createAndStake{value: POSITION_FEE}(amount, alice, rewards);

        assertEq(positions.nextPositionId(), nextId);
        assertEq(positions.activeLegCount(nextId), 0);
        assertFalse(positions.positionInitializing(nextId));
        assertEq(IERC721(address(diamond)).balanceOf(alice), 0);
        vm.expectRevert(abi.encodeWithSelector(IERC721Errors.ERC721NonexistentToken.selector, nextId));
        IERC721(address(diamond)).ownerOf(nextId);
        assertEq(alice.balance, payerEth);
        assertEq(treasury.balance, treasuryEth);
        assertEq(address(diamond).balance, diamondEth);
        assertEq(stakingAsset.balanceOf(alice), amount);
        assertEq(stakingAsset.allowance(alice, address(diamond)), amount);
        _assertStakeCustody(0);
        for (uint256 i; i < rewards.length; ++i) {
            IStaticsGlobalRewards.RewardAssetView memory book = globalRewards.rewardAsset(rewards[i]);
            assertEq(book.pendingStake + book.eligibleStake, 0);
            assertEq(book.pendingWeight + book.eligibleWeight, 0);
        }

        policy.removeRewardRestriction(rewards[1]);
        vm.prank(alice);
        uint256 positionId = globalRewards.createAndStake{value: POSITION_FEE}(amount, alice, rewards);

        assertEq(positionId, nextId);
        assertEq(positions.nextPositionId(), nextId + 1);
        assertEq(positions.activeLegCount(positionId), 1);
        assertEq(IERC721(address(diamond)).ownerOf(positionId), alice);
        assertEq(IERC721(address(diamond)).balanceOf(alice), 1);
        assertEq(alice.balance, payerEth - POSITION_FEE);
        assertEq(treasury.balance, treasuryEth + POSITION_FEE);
        assertEq(address(diamond).balance, diamondEth);
        assertEq(stakingAsset.balanceOf(alice), 0);
        assertEq(stakingAsset.allowance(alice, address(diamond)), 0);
        _assertStakeCustody(amount);
        assertEq(globalRewards.stakePosition(positionId).stakedBalance, amount);
        assertEq(globalRewards.positionRewardAssets(positionId).length, rewards.length);
        for (uint256 i; i < rewards.length; ++i) {
            IStaticsGlobalRewards.RewardSelectionView memory selection =
                globalRewards.rewardSelection(positionId, rewards[i]);
            assertTrue(selection.selected);
            assertEq(selection.pendingStake, amount);
            assertEq(globalRewards.rewardAsset(rewards[i]).pendingStake, amount);
        }
    }

    function _assertStakeCustody(uint256 amount) private view {
        assertEq(globalRewards.totalStaked(), amount);
        assertEq(stakingAsset.balanceOf(address(diamond)), amount);
        assertEq(custody.globalReservedByToken(address(stakingAsset)), amount);
        assertEq(custody.reservedByAccount(custody.stakingCustodyAccount(), address(stakingAsset)), amount);
    }
}
