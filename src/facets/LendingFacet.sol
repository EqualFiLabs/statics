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
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketCreditRevenue} from "../libraries/LibBasketCreditRevenue.sol";
import {LibDiamond} from "../libraries/LibDiamond.sol";
import {LibLending} from "../libraries/LibLending.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibLoanSettlement} from "../libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../libraries/LibPackedAmounts.sol";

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
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        uint256 length = LibBasket.requireBasket(current.basketId).assets.length;
        LibLoanSettlement.repay(loanId, msg.sender, LibPackedAmounts.decode(amounts, length), false);
    }

    function offset(uint256 loanId, bytes calldata amounts) external nonReentrant {
        LibLoanSettlement.offset(loanId, msg.sender, amounts);
    }

    function extend(uint256 loanId, bytes calldata grossFees)
        external
        nonReentrant
        returns (uint256[] memory received)
    {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        uint256 length = LibBasket.requireBasket(current.basketId).assets.length;
        return LibLoanSettlement.extend(loanId, msg.sender, LibPackedAmounts.decode(grossFees, length), false);
    }

    function claimReleased(uint256 basketId, address asset, uint256 amount) external nonReentrant {
        LibLoanSettlement.claimReleased(basketId, msg.sender, asset, amount);
    }
}
