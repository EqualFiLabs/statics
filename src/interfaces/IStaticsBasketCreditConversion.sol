// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsLending} from "./IStaticsLending.sol";
import {BasketConversionRequest} from "./IStaticsBasketConversionRoutes.sol";

/// @notice Wallet credit settled through the registered basket conversion quote asset.
interface IStaticsBasketCreditConversion {
    event LoanBorrowedToQuote(
        uint256 indexed loanId, PoolId indexed poolId, address indexed borrower, address quote, uint256 quoteAmount
    );
    event LoanRepaidWithQuote(
        uint256 indexed loanId, PoolId indexed poolId, address indexed payer, address quote, uint256 quoteAmount
    );
    event LoanExtendedWithQuote(
        uint256 indexed loanId, PoolId indexed poolId, address indexed payer, address quote, uint256 quoteAmount
    );

    /// @notice Open or increase a selected draw and pay the converted net proceeds to the caller.
    /// @param request Minimum aggregate quote receipt and per-constituent sell minimums.
    function borrowToQuote(PoolId poolId, IStaticsLending.Draw calldata draw, BasketConversionRequest calldata request)
        external
        returns (uint256 loanId, uint256 quoteOut);

    /// @notice Pay selected principal in raw units using the basket's canonical packed vector.
    /// @dev The caller approves the configured conversion zap to spend the quote asset.
    /// @param request Maximum aggregate quote spend and per-constituent purchase maximums.
    function repayWithQuote(
        PoolId poolId,
        uint256 loanId,
        bytes calldata amounts,
        BasketConversionRequest calldata request
    ) external returns (uint256 quoteIn);

    /// @notice Buy the extension fees and advance the caller's loan by one term.
    /// @dev The caller approves the configured conversion zap to spend the quote asset.
    /// @param request Maximum aggregate quote spend and per-constituent purchase maximums.
    function extendWithQuote(PoolId poolId, uint256 loanId, BasketConversionRequest calldata request)
        external
        returns (uint256 quoteIn);
}
