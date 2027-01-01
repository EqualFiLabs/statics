// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";

/// @dev Test oracle over bounded fixtures. All book arithmetic uses raw
/// constituents independently of the production credit and custody libraries.
library SelectiveCreditInvariantOracle {
    uint256 internal constant SHARE_SCALE = 1 ether;
    uint256 internal constant BPS = 10_000;

    struct Context {
        address diamond;
        uint256 basketId;
        IStaticsBasket.BasketView basket;
        uint256 increment;
        uint256[] principal;
        uint256[] receivable;
        uint256[] reserve;
        bool[] impaired;
        uint256 redeemedShares;
    }

    function assertBasket(address diamond, uint256 basketId, address[] memory owners, uint256[] memory loanIds)
        internal
        view
    {
        Context memory ctx;
        ctx.diamond = diamond;
        ctx.basketId = basketId;
        ctx.basket = IStaticsBasket(diamond).basket(basketId);
        ctx.increment = increment(ctx.basket.bundleAmounts);
        uint256 count = ctx.basket.assets.length;
        ctx.principal = new uint256[](count);
        ctx.receivable = new uint256[](count);
        ctx.reserve = new uint256[](count);
        ctx.impaired = new bool[](count);
        for (uint256 i; i < count; ++i) {
            ctx.impaired[i] = IStaticsBasketImpairment(diamond).isBasketAssetImpaired(basketId, ctx.basket.assets[i]);
        }
        for (uint256 i; i < owners.length; ++i) {
            _assertWallet(ctx, owners[i], loanIds);
        }
        _assertBacking(ctx);
    }

    function _assertWallet(Context memory ctx, address owner, uint256[] memory loanIds) private view {
        (uint256[] memory principal, uint256[] memory requirement) = _sumLoans(ctx, owner, loanIds);
        IStaticsLending.WalletCredit memory wallet = IStaticsLending(ctx.diamond).walletCredit(ctx.basketId, owner);
        assert(wallet.creditIncrement == ctx.increment);
        uint256 lots;
        for (uint256 i; i < principal.length; ++i) {
            assert(wallet.assets[i] == ctx.basket.assets[i]);
            assert(wallet.principals[i] == principal[i] && wallet.requiredBacking[i] == requirement[i]);
            if (ctx.impaired[i]) {
                assert(wallet.committedBacking[i] == 0 && wallet.freeBacking[i] == 0);
                ctx.reserve[i] += wallet.frozenBacking[i];
                continue;
            }
            uint256 entitlement = wallet.entitlement[i];
            assert(wallet.frozenBacking[i] == 0);
            assert(wallet.freeBacking[i] == positiveDifference(entitlement, requirement[i]));
            assert(wallet.committedBacking[i] + wallet.freeBacking[i] == entitlement);
            uint256 requiredLots = ceil(positiveDifference(requirement[i], entitlement), units(ctx, i));
            if (requiredLots > lots) lots = requiredLots;
            ctx.principal[i] += principal[i];
            ctx.receivable[i] += positiveDifference(principal[i], entitlement);
            ctx.reserve[i] += positiveDifference(entitlement, principal[i]);
        }
        uint256 requiredShares = lots * ctx.increment;
        uint256 balance = IERC20(ctx.basket.token).balanceOf(owner);
        IStaticsBasketToken token = IStaticsBasketToken(ctx.basket.token);
        assert(requiredShares == wallet.requiredLockedShares);
        assert(token.lockedBalanceOf(owner) == wallet.recordedLockedShares);
        assert(requiredShares <= wallet.recordedLockedShares && wallet.recordedLockedShares <= balance);
        assert(balance == wallet.spendableShares + requiredShares);
        assert(wallet.spendableShares == token.spendableBalanceOf(owner));
        ctx.redeemedShares += wallet.spendableShares;
    }

    function _sumLoans(Context memory ctx, address owner, uint256[] memory loanIds)
        private
        view
        returns (uint256[] memory principal, uint256[] memory requirement)
    {
        uint256 count = ctx.basket.assets.length;
        principal = new uint256[](count);
        requirement = new uint256[](count);
        IStaticsLending lending = IStaticsLending(ctx.diamond);
        for (uint256 i; i < loanIds.length; ++i) {
            IStaticsLending.LoanView memory loan = lending.loan(loanIds[i]);
            assert(loan.loanId == loanIds[i]);
            if (loan.borrower != owner || loan.basketId != ctx.basketId) continue;
            assert(loan.assets.length == count);
            for (uint256 j; j < count; ++j) {
                assert(loan.assets[j] == ctx.basket.assets[j]);
                uint256 debt = loan.principals[j];
                if (ctx.impaired[j]) assert(debt == 0);
                else assert(loan.impairedPrincipals[j] == 0);
                principal[j] += debt;
                requirement[j] += need(debt, ctx.basket.ltvBps, ctx.basket.recoveryPenaltyBps);
            }
        }
    }

    function _assertBacking(Context memory ctx) private view {
        IStaticsCustody custody = IStaticsCustody(ctx.diamond);
        bytes32 recovery = recoveryAccount(ctx.basketId);
        bytes32 backingAccount = custody.basketCustodyAccount(ctx.basketId);
        uint256 supply = IERC20(ctx.basket.token).totalSupply();
        for (uint256 i; i < ctx.basket.assets.length; ++i) {
            address asset = ctx.basket.assets[i];
            assert(IStaticsLending(ctx.diamond).outstandingPrincipal(ctx.basketId, asset) == ctx.principal[i]);
            assert(custody.reservedByAccount(recovery, asset) == ctx.reserve[i]);
            uint256 vault = IStaticsBasket(ctx.diamond).vaultBalance(ctx.basketId, asset);
            assert(custody.reservedByAccount(backingAccount, asset) == vault);
            if (ctx.impaired[i]) continue;
            uint256 bundle = ctx.basket.bundleAmounts[i];
            uint256 fullBacking = ceil(supply * bundle, SHARE_SCALE);
            assert(vault + ctx.receivable[i] == fullBacking);
            assert(vault >= fullBacking - ceil((supply - ctx.redeemedShares) * bundle, SHARE_SCALE));
        }
    }

    function recoveryAccount(uint256 basketId) internal pure returns (bytes32) {
        return keccak256(abi.encode(keccak256("statics.custody.account.basket.recovery"), basketId));
    }

    function need(uint256 principal, uint256 ltv, uint256 penaltyBps) internal pure returns (uint256) {
        if (principal == 0) return 0;
        uint256 ltvUnits = ceil(principal * BPS, ltv);
        uint256 cost = recoveryCost(principal, penaltyBps);
        return ltvUnits >= cost ? ltvUnits : cost;
    }

    function recoveryCost(uint256 principal, uint256 penaltyBps) internal pure returns (uint256) {
        return principal + ceil(principal * penaltyBps, BPS);
    }

    function increment(uint256[] memory bundle) internal pure returns (uint256) {
        uint256 divisor = SHARE_SCALE;
        for (uint256 i; i < bundle.length; ++i) {
            uint256 remaining = bundle[i];
            while (remaining != 0) {
                uint256 remainder = divisor % remaining;
                divisor = remaining;
                remaining = remainder;
            }
        }
        return SHARE_SCALE / divisor;
    }

    function units(Context memory ctx, uint256 index) private pure returns (uint256) {
        return ctx.increment * ctx.basket.bundleAmounts[index] / SHARE_SCALE;
    }

    function ceil(uint256 amount, uint256 unit) internal pure returns (uint256) {
        return amount / unit + (amount % unit == 0 ? 0 : 1);
    }

    function positiveDifference(uint256 left, uint256 right) internal pure returns (uint256) {
        return left > right ? left - right : 0;
    }
}
