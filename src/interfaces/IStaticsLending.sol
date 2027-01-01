// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

interface IStaticsCreditLock {
    function requiredCreditLock(uint256 basketId, address borrower) external view returns (uint256 locked);
}

interface IStaticsLending {
    enum BasketCreditFeeKind {
        Origination,
        Extension,
        Recovery
    }

    struct BorrowQuote {
        uint256 feeShares;
        uint256 collateralShares;
        uint256 debtShares;
        uint256 penaltyShares;
        address[] assets;
        uint256[] principals;
    }

    struct RecoveryQuote {
        uint256 recoverableAt;
        uint256 burnShares;
        uint256 unlockedShares;
        address[] assets;
        uint256[] callerAmounts;
        uint256[] protocolAmounts;
    }

    struct LoanView {
        address borrower;
        uint256 basketId;
        uint256 collateralShares;
        uint256 feeShares;
        uint256 debtShares;
        uint256 penaltyShares;
        uint40 maturity;
        address[] assets;
        uint256[] principals;
    }

    /// @notice Select constituents using one packed vector in immutable basket order.
    struct Draw {
        uint256 basketId;
        bool increase;
        uint256 loanId;
        bytes gross;
        uint256 maxLockedShares;
        bytes maxReleasedBackingUsed;
    }

    struct SelectiveBorrowQuote {
        address[] assets;
        uint256[] gross;
        uint256[] fees;
        uint256[] net;
        uint256[] principals;
        uint40 maturity;
        uint256 creditIncrement;
        uint256 currentLockedShares;
        uint256 resultingLockedShares;
        uint256[] releasedBackingUsed;
        uint256 recoveryBurnShares;
        uint256 maxRecoveryBurnShares;
    }

    struct SelectiveRecoveryQuote {
        uint256 recoverableAt;
        uint256 impairmentMask;
        uint256 burnShares;
        uint256 resultingLockedShares;
        uint256 unlockedShares;
        address[] assets;
        uint256[] callerAmounts;
        uint256[] protocolAmounts;
        uint256[] freeBacking;
    }

    struct SelectiveLoanView {
        uint256 loanId;
        address borrower;
        uint256 basketId;
        uint40 maturity;
        address[] assets;
        uint256[] principals;
        uint256[] impairedPrincipals;
        uint256 recoverableAt;
    }

    struct WalletCredit {
        uint256 recordedLockedShares;
        uint256 requiredLockedShares;
        uint256 spendableShares;
        uint256 creditIncrement;
        address[] assets;
        uint256[] principals;
        uint256[] requiredBacking;
        uint256[] entitlement;
        uint256[] committedBacking;
        uint256[] freeBacking;
        uint256[] frozenBacking;
    }

    event LoanDrawn(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address receiver,
        bool increase,
        uint40 maturity
    );
    event LoanPrincipalChanged(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address asset,
        uint256 previousPrincipal,
        uint256 principal
    );
    event LoanRepaid(uint256 indexed loanId, address indexed borrower, uint256 indexed basketId, address payer);
    event LoanExtended(uint256 indexed loanId, address indexed borrower, uint256 indexed basketId, uint40 maturity);
    event LoanExtensionFeePaid(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address asset,
        uint256 requiredFee,
        uint256 receivedFee
    );
    event LoanOffset(
        uint256 indexed loanId, address indexed borrower, uint256 indexed basketId, address asset, uint256 amount
    );
    event ReleasedBackingClaimed(
        uint256 indexed basketId, address indexed borrower, address indexed asset, uint256 amount
    );
    event LoanRecovered(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address caller,
        uint256 burnedShares,
        uint256 unlockedShares
    );
    event LoanImpairedPrincipalWrittenOff(
        uint256 indexed loanId, address indexed borrower, uint256 indexed basketId, address asset, uint256 principal
    );
    event RecoveryPenaltyDistributed(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address asset,
        uint256 callerAmount,
        uint256 callerReceived,
        uint256 protocolAmount
    );
    event LoanClosed(uint256 indexed loanId, address indexed borrower, uint256 indexed basketId);
    event WalletCreditLockChanged(
        uint256 indexed basketId,
        address indexed borrower,
        uint256 previousLockedShares,
        uint256 lockedShares,
        uint256 burnedShares
    );
    event ReleasedBackingChanged(
        uint256 indexed basketId,
        address indexed borrower,
        address indexed asset,
        uint256 previousEntitlement,
        uint256 entitlement,
        uint256 previousReserve,
        uint256 reserve
    );

    event LoanOriginated(
        uint256 indexed loanId,
        address indexed borrower,
        uint256 indexed basketId,
        address receiver,
        uint256 sharesIn,
        uint256 feeShares,
        uint256 collateralShares,
        uint256 debtShares,
        uint256 penaltyShares,
        uint40 maturity
    );
    event LoanImpairedPrincipalWrittenOff(
        uint256 indexed loanId, uint256 indexed basketId, address indexed asset, uint256 principal
    );
    event LoanRepaid(uint256 indexed loanId, address indexed borrower, address indexed payer);
    event LoanExtended(uint256 indexed loanId, uint40 maturity);
    event LoanExtensionFeePaid(uint256 indexed loanId, address indexed asset, uint256 requiredFee, uint256 receivedFee);
    event LoanRecovered(
        uint256 indexed loanId,
        address indexed borrower,
        address indexed caller,
        uint256 burnedShares,
        uint256 unlockedShares
    );
    event RecoveryPenaltyDistributed(
        uint256 indexed loanId,
        address indexed asset,
        uint256 callerAmount,
        uint256 callerReceived,
        uint256 protocolAmount
    );

    event BasketCreditFeeAllocationSet(
        uint16 previousBasketHolderShareBps,
        uint16 previousStaticsStakerShareBps,
        uint16 basketHolderShareBps,
        uint16 staticsStakerShareBps
    );

    /// @notice Realized distribution of the protocol fee in raw units of one basket constituent.
    event BasketCreditFeeDistributed(
        uint256 indexed loanId,
        uint256 indexed basketId,
        address indexed asset,
        BasketCreditFeeKind kind,
        uint256 grossFee,
        uint256 basketHolderAmount,
        uint256 staticsStakerAmount,
        uint256 treasuryAmount
    );

    /// @notice Set the protocol-wide shares of subsequent basket credit fees.
    function setBasketCreditFeeAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps) external;

    /// @notice Configured shares before rounding and the treasury fallback for unavailable rewards.
    function basketCreditFeeAllocation()
        external
        view
        returns (uint16 basketHolderShareBps, uint16 staticsStakerShareBps);

    function borrow(uint256 basketId, uint256 sharesIn, address receiver)
        external
        returns (uint256 loanId, uint256[] memory principals);
    function repay(uint256 loanId) external;
    /// @param packedGrossAmountsIn Gross payment amounts in basket order, using the same encoding as IStaticsBasket.mint.
    function extend(uint256 loanId, bytes calldata packedGrossAmountsIn)
        external
        returns (uint256[] memory receivedAmounts);
    function recover(uint256 loanId) external;
    function quoteBorrow(uint256 basketId, uint256 sharesIn) external view returns (BorrowQuote memory result);
    function quoteRecovery(uint256 loanId) external view returns (RecoveryQuote memory result);
    function quoteExtension(uint256 loanId)
        external
        view
        returns (address[] memory assets, uint256[] memory requiredFees);
    function loan(uint256 loanId) external view returns (LoanView memory);
    function outstandingPrincipal(uint256 basketId, address asset) external view returns (uint256);
    function recoveryGracePeriod() external pure returns (uint256);
}
