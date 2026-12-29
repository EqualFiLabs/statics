// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {TransientSlot} from "@openzeppelin/contracts/utils/TransientSlot.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {IStaticsBasketCreditZap} from "../interfaces/IStaticsBasketCreditZap.sol";
import {IStaticsBasketConversionDelivery} from "../interfaces/IStaticsBasketConversion.sol";
import {BasketConversionRoute, BasketConversionRequest} from "../interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../libraries/LibBasketConversion.sol";

contract StaticsBasketConversionZap is IStaticsBasketConversionDelivery, IStaticsBasketCreditZap {
    using SafeERC20 for IERC20;
    using TransientSlot for *;

    IPoolManager public immutable poolManager;
    IStaticsBasket public immutable core;
    address public immutable hook;
    bytes32 private constant COMMITMENT_SLOT = keccak256("statics.basket.conversion.zap.commitment");

    enum Operation {
        BuyBasket,
        SellBasket,
        SellPrincipal,
        BuyCredit
    }

    constructor(IPoolManager pm, IStaticsBasket diamond, address conversionHook) {
        poolManager = pm;
        core = diamond;
        hook = conversionHook;
    }

    function buy(PoolId id, uint256 shares, address receiver, BasketConversionRequest calldata r)
        external
        returns (uint256)
    {
        return _execute(id, true, shares, receiver, r);
    }

    function sell(PoolId id, uint256 shares, address receiver, BasketConversionRequest calldata r)
        external
        returns (uint256)
    {
        return _execute(id, false, shares, receiver, r);
    }

    function _execute(PoolId id, bool buying, uint256 shares, address receiver, BasketConversionRequest calldata r)
        private
        returns (uint256 result)
    {
        LibBasketConversion.enter();
        if (receiver == address(0) || receiver == address(this) || receiver == address(poolManager)) {
            revert LibBasketConversion.InvalidConversionRoute();
        }
        IERC20 basketToken;
        uint256 beforeBalance;
        if (!buying) {
            LibBasketConversion.Context memory c = LibBasketConversion.context(poolManager, core, hook, id);
            LibBasketConversion.validateLimits(r, c.assets.length);
            LibBasketConversion.signed(shares);
            basketToken = IERC20(c.market.basketToken);
            beforeBalance = basketToken.balanceOf(address(this));
            basketToken.safeTransferFrom(msg.sender, address(this), shares);
            if (basketToken.balanceOf(address(this)) != beforeBalance + shares) {
                revert LibBasketConversion.InexactConversionTransfer();
            }
        }
        Operation operation = buying ? Operation.BuyBasket : Operation.SellBasket;
        result = _unlock(abi.encode(operation, id, shares, msg.sender, receiver, r));
        if (!buying && basketToken.balanceOf(address(this)) != beforeBalance) {
            revert LibBasketConversion.InexactConversionTransfer();
        }
        LibBasketConversion.exit();
    }

    function sellPrincipal(Sale calldata sale, BasketConversionRequest calldata request)
        external
        returns (uint256 proceeds)
    {
        _authorizeCredit(sale.receiver);
        LibBasketConversion.enter();
        proceeds = _unlock(abi.encode(Operation.SellPrincipal, sale, request));
        LibBasketConversion.exit();
    }

    function buyCredit(Purchase calldata purchase, BasketConversionRequest calldata request)
        external
        returns (uint256 cost)
    {
        _authorizeCredit(purchase.payer);
        LibBasketConversion.enter();
        cost = _unlock(abi.encode(Operation.BuyCredit, purchase, request));
        LibBasketConversion.exit();
    }

    function _authorizeCredit(address account) private view {
        if (msg.sender != address(core)) revert LibBasketConversion.UnauthorizedConversionCallback();
        if (
            account == address(0) || account == address(this) || account == address(poolManager)
                || account == address(core)
        ) revert LibBasketConversion.InvalidConversionRoute();
    }

    function _unlock(bytes memory data) private returns (uint256 result) {
        COMMITMENT_SLOT.asBytes32().tstore(keccak256(data));
        result = abi.decode(poolManager.unlock(data), (uint256));
        if (COMMITMENT_SLOT.asBytes32().tload() != bytes32(0)) {
            revert LibBasketConversion.UnauthorizedConversionCallback();
        }
    }

    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        bytes32 commitment = COMMITMENT_SLOT.asBytes32().tload();
        if (msg.sender != address(poolManager) || commitment == bytes32(0) || commitment != keccak256(data)) {
            revert LibBasketConversion.UnauthorizedConversionCallback();
        }
        COMMITMENT_SLOT.asBytes32().tstore(bytes32(0));
        Operation operation = abi.decode(data, (Operation));
        if (operation == Operation.SellPrincipal) return abi.encode(_sellPrincipal(data));
        if (operation == Operation.BuyCredit) return abi.encode(_buyCredit(data));
        return abi.encode(_convertBasket(data, operation == Operation.BuyBasket));
    }

    function _convertBasket(bytes calldata data, bool buying) private returns (uint256 q) {
        (, PoolId id, uint256 shares, address payer, address receiver, BasketConversionRequest memory r) =
            abi.decode(data, (Operation, PoolId, uint256, address, address, BasketConversionRequest));
        LibBasketConversion.Context memory c = LibBasketConversion.context(poolManager, core, hook, id);
        (BasketConversionRoute[] memory paths, uint256[] memory limits) = LibBasketConversion.resolve(c, r, buying);
        if (buying) {
            q = LibBasketConversion.buy(c, shares, receiver, paths, limits);
            if (q > r.limit) revert LibBasketConversion.ConversionBound();
            poolManager.sync(Currency.wrap(c.market.quote));
            IERC20(c.market.quote).safeTransferFrom(payer, address(poolManager), q);
            if (poolManager.settle() != q) revert LibBasketConversion.InexactConversionTransfer();
        } else {
            q = LibBasketConversion.sell(c, shares, paths, limits);
            if (q < r.limit) revert LibBasketConversion.ConversionBound();
            poolManager.take(Currency.wrap(c.market.quote), receiver, q);
        }
    }

    function _sellPrincipal(bytes calldata data) private returns (uint256 proceeds) {
        (, Sale memory sale, BasketConversionRequest memory r) =
            abi.decode(data, (Operation, Sale, BasketConversionRequest));
        LibBasketConversion.Context memory c =
            LibBasketConversion.creditContext(poolManager, core, hook, sale.poolId, false);
        if (
            c.market.basketId != sale.basketId || sale.amounts.length != c.assets.length
                || sale.startingBalances.length != c.assets.length
        ) revert LibBasketConversion.InvalidConversionRoute();

        (BasketConversionRoute[] memory paths, uint256[] memory limits) = LibBasketConversion.resolve(c, r, false);
        IERC20 quote = IERC20(c.market.quote);
        uint256 receiverBefore = quote.balanceOf(sale.receiver);
        uint256 retainedQuote;
        (proceeds, retainedQuote) =
            LibBasketConversion.sellConstituents(c, sale.amounts, sale.startingBalances, paths, limits, true);
        if (proceeds < r.limit) revert LibBasketConversion.ConversionBound();
        _takeExact(quote, sale.receiver, proceeds - retainedQuote);
        if (retainedQuote != 0) quote.safeTransfer(sale.receiver, retainedQuote);
        if (quote.balanceOf(sale.receiver) != receiverBefore + proceeds) {
            revert LibBasketConversion.InexactConversionTransfer();
        }
        for (uint256 i; i < c.assets.length; ++i) {
            if (IERC20(c.assets[i]).balanceOf(address(this)) != sale.startingBalances[i]) {
                revert LibBasketConversion.InexactConversionTransfer();
            }
        }
    }

    function _buyCredit(bytes calldata data) private returns (uint256 cost) {
        (, Purchase memory purchase, BasketConversionRequest memory r) =
            abi.decode(data, (Operation, Purchase, BasketConversionRequest));
        LibBasketConversion.Context memory c =
            LibBasketConversion.creditContext(poolManager, core, hook, purchase.poolId, purchase.repayment);
        if (c.market.basketId != purchase.basketId || purchase.amounts.length != c.assets.length) {
            revert LibBasketConversion.InvalidConversionRoute();
        }

        (BasketConversionRoute[] memory paths, uint256[] memory limits) =
            LibBasketConversion.resolveCredit(c, r, true, purchase.impairedMask);
        IERC20 quote = IERC20(c.market.quote);
        (uint256 payerBefore, uint256 directQuote) = _measurePurchase(c, purchase, quote);
        cost = LibBasketConversion.buyConstituents(c, purchase.amounts, paths, limits);
        if (cost > r.limit) revert LibBasketConversion.ConversionBound();
        if (cost != 0) {
            _payPurchase(quote, purchase.payer, cost - directQuote, directQuote);
        }
        address receiver = address(core);
        for (uint256 i; i < c.assets.length; ++i) {
            if (c.assets[i] != address(quote)) _takeExact(IERC20(c.assets[i]), receiver, purchase.amounts[i]);
        }
        if (cost != 0 && quote.balanceOf(purchase.payer) + cost != payerBefore) {
            revert LibBasketConversion.InexactConversionTransfer();
        }
    }

    function _measurePurchase(LibBasketConversion.Context memory c, Purchase memory purchase, IERC20 quote)
        private
        view
        returns (uint256 payerBefore, uint256 directQuote)
    {
        bool hasPayment;
        for (uint256 i; i < c.assets.length; ++i) {
            uint256 amount = purchase.amounts[i];
            if (amount == 0) continue;
            if (purchase.impairedMask & (uint256(1) << i) != 0) revert LibBasketConversion.InvalidConversionRoute();
            if (c.assets[i] == address(quote)) directQuote = amount;
            hasPayment = true;
        }
        if (hasPayment) payerBefore = quote.balanceOf(purchase.payer);
    }

    function _payPurchase(IERC20 quote, address payer, uint256 swappedQuote, uint256 directQuote) private {
        if (swappedQuote != 0) {
            poolManager.sync(Currency.wrap(address(quote)));
            quote.safeTransferFrom(payer, address(poolManager), swappedQuote);
            if (poolManager.settle() != swappedQuote) revert LibBasketConversion.InexactConversionTransfer();
        }
        if (directQuote != 0) {
            uint256 receiverBefore = quote.balanceOf(address(core));
            quote.safeTransferFrom(payer, address(core), directQuote);
            if (quote.balanceOf(address(core)) != receiverBefore + directQuote) {
                revert LibBasketConversion.InexactConversionTransfer();
            }
        }
    }

    function _takeExact(IERC20 asset, address receiver, uint256 amount) private {
        if (amount == 0) return;
        uint256 managerBefore = asset.balanceOf(address(poolManager));
        uint256 receiverBefore = asset.balanceOf(receiver);
        poolManager.take(Currency.wrap(address(asset)), receiver, amount);
        if (
            asset.balanceOf(address(poolManager)) + amount != managerBefore
                || asset.balanceOf(receiver) != receiverBefore + amount
        ) revert LibBasketConversion.InexactConversionTransfer();
    }

    function deliverBasketConversion(
        PoolId id,
        uint256 basketId,
        uint256 shares,
        address receiver,
        uint256[] calldata amounts
    ) external {
        LibBasketConversion.deliver(poolManager, core, id, basketId, shares, receiver, amounts);
    }
}
