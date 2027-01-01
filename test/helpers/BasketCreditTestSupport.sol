// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";

library BasketCreditTestSupport {
    /// @dev Seed loan and wallet aggregates for narrow library tests without custody.
    function setPrincipal(uint256 loanId, address asset, uint256 amount) internal {
        LibLending.Loan storage current = LibLending.requireLoan(loanId);
        uint256 basketId = current.basketId;
        LibLending.WalletAsset storage wallet =
            LibLending.lendingStorage().walletAssets[basketId][current.borrower][asset];
        LibLending.setPrincipal(loanId, basketId, wallet, asset, amount);
    }

    function drawForBacking(IStaticsBasket baskets, uint256 basketId, uint256 shares)
        internal
        view
        returns (IStaticsLending.Draw memory)
    {
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        uint256[] memory gross = new uint256[](configured.bundleAmounts.length);
        for (uint256 i; i < gross.length; ++i) {
            uint256 backing = Math.mulDiv(configured.bundleAmounts[i], shares, 1 ether);
            gross[i] = Math.min(
                Math.mulDiv(backing, configured.ltvBps, 10_000),
                Math.mulDiv(backing, 10_000, 10_000 + uint256(configured.recoveryPenaltyBps))
            );
        }
        return IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), type(uint256).max, "");
    }
}
