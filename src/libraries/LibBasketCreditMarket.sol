// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketCreditZap} from "../interfaces/IStaticsBasketCreditZap.sol";
import {IStaticsGovernance} from "../interfaces/IStaticsGovernance.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketConversion} from "./LibBasketConversion.sol";

/// @notice Bind credit conversion to the basket and market selected before settlement.
library LibBasketCreditMarket {
    error CreditMarketMismatch(PoolId poolId, uint256 loanBasketId, uint256 marketBasketId);
    error CreditConversionImpairmentChanged(uint256 basketId);

    function requireMarket(PoolId poolId, uint256 basketId)
        internal
        view
        returns (IStaticsBasketConversion.Market memory market)
    {
        market = _market(poolId);
        if (market.basketId != basketId) revert CreditMarketMismatch(poolId, basketId, market.basketId);
    }

    function _market(PoolId poolId) private view returns (IStaticsBasketConversion.Market memory market) {
        market = IStaticsBasketConversion(address(this)).basketConversionMarket(poolId);
        if (!market.active || IStaticsGovernance(address(this)).protocolPoolSwapsBlocked(poolId)) {
            revert LibBasketConversion.ConversionUnavailable();
        }
    }

    function requireUnchanged(PoolId poolId, IStaticsBasketConversion.Market memory expected, uint256 impairedMask)
        internal
        view
    {
        if (keccak256(abi.encode(_market(poolId))) != keccak256(abi.encode(expected))) {
            revert LibBasketConversion.ConversionUnavailable();
        }
        if (LibBasket.basketStorage().impairedAssets[expected.basketId] != impairedMask) {
            revert CreditConversionImpairmentChanged(expected.basketId);
        }
    }

    function zap() internal view returns (IStaticsBasketCreditZap) {
        return IStaticsBasketCreditZap(IStaticsBasketConversion(address(this)).basketConversionConfiguration().zap);
    }
}
