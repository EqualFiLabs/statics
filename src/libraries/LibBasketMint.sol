// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {StaticsBasketToken} from "../tokens/StaticsBasketToken.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketHolderRewards} from "./LibBasketHolderRewards.sol";
import {LibCustody} from "./LibCustody.sol";
import {LibGovernance} from "./LibGovernance.sol";
import {LibPackedAmounts} from "./LibPackedAmounts.sol";

library LibBasketMint {
    error InvalidAmountsLength();
    error MaximumInputExceeded(address asset, uint256 required, uint256 maximum);
    error InputDebitExceedsMaximum(address asset, uint256 debit, uint256 maximum);

    struct MintSettlement {
        address payer;
        LibBasketHolderRewards.FeeSettlement fees;
    }

    struct MintQuote {
        uint256[] amountsIn;
        uint256[] backing;
    }

    function mintFromPacked(uint256 basketId, uint256 shares, address payer, address receiver, bytes calldata packed)
        internal
        returns (uint256[] memory amountsIn)
    {
        LibBasket.Basket storage configured = _validateMint(basketId, shares, receiver, false);
        uint256[] memory maximums = LibPackedAmounts.decode(packed, configured.assets.length);
        return _settleMint(configured, basketId, shares, payer, receiver, maximums);
    }

    function mintFromPayer(
        uint256 basketId,
        uint256 shares,
        address payer,
        address receiver,
        uint256[] memory maxAmountsIn
    ) internal returns (uint256[] memory amountsIn) {
        return _mintFromPayer(basketId, shares, payer, receiver, maxAmountsIn, false);
    }

    function mintLaunchFromPayer(uint256 basketId, uint256 shares, address payer, uint256[] memory maximums)
        internal
        returns (uint256[] memory)
    {
        return _mintFromPayer(basketId, shares, payer, address(this), maximums, true);
    }

    function _mintFromPayer(
        uint256 basketId,
        uint256 shares,
        address payer,
        address receiver,
        uint256[] memory maxAmountsIn,
        bool launch
    ) private returns (uint256[] memory amountsIn) {
        LibBasket.Basket storage configured = _validateMint(basketId, shares, receiver, launch);
        if (maxAmountsIn.length != configured.assets.length) revert InvalidAmountsLength();
        return _settleMint(configured, basketId, shares, payer, receiver, maxAmountsIn);
    }

    function _settleMint(
        LibBasket.Basket storage configured,
        uint256 basketId,
        uint256 shares,
        address payer,
        address receiver,
        uint256[] memory maxAmountsIn
    ) private returns (uint256[] memory amountsIn) {
        uint256 length = configured.assets.length;
        MintQuote memory quoted = quote(configured, shares, IERC20(configured.token).totalSupply(), true);
        MintSettlement memory settlement = MintSettlement(payer, LibBasketHolderRewards.feeSettlement(basketId));

        for (uint256 i; i < length; ++i) {
            _pullAsset(configured, settlement, quoted, maxAmountsIn[i], i);
        }
        StaticsBasketToken(configured.token).mint(receiver, shares);
        emit IStaticsBasket.BasketMinted(basketId, payer, receiver, shares);
        return quoted.amountsIn;
    }

    function _pullAsset(
        LibBasket.Basket storage configured,
        MintSettlement memory settlement,
        MintQuote memory quoted,
        uint256 maximum,
        uint256 index
    ) private {
        address asset = configured.assets[index];
        uint256 required = quoted.amountsIn[index];
        if (required > maximum) revert MaximumInputExceeded(asset, required, maximum);
        uint256 baseIn = quoted.backing[index];
        uint256 payerBefore = IERC20(asset).balanceOf(settlement.payer);
        uint256 received = LibCustody.pullAndReserve(settlement.fees.sourceAccount, asset, settlement.payer, required);
        uint256 payerAfter = IERC20(asset).balanceOf(settlement.payer);
        uint256 debit = payerBefore > payerAfter ? payerBefore - payerAfter : 0;
        if (debit > maximum) revert InputDebitExceedsMaximum(asset, debit, maximum);
        if (received < baseIn) revert IStaticsBasketErrors.InsufficientTransferReceived(asset, baseIn, received);
        quoted.amountsIn[index] = received;
        LibBasket.basketStorage().vaultBalances[settlement.fees.basketId][asset] += baseIn;
        LibBasketHolderRewards.allocatePrimaryFee(settlement.fees, asset, index, received - baseIn);
    }

    function validateRetainedMint(uint256 basketId, uint256 shares, address receiver)
        internal
        view
        returns (LibBasket.Basket storage configured)
    {
        return _validateMint(basketId, shares, receiver, false);
    }

    function _validateMint(uint256 basketId, uint256 shares, address receiver, bool launch)
        private
        view
        returns (LibBasket.Basket storage configured)
    {
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_MINT != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_MINT);
        }
        if (shares == 0) revert IStaticsBasketErrors.InvalidShares();
        if (receiver == address(0)) revert IStaticsBasketErrors.InvalidReceiver();
        configured = LibBasket.requireBasket(basketId);
        if (!launch || configured.status != IStaticsBasket.BasketStatus.Pending) {
            LibBasket.enforceActive(configured, basketId);
        }
    }

    /// @dev Consume a same-state internal quote after validating the mint and covering every input.
    function mintFromRetainedPrincipal(
        LibBasket.Basket storage configured,
        uint256 basketId,
        uint256 shares,
        address payer,
        address receiver,
        MintQuote memory quoted
    ) internal {
        LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
        LibBasketHolderRewards.FeeSettlement memory fees = LibBasketHolderRewards.feeSettlement(basketId);
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            address asset = configured.assets[i];
            uint256 baseIn = quoted.backing[i];
            bs.vaultBalances[basketId][asset] += baseIn;
            LibBasketHolderRewards.allocatePrimaryFee(fees, asset, i, quoted.amountsIn[i] - baseIn);
        }
        StaticsBasketToken(configured.token).mint(receiver, shares);
        emit IStaticsBasket.BasketMinted(basketId, payer, receiver, shares);
    }

    function quote(LibBasket.Basket storage configured, uint256 shares, uint256 supply, bool retainBacking)
        internal
        view
        returns (MintQuote memory quoted)
    {
        if (shares == 0) revert IStaticsBasketErrors.InvalidShares();
        uint256 length = configured.assets.length;
        uint256 feeShares = LibBasket.selectFeeShares(configured.mintFeeTiers, shares);
        quoted.amountsIn = new uint256[](length);
        if (retainBacking) quoted.backing = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            uint256 bundleAmount = configured.bundleAmounts[i];
            uint256 baseIn = LibBasket.backingIncrease(bundleAmount, supply, shares);
            quoted.amountsIn[i] = baseIn + LibBasket.convertFeeShares(bundleAmount, feeShares);
            if (retainBacking) quoted.backing[i] = baseIn;
        }
    }
}
