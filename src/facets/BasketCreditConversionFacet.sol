// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketCreditConversion} from "../interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsBasketCreditZap} from "../interfaces/IStaticsBasketCreditZap.sol";
import {IStaticsGovernance} from "../interfaces/IStaticsGovernance.sol";
import {BasketConversionRequest} from "../interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketConversion} from "../libraries/LibBasketConversion.sol";
import {LibLending} from "../libraries/LibLending.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";

/// @notice Quote-asset payments compose with the Diamond's existing constituent loan book.
contract BasketCreditConversionFacet is IStaticsBasketCreditConversion, ReentrancyGuard {
    error CreditMarketMismatch(PoolId poolId, uint256 loanBasketId, uint256 marketBasketId);
    error CreditConversionArrivalMismatch(address asset);
    error CreditConversionImpairmentChanged(uint256 basketId);

    function borrowToQuote(PoolId poolId, uint256 sharesIn, BasketConversionRequest calldata request)
        external
        nonReentrant
        returns (uint256 loanId, uint256 quoteOut)
    {
        IStaticsBasketConversion.Market memory market = _market(poolId);
        IStaticsBasketCreditZap zap = _zap();
        LibBasket.Basket storage configured = LibBasket.requireBasket(market.basketId);
        LibBasket.enforceActive(configured, market.basketId);
        LibBasketConversion.validateLimits(request, configured.assets.length);

        IStaticsBasketCreditZap.Sale memory sale;
        sale.poolId = poolId;
        sale.basketId = market.basketId;
        sale.receiver = msg.sender;
        sale.startingBalances = new uint256[](configured.assets.length);
        for (uint256 i; i < sale.startingBalances.length; ++i) {
            sale.startingBalances[i] = IERC20(configured.assets[i]).balanceOf(address(zap));
        }
        (loanId, sale.amounts) = LibLoanOrigination.originate(
            LibLoanOrigination.OriginationRequest(market.basketId, sharesIn, msg.sender, msg.sender, address(zap))
        );
        quoteOut = zap.sellPrincipal(sale, request);
        _market(poolId);
        LibBasket.enforceActive(configured, market.basketId);
        emit LoanBorrowedToQuote(loanId, poolId, msg.sender, market.quote, quoteOut);
    }

    function repayWithQuote(PoolId poolId, uint256 loanId, BasketConversionRequest calldata request)
        external
        nonReentrant
        returns (uint256 quoteIn)
    {
        LibLending.Loan storage current = LibLoanSettlement.requireLoan(LibLending.lendingStorage(), loanId);
        uint256 basketId = current.basketId;
        IStaticsBasketConversion.Market memory market = _loanMarket(poolId, basketId);
        address[] memory assets = LibBasket.requireBasket(basketId).assets;
        uint256 impairedMask = LibBasket.basketStorage().impairedAssets[basketId];
        uint256[] memory amounts = LibLoanSettlement.repaymentAmounts(loanId, assets, impairedMask);
        IStaticsBasketCreditZap.Purchase memory purchase =
            IStaticsBasketCreditZap.Purchase(poolId, basketId, msg.sender, amounts, impairedMask, true);

        quoteIn = _purchase(purchase, assets, request);
        if (impairedMask != LibBasket.basketStorage().impairedAssets[basketId]) {
            revert CreditConversionImpairmentChanged(basketId);
        }
        LibLoanSettlement.repay(loanId, msg.sender, amounts, true);
        emit LoanRepaidWithQuote(loanId, poolId, msg.sender, market.quote, quoteIn);
    }

    function extendWithQuote(PoolId poolId, uint256 loanId, BasketConversionRequest calldata request)
        external
        nonReentrant
        returns (uint256 quoteIn)
    {
        LibLending.Loan storage current = LibLoanSettlement.requireExtension(loanId, msg.sender);
        uint256 basketId = current.basketId;
        IStaticsBasketConversion.Market memory market = _loanMarket(poolId, basketId);
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        uint256[] memory amounts = LibLoanSettlement.extensionAmounts(loanId, configured);
        IStaticsBasketCreditZap.Purchase memory purchase =
            IStaticsBasketCreditZap.Purchase(poolId, basketId, msg.sender, amounts, 0, false);

        quoteIn = _purchase(purchase, configured.assets, request);
        LibLoanSettlement.requireExtension(loanId, msg.sender);
        LibLoanSettlement.extend(loanId, msg.sender, current, amounts, true);
        emit LoanExtendedWithQuote(loanId, poolId, msg.sender, market.quote, quoteIn);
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
        quoteIn = _zap().buyCredit(purchase, request);
        _market(purchase.poolId);
        for (uint256 i; i < assets.length; ++i) {
            uint256 amount = purchase.amounts[i];
            if (amount != 0 && IERC20(assets[i]).balanceOf(address(this)) != beforeBalances[i] + amount) {
                revert CreditConversionArrivalMismatch(assets[i]);
            }
        }
    }

    function _loanMarket(PoolId poolId, uint256 basketId)
        private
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

    function _zap() private view returns (IStaticsBasketCreditZap) {
        return IStaticsBasketCreditZap(IStaticsBasketConversion(address(this)).basketConversionConfiguration().zap);
    }
}
