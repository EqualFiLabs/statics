// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

/// @notice Errors shared by basket minting and credit flows.
interface IStaticsBasketErrors {
    error ActionPaused(uint256 action);
    error InvalidReceiver();
    error InvalidShares();
    error InsufficientTransferReceived(address asset, uint256 required, uint256 received);
    error MaturityOverflow();
}
