// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {LibBasket} from "./LibBasket.sol";

/// @dev Reward eligibility depends on time and weight, independent of where shares are held.
library LibBasketRewardTerms {
    uint256 internal constant ELIGIBILITY_DELAY = 24 hours;
    uint256 internal constant BUCKET_SIZE = 1 hours;
    uint8 internal constant BUCKET_COUNT = 25;

    function commitment(
        address protocol,
        address poolManager,
        address[] memory constituents,
        address[3] memory conversionCustody
    ) internal pure returns (bytes32) {
        return keccak256(
            abi.encode(
                keccak256("statics.basket.wallet-rewards.v1"),
                ELIGIBILITY_DELAY,
                BUCKET_SIZE,
                BUCKET_COUNT,
                protocol,
                poolManager,
                constituents,
                conversionCustody
            )
        );
    }

    function weightedPendingStart(uint256 timestamp, uint256 priorPending, uint256 priorStart, uint256 added)
        internal
        pure
        returns (uint256)
    {
        if (priorPending == 0 || timestamp <= priorStart) return timestamp;
        uint256 priorAge = Math.min(timestamp - priorStart, ELIGIBILITY_DELAY);
        return timestamp - Math.mulDiv(priorPending, priorAge, priorPending + added);
    }

    function maturityTime(uint256 pendingStart) internal pure returns (uint40) {
        return uint40(Math.ceilDiv(pendingStart + ELIGIBILITY_DELAY, BUCKET_SIZE) * BUCKET_SIZE);
    }

    /// @dev The caller keeps the remainder for treasury. Use supply after rolling due maturities.
    function eligibleFeeShare(uint256 grossFee, uint16 shareBps, bool canCredit) internal pure returns (uint256) {
        return canCredit ? Math.mulDiv(grossFee, shareBps, LibBasket.BPS) : 0;
    }
}
