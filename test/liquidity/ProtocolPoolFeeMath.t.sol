// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibPublicHookFeeMath} from "../../src/libraries/LibPublicHookFeeMath.sol";

contract ProtocolPoolFeeMathTest is Test {
    function testFuzz_FeeMatchesRoundedRational(uint256 amount, uint256 rate) public pure {
        uint16 feePips = uint16(bound(rate, 0, 20_000));

        assertEq(LibPublicHookFeeMath.feeForSwapLeg(amount, feePips, true), _roundedFee(amount, feePips, 1_000_000));
        assertEq(
            LibPublicHookFeeMath.feeForSwapLeg(amount, feePips, false),
            _roundedFee(amount, feePips, 1_000_000 - uint256(feePips))
        );
    }

    function testRoundingAtExactDivisibilityInBothModes() public pure {
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(1_000_000, 20_000, true), 20_000);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(1_000_001, 20_000, true), 20_001);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(980_000, 20_000, false), 20_000);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(980_001, 20_000, false), 20_001);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(1, 1, true), 1);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(1, 1, false), 1);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(0, 20_000, true), 0);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(0, 20_000, false), 0);
    }

    function testMaximumAmountWithZeroAndMaximumRates() public pure {
        uint256 maximum = type(uint256).max;
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(maximum, 0, true), 0);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(maximum, 0, false), 0);
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(maximum, 20_000, true), _roundedFee(maximum, 20_000, 1_000_000));
        assertEq(LibPublicHookFeeMath.feeForSwapLeg(maximum, 20_000, false), _roundedFee(maximum, 20_000, 980_000));
    }

    function testSignedMagnitudeAtBothSwapLegWidths() public pure {
        assertEq(LibPublicHookFeeMath.absolute(type(int256).min), uint256(1) << 255);
        assertEq(LibPublicHookFeeMath.absolute(type(int256).min + 1), uint256(type(int256).max));
        assertEq(LibPublicHookFeeMath.absolute(type(int256).max), uint256(type(int256).max));
        assertEq(LibPublicHookFeeMath.absolute(type(int128).min), uint256(1) << 127);
        assertEq(LibPublicHookFeeMath.absolute(type(int128).max), uint256(uint128(type(int128).max)));
        assertEq(LibPublicHookFeeMath.absolute(-1), 1);
        assertEq(LibPublicHookFeeMath.absolute(0), 0);
    }

    // Divide first to keep the independent reference valid for the full uint256 domain.
    function _roundedFee(uint256 amount, uint256 feePips, uint256 denominator) private pure returns (uint256) {
        return amount / denominator * feePips + (amount % denominator * feePips + denominator - 1) / denominator;
    }
}
