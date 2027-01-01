// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {TransientSlot} from "@openzeppelin/contracts/utils/TransientSlot.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {TransientStateLibrary} from "@uniswap/v4-core/src/libraries/TransientStateLibrary.sol";
import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {IStaticsBasket} from "../interfaces/IStaticsBasket.sol";
import {IStaticsCreditLock, IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketAdmin} from "../interfaces/IStaticsBasketAdmin.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {ERC20Permit} from "@openzeppelin/contracts/token/ERC20/extensions/ERC20Permit.sol";

/// @notice Basket shares with governed distributor transfers and exact protocol settlement.
/// @dev Budgets constrain actual ERC-20 movement, not internally netted PoolManager operations.
contract StaticsBasketToken is ERC20, ERC20Permit, IStaticsBasketToken {
    using TransientSlot for *;
    using TransientStateLibrary for IPoolManager;

    bytes32 private constant TRANSFER_DOMAIN = keccak256("statics.basket.protocol.transfer");
    bytes32 private constant INBOUND_SLOT = keccak256("statics.basket.pool.inbound");
    bytes32 private constant OUTBOUND_SLOT = keccak256("statics.basket.pool.outbound");
    bytes32 private constant CLAIM_DOMAIN = keccak256("statics.basket.pool.claim");

    // forge-lint: disable-next-line(screaming-snake-case-immutable)
    address public immutable protocol;
    // forge-lint: disable-next-line(screaming-snake-case-immutable)
    uint256 public immutable basketId;
    // forge-lint: disable-next-line(screaming-snake-case-immutable)
    IPoolManager public immutable poolManager;

    IStaticsBasketRewardLedger public override rewardLedger;
    mapping(address account => uint256 shares) private lockedBalances;

    error OnlyProtocol(address caller);
    error InvalidSettlementAuthority(address authority);
    error InvalidRewardLedger(address ledger);
    error TransferNotAuthorized(address from, address to, uint256 amount);
    error AuthorizationAlreadyPending(address from, address to, uint256 amount);
    error PoolManagerLocked();
    error SettlementBudgetExceeded(bool inbound, uint256 requested, uint256 available);
    error InsufficientSpendableBalance(address account, uint256 requested, uint256 available);
    error InvalidCreditLock(address account, uint256 lockedShares, uint256 burnedShares);

    constructor(string memory name, string memory symbol, address protocol_, uint256 basketId_, IPoolManager manager)
        ERC20(name, symbol)
        ERC20Permit(name)
    {
        if (protocol_ == address(0) || address(manager) == address(0) || address(manager) == protocol_) {
            revert InvalidSettlementAuthority(address(manager));
        }
        protocol = protocol_;
        basketId = basketId_;
        poolManager = manager;
    }

    modifier onlyProtocol() {
        if (msg.sender != protocol) revert OnlyProtocol(msg.sender);
        _;
    }

    /// @dev The Diamond binds the factory-created ledger atomically before the first mint.
    function bindRewardLedger(IStaticsBasketRewardLedger ledger, bytes32 terms) external onlyProtocol {
        if (
            address(rewardLedger) != address(0) || totalSupply() != 0 || address(ledger).code.length == 0
                || ledger.basketToken() != address(this) || ledger.protocol() != protocol
                || ledger.poolManager() != address(poolManager) || ledger.rewardTermsHash() != terms
        ) revert InvalidRewardLedger(address(ledger));
        rewardLedger = ledger;
    }

    function mint(address receiver, uint256 shares) external onlyProtocol {
        _mint(receiver, shares);
    }

    function burn(address owner, uint256 shares) external onlyProtocol {
        _burn(owner, shares);
    }

    function lockedBalanceOf(address account) external view returns (uint256) {
        return lockedBalances[account];
    }

    function spendableBalanceOf(address account) external view returns (uint256) {
        return balanceOf(account) - _effectiveCreditLock(account, lockedBalances[account]);
    }

    /// @dev Only the lending path changes the aggregate lock. Wallet ownership and reward weight are unchanged.
    function lockCredit(address account, uint256 shares) external onlyProtocol {
        if (shares == 0) revert InvalidCreditLock(account, shares, 0);
        _checkSpendable(account, balanceOf(account), shares);
        lockedBalances[account] += shares;
    }

    /// @dev The Diamond derives the lock decrease and burn while preserving surviving wallet obligations.
    function closeCredit(address account, uint256 lockedShares, uint256 burnedShares) external onlyProtocol {
        uint256 aggregate = lockedBalances[account];
        if (lockedShares == 0 || lockedShares > aggregate || burnedShares > lockedShares) {
            revert InvalidCreditLock(account, lockedShares, burnedShares);
        }
        lockedBalances[account] = aggregate - lockedShares;
        if (burnedShares != 0) _burn(account, burnedShares);
    }

    /// @dev No wildcard endpoints or amounts. Consumption happens before the balance update.
    function authorizeProtocolTransfer(address from, address to, uint256 amount) external onlyProtocol {
        if (
            from == address(0) || to == address(0) || (from != protocol && to != protocol)
                || from == address(poolManager) || to == address(poolManager)
        ) revert TransferNotAuthorized(from, to, amount);
        bytes32 slot = _transferSlot(from, to, amount);
        if (slot.asBoolean().tload()) revert AuthorizationAlreadyPending(from, to, amount);
        slot.asBoolean().tstore(true);
    }

    /// @dev The Diamond authenticates the registered pool hook and final delta before granting.
    function authorizePoolSettlement(uint256 inbound, uint256 outbound) external onlyProtocol {
        if (!poolManager.isUnlocked()) revert PoolManagerLocked();
        INBOUND_SLOT.asUint256().tstore(INBOUND_SLOT.asUint256().tload() + inbound);
        OUTBOUND_SLOT.asUint256().tstore(OUTBOUND_SLOT.asUint256().tload() + outbound);
    }

    function authorizePoolClaim(address receiver, uint256 amount) external onlyProtocol {
        if (!poolManager.isUnlocked()) revert PoolManagerLocked();
        if (receiver == address(0) || receiver == address(poolManager)) {
            revert TransferNotAuthorized(address(poolManager), receiver, amount);
        }
        bytes32 slot = _claimSlot(receiver, amount);
        if (slot.asBoolean().tload()) revert AuthorizationAlreadyPending(address(poolManager), receiver, amount);
        slot.asBoolean().tstore(true);
    }

    function settlementBudgets() external view returns (uint256 inbound, uint256 outbound) {
        return (INBOUND_SLOT.asUint256().tload(), OUTBOUND_SLOT.asUint256().tload());
    }

    function _update(address from, address to, uint256 amount) internal override {
        // Only the protocol mint/burn entrypoints can reach these cases.
        if (from != address(0) && to != address(0)) {
            if (from == address(poolManager) || to == address(poolManager)) {
                if (!poolManager.isUnlocked()) revert PoolManagerLocked();
                if (from == to) revert TransferNotAuthorized(from, to, amount);
                if (from == address(poolManager) && msg.sender != address(poolManager)) {
                    revert TransferNotAuthorized(from, to, amount);
                }
                bool inbound = to == address(poolManager);
                bytes32 claimSlot = _claimSlot(to, amount);
                if (!inbound && claimSlot.asBoolean().tload()) {
                    claimSlot.asBoolean().tstore(false);
                } else {
                    bytes32 slot = inbound ? INBOUND_SLOT : OUTBOUND_SLOT;
                    uint256 available = slot.asUint256().tload();
                    if (amount > available) revert SettlementBudgetExceeded(inbound, amount, available);
                    slot.asUint256().tstore(available - amount);
                }
            } else {
                bytes32 slot = _transferSlot(from, to, amount);
                if (slot.asBoolean().tload()) {
                    // Consume exact tickets even when a distributor could authorize the transfer.
                    slot.asBoolean().tstore(false);
                } else if (
                    IStaticsBasket(protocol).basketStatus(basketId) == IStaticsBasket.BasketStatus.Pending
                        || (!IStaticsBasketAdmin(protocol).isBasketDistributor(basketId, from)
                            && !IStaticsBasketAdmin(protocol).isBasketDistributor(basketId, to))
                ) {
                    revert TransferNotAuthorized(from, to, amount);
                }
            }
        }
        if (amount != 0 && from != to) {
            uint256 fromBalance = from == address(0) ? 0 : balanceOf(from);
            if (from != address(0)) {
                if (amount > fromBalance) revert ERC20InsufficientBalance(from, fromBalance, amount);
                _checkSpendable(from, fromBalance, amount);
            }
            IStaticsBasketRewardLedger ledger = rewardLedger;
            if (address(ledger) != address(0)) {
                uint256 toBalance = to == address(0) ? 0 : balanceOf(to);
                ledger.onBalanceChange(from, to, amount, fromBalance, toBalance);
            }
        }
        super._update(from, to, amount);
    }

    function _checkSpendable(address account, uint256 balance, uint256 amount) private {
        uint256 recorded = lockedBalances[account];
        if (amount <= balance - recorded) return;

        uint256 required = _effectiveCreditLock(account, recorded);
        uint256 spendable = balance - required;
        if (amount > spendable) revert InsufficientSpendableBalance(account, amount, spendable);
        if (required < recorded) {
            lockedBalances[account] = required;
            emit IStaticsLending.WalletCreditLockChanged(basketId, account, recorded, required, 0);
        }
    }

    function _effectiveCreditLock(address account, uint256 recorded) private view returns (uint256) {
        if (recorded == 0 || IStaticsBasket(protocol).basketStatus(basketId) != IStaticsBasket.BasketStatus.ExitOnly) {
            return recorded;
        }

        try IStaticsCreditLock(protocol).requiredCreditLock(basketId, account) returns (uint256 required) {
            return required < recorded ? required : recorded;
        } catch (bytes memory reason) {
            // The staged Diamond keeps the posted lock until the selective credit cut installs the read.
            bytes memory missingView =
                abi.encodeWithSignature("FunctionNotFound(bytes4)", IStaticsCreditLock.requiredCreditLock.selector);
            if (keccak256(reason) == keccak256(missingView)) return recorded;
            assembly ("memory-safe") {
                revert(add(reason, 32), mload(reason))
            }
        }
    }

    function _transferSlot(address from, address to, uint256 amount) private pure returns (bytes32) {
        return keccak256(abi.encode(TRANSFER_DOMAIN, from, to, amount));
    }

    function _claimSlot(address receiver, uint256 amount) private pure returns (bytes32) {
        return keccak256(abi.encode(CLAIM_DOMAIN, receiver, amount));
    }
}
