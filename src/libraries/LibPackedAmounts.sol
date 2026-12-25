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

    function decode(bytes calldata packed, uint256 count) internal pure returns (uint256[] memory) {
        uint256 width = packed.length == 0 ? 0 : uint8(packed[0]);
        _validateHeader(packed.length, count, width);
        // Copy only after the declared width and count bound the payload.
        return _decode(packed, count, width);
    }

    function decodeMemory(bytes memory packed, uint256 count) internal pure returns (uint256[] memory) {
        uint256 width = packed.length == 0 ? 0 : uint8(packed[0]);
        _validateHeader(packed.length, count, width);
        return _decode(packed, count, width);
    }

    function validateMemory(bytes memory packed, uint256 count) internal pure {
        uint256 width = packed.length == 0 ? 0 : uint8(packed[0]);
        _validateHeader(packed.length, count, width);
        _validateMinimalWidth(packed, width);
    }

    function _validateHeader(uint256 length, uint256 count, uint256 width) private pure {
        _validateCount(count);
        if (width == 0 || width > 32 || length != 1 + width * count) revert InvalidPackedAmounts();
    }

    function _decode(bytes memory packed, uint256 count, uint256 width)
        private
        pure
        returns (uint256[] memory amounts)
    {
        _validateMinimalWidth(packed, width);
        amounts = new uint256[](count);
        uint256 offset = 1 + width;
        uint256 mask = type(uint256).max >> ((32 - width) * 8);
        for (uint256 i; i < count; ++i) {
            uint256 amount;
            assembly ("memory-safe") {
                // Read a word ending at the end of this entry and retain its low bytes.
                amount := and(mload(add(packed, offset)), mask)
            }
            amounts[i] = amount;
            offset += width;
        }
    }

    function _validateMinimalWidth(bytes memory packed, uint256 width) private pure {
        if (width == 1) return;
        // The declared width is minimal if any entry uses its highest byte.
        for (uint256 offset = 1; offset < packed.length; offset += width) {
            if (packed[offset] != 0) return;
        }
        revert InvalidPackedAmounts();
    }

    function _validateCount(uint256 count) private pure {
        if (count == 0 || count > LibBasket.MAX_ASSETS) revert InvalidPackedAmounts();
    }
}
