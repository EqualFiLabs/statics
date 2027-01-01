// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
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

    function offsetSelective(uint256 loanId, bytes calldata amounts) external nonReentrant {
        _offsetSelective(loanId, amounts);
    }

    function claimReleased(uint256 basketId, address asset, uint256 amount) external nonReentrant {
        _claimReleased(basketId, asset, amount);
    }

    function walletCredit(uint256 basketId, address borrower) external view returns (WalletCredit memory) {
        return _walletCredit(basketId, borrower);
    }

    /// @dev Seed a balanced recovery cash position before the recovery path is available to the tests.
    function seedReleased(uint256 basketId, address borrower, address asset, uint256 amount, address emptyToken)
        external
    {
        LibDiamond.enforceIsContractOwner();
        if (emptyToken != address(0)) {
            LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[basketId];
            require(configured.token == address(0));
            configured.token = emptyToken;
            configured.assets.push(asset);
            configured.bundleAmounts.push(1 ether);
            configured.creditIncrement = 1;
        }
        LibLending.WalletAsset storage wallet = LibLending.lendingStorage().walletAssets[basketId][borrower][asset];
        LibBasketCredit.pullExact(LibCustody.basketAccount(basketId), asset, msg.sender, amount);
        LibBasketCredit.WalletCustody memory prior = LibBasketCredit.walletCustody(wallet.principal, wallet.entitlement);
        wallet.entitlement += amount;
        LibBasketCredit.reconcileCustody(
            basketId, asset, prior, LibBasketCredit.walletCustody(wallet.principal, wallet.entitlement), 0
        );
    }

    function extendSelective(uint256 loanId, bytes calldata grossFees)
        external
        nonReentrant
        returns (uint256[] memory)
    {
        return _extendSelective(loanId, grossFees);
    }

    function syncCreditLock(uint256 basketId, address borrower) external nonReentrant returns (uint256 locked) {
        return _syncCreditLock(basketId, borrower);
    }

    function requiredCreditLock(uint256 basketId, address borrower) external view returns (uint256 locked) {
        return _requiredCreditLock(basketId, borrower);
    }

    function closeImpaired(uint256 loanId) external nonReentrant {
        _closeImpaired(loanId);
    }

    function activeOutstandingPrincipal(uint256 basketId, address asset) external view returns (uint256) {
        return _activeOutstandingPrincipal(basketId, asset);
    }

    function recoverSelective(uint256 loanId) external nonReentrant {
        _recoverSelective(loanId);
    }

    function quoteSelectiveRecovery(uint256 loanId) external view returns (SelectiveRecoveryQuote memory) {
        return _quoteSelectiveRecovery(loanId);
    }

    function selectiveLoan(uint256 loanId) external view returns (SelectiveLoanView memory) {
        return _selectiveLoan(loanId);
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
        bytes4[] memory selectors = new bytes4[](15);
        selectors[0] = SelectiveCreditTestFacet.borrowSelective.selector;
        selectors[1] = SelectiveCreditTestFacet.quoteSelectiveBorrow.selector;
        selectors[2] = SelectiveCreditTestFacet.repaySelective.selector;
        selectors[3] = SelectiveCreditTestFacet.extendSelective.selector;
        selectors[4] = SelectiveCreditTestFacet.offsetSelective.selector;
        selectors[5] = SelectiveCreditTestFacet.claimReleased.selector;
        selectors[6] = SelectiveCreditTestFacet.walletCredit.selector;
        selectors[7] = SelectiveCreditTestFacet.seedReleased.selector;
        selectors[8] = SelectiveCreditTestFacet.recoverSelective.selector;
        selectors[9] = SelectiveCreditTestFacet.quoteSelectiveRecovery.selector;
        selectors[10] = SelectiveCreditTestFacet.selectiveLoan.selector;
        selectors[11] = SelectiveCreditTestFacet.closeImpaired.selector;
        selectors[12] = SelectiveCreditTestFacet.activeOutstandingPrincipal.selector;
        selectors[13] = SelectiveCreditTestFacet.syncCreditLock.selector;
        selectors[14] = SelectiveCreditTestFacet.requiredCreditLock.selector;
        IDiamondCut.FacetCut[] memory cuts = new IDiamondCut.FacetCut[](1);
        cuts[0] =
            IDiamondCut.FacetCut(address(new SelectiveCreditTestFacet()), IDiamondCut.FacetCutAction.Add, selectors);
        IDiamondCut(diamond).diamondCut(cuts, address(0), "");
        credit = SelectiveCreditTestFacet(diamond);
    }
}
