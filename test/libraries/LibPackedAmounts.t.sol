// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";

contract LibPackedAmountsTest is Test {
    function decode(bytes calldata data, uint256 count) external pure returns (uint256[] memory) {
        return LibPackedAmounts.decode(data, count);
    }

    function decodeFromMemory(bytes memory data, uint256 count) external pure returns (uint256[] memory) {
        return LibPackedAmounts.decodeMemory(data, count);
    }

    function validateFromMemory(bytes memory data, uint256 count) external pure {
        LibPackedAmounts.validateMemory(data, count);
    }

    function pack(uint256[] calldata amounts) external pure returns (bytes memory) {
        return LibPackedAmounts.pack(amounts);
    }

    function testGoldenVectors() public view {
        uint256[] memory amounts = new uint256[](3);
        _assertGolden(amounts, hex"01000000");
        amounts[0] = 0xff;
        amounts[2] = 1;
        _assertGolden(amounts, hex"01ff0001");

        // The widest amount is the final member, and earlier entries retain leading zeros.
        amounts[2] = 0x0100;
        _assertGolden(amounts, hex"0200ff00000100");

        amounts[0] = 0;
        amounts[1] = type(uint256).max;
        amounts[2] = 0x0102;
        _assertGolden(
            amounts,
            hex"200000000000000000000000000000000000000000000000000000000000000000"
            hex"ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
            hex"0000000000000000000000000000000000000000000000000000000000000102"
        );
    }

    function testZeroEncodingAtConstituentLimit() public view {
        bytes memory expected = hex"0100000000000000000000000000000000";
        assertEq(LibPackedAmounts.zeros(16), expected);
        _assertGolden(new uint256[](16), expected);
    }

    function testRejectsInvalidWidthsAndLengths() public {
        _assertInvalid(hex"", 2);
        _assertInvalid(hex"000000", 2);
        _assertInvalid(hex"210000", 2);
        _assertInvalid(hex"0100", 2);
        _assertInvalid(hex"01000000", 2);
        _assertInvalid(hex"02010001", 2);
        _assertInvalid(hex"020100000101", 2);
    }

    function testRejectsRedundantWidth() public {
        _assertInvalid(hex"0200000000", 2);
        _assertInvalid(hex"0200ff0001", 2);
        // Width 32 requires a nonzero first byte in at least one of the entries.
        _assertInvalid(hex"2000ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff", 1);
    }

    function testRejectsInvalidConstituentCount() public {
        _assertInvalid(hex"01", 0);
        _assertInvalid(hex"010000000000000000000000000000000000", 17);
        _assertInvalid(hex"01", type(uint256).max);

        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.pack(new uint256[](0));
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.pack(new uint256[](17));
    }

    function testFuzzRoundTripAcrossWidths(uint256[16] calldata words, uint256 seedCount, uint256 seedWidth)
        public
        view
    {
        uint256 count = bound(seedCount, 1, 16);
        uint256 width = bound(seedWidth, 1, 32);
        uint256 mask = type(uint256).max >> (8 * (32 - width));
        uint256[] memory amounts = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            amounts[i] = words[i] & mask;
        }
        amounts[words[0] % count] |= uint256(1) << (8 * (width - 1));

        bytes memory packed = LibPackedAmounts.pack(amounts);
        assertEq(uint8(packed[0]), width);
        assertEq(packed.length, 1 + count * width);
        assertEq(this.decode(packed, count), amounts);
        assertEq(this.decodeFromMemory(packed, count), amounts);
    }

    function _assertGolden(uint256[] memory amounts, bytes memory expected) private view {
        assertEq(LibPackedAmounts.pack(amounts), expected);
        assertEq(this.decode(expected, amounts.length), amounts);
        assertEq(this.decodeFromMemory(expected, amounts.length), amounts);
        this.validateFromMemory(expected, amounts.length);
    }

    function _assertInvalid(bytes memory data, uint256 count) private {
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.decode(data, count);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.decodeFromMemory(data, count);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        this.validateFromMemory(data, count);
    }
}
