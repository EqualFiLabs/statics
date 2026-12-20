// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity ^0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @notice Pure bilateral swap-fee arithmetic for General V2 and Basket hooks.
library LibPublicHookFeeMath {
    uint256 private constant PIPS = 1_000_000;

    /// @dev Exact input charges on the gross amount. Exact output grosses up the net amount.
    function feeForSwapLeg(uint256 amount, uint16 feePips, bool exactInput) internal pure returns (uint256) {
        return exactInput ? feeFromGross(amount, feePips) : feeFromNet(amount, feePips);
    }

    function feeFromGross(uint256 amount, uint16 feePips) private pure returns (uint256) {
        return Math.mulDiv(amount, feePips, PIPS, Math.Rounding.Ceil);
    }

    function feeFromNet(uint256 amount, uint16 feePips) private pure returns (uint256) {
        if (feePips == 0) return 0;
        return Math.mulDiv(amount, feePips, PIPS - feePips, Math.Rounding.Ceil);
    }

    /// @dev Offset before negating so the magnitude of int256's minimum value is representable.
    function absolute(int256 value) internal pure returns (uint256) {
        return value < 0 ? uint256(-(value + 1)) + 1 : uint256(value);
    }
}
