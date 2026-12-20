// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {StaticsSwapFeeHookV2} from "../../src/liquidity/StaticsSwapFeeHookV2.sol";

library DeployGeneralHookV2 {
    uint160 internal constant REQUIRED_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG;

    error HookAddressMismatch(address expected, address actual);

    function deployFromLegacy(address diamond, IPoolManager manager, address legacy, address create2Deployer)
        internal
        returns (address)
    {
        IStaticsSwapFeeHook legacyHook = IStaticsSwapFeeHook(legacy);
        (uint16 inputFeePips, uint16 outputFeePips) = legacyHook.defaultFeeRate();
        return deploy(diamond, manager, inputFeePips, outputFeePips, legacyHook.weth(), create2Deployer);
    }

    function deploy(
        address diamond,
        IPoolManager manager,
        uint16 inputFeePips,
        uint16 outputFeePips,
        address weth,
        address create2Deployer
    ) internal returns (address hook) {
        bytes memory args = abi.encode(manager, diamond, inputFeePips, outputFeePips, weth);
        (address expected, bytes32 salt) =
            HookMiner.find(create2Deployer, REQUIRED_FLAGS, type(StaticsSwapFeeHookV2).creationCode, args);
        hook = address(new StaticsSwapFeeHookV2{salt: salt}(manager, diamond, inputFeePips, outputFeePips, weth));
        if (hook != expected) revert HookAddressMismatch(expected, hook);
    }
}
