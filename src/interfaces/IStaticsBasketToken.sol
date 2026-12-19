// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasketRewardLedger} from "./IStaticsBasketRewardLedger.sol";

/// @notice Wallet credit locks and protocol settlement capabilities for one basket.
interface IStaticsBasketToken {
    function rewardLedger() external view returns (IStaticsBasketRewardLedger);
    function lockedBalanceOf(address account) external view returns (uint256);
    function spendableBalanceOf(address account) external view returns (uint256);
    function lockCredit(address account, uint256 shares) external;
    function closeCredit(address account, uint256 lockedShares, uint256 burnedShares) external;
    function authorizeProtocolTransfer(address from, address to, uint256 amount) external;
    function authorizePoolSettlement(uint256 inbound, uint256 outbound) external;
    function authorizePoolClaim(address receiver, uint256 amount) external;
    function settlementBudgets() external view returns (uint256 inbound, uint256 outbound);
}
