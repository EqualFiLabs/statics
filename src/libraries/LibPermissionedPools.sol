// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsPermissionedSwapFeeHook} from "../interfaces/IStaticsPermissionedSwapFeeHook.sol";
import {LibPoolCreation} from "./LibPoolCreation.sol";

library LibPermissionedPools {
    using PoolIdLibrary for PoolKey;

    bytes32 internal constant PERMISSIONED_POOL_STORAGE_POSITION =
        keccak256("statics.storage.permissioned.protocol.pools.v1");

    bytes32 private constant DOMAIN_NAME_HASH = keccak256(bytes("Statics Permissioned Pools"));
    bytes32 private constant DOMAIN_VERSION_HASH = keccak256(bytes("1"));

    struct PermissionedPool {
        PoolKey key;
        address creator;
        uint256 configurationNonce;
        bool registered;
        bool decommissioned;
    }

    struct PermissionedPoolStorage {
        mapping(PoolId poolId => PermissionedPool pool) pools;
        mapping(address creator => mapping(uint256 nonce => bool used)) authorizationNonceUsed;
    }

    error InvalidEconomics();
    error PermissionedPoolNotRegistered(PoolId poolId);
    error PermissionedPoolAlreadyRegistered(PoolId poolId);

    function authorizationDigest(bytes32 structHash) internal view returns (bytes32) {
        return LibPoolCreation.authorizationDigest(DOMAIN_NAME_HASH, DOMAIN_VERSION_HASH, structHash);
    }

    function economicsHash(IStaticsPermissionedSwapFeeHook.PoolEconomics calldata economics)
        internal
        pure
        returns (bytes32)
    {
        IStaticsPermissionedSwapFeeHook.FeeAllocation calldata a = economics.allocation;
        return keccak256(
            abi.encode(
                economics.venueFeeBps,
                economics.additionalRewardRestrictedMask,
                a.creatorShareBps,
                a.treasuryShareBps,
                a.staticsStakerShareBps,
                a.basketStakerShareBps
            )
        );
    }

    function validateEconomics(IStaticsPermissionedSwapFeeHook.PoolEconomics calldata economics) internal pure {
        IStaticsPermissionedSwapFeeHook.FeeAllocation calldata a = economics.allocation;
        uint256 total = uint256(a.creatorShareBps) + uint256(a.treasuryShareBps) + uint256(a.staticsStakerShareBps)
            + uint256(a.basketStakerShareBps);
        if (
            economics.venueFeeBps > 10_000 || economics.additionalRewardRestrictedMask > 3 || total != 10_000
                || a.basketStakerShareBps != 0
        ) revert InvalidEconomics();
    }

    function permissionedPoolStorage() internal pure returns (PermissionedPoolStorage storage ps) {
        bytes32 position = PERMISSIONED_POOL_STORAGE_POSITION;
        assembly ("memory-safe") {
            ps.slot := position
        }
    }

    function resolve(PoolId poolId) internal view returns (PermissionedPool storage pool) {
        pool = permissionedPoolStorage().pools[poolId];
    }

    function enforceRegistered(PoolId poolId) internal view returns (PermissionedPool storage pool) {
        pool = resolve(poolId);
        if (!pool.registered || PoolId.unwrap(pool.key.toId()) != PoolId.unwrap(poolId)) {
            revert PermissionedPoolNotRegistered(poolId);
        }
    }

    function enforceUnregistered(PoolId poolId) internal view {
        if (resolve(poolId).registered) revert PermissionedPoolAlreadyRegistered(poolId);
    }
}
