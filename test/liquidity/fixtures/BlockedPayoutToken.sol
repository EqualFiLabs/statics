// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// @dev Fork rehearsal asset with a selectable recipient that cannot receive transfers.
contract BlockedPayoutToken is ERC20 {
    error RecipientBlocked(address account);
    error UnauthorizedOperator();

    address private immutable operator;
    address private blocked;

    constructor() ERC20("Fork Rehearsal Asset", "FRA") {
        operator = msg.sender;
        _mint(msg.sender, 1_000 ether);
    }

    function setBlocked(address account) external {
        if (msg.sender != operator) revert UnauthorizedOperator();
        blocked = account;
    }

    function _update(address from, address to, uint256 amount) internal override {
        if (to != address(0) && to == blocked) revert RecipientBlocked(to);
        super._update(from, to, amount);
    }
}
