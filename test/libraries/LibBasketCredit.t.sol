// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {Test} from "forge-std/Test.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";

contract LibBasketCreditTest is Test {
    function testFractionalSupplyAndUnrelatedMovementsReleaseExactBacking() public pure {
        uint256[] memory bundle = new uint256[](3);
        bundle[0] = 24 ether;
        bundle[1] = 6_000_000;
        bundle[2] = 84;
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        assertEq(increment, 0.25 ether);
        uint256 supply = 2 ether + 1;
        supply += 0.13 ether;
        supply -= 0.04 ether + 2;
        _assertExactReduction(bundle, increment, supply, 3);
    }

    function testAnIndivisibleConstituentRequiresWholeShares() public pure {
        uint256[] memory bundle = new uint256[](2);
        bundle[0] = 1 ether;
        bundle[1] = 3;
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        assertEq(increment, 1 ether);
        _assertExactReduction(bundle, increment, 4 ether + 1, 2);
    }

    function testOrdinaryRedemptionKeepsSubIncrementPrecision() public pure {
        uint256[] memory bundle = new uint256[](2);
        bundle[0] = 10 ether;
        bundle[1] = 3;
        assertEq(LibBasketCredit.creditIncrement(bundle), 1 ether);
        assertEq(LibBasket.backingReduction(bundle[0], 2 ether + 1, 0.1 ether), 1 ether);
        assertEq(LibBasket.backingReduction(bundle[1], 2 ether + 1, 0.1 ether), 1);
        assertEq(LibBasket.backingReduction(bundle[1], 2 ether, 0.1 ether), 0);
    }

    function testFuzzExactReductionAcrossConstituentCounts(uint256 seed, uint256 length, uint256 extraSupply)
        public
        pure
    {
        length = bound(length, 1, LibBasket.MAX_ASSETS);
        uint256[] memory bundle = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            bundle[i] = bound(uint256(keccak256(abi.encode(seed, i))), 1, type(uint128).max);
        }
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        uint256 supply = 3 * increment + bound(extraSupply, 0, type(uint128).max);
        _assertExactReduction(bundle, increment, supply, 3);
    }

    function testIndependentLoanRequirementsShareTheLargestConstituentLock() public pure {
        uint16 ltv = 8_000;
        uint16 penalty = 2_500;
        uint256 eth = LibBasketCredit.requiredBacking(64 ether, ltv, penalty);
        uint256 usdg = LibBasketCredit.requiredBacking(40_000e6, ltv, penalty);
        assertEq(eth, 80 ether);
        assertEq(usdg, 50_000e6);
        uint256 ethLots = LibBasketCredit.lotsRequired(eth, 0, 1 ether);
        uint256 usdgLots = LibBasketCredit.lotsRequired(usdg, 0, 1_000e6);
        assertEq(Math.max(ethLots, usdgLots), 80);
        eth = LibBasketCredit.requiredBackingAfter(eth, 0, 8 ether, ltv, penalty);
        ethLots = LibBasketCredit.lotsRequired(eth, 0, 1 ether);
        assertEq(Math.max(ethLots, usdgLots), 90);
        assertEq(usdgLots, 50);
    }

    function testRequirementsRoundAtTheLoanLegBeforeTakingTheWalletMaximum() public pure {
        assertEq(LibBasketCredit.requiredBacking(11, 8_000, 1_000), 14);
        assertEq(LibBasketCredit.requiredBacking(11, 9_000, 2_500), 14);
        uint256 total = LibBasketCredit.requiredBackingAfter(14, 0, 1, 9_000, 2_500);
        assertEq(total, 16);
        assertEq(LibBasketCredit.requiredBackingAfter(total, 11, 10, 9_000, 2_500), 15);
        assertEq(LibBasketCredit.lotsRequired(total, 6, 4), 3);
        assertEq(LibBasketCredit.lotsRequired(total, 17, 4), 0);
    }

    function testEmptyLegNeedsNoLtvAndZeroLtvDisablesNonzeroDebt() public {
        assertEq(LibBasketCredit.requiredBacking(0, 0, 0), 0);
        vm.expectRevert(LibBasketCredit.CreditDisabled.selector);
        this.requiredBacking(1, 0, 0);
    }

    function testFullPrecisionAndOverflowBoundaries() public {
        uint256 max = type(uint256).max;
        assertEq(LibBasketCredit.requiredBacking(max, 10_000, 0), max);
        assertEq(LibBasketCredit.lotsRequired(max, 0, 2), max / 2 + 1);
        uint256 maximumPrincipal = max / 2;
        assertEq(LibBasketCredit.requiredBacking(maximumPrincipal, 5_000, 10_000), max - 1);

        vm.expectRevert();
        this.requiredBacking(maximumPrincipal + 1, 5_000, 0);
        vm.expectRevert();
        this.requiredBacking(maximumPrincipal + 1, 10_000, 10_000);
        vm.expectRevert();
        this.addLegToMaximumRequirement();
    }

    function testFeeAfterRepaymentUsesCumulativeDrawRatherThanOutstandingPrincipal() public pure {
        (uint256 firstFee, uint16 carry) = LibBasketCredit.originationFee(9, 1_000, 0);
        uint256 remaining = 9 - 8;
        (uint256 laterFee, uint16 nextCarry) = LibBasketCredit.originationFee(3, 1_000, carry);
        assertEq(firstFee + laterFee, 2);
        assertEq(nextCarry, 2_000);
        assertEq(remaining + 3 - laterFee, 3);
    }

    function testIndependentIdsAndZeroNetDraws() public pure {
        (uint256 firstFee, uint16 carry) = LibBasketCredit.originationFee(2, 1_000, 0);
        (uint256 increaseFee,) = LibBasketCredit.originationFee(1, 1_000, carry);
        (uint256 separateFee,) = LibBasketCredit.originationFee(1, 1_000, 0);
        assertEq(firstFee, 1);
        assertEq(increaseFee, 0);
        assertEq(separateFee, 1);
        assertEq(1 - separateFee, 0);
        (uint256 maximumFee,) = LibBasketCredit.originationFee(type(uint256).max, 10_000, 0);
        assertEq(maximumFee, type(uint256).max);
    }

    function testExactRemainderBoundaryDoesNotOvercharge() public pure {
        (uint256 fee, uint16 carry) = LibBasketCredit.originationFee(1, 1_000, 9_000);
        assertEq(fee, 0);
        assertEq(carry, 0);
        (fee, carry) = LibBasketCredit.originationFee(2, 1_000, 9_000);
        assertEq(fee, 1);
        assertEq(carry, 1_000);
    }

    function testFuzzSplitFeesEqualSingleDraw(uint256 first, uint256 second, uint256 rawRate) public pure {
        first = bound(first, 1, type(uint128).max);
        second = bound(second, 1, type(uint128).max);
        uint16 rate = uint16(bound(rawRate, 0, 10_000));
        (uint256 firstFee, uint16 carry) = LibBasketCredit.originationFee(first, rate, 0);
        (uint256 secondFee, uint16 endCarry) = LibBasketCredit.originationFee(second, rate, carry);
        (uint256 singleFee, uint16 singleCarry) = LibBasketCredit.originationFee(first + second, rate, 0);
        assertEq(firstFee + secondFee, ((first + second) * rate + 9_999) / 10_000);
        assertEq(firstFee + secondFee, singleFee);
        assertEq(endCarry, singleCarry);
    }

    function requiredBacking(uint256 principal, uint256 ltvBps, uint256 penaltyBps) external pure returns (uint256) {
        require(ltvBps <= 10_000 && penaltyBps <= 10_000);
        return LibBasketCredit.requiredBacking(principal, uint16(ltvBps), uint16(penaltyBps));
    }

    function addLegToMaximumRequirement() external pure returns (uint256) {
        return LibBasketCredit.requiredBackingAfter(type(uint256).max, 0, 1, 8_000, 0);
    }

    function _assertExactReduction(uint256[] memory bundle, uint256 increment, uint256 supply, uint256 lots)
        private
        pure
    {
        for (uint256 i; i < bundle.length; ++i) {
            uint256 units = LibBasketCredit.unitsPerIncrement(bundle[i], increment);
            assertEq(LibBasket.backingReduction(bundle[i], supply, lots * increment), lots * units);
        }
    }
}
