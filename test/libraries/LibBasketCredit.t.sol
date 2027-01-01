// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";

contract LibBasketCreditTest is Test {
    function testFractionalSupplyAndUnrelatedMovementsReleaseExactBacking() public pure {
        uint256[] memory bundle = new uint256[](3);
        bundle[0] = 24 ether;
        bundle[1] = 6_000_000;
        bundle[2] = 84;
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        assertEq(increment, 0.25 ether);
        uint256 supply = 2 ether + 1;
        supply += 0.13 ether;
        supply -= 0.04 ether + 2;
        _assertExactReduction(bundle, increment, supply, 3);
    }

    function testAnIndivisibleConstituentRequiresWholeShares() public pure {
        uint256[] memory bundle = new uint256[](2);
        bundle[0] = 1 ether;
        bundle[1] = 3;
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        assertEq(increment, 1 ether);
        _assertExactReduction(bundle, increment, 4 ether + 1, 2);
    }

    function testOrdinaryRedemptionKeepsSubIncrementPrecision() public pure {
        uint256[] memory bundle = new uint256[](2);
        bundle[0] = 10 ether;
        bundle[1] = 3;
        assertEq(LibBasketCredit.creditIncrement(bundle), 1 ether);
        assertEq(LibBasket.backingReduction(bundle[0], 2 ether + 1, 0.1 ether), 1 ether);
        assertEq(LibBasket.backingReduction(bundle[1], 2 ether + 1, 0.1 ether), 1);
        assertEq(LibBasket.backingReduction(bundle[1], 2 ether, 0.1 ether), 0);
    }

    function testFuzzExactReductionAcrossConstituentCounts(uint256 seed, uint256 length, uint256 extraSupply)
        public
        pure
    {
        length = bound(length, 1, LibBasket.MAX_ASSETS);
        uint256[] memory bundle = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            bundle[i] = bound(uint256(keccak256(abi.encode(seed, i))), 1, type(uint128).max);
        }
        uint256 increment = LibBasketCredit.creditIncrement(bundle);
        uint256 supply = 3 * increment + bound(extraSupply, 0, type(uint128).max);
        _assertExactReduction(bundle, increment, supply, 3);
    }

    function _assertExactReduction(uint256[] memory bundle, uint256 increment, uint256 supply, uint256 lots)
        private
        pure
    {
        for (uint256 i; i < bundle.length; ++i) {
            uint256 units = LibBasketCredit.unitsPerIncrement(bundle[i], increment);
            assertEq(LibBasket.backingReduction(bundle[i], supply, lots * increment), lots * units);
        }
    }
}
