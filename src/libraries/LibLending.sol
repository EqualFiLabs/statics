// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {LibBasket} from "./LibBasket.sol";
import {LibBasketCredit} from "./LibBasketCredit.sol";

library LibLending {
    error LoanNotFound(uint256 loanId);
    error InvalidBorrower();

    bytes32 internal constant LENDING_STORAGE_POSITION = keccak256("statics.storage.lending");
    uint40 internal constant RECOVERY_GRACE_PERIOD = 1 hours;
    uint16 internal constant MAX_LTV_BPS = 9_500;
    uint16 internal constant RECOVERY_CALLER_SHARE_BPS = 2_000;

    struct Loan {
        address borrower;
        uint40 maturity;
        uint256 basketId;
    }

    struct WalletAsset {
        uint256 principal;
        uint256 requiredBacking;
        uint256 entitlement;
    }

    struct LendingStorage {
        uint256 nextLoanId;
        mapping(uint256 loanId => Loan) loans;
        mapping(uint256 loanId => mapping(address asset => uint256 amount)) principals;
        mapping(uint256 basketId => mapping(address asset => uint256 amount)) outstandingPrincipal;
        mapping(uint256 basketId => mapping(address borrower => mapping(address asset => WalletAsset))) walletAssets;
        mapping(uint256 loanId => mapping(address asset => uint16 remainder)) feeRemainders;
    }

    function lendingStorage() internal pure returns (LendingStorage storage ls) {
        bytes32 position = LENDING_STORAGE_POSITION;
        assembly ("memory-safe") {
            ls.slot := position
        }
    }

    function requireLoan(uint256 loanId) internal view returns (Loan storage current) {
        current = lendingStorage().loans[loanId];
        if (current.borrower == address(0)) revert LoanNotFound(loanId);
    }

    function openLoan(uint256 basketId, address borrower, uint40 maturity) internal returns (uint256 loanId) {
        if (borrower == address(0)) revert InvalidBorrower();
        LendingStorage storage ls = lendingStorage();
        loanId = ls.nextLoanId++;
        Loan storage current = ls.loans[loanId];
        current.borrower = borrower;
        current.basketId = basketId;
        current.maturity = maturity;
    }

    function activePrincipal(uint256 basketId, address asset) internal view returns (uint256 principal) {
        principal = lendingStorage().outstandingPrincipal[basketId][asset];
        uint256 mask = LibBasket.basketStorage().impairedAssets[basketId];
        if (principal == 0 || mask == 0) return principal;
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        uint256 index = LibBasket.assetIndex(configured, basketId, asset);
        if (mask & (1 << index) != 0) return 0;
    }

    function requiredCreditLock(uint256 basketId, address borrower) internal view returns (uint256) {
        return requiredCreditLock(basketId, borrower, LibBasket.requireBasket(basketId));
    }

    function requiredCreditLock(uint256 basketId, address borrower, LibBasket.Basket storage configured)
        internal
        view
        returns (uint256)
    {
        uint256 mask = LibBasket.basketStorage().impairedAssets[basketId];
        LendingStorage storage ls = lendingStorage();
        uint256 increment = configured.creditIncrement;
        uint256 lots = 0;
        for (uint256 i; i < configured.assets.length; ++i) {
            if (mask & (1 << i) != 0) continue;
            WalletAsset storage wallet = ls.walletAssets[basketId][borrower][configured.assets[i]];
            uint256 assetLots = LibBasketCredit.creditLockLots(
                wallet.requiredBacking, wallet.entitlement, configured.bundleAmounts[i], increment
            );
            lots = Math.max(lots, assetLots);
        }
        return lots * increment;
    }

    /// @dev The wallet and basket must match the validated loan and healthy asset.
    ///      An impaired write-off must leave wallet history intact.
    function setPrincipal(
        uint256 loanId,
        uint256 basketId,
        WalletAsset storage wallet,
        address asset,
        uint256 principal
    ) internal returns (uint256 previous) {
        LendingStorage storage ls = lendingStorage();
        previous = ls.principals[loanId][asset];
        if (previous == principal) return previous;

        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[basketId];
        wallet.requiredBacking = LibBasketCredit.requiredBackingAfter(
            wallet.requiredBacking, previous, principal, configured.ltvBps, configured.recoveryPenaltyBps
        );
        wallet.principal = wallet.principal - previous + principal;
        ls.outstandingPrincipal[basketId][asset] = ls.outstandingPrincipal[basketId][asset] - previous + principal;
        ls.principals[loanId][asset] = principal;
    }
}
