// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity ^0.8.26;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @notice Shared fee policy for the Diamond and pure swap-fee arithmetic for both public hooks.
library LibProtocolPoolFee {
    /// @dev The fixed creator allocation, sourced from the prior treasury allocation.
    uint16 internal constant CREATOR_SHARE_BPS = 500;

    /// @dev Total basis points.
    uint16 internal constant TOTAL_SHARE_BPS = 10_000;

    /// @dev Configurable (non-creator) allocation share that every stored profile must total.
    uint16 internal constant CONFIGURABLE_SHARE_BPS = TOTAL_SHARE_BPS - CREATOR_SHARE_BPS;

    uint256 private constant PIPS = 1_000_000;

    /// @dev Maximum combined bilateral swap-fee rate.
    uint256 internal constant MAX_COMBINED_FEE_PIPS = 20_000;

    /// @dev Minimum initial hook fee on each leg of a creator-selected general pool.
    uint16 internal constant MIN_CREATOR_FEE_PIPS = 10;

    uint16 internal constant MAX_REVENUE_TIP_BPS = 2_000;

    /// @dev Highest creator-selectable static Uniswap v4 LP fee. Statics intentionally excludes
    /// the 100% boundary and the dynamic-fee flag.
    uint24 internal constant MAX_STATIC_LP_FEE_PIPS = 999_999;

    /// @dev Inclusive tick-spacing bounds enforced before requesting creator authorization.
    int24 internal constant MIN_TICK_SPACING = 1;
    int24 internal constant MAX_TICK_SPACING = 32_767;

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

    /// @return valid Whether `inputFeePips + outputFeePips` satisfies the canonical Statics bound.
    function isValidFeeRate(uint16 inputFeePips, uint16 outputFeePips) internal pure returns (bool valid) {
        return uint256(inputFeePips) + uint256(outputFeePips) <= MAX_COMBINED_FEE_PIPS;
    }

    /// @return valid Whether `lpFee` is an allowed static Uniswap v4 fee for a Statics pool.
    function isValidStaticLpFee(uint24 lpFee) internal pure returns (bool valid) {
        return lpFee <= MAX_STATIC_LP_FEE_PIPS;
    }

    /// @return valid Whether the configurable shares sum to exactly 9,500 bps.
    function isValidConfigurableShares(
        uint16 polShareBps,
        uint16 basketStakerShareBps,
        uint16 staticsStakerShareBps,
        uint16 treasuryShareBps
    ) internal pure returns (bool valid) {
        return uint256(polShareBps) + uint256(basketStakerShareBps) + uint256(staticsStakerShareBps)
                + uint256(treasuryShareBps) == CONFIGURABLE_SHARE_BPS;
    }

    /// @return valid Whether the tick spacing lies within the inclusive Statics policy bounds.
    function isValidTickSpacing(int24 tickSpacing) internal pure returns (bool valid) {
        return tickSpacing >= MIN_TICK_SPACING && tickSpacing <= MAX_TICK_SPACING;
    }
}
