// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasketConversion} from "../interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketCreditConversion} from "../interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsBasketCreditZap} from "../interfaces/IStaticsBasketCreditZap.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {BasketConversionRequest} from "../interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketCreditMarket} from "../libraries/LibBasketCreditMarket.sol";
import {LibBasketConversion} from "../libraries/LibBasketConversion.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibPackedAmounts} from "../libraries/LibPackedAmounts.sol";

/// @notice Open or increase wallet credit and convert selected net proceeds.
contract BasketCreditConversionFacet is ReentrancyGuard {
    function borrowToQuote(PoolId poolId, IStaticsLending.Draw calldata draw, BasketConversionRequest calldata request)
        external
        nonReentrant
        returns (uint256 loanId, uint256 quoteOut)
    {
        IStaticsBasketConversion.Market memory market = LibBasketCreditMarket.requireMarket(poolId, draw.basketId);
        IStaticsBasketCreditZap zap = LibBasketCreditMarket.zap();
        LibBasket.Basket storage configured = LibBasket.requireBasket(draw.basketId);
        LibBasket.enforceActive(configured, draw.basketId);
        uint256 assetCount = configured.assets.length;
        LibBasketConversion.validateLimits(request, assetCount);
        uint256 impairedMask = LibBasket.basketStorage().impairedAssets[draw.basketId];

        IStaticsBasketCreditZap.Sale memory sale = IStaticsBasketCreditZap.Sale({
            poolId: poolId,
            basketId: draw.basketId,
            receiver: msg.sender,
            amounts: new uint256[](0),
            startingBalances: new uint256[](assetCount)
        });
        {
            uint256[] memory selected = LibPackedAmounts.decode(draw.gross, assetCount);
            for (uint256 i; i < assetCount; ++i) {
                if (selected[i] != 0) sale.startingBalances[i] = IERC20(configured.assets[i]).balanceOf(address(zap));
            }
        }

        (loanId, sale.amounts) =
            LibLoanOrigination.originate(draw, LibLoanOrigination.DrawRecipients(msg.sender, msg.sender, address(zap)));
        quoteOut = zap.sellPrincipal(sale, request);
        LibBasketCreditMarket.requireUnchanged(poolId, market, impairedMask);
        LibBasket.enforceActive(configured, draw.basketId);
        emit IStaticsBasketCreditConversion.LoanBorrowedToQuote(loanId, poolId, msg.sender, market.quote, quoteOut);
    }
}
