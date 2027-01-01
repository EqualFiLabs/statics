// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {LibBasketCreditRevenue} from "../libraries/LibBasketCreditRevenue.sol";
import {LibDiamond} from "../libraries/LibDiamond.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";

contract LendingFacet is ReentrancyGuard {
    function setBasketCreditFeeAllocation(uint16 basketHolderShareBps, uint16 staticsStakerShareBps) external {
        LibDiamond.enforceIsContractOwner();
        LibBasketCreditRevenue.setAllocation(basketHolderShareBps, staticsStakerShareBps);
    }

    function basketCreditFeeAllocation()
        external
        view
        returns (uint16 basketHolderShareBps, uint16 staticsStakerShareBps)
    {
        return LibBasketCreditRevenue.allocation();
    }

    function borrow(IStaticsLending.Draw calldata draw, address receiver)
        external
        nonReentrant
        returns (uint256 loanId, uint256[] memory net)
    {
        return LibLoanOrigination.originate(draw, LibLoanOrigination.DrawRecipients(msg.sender, receiver, receiver));
    }

    function repay(uint256 loanId, bytes calldata amounts) external nonReentrant {
        LibLoanSettlement.repay(loanId, msg.sender, amounts);
    }

    function offset(uint256 loanId, bytes calldata amounts) external nonReentrant {
        LibLoanSettlement.offset(loanId, msg.sender, amounts);
    }

    function extend(uint256 loanId, bytes calldata grossFees)
        external
        nonReentrant
        returns (uint256[] memory received)
    {
        return LibLoanSettlement.extend(loanId, msg.sender, grossFees);
    }

    function claimReleased(uint256 basketId, address asset, uint256 amount) external nonReentrant {
        LibLoanSettlement.claimReleased(basketId, msg.sender, asset, amount);
    }
}
