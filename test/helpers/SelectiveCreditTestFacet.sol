// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";

/// @dev Exercises staged credit internals through the production Diamond before the ABI switch.
contract SelectiveCreditTestFacet is LendingFacet {
    function borrowSelective(Draw calldata draw, address receiver)
        external
        nonReentrant
        returns (uint256 loanId, uint256[] memory net)
    {
        return _borrowSelective(draw, receiver);
    }

    function repaySelective(uint256 loanId, bytes calldata amounts) external nonReentrant {
        _repaySelective(loanId, amounts);
    }

    function extendSelective(uint256 loanId, bytes calldata grossFees)
        external
        nonReentrant
        returns (uint256[] memory)
    {
        return _extendSelective(loanId, grossFees);
    }

    function quoteSelectiveBorrow(address borrower, Draw calldata draw)
        external
        view
        returns (SelectiveBorrowQuote memory)
    {
        return _quoteSelectiveBorrow(borrower, draw);
    }
}

library SelectiveCreditTestTools {
    function install(address diamond) internal returns (SelectiveCreditTestFacet credit) {
        bytes4[] memory selectors = new bytes4[](4);
        selectors[0] = SelectiveCreditTestFacet.borrowSelective.selector;
        selectors[1] = SelectiveCreditTestFacet.quoteSelectiveBorrow.selector;
        selectors[2] = SelectiveCreditTestFacet.repaySelective.selector;
        selectors[3] = SelectiveCreditTestFacet.extendSelective.selector;
        IDiamondCut.FacetCut[] memory cuts = new IDiamondCut.FacetCut[](1);
        cuts[0] =
            IDiamondCut.FacetCut(address(new SelectiveCreditTestFacet()), IDiamondCut.FacetCutAction.Add, selectors);
        IDiamondCut(diamond).diamondCut(cuts, address(0), "");
        credit = SelectiveCreditTestFacet(diamond);
    }
}
