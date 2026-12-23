// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {LibBasket} from "./LibBasket.sol";

/// @notice Canonical fixed-width, big-endian encoding for a basket's amount vector.
library LibPackedAmounts {
    error InvalidPackedAmounts();

    function pack(uint256[] memory amounts) internal pure returns (bytes memory packed) {
        uint256 count = amounts.length;
        _validateCount(count);
        uint256 combined;
        for (uint256 i; i < count; ++i) {
            combined |= amounts[i];
        }
        // The highest set bit across the vector determines the minimum byte width.
        uint256 width = Math.log256(combined) + 1;
        packed = new bytes(1 + width * count);
        // forge-lint: disable-next-line(unsafe-typecast)
        packed[0] = bytes1(uint8(width));

        uint256 offset = 1;
        uint256 shift = (32 - width) * 8;
        for (uint256 i; i < count; ++i) {
            uint256 amount = amounts[i];
            assembly ("memory-safe") {
                // Copy only this entry's bytes from scratch memory into the payload.
                mstore(0, shl(shift, amount))
                mcopy(add(add(packed, 0x20), offset), 0, width)
            }
            offset += width;
        }
    }

    function zeros(uint256 count) internal pure returns (bytes memory packed) {
        _validateCount(count);
        packed = new bytes(1 + count);
        packed[0] = 0x01;
    }

    function decode(bytes calldata packed, uint256 count) internal pure returns (uint256[] memory amounts) {
        _validateCount(count);
        if (packed.length == 0) revert InvalidPackedAmounts();
        uint256 width = uint8(packed[0]);
        if (width == 0 || width > 32 || packed.length != 1 + width * count) revert InvalidPackedAmounts();

        amounts = new uint256[](count);
        uint256 combined;
        uint256 offset = 1;
        uint256 shift = (32 - width) * 8;
        for (uint256 i; i < count; ++i) {
            uint256 amount;
            assembly ("memory-safe") {
                // Discard bytes after the entry, including any bytes beyond the payload.
                amount := shr(shift, calldataload(add(packed.offset, offset)))
            }
            amounts[i] = amount;
            combined |= amount;
            offset += width;
        }
        if (width > 1 && combined >> ((width - 1) * 8) == 0) revert InvalidPackedAmounts();
    }

    function _validateCount(uint256 count) private pure {
        if (count == 0 || count > LibBasket.MAX_ASSETS) revert InvalidPackedAmounts();
    }
}
