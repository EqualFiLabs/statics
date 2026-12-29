// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {FundingArithmeticFacts} from "./FundingArithmeticFacts.sol";

contract FundingArithmeticFV is Test {
    uint256 private constant RAY = 1e27;

    function check_FundingResidueZero(uint16 quotient) public {
        _check(quotient, 0);
    }

    function check_FundingResidueOne(uint16 quotient) public {
        _check(quotient, 1);
    }

    function check_FundingResidueTwo(uint16 quotient) public {
        _check(quotient, 2);
    }

    function _check(uint256 quotient, uint256 residue) private {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_FundingArithmetic, (quotient, residue)));
        assert(reached);
    }

    function path_FundingArithmetic(uint256 quotient, uint256 residue) external pure returns (uint256 mixedHistories) {
        assert(quotient <= type(uint16).max);
        assert(residue < 3);
        // Widen before reconstruction: the full domain reaches amount 196,607.
        uint256 amount = 3 * quotient + residue;
        assert(amount <= 196607);
        assert(amount / 3 == quotient && amount % 3 == residue);
        uint256 expectedQuotient = RAY * quotient + (RAY / 3) * residue;
        uint256 product = 3 * expectedQuotient + residue;
        assert(product == RAY * amount);
        assert(product <= type(uint128).max);
        assert(FundingArithmeticFacts.holds(amount, product));
        uint256 quarterCoverage;
        for (uint256 quarterResidue; quarterResidue < 4; ++quarterResidue) {
            uint256 index = expectedQuotient + (RAY / 4) * quarterResidue;
            assert(FundingArithmeticFacts.mixedPayoutHolds(quotient, residue, quarterResidue, index));
            uint256 bit = uint256(1) << quarterResidue;
            assert(bit != 0 && (quarterCoverage & bit) == 0);
            quarterCoverage |= bit;
            ++mixedHistories;
        }
        assert(quarterCoverage == 15 && mixedHistories == 4);
    }

    function test_ResidueZeroMinimum() public {
        check_FundingResidueZero(0);
    }

    function test_ResidueZeroMaximum() public {
        check_FundingResidueZero(type(uint16).max);
    }

    function test_ResidueOneMinimum() public {
        check_FundingResidueOne(0);
    }

    function test_ResidueOneMaximum() public {
        check_FundingResidueOne(type(uint16).max);
    }

    function test_ResidueTwoMinimum() public {
        check_FundingResidueTwo(0);
    }

    function test_ResidueTwoMaximum() public {
        check_FundingResidueTwo(type(uint16).max);
    }
}
