// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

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
            flags &= _bit(_payoutHolds(1, quotient));
            flags &= _bit(_payoutHolds(2, quotient));
            flags &= _bit(_payoutHolds(1, quotient + 1));
            return flags == 1;
        }
    }

    function _payoutHolds(uint256 shares, uint256 delta) private pure returns (bool) {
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
