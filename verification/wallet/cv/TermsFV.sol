// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {LibIndexMath} from "../../src/libraries/LibIndexMath.sol";
import {LibBasketRewardTerms as T} from "../../src/libraries/LibBasketRewardTerms.sol";
import {LibBasket as B} from "../../src/libraries/LibBasket.sol";

contract TermsFV {
    function delta(uint256 v, uint256 d, uint256 r) external pure returns (uint256, uint256) {
        return LibIndexMath.indexDelta(v, d, r);
    }

    function fee(uint256 v, uint16 basis, bool ok) external pure returns (uint256) {
        return T.eligibleFeeShare(v, basis, ok);
    }

    function age(uint256 t, uint256 p, uint256 s, uint256 a) external pure returns (uint256) {
        return T.weightedPendingStart(t, p, s, a);
    }

    function mature(uint256 t) external pure returns (uint40) {
        return T.maturityTime(t);
    }

    function roundtrip(uint256 bundle, uint256 s, uint256 n) external pure returns (uint256, uint256) {
        return (B.backingIncrease(bundle, s, n), B.backingReduction(bundle, s + n, n));
    }
}
