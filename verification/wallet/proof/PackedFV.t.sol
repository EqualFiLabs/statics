// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";

contract PackedFV is Test {
    function decodeCalldata(bytes calldata packed, uint256 count) external pure returns (uint256[] memory) {
        return LibPackedAmounts.decode(packed, count);
    }

    function decodeMemory(bytes memory packed, uint256 count) external pure returns (uint256[] memory) {
        return LibPackedAmounts.decodeMemory(packed, count);
    }

    function validateMemory(bytes memory packed, uint256 count) external pure {
        LibPackedAmounts.validateMemory(packed, count);
    }

    function packAmounts(uint256[] memory amounts) external pure returns (bytes memory) {
        return LibPackedAmounts.pack(amounts);
    }

    function packZeros(uint256 count) external pure returns (bytes memory) {
        return LibPackedAmounts.zeros(count);
    }

    function check_oneBytePayload(uint8 first, uint8 second) public view {
        _assertCompleted(abi.encodeCall(this.path_oneBytePayload, (first, second)));
    }

    function path_oneBytePayload(uint8 first, uint8 second) external view {
        bytes memory packed = abi.encodePacked(hex"01", first, second);
        _checkTwoAmounts(packed, first, second);
    }

    function check_twoByteCanonical(uint8 lead, uint8 first, uint8 second) public view {
        _assertCompleted(abi.encodeCall(this.path_twoByteCanonical, (lead, first, second)));
    }

    function path_twoByteCanonical(uint8 lead, uint8 first, uint8 second) external view {
        // The first amount uses only its low byte. The last lane alone can
        // establish minimal width, with arbitrary low bytes in both lanes.
        bytes memory packed = abi.encodePacked(hex"0200", first, lead, second);
        if (lead != 0) {
            _checkTwoAmounts(packed, first, uint256(lead) * 256 + second);
        } else {
            _checkRejected(packed, 2);
        }
    }

    function check_wideRoundTrip(uint256 second) public view {
        _assertCompleted(abi.encodeCall(this.path_wideRoundTrip, (second)));
    }

    function path_wideRoundTrip(uint256 second) external view {
        // A full-width constant anchors the minimum width even when the
        // neighboring amount ranges over all uint256 values.
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = type(uint256).max;
        amounts[1] = second;
        bytes memory packed = LibPackedAmounts.pack(amounts);

        assert(packed.length == 65);
        assert(packed[0] == 0x20);
        uint256 firstWord;
        uint256 secondWord;
        assembly ("memory-safe") {
            firstWord := mload(add(packed, 33))
            secondWord := mload(add(packed, 65))
        }
        assert(firstWord == type(uint256).max);
        assert(secondWord == second);
        _checkTwoAmounts(packed, type(uint256).max, second);
    }

    function check_badLength(uint8 last) public view {
        _assertCompleted(abi.encodeCall(this.path_badLength, (last)));
    }

    function path_badLength(uint8 last) external view {
        _checkRejected(abi.encodePacked(hex"02010000", last, hex"00"), 2);
        _checkRejected(abi.encodePacked(hex"020100", last), 2);
    }

    function testPackedAllShapes() public {
        uint256 vectors;
        for (uint256 count = 1; count <= 16; ++count) {
            for (uint256 width = 1; width <= 32; ++width) {
                uint256[] memory amounts = new uint256[](count);
                uint256 minimum = 256 ** (width - 1);
                uint256 maximum = ((minimum - 1) * 256) + 255;

                // The last member sets the width, with zeros and alternating
                // values before it. At width one explicitly use the low edge.
                for (uint256 index = 1; index < count; index += 2) {
                    amounts[index] = minimum - 1;
                }
                amounts[count - 1] = width == 1 ? 0 : minimum;
                _assertVector(amounts, width);
                ++vectors;

                for (uint256 index; index < count; ++index) {
                    amounts[index] = index % 2 == 0 ? index : minimum - 1;
                }
                amounts[0] = maximum;
                _assertVector(amounts, width);
                ++vectors;
            }
        }
        emit log_named_uint("packed canonical vectors", vectors);
    }

    function testPackedZerosAllCounts() public view {
        for (uint256 count = 1; count <= 16; ++count) {
            uint256[] memory zeros = new uint256[](count);
            assertEq(LibPackedAmounts.zeros(count), _referenceBytes(zeros, 1));
            _assertVector(zeros, 1);
        }
    }

    function testPackedRejectsMalformedShapes() public {
        uint256 vectors;
        for (uint256 count = 1; count <= 16; ++count) {
            for (uint256 width = 1; width <= 32; ++width) {
                uint256[] memory amounts = new uint256[](count);
                amounts[count - 1] = 256 ** (width - 1);
                bytes memory correct = _referenceBytes(amounts, width);

                bytes memory shortened = new bytes(correct.length - 1);
                for (uint256 i; i < shortened.length; ++i) {
                    shortened[i] = correct[i];
                }
                _checkRejected(shortened, count);
                _checkRejected(bytes.concat(correct, hex"00"), count);
                vectors += 2;
                if (width > 1) {
                    amounts[count - 1] = 17;
                    _checkRejected(_referenceBytes(amounts, width), count);
                    ++vectors;
                }
            }
        }
        emit log_named_uint("packed malformed vectors", vectors);
    }

    function testPackedRejectsInvalidHeadersAndCounts() public {
        _checkRejected(hex"", 1);
        _checkRejected(hex"0000", 1);
        _checkRejected(hex"2100", 1);
        _checkRejected(hex"ff00", 1);
        _checkRejected(hex"01", 0);
        bytes memory excessive = new bytes(18);
        excessive[0] = 0x01;
        _checkRejected(excessive, 17);
        _checkRejected(hex"0100", type(uint256).max);

        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.packAmounts(new uint256[](0));
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.packAmounts(new uint256[](17));
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.packZeros(0);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.packZeros(17);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.packZeros(type(uint256).max);
    }

    function _assertCompleted(bytes memory callData) private view {
        // Make unexpected reverts counterexamples, including on any strict
        // subset of an otherwise reachable symbolic input domain.
        (bool ok,) = address(this).staticcall(callData);
        assert(ok);
    }

    function _checkTwoAmounts(bytes memory packed, uint256 first, uint256 second) private view {
        this.validateMemory(packed, 2);
        uint256[] memory fromMemory = this.decodeMemory(packed, 2);
        uint256[] memory fromCalldata = this.decodeCalldata(packed, 2);
        assert(fromMemory.length == 2);
        assert(fromCalldata.length == 2);
        assert(fromMemory[0] == first);
        assert(fromMemory[1] == second);
        assert(fromCalldata[0] == first);
        assert(fromCalldata[1] == second);
    }

    function _checkRejected(bytes memory packed, uint256 count) private view {
        _assertInvalid(abi.encodeCall(this.decodeMemory, (packed, count)));
        _assertInvalid(abi.encodeCall(this.decodeCalldata, (packed, count)));
        _assertInvalid(abi.encodeCall(this.validateMemory, (packed, count)));
    }

    function _assertInvalid(bytes memory callData) private view {
        (bool ok, bytes memory errorData) = address(this).staticcall(callData);
        assert(!ok);
        assert(errorData.length == 4);
        assert(bytes4(errorData) == LibPackedAmounts.InvalidPackedAmounts.selector);
    }

    function _assertVector(uint256[] memory expected, uint256 width) private view {
        bytes memory referenceBytes = _referenceBytes(expected, width);
        assertEq(LibPackedAmounts.pack(expected), referenceBytes);
        this.validateMemory(referenceBytes, expected.length);
        uint256[] memory decoded = this.decodeCalldata(referenceBytes, expected.length);
        assertEq(decoded, expected);
        assertEq(this.decodeMemory(referenceBytes, expected.length), expected);
        assertEq(LibPackedAmounts.pack(decoded), referenceBytes);
    }

    function _referenceBytes(uint256[] memory amounts, uint256 width) private pure returns (bytes memory encoded) {
        encoded = new bytes(1 + amounts.length * width);
        // forge-lint: disable-next-line(unsafe-typecast)
        encoded[0] = bytes1(uint8(width));
        for (uint256 index; index < amounts.length; ++index) {
            uint256 value = amounts[index];
            uint256 end = 1 + (index + 1) * width;
            for (uint256 digit; digit < width; ++digit) {
                // The remainder is a single base-256 digit.
                // forge-lint: disable-next-line(unsafe-typecast)
                encoded[end - digit - 1] = bytes1(uint8(value % 256));
                value /= 256;
            }
            assert(value == 0);
        }
    }
}
