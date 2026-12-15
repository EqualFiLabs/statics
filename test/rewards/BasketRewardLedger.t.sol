// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";

contract BasketRewardLedgerTest is Test {
    address internal constant TOKEN = address(0x1001);
    address internal constant MANAGER = address(0x1002);
    address internal constant ASSET = address(0x1003);
    address internal constant SECOND_ASSET = address(0x1004);
    address internal constant ZAP = address(0x1005);
    address internal constant ALICE = address(0x1006);
    address internal constant BOB = address(0x1007);
    address internal constant UNSUPPORTED = address(0x1008);

    StaticsBasketRewardLedger internal ledger;

    function setUp() public {
        vm.warp(100 hours);
        address[] memory assets = new address[](2);
        assets[0] = ASSET;
        assets[1] = SECOND_ASSET;
        ledger = new StaticsBasketRewardLedger(address(this), MANAGER, TOKEN, assets, [address(0), ZAP, address(0)]);
    }

    function testOnlyTokenCanCheckpointAndOnlyProtocolCanChangeCredit() public {
        vm.prank(ALICE);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.UnauthorizedLedgerCaller.selector, ALICE));
        ledger.onBalanceChange(address(0), ALICE, 1, 0, 0);

        _move(address(0), ALICE, 1, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 20);

        vm.startPrank(ALICE);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.UnauthorizedLedgerCaller.selector, ALICE));
        ledger.accrueReserved(ASSET, 40);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.UnauthorizedLedgerCaller.selector, ALICE));
        ledger.takeReward(ALICE, ASSET);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.UnauthorizedLedgerCaller.selector, ALICE));
        ledger.takeTreasuryDust(ASSET);
        vm.stopPrank();
        assertEq(ledger.earned(ALICE, ASSET), 20);
    }

    function testFunderCannotRegisterAssetOrIndexAgainstEmptySupply() public {
        _move(address(0), ALICE, 1, 0, 0);
        vm.expectRevert(StaticsBasketRewardLedger.NoEligibleShares.selector);
        ledger.accrueReserved(ASSET, 20);
        vm.warp(124 hours);
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.UnsupportedRewardAsset.selector, UNSUPPORTED));
        ledger.accrueReserved(UNSUPPORTED, 40);
        ledger.accrueReserved(TOKEN, 10);
        assertEq(ledger.takeReward(ALICE, TOKEN), 10);
        assertEq(ledger.takeReward(ALICE, ASSET), 0);
    }

    function testDustConservesFundingAndKeepsUnpaidCreditsAfterExit() public {
        _move(address(0), ALICE, 1, 0, 0);
        _move(address(0), BOB, 2, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 7);
        _move(ALICE, address(0), 1, 1, 0);
        _move(BOB, address(0), 2, 2, 0);
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(ledger.takeTreasuryDust(ASSET), 1);
        assertEq(ledger.takeTreasuryDust(ASSET), 0);
        assertEq(ledger.takeReward(ALICE, ASSET), 2);
        assertEq(ledger.takeReward(BOB, ASSET), 4);
        assertEq(ledger.takeReward(BOB, ASSET), 0);
    }

    function testIndexCapacityRejectionPreservesExitAndOtherAssets() public {
        _move(address(0), ALICE, 1, 0, 0);
        vm.warp(124 hours);
        uint256 capacity = type(uint256).max / 1e27;
        assertTrue(ledger.canAccrueReserved(ASSET, capacity));
        assertFalse(ledger.canAccrueReserved(ASSET, capacity + 1));
        ledger.accrueReserved(ASSET, capacity);

        assertFalse(ledger.canAccrueReserved(ASSET, 1));
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketRewardLedger.RewardCapacityExceeded.selector, ASSET));
        ledger.accrueReserved(ASSET, 1);
        ledger.accrueReserved(SECOND_ASSET, 1);
        _move(ALICE, address(0), 1, 1, 0);
        assertEq(ledger.takeReward(ALICE, ASSET), capacity);
        assertEq(ledger.takeReward(ALICE, SECOND_ASSET), 1);
    }

    function _move(address from, address to, uint256 value, uint256 fromBalance, uint256 toBalance) internal {
        vm.prank(TOKEN);
        ledger.onBalanceChange(from, to, value, fromBalance, toBalance);
    }
}
