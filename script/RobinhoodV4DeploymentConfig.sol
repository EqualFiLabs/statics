// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Script} from "forge-std/Script.sol";

import {RobinhoodDeploymentConfig} from "./RobinhoodDeploymentConfig.sol";

interface IPositionManagerBindings {
    function poolManager() external view returns (address);
    function permit2() external view returns (address);
    function WETH9() external view returns (address);
}

abstract contract RobinhoodV4DeploymentConfig is Script, RobinhoodDeploymentConfig {
    struct V4Config {
        address poolManager;
        address positionManager;
        address permit2;
        uint16 inputFeePips;
        uint16 outputFeePips;
        bytes32 poolManagerCodeHash;
        bytes32 positionManagerCodeHash;
        bytes32 permit2CodeHash;
    }

    error InvalidChain(uint256 expected, uint256 actual);
    error InvalidV4Contract(address target);
    error InvalidV4CodeHash(address target, bytes32 expected, bytes32 actual);
    error InvalidV4Binding(address target, address expected, address actual);
    error InvalidHookFees(uint256 inputFeePips, uint256 outputFeePips);

    function _validateV4(V4Config memory config, address weth) internal view {
        if (
            config.inputFeePips == 0 || config.outputFeePips == 0
                || uint256(config.inputFeePips) + uint256(config.outputFeePips) > 20_000
        ) revert InvalidHookFees(config.inputFeePips, config.outputFeePips);
        _validateContract(config.poolManager, config.poolManagerCodeHash);
        _validateContract(config.positionManager, config.positionManagerCodeHash);
        _validateContract(config.permit2, config.permit2CodeHash);
        IPositionManagerBindings positionManager = IPositionManagerBindings(config.positionManager);
        address boundPoolManager = positionManager.poolManager();
        if (boundPoolManager != config.poolManager) {
            revert InvalidV4Binding(config.positionManager, config.poolManager, boundPoolManager);
        }
        address boundPermit2 = positionManager.permit2();
        if (boundPermit2 != config.permit2) {
            revert InvalidV4Binding(config.positionManager, config.permit2, boundPermit2);
        }
        address boundWeth = positionManager.WETH9();
        if (boundWeth != weth) revert InvalidV4Binding(config.positionManager, weth, boundWeth);
    }

    function _validateContract(address target, bytes32 expectedHash) internal view {
        if (target.code.length == 0) revert InvalidV4Contract(target);
        bytes32 actualHash = target.codehash;
        if (expectedHash != bytes32(0) && actualHash != expectedHash) {
            revert InvalidV4CodeHash(target, expectedHash, actualHash);
        }
    }

    function _loadRobinhoodV4Config() internal view returns (V4Config memory config) {
        string memory manifest = vm.readFile(_robinhoodManifestPath(block.chainid));
        return _parseV4Config(manifest);
    }

    function _parseV4Config(string memory manifest) internal view returns (V4Config memory config) {
        _validateManifestChain(manifest, ".chainId");
        uint256 inputFee = vm.parseJsonUint(manifest, ".staticsLiquidityCalibration.inputFeePips");
        uint256 outputFee = vm.parseJsonUint(manifest, ".staticsLiquidityCalibration.outputFeePips");
        if (inputFee > type(uint16).max || outputFee > type(uint16).max) {
            revert InvalidHookFees(inputFee, outputFee);
        }
        config = V4Config({
            poolManager: vm.parseJsonAddress(manifest, ".contracts.poolManager.address"),
            positionManager: vm.parseJsonAddress(manifest, ".contracts.positionManager.address"),
            permit2: vm.parseJsonAddress(manifest, ".contracts.permit2.address"),
            inputFeePips: uint16(inputFee),
            outputFeePips: uint16(outputFee),
            poolManagerCodeHash: vm.parseJsonBytes32(manifest, ".contracts.poolManager.runtimeCodeHash"),
            positionManagerCodeHash: vm.parseJsonBytes32(manifest, ".contracts.positionManager.runtimeCodeHash"),
            permit2CodeHash: vm.parseJsonBytes32(manifest, ".contracts.permit2.runtimeCodeHash")
        });
    }

    function _validateManifestChain(string memory manifest, string memory path) internal view {
        uint256 expectedChainId = vm.parseJsonUint(manifest, path);
        if (block.chainid != expectedChainId) revert InvalidChain(expectedChainId, block.chainid);
    }
}
