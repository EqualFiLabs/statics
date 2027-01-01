// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketCreditConversion} from "../interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsBasketCreditZap} from "../interfaces/IStaticsBasketCreditZap.sol";
import {BasketConversionRequest} from "../interfaces/IStaticsBasketConversionRoutes.sol";
import {LibLending} from "../libraries/LibLending.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketCreditMarket} from "../libraries/LibBasketCreditMarket.sol";

/// @notice Repay selected principal or purchase loan extension fees with the registered quote asset.
contract BasketCreditPaymentFacet is ReentrancyGuard {
    error CreditConversionArrivalMismatch(address asset);

    function repayWithQuote(
        PoolId poolId,
        uint256 loanId,
        bytes calldata amounts,
        BasketConversionRequest calldata request
    ) external nonReentrant returns (uint256 quoteIn) {
        uint256 basketId = LibLending.requireLoan(loanId).basketId;
        IStaticsBasketConversion.Market memory market = LibBasketCreditMarket.requireMarket(poolId, basketId);
        uint256 impairedMask = LibBasket.basketStorage().impairedAssets[basketId];
        uint256[] memory payments = LibLoanSettlement.validateRepayment(loanId, amounts);
        IStaticsBasketCreditZap.Purchase memory purchase =
            IStaticsBasketCreditZap.Purchase(poolId, basketId, msg.sender, payments, impairedMask, true);

        quoteIn = _purchase(purchase, LibBasket.requireBasket(basketId).assets, request);
        LibBasketCreditMarket.requireUnchanged(poolId, market, impairedMask);
        LibLoanSettlement.repayRetained(loanId, msg.sender, payments);
        emit IStaticsBasketCreditConversion.LoanRepaidWithQuote(loanId, poolId, msg.sender, market.quote, quoteIn);
    }

    function extendWithQuote(PoolId poolId, uint256 loanId, BasketConversionRequest calldata request)
        external
        nonReentrant
        returns (uint256 quoteIn)
    {
        uint256 basketId = LibLoanSettlement.requireExtension(loanId, msg.sender).basketId;
        IStaticsBasketConversion.Market memory market = LibBasketCreditMarket.requireMarket(poolId, basketId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        uint256 impairedMask = LibBasket.basketStorage().impairedAssets[basketId];
        uint256[] memory fees = LibLoanSettlement.extensionAmounts(loanId, configured);
        IStaticsBasketCreditZap.Purchase memory purchase =
            IStaticsBasketCreditZap.Purchase(poolId, basketId, msg.sender, fees, impairedMask, false);

        quoteIn = _purchase(purchase, configured.assets, request);
        LibBasketCreditMarket.requireUnchanged(poolId, market, impairedMask);
        LibLoanSettlement.extendRetained(loanId, msg.sender, fees);
        emit IStaticsBasketCreditConversion.LoanExtendedWithQuote(loanId, poolId, msg.sender, market.quote, quoteIn);
    }

    function _purchase(
        IStaticsBasketCreditZap.Purchase memory purchase,
        address[] memory assets,
        BasketConversionRequest calldata request
    ) private returns (uint256 quoteIn) {
        uint256[] memory beforeBalances = new uint256[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            if (purchase.amounts[i] != 0) beforeBalances[i] = IERC20(assets[i]).balanceOf(address(this));
        }
        quoteIn = LibBasketCreditMarket.zap().buyCredit(purchase, request);
        for (uint256 i; i < assets.length; ++i) {
            uint256 amount = purchase.amounts[i];
            if (amount != 0 && IERC20(assets[i]).balanceOf(address(this)) != beforeBalances[i] + amount) {
                revert CreditConversionArrivalMismatch(assets[i]);
            }
        }
    }
}
