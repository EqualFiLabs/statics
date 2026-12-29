// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {BasketConversionRequest} from "./IStaticsBasketConversionRoutes.sol";

/// @dev The Diamond is the only authorized caller of loan-conversion operations.
interface IStaticsBasketCreditZap {
    struct Sale {
        PoolId poolId;
        uint256 basketId;
        address receiver;
        uint256[] amounts;
        uint256[] startingBalances;
    }

    struct Purchase {
        PoolId poolId;
        uint256 basketId;
        address payer;
        uint256[] amounts;
        uint256 impairedMask;
        bool repayment;
    }

    function sellPrincipal(Sale calldata sale, BasketConversionRequest calldata request) external returns (uint256);
    function buyCredit(Purchase calldata purchase, BasketConversionRequest calldata request) external returns (uint256);
}
