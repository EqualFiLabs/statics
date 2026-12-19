// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @dev Loopback fixture for explicitly controlled transfer and balance behavior.
contract SimulatedConstituent is ERC20 {
    address private immutable controller = msg.sender;
    address private taxedSender;
    address private callbackSender;
    address private callbackTarget;
    bytes private callbackData;

    error OnlyController();

    constructor() ERC20("Rehearsal Constituent", "RC") {}

    modifier onlyController() {
        if (msg.sender != controller) revert OnlyController();
        _;
    }

    function mint(address receiver, uint256 amount) external onlyController {
        _mint(receiver, amount);
    }

    function simulateLoss(address account, uint256 amount) external onlyController {
        _burn(account, amount);
    }

    function setTaxedSender(address sender) external onlyController {
        taxedSender = sender;
    }

    function setCallback(address sender, address target, bytes calldata data) external onlyController {
        callbackSender = sender;
        callbackTarget = target;
        callbackData = data;
    }

    function _update(address from, address to, uint256 amount) internal override {
        if (from != address(0) && to != address(0) && from == taxedSender) {
            uint256 tax = amount / 100;
            super._update(from, address(0), tax);
            amount -= tax;
        }
        super._update(from, to, amount);
        if (from == callbackSender && to != address(0) && callbackTarget != address(0)) {
            (bool success, bytes memory result) = callbackTarget.call(callbackData);
            emit CallbackObserved(success, result);
        }
    }

    event CallbackObserved(bool success, bytes result);
}
