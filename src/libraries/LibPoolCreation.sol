// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";

library LibPoolCreation {
    uint256 private constant Q96 = 1 << 96;
    bytes32 private constant DOMAIN_TYPEHASH =
        keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)");

    error InvalidPoolPrice(uint160 sqrtPriceBPerAX96);

    function sortedSqrtPrice(address tokenA, address tokenB, uint160 sqrtPriceBPerAX96)
        internal
        pure
        returns (uint160 sqrtPriceX96)
    {
        if (sqrtPriceBPerAX96 == 0) revert InvalidPoolPrice(sqrtPriceBPerAX96);
        uint256 sorted =
            tokenA < tokenB ? uint256(sqrtPriceBPerAX96) : Math.mulDiv(Q96, Q96, uint256(sqrtPriceBPerAX96));
        if (sorted > type(uint160).max) revert InvalidPoolPrice(sqrtPriceBPerAX96);
        sqrtPriceX96 = uint160(sorted);
        if (sqrtPriceX96 < TickMath.MIN_SQRT_PRICE || sqrtPriceX96 >= TickMath.MAX_SQRT_PRICE) {
            revert InvalidPoolPrice(sqrtPriceBPerAX96);
        }
    }

    function authorizationDigest(bytes32 nameHash, bytes32 versionHash, bytes32 structHash)
        internal
        view
        returns (bytes32)
    {
        bytes32 domain = keccak256(abi.encode(DOMAIN_TYPEHASH, nameHash, versionHash, block.chainid, address(this)));
        return keccak256(abi.encodePacked("\x19\x01", domain, structHash));
    }
}
