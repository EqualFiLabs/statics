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

    function testFreshRoundingAndWeightedPendingTopUps() public {
        vm.warp(100 hours + 1);
        _move(address(0), ALICE, 9, 0, 0);
        _assertEligibility(ALICE, 0, 9, 100 hours + 1, 125 hours);

        vm.warp(112 hours + 1);
        _move(address(0), ALICE, 3, 0, 9);
        _assertEligibility(ALICE, 0, 12, 103 hours + 1, 128 hours);

        vm.warp(120 hours + 1);
        _move(address(0), ALICE, 4, 0, 12);
        _assertEligibility(ALICE, 0, 16, 107 hours + 15 minutes + 1, 132 hours);

        vm.warp(132 hours - 1);
        assertEq(ledger.effectiveEligibleShares(), 0);
        vm.warp(132 hours);
        assertEq(ledger.effectiveEligibleShares(), 16);
        ledger.accrueReserved(ASSET, 32);
        assertEq(ledger.earned(ALICE, ASSET), 32);
    }

    function testDebitConsumesPendingAndTheRecipientStartsASeparateWarmUp() public {
        _move(address(0), ALICE, 8, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 40);
        _move(address(0), ALICE, 4, 0, 8);
        vm.warp(130 hours);
        _move(ALICE, BOB, 3, 12, 0);
        _assertEligibility(ALICE, 8, 1, 124 hours, 148 hours);
        _assertEligibility(BOB, 0, 3, 130 hours, 154 hours);
        assertEq(ledger.effectiveEligibleShares(), 8);

        _move(ALICE, MANAGER, 2, 9, 0);
        _assertEligibility(ALICE, 7, 0, 0, 0);
        _assertEligibility(MANAGER, 0, 0, 0, 0);
        _move(address(0), ZAP, 7, 0, 0);
        _move(ZAP, BOB, 1, 7, 3);
        _assertEligibility(ZAP, 0, 0, 0, 0);
        _assertEligibility(BOB, 0, 4, 130 hours, 154 hours);

        assertEq(ledger.takeReward(ALICE, ASSET), 40);
        ledger.accrueReserved(ASSET, 14);
        assertEq(ledger.takeReward(ALICE, ASSET), 14);
        assertEq(ledger.takeReward(BOB, ASSET), 0);
        vm.warp(154 hours);
        assertEq(ledger.effectiveEligibleShares(), 11);
    }

    function testNoOpMovementsLeaveTimingAndCreditIntact() public {
        _move(address(0), ALICE, 12, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 12);
        _move(address(0), ALICE, 5, 0, 12);
        vm.warp(125 hours + 1);
        _move(ALICE, ALICE, 13, 17, 17);
        _move(ALICE, BOB, 0, 17, 0);
        _assertEligibility(ALICE, 12, 5, 124 hours, 148 hours);
        _assertEligibility(BOB, 0, 0, 0, 0);
        assertEq(ledger.earned(ALICE, ASSET), 12);
        assertEq(ledger.earned(BOB, ASSET), 0);
    }

    function testFeesJustBeforeAndAtMaturityFollowDormantWeights() public {
        _move(address(0), ALICE, 2, 0, 0);
        vm.warp(101 hours + 1);
        _move(address(0), BOB, 1, 0, 0);
        vm.warp(126 hours - 1);
        ledger.accrueReserved(ASSET, 10);
        ledger.accrueReserved(SECOND_ASSET, 5);
        assertEq(ledger.earned(BOB, ASSET), 0);
        assertEq(ledger.effectiveEligibleShares(), 2);

        vm.warp(126 hours);
        assertEq(ledger.effectiveEligibleShares(), 3);
        ledger.accrueReserved(ASSET, 9);
        ledger.accrueReserved(SECOND_ASSET, 6);
        vm.warp(block.timestamp + 365 days);
        ledger.accrueReserved(ASSET, 21);
        assertEq(ledger.takeReward(BOB, ASSET), 10);
        assertEq(ledger.takeReward(ALICE, ASSET), 30);
        assertEq(ledger.takeReward(BOB, SECOND_ASSET), 2);
        assertEq(ledger.takeReward(ALICE, SECOND_ASSET), 9);
    }

    function testMaturesAllTwentyFiveSlotsAfterLongInactivity() public {
        for (uint256 i; i < 25; ++i) {
            vm.warp(100 hours + i * 1 hours + 1);
            _move(address(0), address(uint160(0x2000 + i)), 1, 0, 0);
        }
        assertEq(ledger.effectiveEligibleShares(), 0);
        vm.warp(125 hours);
        assertEq(ledger.effectiveEligibleShares(), 1);
        vm.warp(365 days);
        assertEq(ledger.effectiveEligibleShares(), 25);

        uint256 gasBefore = gasleft();
        ledger.accrueReserved(ASSET, 100);
        emit log_named_uint("roll-all-occupied-maturity-slots", gasBefore - gasleft());
        for (uint256 i; i < 25; ++i) {
            assertEq(ledger.earned(address(uint160(0x2000 + i)), ASSET), 4);
        }
    }

    function testSplitFundingRetainsDenominatorCarryAndWalletFractions() public {
        _move(address(0), ALICE, 1, 0, 0);
        _move(address(0), BOB, 2, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 1);
        assertEq(ledger.takeReward(ALICE, ASSET), 0);
        assertEq(ledger.takeReward(BOB, ASSET), 0);

        _move(address(0), BOB, 3, 0, 2);
        _move(BOB, address(0), 3, 5, 0);
        (, uint256 remainder,,) = ledger.rewardIndexState(ASSET);
        assertEq(remainder, 1);

        ledger.accrueReserved(ASSET, 1);
        assertEq(ledger.takeReward(ALICE, ASSET), 0);
        assertEq(ledger.takeReward(BOB, ASSET), 1);
        ledger.accrueReserved(ASSET, 1);
        ledger.accrueReserved(SECOND_ASSET, 3);
        assertEq(ledger.takeReward(ALICE, ASSET), 1);
        assertEq(ledger.takeReward(BOB, ASSET), 1);
        assertEq(ledger.takeReward(ALICE, SECOND_ASSET), 1);
        assertEq(ledger.takeReward(BOB, SECOND_ASSET), 2);
    }

    function testRestakingDoesNotCarryFractionsAlreadyReconciledAsDust() public {
        _move(address(0), ALICE, 1, 0, 0);
        _move(address(0), BOB, 2, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 2);
        _move(ALICE, address(0), 1, 1, 0);
        _move(BOB, address(0), 2, 2, 0);
        assertEq(ledger.takeTreasuryDust(ASSET), 1);

        _move(address(0), ALICE, 1, 0, 0);
        _move(address(0), BOB, 2, 0, 0);
        vm.warp(148 hours);
        ledger.accrueReserved(ASSET, 2);
        assertEq(ledger.takeReward(ALICE, ASSET), 0);
        assertEq(ledger.takeReward(BOB, ASSET), 2);
        _move(ALICE, address(0), 1, 1, 0);
        _move(BOB, address(0), 2, 2, 0);
        assertEq(ledger.takeTreasuryDust(ASSET), 1);
    }

    function testFullPrecisionFundingFlushesWholeRemainderBeforeSupplyChanges() public {
        uint256 shares = 2e27;
        uint256 funding = type(uint256).max;
        _move(address(0), ALICE, shares, 0, 0);
        vm.warp(124 hours);
        assertTrue(ledger.canAccrueReserved(ASSET, funding));
        ledger.accrueReserved(ASSET, funding);

        (, uint256 remainder,,) = ledger.rewardIndexState(ASSET);
        assertEq(remainder, 1e27);
        _move(ALICE, address(0), 1, shares, 0);
        assertEq(ledger.takeTreasuryDust(ASSET), 1);
        assertEq(ledger.takeReward(ALICE, ASSET), funding - 1);
        _move(ALICE, address(0), shares - 1, shares - 1, 0);
        assertEq(ledger.takeTreasuryDust(ASSET), 0);
    }

    function testMaturityAndMatureDebitFlushBothAssetsBeforeFinalExit() public {
        uint256 oldShares = 3e27;
        uint256 newShares = oldShares + 1;
        _move(address(0), ALICE, oldShares, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, 4);
        ledger.accrueReserved(SECOND_ASSET, 8);
        _move(address(0), BOB, newShares, 0, 0);

        vm.warp(148 hours);
        _expectDust(ASSET, 1);
        _expectDust(SECOND_ASSET, 2);
        _move(ALICE, MANAGER, oldShares, oldShares, 0);
        assertEq(ledger.effectiveEligibleShares(), newShares);
        assertEq(ledger.earned(BOB, ASSET), 0);
        assertEq(ledger.earned(BOB, SECOND_ASSET), 0);

        ledger.accrueReserved(ASSET, 5);
        ledger.accrueReserved(SECOND_ASSET, 8);
        // Both asset remainders flush before the last exit reconciles the period.
        _expectDust(ASSET, 1);
        _expectDust(SECOND_ASSET, 1);
        _expectDust(ASSET, 1);
        _expectDust(SECOND_ASSET, 1);
        _move(BOB, MANAGER, newShares, newShares, oldShares);

        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(ledger.takeReward(ALICE, ASSET), 3);
        assertEq(ledger.takeReward(ALICE, SECOND_ASSET), 6);
        assertEq(ledger.takeReward(BOB, ASSET), 3);
        assertEq(ledger.takeReward(BOB, SECOND_ASSET), 6);
        assertEq(ledger.takeTreasuryDust(ASSET), 3);
        assertEq(ledger.takeTreasuryDust(SECOND_ASSET), 4);
    }

    function testFuzzIndependentAssetConservationAfterFullExit(uint256 a, uint256 b, uint256 x, uint256 y) public {
        a = bound(a, 1, 1e30);
        b = bound(b, 1, 1e30);
        x = bound(x, 1, 1e36);
        y = bound(y, 1, 1e36);
        _move(address(0), ALICE, a, 0, 0);
        _move(address(0), BOB, b, 0, 0);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, x);
        ledger.accrueReserved(SECOND_ASSET, y);
        uint256 paidFirst = ledger.takeReward(ALICE, ASSET);
        uint256 paidSecond = ledger.takeReward(BOB, SECOND_ASSET);
        _move(ALICE, MANAGER, a, a, 0);

        ledger.accrueReserved(ASSET, y);
        ledger.accrueReserved(SECOND_ASSET, x);
        _move(BOB, address(0), b, b, 0);
        assertEq(ledger.effectiveEligibleShares(), 0);
        paidFirst += ledger.takeReward(ALICE, ASSET) + ledger.takeReward(BOB, ASSET);
        paidSecond += ledger.takeReward(ALICE, SECOND_ASSET) + ledger.takeReward(BOB, SECOND_ASSET);
        assertEq(paidFirst + ledger.takeTreasuryDust(ASSET), x + y);
        assertEq(paidSecond + ledger.takeTreasuryDust(SECOND_ASSET), x + y);
        assertEq(ledger.takeTreasuryDust(ASSET), 0);
        assertEq(ledger.takeTreasuryDust(SECOND_ASSET), 0);
    }

    function _assertEligibility(address account, uint256 mature, uint256 pending, uint40 start, uint40 maturity)
        private
        view
    {
        (uint256 actualMature, uint256 actualPending, uint40 actualStart, uint40 actualMaturity) =
            ledger.walletEligibility(account);
        assertEq(actualMature, mature);
        assertEq(actualPending, pending);
        assertEq(actualStart, start);
        assertEq(actualMaturity, maturity);
    }

    function _expectDust(address asset, uint256 amount) private {
        vm.expectEmit(true, false, false, true, address(ledger));
        emit StaticsBasketRewardLedger.TreasuryDustAssigned(asset, amount);
    }

    function _move(address from, address to, uint256 value, uint256 fromBalance, uint256 toBalance) internal {
        vm.prank(TOKEN);
        ledger.onBalanceChange(from, to, value, fromBalance, toBalance);
    }
}
