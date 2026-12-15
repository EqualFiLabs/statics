// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

/// @notice Accounting for one basket's eligible wallet balances and in-kind rewards.
/// @dev The Diamond holds all funds and accounts for physical receipts and payouts.
interface IStaticsBasketRewardLedger {
    function basketToken() external view returns (address);
    function protocol() external view returns (address);
    function poolManager() external view returns (address);
    function rewardTermsHash() external view returns (bytes32);
    function isExcluded(address account) external view returns (bool);
    function isRewardAsset(address asset) external view returns (bool);
    function canAccrueReserved(address asset, uint256 amount) external view returns (bool);
    function effectiveEligibleShares() external view returns (uint256);
    function walletEligibility(address account)
        external
        view
        returns (uint256 eligible, uint256 pending, uint40 pendingStart, uint40 eligibleAt);
    function earned(address account, address asset) external view returns (uint256);
    function treasuryDust(address asset) external view returns (uint256);

    function onBalanceChange(address from, address to, uint256 amount, uint256 fromBalance, uint256 toBalance) external;
    function accrueReserved(address asset, uint256 amount) external;
    function takeReward(address account, address asset) external returns (uint256);
    function takeTreasuryDust(address asset) external returns (uint256);
}
