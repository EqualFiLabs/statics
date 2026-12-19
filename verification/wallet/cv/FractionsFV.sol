// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {LibIndexMath} from "../../src/libraries/LibIndexMath.sol";

contract FractionsFV {
    function settle(uint256 weight, uint256 rayDelta, uint96 prior) external pure returns (uint256, uint256) {
        return LibIndexMath.indexDeltaAtScale(weight, 1e27, prior, rayDelta);
    }
}
