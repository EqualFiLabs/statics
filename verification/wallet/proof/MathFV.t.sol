// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {LibIndexMath} from "../../src/libraries/LibIndexMath.sol";
import {LibBasketRewardTerms as Terms} from "../../src/libraries/LibBasketRewardTerms.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";

contract MathFV {
    uint256 constant R = 1e27;

    function check_rayCarry(uint128 amount, uint16 prior) public pure {
        (uint256 delta, uint256 rem) = LibIndexMath.indexDelta(amount, 65536, prior);
        assert(rem < 65536 && (delta << 16) + rem == uint256(amount) * R + prior);
    }

    function check_splitFunding(uint96 first, uint96 second, uint16 carry) public pure {
        (uint256 a, uint256 r) = LibIndexMath.indexDelta(first, 65536, carry);
        (uint256 b, uint256 s) = LibIndexMath.indexDelta(second, 65536, r);
        (uint256 c, uint256 t) = LibIndexMath.indexDelta(uint256(first) + second, 65536, carry);
        assert(c == a + b && s == t);
    }

    function check_hourCeiling(uint32 start) public pure {
        uint256 at = Terms.maturityTime(start);
        assert(at >= uint256(start) + 1 days && at < uint256(start) + 25 hours && at % 1 hours == 0);
    }

    function check_age(uint16 priorAge) public pure {
        uint256 t = 10 days;
        uint256 start = Terms.weightedPendingStart(t, 3, t - priorAge, 1);
        assert(start >= t - priorAge && start <= t && start == t - (uint256(priorAge) * 3 >> 2));
    }

    function check_feeRemainder(uint64 gross) public pure {
        uint256 part = Terms.eligibleFeeShare(gross, 7500, true);
        assert(part == uint256(gross) * 3 / 4 && part <= gross);
        assert(Terms.eligibleFeeShare(gross, 7500, false) == 0);
    }

    function check_backingRoundTrip(uint64 s, uint64 d) public pure {
        uint256 x = LibBasket.backingReduction(1e15, uint256(s) + d, d);
        assert(x == LibBasket.backingAtSupply(1e15, uint256(s) + d) - LibBasket.backingAtSupply(1e15, s));
        assert(x >= d / 1000 && x <= (uint256(d) + 999) / 1000);
    }
}
