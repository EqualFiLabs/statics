// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

/// @dev Exact denominator-three facts shared by independent lemmas and conditional consumers.
library FundingArithmeticFacts {
    uint256 private constant RAY = 1e27;
    uint256 private constant MAX = type(uint256).max;
    uint256 private constant DENOMINATOR = 3;

    struct Products {
        uint256 smallMultiple;
        uint256 raw;
        uint256 indexedMultiple;
        uint256 whole;
        uint256 fraction;
    }

    struct Capacity {
        uint256 product;
        uint256 rawProduct;
        uint256 high;
        uint256 low;
        uint256 carry;
        uint256 limit;
    }

    function holds(uint256 amount, uint256 product) internal pure returns (bool) {
        // Return false before any narrowing outside the original helper's bounds.
        if (amount > type(uint32).max || product >= MAX || product > type(uint128).max) return false;
        amount = uint32(amount);
        product = uint128(product);
        uint256 smallWhole = amount / DENOMINATOR;
        uint256 smallResidue = amount % DENOMINATOR;
        uint256 quotient = product / DENOMINATOR;
        if (smallWhole > type(uint32).max || smallResidue > type(uint32).max || quotient > type(uint128).max) {
            return false;
        }
        smallWhole = uint32(smallWhole);
        smallResidue = uint32(smallResidue);
        uint256 remainder = product % DENOMINATOR;

        // Bounds and explicit carry checks retain the checked arithmetic of the consumer.
        unchecked {
            Products memory products = Products(0, 0, 0, 0, 0);
            products.smallMultiple = uint256(uint128(smallWhole)) * uint256(uint128(DENOMINATOR));
            products.raw = amount * RAY;
            products.indexedMultiple = uint256(uint128(quotient)) * uint256(uint128(DENOMINATOR));
            products.whole = uint256(uint128(RAY)) * uint256(uint128(smallWhole));
            products.fraction = uint256(uint128(RAY / 3)) * uint256(uint128(smallResidue));
            uint256 flags = 1;
            flags &= _bit(amount <= type(uint128).max);
            flags &= _bit(RAY <= type(uint128).max);
            flags &= _bit(DENOMINATOR > 0);
            flags &= _bit(DENOMINATOR <= type(uint128).max);
            flags &= _bit(smallWhole <= type(uint128).max);
            flags &= _bit(smallResidue <= type(uint128).max);
            flags &= _bit(RAY / 3 <= type(uint128).max);
            flags &= _bit(smallResidue < DENOMINATOR);
            flags &= _bit(products.smallMultiple + smallResidue >= products.smallMultiple);
            flags &= _bit(products.smallMultiple + smallResidue == amount);
            flags &= _bit(products.raw == product);
            flags &= _bit(mulmod(amount, RAY, MAX) == products.raw);
            flags &= _bit(remainder < DENOMINATOR);
            flags &= _bit(remainder / DENOMINATOR == 0);
            flags &= _bit(remainder % DENOMINATOR == remainder);
            flags &= _bit(mulmod(amount, RAY, DENOMINATOR) == remainder);
            flags &= _bit(products.indexedMultiple + remainder >= products.indexedMultiple);
            flags &= _bit(products.indexedMultiple + remainder == product);
            flags &= _bit(products.whole + products.fraction >= products.whole);
            flags &= _bit(quotient == products.whole + products.fraction);
            flags &= _bit(remainder == amount % DENOMINATOR);
            flags &= _bit(quotient / RAY == smallWhole);
            flags &= _bit(quotient % RAY == products.fraction);
            flags &= _bit(products.fraction + 1 < RAY);
            flags &= _bit((quotient + 1) / RAY == smallWhole);
            flags &= _bit((quotient + 1) % RAY == products.fraction + 1);
            flags &= _bit((2 * quotient) / RAY == (2 * amount) / DENOMINATOR);
            flags &= _bit(payoutHolds(1, quotient));
            flags &= _bit(payoutHolds(2, quotient));
            flags &= _bit(payoutHolds(1, quotient + 1));
            flags &= _bit(payoutDetailsHolds(1, quotient, amount, 0));
            flags &= _bit(payoutDetailsHolds(2, quotient, amount, 0));
            flags &= _bit(payoutDetailsHolds(1, quotient + 1, amount, 1));
            flags &= _bit(capacityHolds(quotient, 3));
            flags &= _bit(capacityHolds(quotient, 4));
            flags &= _bit(fundingRemainderHolds(amount, mulmod(amount, RAY, DENOMINATOR)));
            return flags == 1;
        }
    }

    function payoutDetailsHolds(uint256 shares, uint256 delta, uint256 amount, uint256 offset)
        internal
        pure
        returns (bool)
    {
        if (amount > type(uint32).max || delta > type(uint128).max) return false;
        if (!((shares == 1 && offset <= 1) || (shares == 2 && offset == 0))) return false;
        unchecked {
            // These bounds keep both raw products and the third-grid fraction representable.
            uint256 rawFraction = mulmod(shares, delta, RAY);
            uint256 expectedFraction = (RAY / 3) * (amount % DENOMINATOR);
            expectedFraction = shares == 1 ? expectedFraction + offset : (2 * expectedFraction) % RAY;
            uint256 flags = 1;
            flags &= _bit((shares * delta) / RAY == (shares * amount) / DENOMINATOR);
            flags &= _bit(rawFraction < RAY);
            flags &= _bit(rawFraction / RAY == 0);
            flags &= _bit(rawFraction % RAY == rawFraction);
            flags &= _bit(rawFraction == expectedFraction);
            return flags == 1;
        }
    }

    function fundingRemainderHolds(uint256 amount, uint256 remainder) internal pure returns (bool) {
        if (amount > type(uint32).max) return false;
        uint256 flags = 1;
        flags &= _bit(remainder == mulmod(amount, RAY, DENOMINATOR));
        flags &= _bit(remainder == amount % DENOMINATOR);
        flags &= _bit(remainder < DENOMINATOR);
        flags &= _bit(remainder / DENOMINATOR == 0);
        flags &= _bit(remainder % DENOMINATOR == remainder);
        flags &= _bit(remainder / RAY == 0);
        flags &= _bit(remainder % RAY == remainder);
        return flags == 1;
    }

    function mixedPayoutHolds(uint256 whole, uint256 thirdResidue, uint256 quarterResidue, uint256 index)
        internal
        pure
        returns (bool)
    {
        if (whole > type(uint16).max || thirdResidue >= 3 || quarterResidue >= 4) return false;
        uint256 expected = uint256(mixedGrid128(uint128(whole), uint128(thirdResidue), uint128(quarterResidue)));
        uint256 flags = 1;
        flags &= _bit(index == expected);
        flags &= _bit(payoutHolds(3, index));
        flags &= _bit(payoutHolds(1, index));
        unchecked {
            uint256 expectedOne = whole + (4 * thirdResidue + 3 * quarterResidue) / 12;
            // RAY % 3 == 1: a nonzero third loses one only when the quarter is zero.
            uint256 expectedThree = 3 * whole + thirdResidue + (3 * quarterResidue) / 4 - _bit(thirdResidue > 0)
                * _bit(quarterResidue == 0);
            flags &= _bit(index / RAY == expectedOne);
            flags &= _bit(uint256(uint128(index)) / RAY == expectedOne);
            flags &= _bit((3 * index) / RAY == expectedThree);
            flags &= _bit((3 * uint256(uint128(index))) / RAY == expectedThree);
            flags &= _bit(uint256(uint128(3 * uint256(uint128(index)))) / RAY == expectedThree);
        }
        return flags == 1;
    }

    function mixedGrid128(uint128 whole, uint128 thirdResidue, uint128 quarterResidue) internal pure returns (uint128) {
        assert(whole <= type(uint16).max);
        assert(thirdResidue < 3);
        assert(quarterResidue < 4);
        unchecked {
            // The guarded grid is below 65,537*RAY; even its triple is below 2**108.
            uint128 scale = uint128(RAY);
            uint128 thirdScale = uint128(RAY / 3);
            uint128 quarterScale = uint128(RAY / 4);
            return scale * whole + thirdScale * thirdResidue + quarterScale * quarterResidue;
        }
    }

    function capacityHolds(uint256 index, uint256 supply) internal pure returns (bool) {
        if (index > type(uint128).max || (supply != 3 && supply != 4)) return false;
        unchecked {
            Capacity memory capacity = Capacity(0, 0, 0, 0, 0, 0);
            capacity.product = uint256(uint128(supply)) * uint256(uint128(index));
            capacity.rawProduct = supply * index;
            (capacity.high, capacity.low) = Math.mul512(MAX - index, supply);
            (capacity.carry, capacity.limit) = Math.add512(capacity.low, supply - 1);
            uint256 flags = 1;
            flags &= _bit(index <= type(uint128).max);
            flags &= _bit(supply >= 1);
            flags &= _bit(supply <= 4);
            flags &= _bit(supply <= type(uint128).max);
            flags &= _bit(capacity.rawProduct == capacity.product);
            // Preserve the consumer's checked subtractions and high-word addition.
            flags &= _bit(capacity.product <= MAX - (supply - 1));
            flags &= _bit(capacity.rawProduct <= MAX - (supply - 1));
            flags &= _bit(capacity.high == supply - 1);
            flags &= _bit(capacity.low == MAX - (supply - 1) - capacity.product);
            flags &= _bit(capacity.low == MAX - (supply - 1) - capacity.rawProduct);
            flags &= _bit(capacity.carry == 0);
            flags &= _bit(capacity.limit == MAX - capacity.rawProduct);
            flags &= _bit(capacity.high + capacity.carry >= capacity.high);
            flags &= _bit(capacity.high + capacity.carry == supply - 1);
            return flags == 1;
        }
    }

    function payoutHolds(uint256 shares, uint256 delta) internal pure returns (bool) {
        if (shares > type(uint128).max || delta > type(uint128).max) return false;
        unchecked {
            uint256 product = uint256(uint128(shares)) * uint256(uint128(delta));
            if (product > type(uint128).max) return false;
            product = uint128(product);
            uint256 quotient = product / RAY;
            if (quotient > type(uint128).max) return false;
            uint256 rawProduct = shares * delta;
            uint256 fraction = product % RAY;
            uint256 multiple = uint256(uint128(quotient)) * uint256(uint128(RAY));
            uint256 flags = 1;
            flags &= _bit(mulmod(uint256(uint128(shares)), uint256(uint128(delta)), MAX) == product);
            flags &= _bit(rawProduct == product);
            flags &= _bit(mulmod(shares, delta, MAX) == rawProduct);
            flags &= _bit(mulmod(uint256(uint128(shares)), uint256(uint128(delta)), RAY) < RAY);
            flags &= _bit(mulmod(shares, delta, RAY) < RAY);
            flags &= _bit(fraction < RAY);
            flags &= _bit(fraction / RAY == 0);
            flags &= _bit(fraction % RAY == fraction);
            flags &= _bit(mulmod(shares, delta, RAY) == fraction);
            flags &= _bit(RAY <= type(uint128).max);
            flags &= _bit(multiple + fraction >= multiple);
            flags &= _bit(multiple + fraction == product);
            return flags == 1;
        }
    }

    function _bit(bool condition) private pure returns (uint256 value) {
        assembly ("memory-safe") {
            value := iszero(iszero(condition))
        }
    }
}
