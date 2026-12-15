// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IStaticsBasketRewardLedger} from "../interfaces/IStaticsBasketRewardLedger.sol";
import {StaticsBasketRewardLedger} from "../tokens/StaticsBasketRewardLedger.sol";

/// @dev Keeps the ledger creation bytecode outside the token factory's deployed bytecode.
contract StaticsBasketRewardLedgerDeployer {
    address private immutable protocol;
    address private immutable poolManager;
    address private immutable tokenFactory;

    error OnlyTokenFactory();

    constructor(address protocol_, address manager) {
        protocol = protocol_;
        poolManager = manager;
        tokenFactory = msg.sender;
    }

    function deploy(address token, address[] calldata constituents, address[3] calldata conversionCustody)
        external
        returns (IStaticsBasketRewardLedger)
    {
        if (msg.sender != tokenFactory) revert OnlyTokenFactory();
        return new StaticsBasketRewardLedger(protocol, poolManager, token, constituents, conversionCustody);
    }
}
