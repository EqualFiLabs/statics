// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasketRewardLedger} from "./IStaticsBasketRewardLedger.sol";

/// @notice Protocol-only, transaction-local settlement capabilities; allowances are independent.
interface IStaticsBasketToken {
    function rewardLedger() external view returns (IStaticsBasketRewardLedger);
    function authorizeProtocolTransfer(address from, address to, uint256 amount) external;
    function authorizePoolSettlement(uint256 inbound, uint256 outbound) external;
    function authorizePoolClaim(address receiver, uint256 amount) external;
    function settlementBudgets() external view returns (uint256 inbound, uint256 outbound);
}
