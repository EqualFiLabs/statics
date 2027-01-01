// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketCredit} from "../../src/libraries/LibBasketCredit.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";

contract LibBasketCreditCustodyTest is Test {
    MockERC20 private asset;
    address private constant ALICE = address(0xA11CE);

    function setUp() public {
        asset = new MockERC20("Shared constituent", "SHARED", 6);
        // Alice has 60 of receivable and Bob has 40 of recovery cash in basket zero.
        // Basket one uses the same token and reserves its own backing and recovery cash.
        asset.mint(address(this), 280e6);
        _seedCustody(0, 140e6, 40e6);
        _seedCustody(1, 80e6, 20e6);
    }

    function testOpposingWalletBalancesAreReconciledBeforeAggregation() public {
        _assertBasketCustody(0, 140e6, 40e6);
        uint256 repayment = 65e6;
        asset.mint(ALICE, repayment);
        vm.prank(ALICE);
        asset.approve(address(this), repayment);
        assertEq(LibCustody.pullAndReserve(LibCustody.basketAccount(0), address(asset), ALICE, repayment), repayment);
        _reconcile(0, 90e6, 30e6, 25e6, 30e6, 0);

        // Alice's 60 receivable is now cash in the vault. The remaining 5 adds to Bob's 40.
        _assertBasketCustody(0, 200e6, 45e6);
        _assertBasketCustody(1, 80e6, 20e6);

        _reconcile(0, 10e6, 50e6, 60e6, 50e6, 0);
        (uint256 spent, uint256 received) =
            LibCustody.pushReserved(LibCustody.basketAccount(0), address(asset), ALICE, 50e6, 50e6);
        assertEq(spent, 50e6);
        assertEq(received, 50e6);
        // Bob's new draw uses 40 from his reserve and 10 from the vault. Alice's reserve stays 5.
        _assertBasketCustody(0, 190e6, 5e6);
        _assertBasketCustody(1, 80e6, 20e6);
        assertEq(LibCustody.globalReserved(address(asset)), 295e6);
        assertEq(asset.balanceOf(address(this)), 295e6);
    }

    function testOffsetKeepsCashReservationsAndBothVaultsUnchanged() public {
        _reconcile(0, 90e6, 30e6, 80e6, 20e6, 0);
        _reconcile(0, 10e6, 50e6, 0, 40e6, 0);
        _assertBasketCustody(0, 140e6, 40e6);
        _assertBasketCustody(1, 80e6, 20e6);
        assertEq(LibCustody.globalReserved(address(asset)), 280e6);
    }

    function testRecoveryMovesOnlyActualPenaltyOutOfExistingReserve() public {
        // Bob uses existing entitlement for 10 principal and 2.5 penalty. No backing is burned.
        _reconcile(0, 10e6, 50e6, 0, 37_500_000, 0);
        (uint256 spent, uint256 received) =
            LibCustody.pushReserved(LibCustody.basketAccount(0), address(asset), ALICE, 2_500_000, 2_500_000);
        assertEq(spent, 2_500_000);
        assertEq(received, 2_500_000);
        _assertBasketCustody(0, 140e6, 37_500_000);
        _assertBasketCustody(1, 80e6, 20e6);
        assertEq(asset.balanceOf(address(this)), LibCustody.globalReserved(address(asset)));
    }

    function testRecoveryBurnWithNoDebtCreditsAllBackingToRecoveryCustody() public {
        _reconcile(1, 0, 20e6, 0, 30e6, 10e6);
        _assertBasketCustody(0, 140e6, 40e6);
        _assertBasketCustody(1, 70e6, 30e6);
        assertEq(LibCustody.globalReserved(address(asset)), 280e6);
    }

    function _reconcile(
        uint256 basketId,
        uint256 oldPrincipal,
        uint256 oldEntitlement,
        uint256 newPrincipal,
        uint256 newEntitlement,
        uint256 backingBurned
    ) private {
        LibBasketCredit.reconcileCustody(
            basketId,
            address(asset),
            LibBasketCredit.walletCustody(oldPrincipal, oldEntitlement),
            LibBasketCredit.walletCustody(newPrincipal, newEntitlement),
            backingBurned
        );
    }

    function _seedCustody(uint256 basketId, uint256 vault, uint256 recovery) private {
        LibBasket.basketStorage().vaultBalances[basketId][address(asset)] = vault;
        LibCustody.reserve(LibCustody.basketAccount(basketId), address(asset), vault);
        LibCustody.reserve(LibCustody.basketRecoveryAccount(basketId), address(asset), recovery);
    }

    function _assertBasketCustody(uint256 basketId, uint256 vault, uint256 recovery) private view {
        assertEq(LibBasket.basketStorage().vaultBalances[basketId][address(asset)], vault);
        assertEq(LibCustody.accountReserved(LibCustody.basketAccount(basketId), address(asset)), vault);
        assertEq(LibCustody.accountReserved(LibCustody.basketRecoveryAccount(basketId), address(asset)), recovery);
    }
}
