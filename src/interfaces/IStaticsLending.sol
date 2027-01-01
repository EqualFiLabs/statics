// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

interface IStaticsLending {
    enum BasketCreditFeeKind {
        Origination,
        Extension,
        Recovery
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

    struct BorrowQuote {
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

    struct RecoveryQuote {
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

    struct LoanView {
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

    function borrow(Draw calldata draw, address receiver) external returns (uint256 loanId, uint256[] memory net);
    function repay(uint256 loanId, bytes calldata amounts) external;
    function offset(uint256 loanId, bytes calldata amounts) external;
    function extend(uint256 loanId, bytes calldata grossFees) external returns (uint256[] memory received);
    function recover(uint256 loanId) external;
    function closeImpaired(uint256 loanId) external;
    function claimReleased(uint256 basketId, address asset, uint256 amount) external;
    function syncCreditLock(uint256 basketId, address borrower) external returns (uint256 locked);

    function quoteBorrow(address borrower, Draw calldata draw) external view returns (BorrowQuote memory result);
    function quoteRecovery(uint256 loanId) external view returns (RecoveryQuote memory result);
    function quoteExtension(uint256 loanId) external view returns (address[] memory assets, uint256[] memory fees);
    function loan(uint256 loanId) external view returns (LoanView memory result);
    function walletCredit(uint256 basketId, address borrower) external view returns (WalletCredit memory result);
    function requiredCreditLock(uint256 basketId, address borrower) external view returns (uint256 locked);
    function outstandingPrincipal(uint256 basketId, address asset) external view returns (uint256 activeGross);
    function recoveryGracePeriod() external pure returns (uint256);
}
