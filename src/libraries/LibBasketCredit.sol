// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibBasket} from "./LibBasket.sol";

library LibBasketCredit {
    /// @dev Smallest share quantity with an integral backing change in every original asset.
    ///      The bundle contains at least one positive amount per basket definition.
    function creditIncrement(uint256[] memory bundleAmounts) internal pure returns (uint256) {
        uint256 divisor = LibBasket.SHARE_SCALE;
        for (uint256 i; i < bundleAmounts.length && divisor != 1; ++i) {
            uint256 remainder = bundleAmounts[i] % divisor;
            while (remainder != 0) {
                (divisor, remainder) = (remainder, divisor % remainder);
            }
        }
        return LibBasket.SHARE_SCALE / divisor;
    }

    /// @dev Raw constituent units released by burning one credit increment.
    function unitsPerIncrement(uint256 bundleAmount, uint256 increment) internal pure returns (uint256) {
        return bundleAmount / (LibBasket.SHARE_SCALE / increment);
    }
}
