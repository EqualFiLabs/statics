// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {StaticsBasketTokenFactory} from "../liquidity/StaticsBasketTokenFactory.sol";
import {LibBasketRewardTerms} from "./LibBasketRewardTerms.sol";
import {LibDiamond} from "./LibDiamond.sol";

library LibBasketDeployment {
    bytes32 private constant STORAGE_POSITION = keccak256("statics.storage.basket.deployment");

    struct PreparedContracts {
        uint256 basketIdPlusOne;
        address token;
        bool finalized;
        address creator;
        bytes32 configurationHash;
    }

    struct StagedLaunch {
        bytes32 terms;
        uint256 nextPool;
        uint256 basketShares;
        uint256[] assetDebits;
    }

    struct DeploymentStorage {
        StaticsBasketTokenFactory factory;
        address basketHook;
        mapping(bytes32 id => PreparedContracts contracts) deployed;
        mapping(uint256 basketId => StagedLaunch launch) staged;
    }

    error BasketFactoryNotInstalled();
    error PreparationIntentMismatch();
    error InvalidRewardConversionConfiguration();

    function deploymentStorage() internal pure returns (DeploymentStorage storage ds) {
        bytes32 slot = STORAGE_POSITION;
        assembly ("memory-safe") { ds.slot := slot }
    }

    function factory() internal view returns (StaticsBasketTokenFactory configured) {
        configured = deploymentStorage().factory;
        if (address(configured) == address(0)) revert BasketFactoryNotInstalled();
    }

    function deployToken(bytes32 salt, IStaticsBasket.CreateBasketParams calldata params, uint256 basketId)
        internal
        returns (address token)
    {
        StaticsBasketTokenFactory configured = factory();
        address manager = address(configured.poolManager());
        address[3] memory custody = _conversionCustody(manager);
        StaticsBasketTokenFactory.RewardTerms memory terms =
            StaticsBasketTokenFactory.RewardTerms(params.assets, custody);
        IStaticsBasketRewardLedger ledger;
        if (salt == bytes32(0)) {
            (token, ledger) = configured.deployNextBasketToken(params.name, params.symbol, basketId, terms);
        } else {
            (token, ledger) = configured.deployBasketToken(salt, params.name, params.symbol, basketId, terms);
        }
        bytes32 commitment = LibBasketRewardTerms.commitment(address(this), manager, params.assets, custody);
        StaticsBasketToken(token).bindRewardLedger(ledger, commitment);
    }

    /// @dev A prepared token is bound to the creator's launch settings and fixed reward exclusions.
    function configurationHash(
        IStaticsBasket.CreateBasketParams calldata params,
        IStaticsBasket.PoolLaunchParams[] calldata pools,
        uint256[] calldata maxAmountsIn,
        uint256 deadline
    ) internal view returns (bytes32) {
        address manager = address(factory().poolManager());
        bytes32 terms =
            LibBasketRewardTerms.commitment(address(this), manager, params.assets, _conversionCustody(manager));
        return keccak256(abi.encode(params, pools, maxAmountsIn, deadline, terms));
    }

    function _conversionCustody(address manager) private view returns (address[3] memory custody) {
        bytes4 selector = IStaticsBasketConversion.basketConversionConfiguration.selector;
        if (LibDiamond.diamondStorage().selectorToFacetAndPosition[selector].facetAddress == address(0)) {
            return custody;
        }

        IStaticsBasketConversion.Configuration memory conversion =
            IStaticsBasketConversion(address(this)).basketConversionConfiguration();
        if (
            conversion.poolManager != manager || conversion.hook.code.length == 0 || conversion.zap.code.length == 0
                || conversion.router.code.length == 0
        ) revert InvalidRewardConversionConfiguration();
        return [conversion.hook, conversion.zap, conversion.router];
    }
}
