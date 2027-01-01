// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";

contract SelectiveCreditMathFV is Test {
    function check_ExactBackingIncrement(bool coarse) public pure {
        uint256[] memory bundles = new uint256[](2);
        bundles[0] = coarse ? 3 : 3.25 ether;
        bundles[1] = coarse ? 5 : 5.5 ether;
        uint256 increment = LibBasketCredit.creditIncrement(bundles);
        uint256 expected = coarse ? 1 ether : 4;
        assert(increment == expected);
        uint256 supply = 2 * expected + 1;
        for (uint256 i; i < 2; ++i) {
            uint256 units = LibBasketCredit.unitsPerIncrement(bundles[i], increment);
            assert(units * 1 ether == increment * bundles[i]);
            assert(_backing(supply, bundles[i]) - _backing(supply - increment, bundles[i]) == units);
        }
    }

    function check_RoundedRequirementAndFeeCarry(bool penaltyDominates) public pure {
        uint256 principal = penaltyDominates ? 101 : 103;
        uint16 ltv = penaltyDominates ? 9000 : 5000;
        uint16 penalty = penaltyDominates ? 2500 : 700;
        uint256 cost = principal + (principal * penalty + 9999) / 10_000;
        uint256 coverage = (principal * 10_000 + ltv - 1) / ltv;
        uint256 requirement = LibBasketCredit.requiredBacking(principal, ltv, penalty);
        assert(requirement == (penaltyDominates ? cost : coverage));
        uint256 lots = LibBasketCredit.lotsRequired(requirement, 7, 3);
        assert(lots * 3 >= requirement - 7 && (lots - 1) * 3 < requirement - 7);
        _checkCarry(principal, 9999);
    }

    function _checkCarry(uint256 first, uint256 second) private pure {
        (uint256 firstFee, uint16 remainder) = LibBasketCredit.originationFee(first, 33, 0);
        (uint256 secondFee, uint16 finalRemainder) = LibBasketCredit.originationFee(second, 33, remainder);
        assert(firstFee + secondFee == ((first + second) * 33 + 9999) / 10_000);
        assert(finalRemainder == (first + second) * 33 % 10_000);
    }

    function test_WholeShareIncrement() public pure {
        check_ExactBackingIncrement(true);
    }

    function test_FractionalIncrement() public pure {
        check_ExactBackingIncrement(false);
    }

    function test_PenaltyDominates() public pure {
        check_RoundedRequirementAndFeeCarry(true);
    }

    function test_LtvDominates() public pure {
        check_RoundedRequirementAndFeeCarry(false);
    }

    function test_FullWidthMathAndOverflowBoundary() public {
        uint256 largest = type(uint256).max;
        assertEq(LibBasketCredit.lotsRequired(largest, 0, largest - 1), 2);

        uint256 half = largest / 2;
        assertEq(this.requiredBacking(half), largest - 1);
        vm.expectRevert();
        this.requiredBacking(half + 1);

        (uint256 fee, uint16 remainder) = LibBasketCredit.originationFee(largest, 100, 9900);
        uint256 low = (largest % 10_000) * 100 + 9900;
        uint256 referenceFee = largest / 10_000 * 100 + (low + 9999) / 10_000 - 1;
        assertEq(fee, referenceFee);
        assertEq(remainder, low % 10_000);

        LibBasketCredit.WalletCustody memory asset = LibBasketCredit.walletCustody(largest, 0);
        assertEq(asset.receivable, largest);
        assertEq(asset.reserve, 0);
        asset = LibBasketCredit.walletCustody(0, largest);
        assertEq(asset.receivable, 0);
        assertEq(asset.reserve, largest);
    }

    function requiredBacking(uint256 principal) external pure returns (uint256) {
        return LibBasketCredit.requiredBacking(principal, 5000, 0);
    }

    function _backing(uint256 supply, uint256 bundle) private pure returns (uint256) {
        return (supply * bundle + 1 ether - 1) / 1 ether;
    }
}
