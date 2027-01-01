// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../interfaces/IStaticsBasketImpairment.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketHolderRewards} from "../libraries/LibBasketHolderRewards.sol";
import {LibCustody} from "../libraries/LibCustody.sol";
import {LibGovernance} from "../libraries/LibGovernance.sol";
import {LibPackedAmounts} from "../libraries/LibPackedAmounts.sol";

contract BasketRedemptionFacet is ReentrancyGuard {
    error InvalidReceiver();
    error InvalidShares();
    error MinimumOutputNotMet(address asset, uint256 actual, uint256 minimum);
    error ActionPaused(uint256 action);
    error InsufficientVaultBalance(address asset, uint256 required, uint256 available);

    struct RedeemSettlement {
        address receiver;
        LibBasketHolderRewards.FeeSettlement fees;
    }

    struct RedeemQuote {
        uint256[] amountsOut;
        uint256[] backing;
    }

    function redeem(uint256 basketId, uint256 shares, address receiver, bytes calldata packedMinAmountsOut)
        external
        nonReentrant
        returns (uint256[] memory amountsOut)
    {
        return _redeem(basketId, shares, receiver, packedMinAmountsOut, false);
    }

    function redeemImpaired(uint256 basketId, uint256 shares, address receiver, bytes calldata packedMinAmountsOut)
        external
        nonReentrant
        returns (uint256[] memory amountsOut)
    {
        return _redeem(basketId, shares, receiver, packedMinAmountsOut, true);
    }

    function _redeem(
        uint256 basketId,
        uint256 shares,
        address receiver,
        bytes calldata packedMinAmountsOut,
        bool impaired
    ) private returns (uint256[] memory amountsOut) {
        if (shares == 0) revert InvalidShares();
        if (receiver == address(0)) revert InvalidReceiver();
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        _enforceRedemptionMode(bs, basketId, impaired);
        if (configured.status == IStaticsBasket.BasketStatus.Pending) LibBasket.enforceActive(configured, basketId);
        if (configured.status != IStaticsBasket.BasketStatus.ExitOnly) {
            _enforceNotPaused(LibGovernance.PAUSE_REDEEM);
        }
        uint256[] memory minAmountsOut = LibPackedAmounts.decode(packedMinAmountsOut, configured.assets.length);
        uint256 supply = IERC20(configured.token).totalSupply();
        _checkRedeemBalance(StaticsBasketToken(configured.token), shares, impaired);
        RedeemQuote memory quoted = _quoteRedeem(bs, configured, basketId, shares, supply, true);

        StaticsBasketToken(configured.token).burn(msg.sender, shares);
        RedeemSettlement memory settlement = RedeemSettlement(receiver, LibBasketHolderRewards.feeSettlement(basketId));
        _settleRedemption(bs, configured, settlement, minAmountsOut, quoted);
        emit IStaticsBasket.BasketRedeemed(basketId, msg.sender, receiver, shares);
        if (impaired) emit IStaticsBasketImpairment.BasketImpairedRedeemed(basketId, msg.sender, receiver, shares);
        return quoted.amountsOut;
    }

    function _checkRedeemBalance(StaticsBasketToken token, uint256 shares, bool impaired) private view {
        if (shares > token.balanceOf(msg.sender)) revert InvalidShares();
        if (impaired) {
            uint256 available = token.spendableBalanceOf(msg.sender);
            if (shares > available) {
                revert StaticsBasketToken.InsufficientSpendableBalance(msg.sender, shares, available);
            }
        }
    }

    function quoteRedeem(uint256 basketId, uint256 shares) external view returns (uint256[] memory amountsOut) {
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        _enforceRedemptionMode(bs, basketId, false);
        return _quoteRedeem(bs, configured, basketId, shares, IERC20(configured.token).totalSupply(), false).amountsOut;
    }

    function quoteRedeemImpaired(uint256 basketId, uint256 shares) external view returns (uint256[] memory amountsOut) {
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        _enforceRedemptionMode(bs, basketId, true);
        return _quoteRedeem(bs, configured, basketId, shares, IERC20(configured.token).totalSupply(), false).amountsOut;
    }

    function _enforceRedemptionMode(LibBasket.BasketStorage storage bs, uint256 basketId, bool impaired) private view {
        bool marked = bs.impairedAssets[basketId] != 0;
        if (impaired && !marked) revert IStaticsBasketImpairment.BasketNotImpaired(basketId);
        if (!impaired && marked) revert IStaticsBasketImpairment.ImpairedRedemptionRequired(basketId);
    }

    function _settleRedemption(
        LibBasket.BasketStorage storage bs,
        LibBasket.Basket storage configured,
        RedeemSettlement memory settlement,
        uint256[] memory minAmountsOut,
        RedeemQuote memory quoted
    ) private {
        uint256 length = configured.assets.length;
        uint256 impairedMask = bs.impairedAssets[settlement.fees.basketId];
        for (uint256 i; i < length; ++i) {
            if (impairedMask & (uint256(1) << i) != 0) {
                if (minAmountsOut[i] != 0) revert MinimumOutputNotMet(configured.assets[i], 0, minAmountsOut[i]);
                continue;
            }
            _redeemAsset(bs, configured, settlement, i, minAmountsOut[i], quoted);
        }
    }

    function _redeemAsset(
        LibBasket.BasketStorage storage bs,
        LibBasket.Basket storage configured,
        RedeemSettlement memory settlement,
        uint256 index,
        uint256 minimumAmountOut,
        RedeemQuote memory quoted
    ) private {
        address asset = configured.assets[index];
        uint256 baseOut = quoted.backing[index];
        uint256 payout = quoted.amountsOut[index];
        uint256 available = bs.vaultBalances[settlement.fees.basketId][asset];
        if (baseOut > available) revert InsufficientVaultBalance(asset, baseOut, available);
        bs.vaultBalances[settlement.fees.basketId][asset] = available - baseOut;
        LibBasketHolderRewards.allocatePrimaryFee(settlement.fees, asset, index, baseOut - payout);
        uint256 received;
        if (payout != 0) {
            (, received) =
                LibCustody.pushReserved(settlement.fees.sourceAccount, asset, settlement.receiver, payout, payout);
        }
        if (received < minimumAmountOut) revert MinimumOutputNotMet(asset, received, minimumAmountOut);
    }

    function _quoteRedeem(
        LibBasket.BasketStorage storage bs,
        LibBasket.Basket storage configured,
        uint256 basketId,
        uint256 shares,
        uint256 supply,
        bool retainBacking
    ) private view returns (RedeemQuote memory quoted) {
        if (shares == 0 || shares > supply) revert InvalidShares();
        uint256 length = configured.assets.length;
        uint256 feeShares = LibBasket.selectFeeShares(configured.redemptionFeeTiers, shares);
        quoted.amountsOut = new uint256[](length);
        if (retainBacking) quoted.backing = new uint256[](length);
        uint256 impairedMask = bs.impairedAssets[basketId];
        for (uint256 i; i < length; ++i) {
            if (impairedMask & (uint256(1) << i) != 0) continue;
            address asset = configured.assets[i];
            uint256 bundleAmount = configured.bundleAmounts[i];
            uint256 baseOut = LibBasket.backingReduction(bundleAmount, supply, shares);
            uint256 available = bs.vaultBalances[basketId][asset];
            if (baseOut > available) revert InsufficientVaultBalance(asset, baseOut, available);
            uint256 fee = LibBasket.convertFeeShares(bundleAmount, feeShares);
            quoted.amountsOut[i] = fee < baseOut ? baseOut - fee : 0;
            if (retainBacking) quoted.backing[i] = baseOut;
        }
    }

    function _enforceNotPaused(uint256 action) private view {
        if (LibGovernance.governanceStorage().pausedActions & action != 0) revert ActionPaused(action);
    }
}
