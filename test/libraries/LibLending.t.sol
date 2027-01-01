// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {BasketCreditTestSupport} from "../helpers/BasketCreditTestSupport.sol";

contract LibLendingTest is Test {
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant ETH = address(0x11);
    address private constant USDG = address(0x22);

    function setUp() public {
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[0];
        configured.ltvBps = 8_000;
        configured.recoveryPenaltyBps = 2_500;
    }

    function testIdZeroAndIndependentMaturitiesUseTheEstablishedNamespace() public {
        uint256 first = LibLending.openLoan(0, ALICE, 1 days);
        uint256 second = LibLending.openLoan(0, ALICE, 2 days);
        assertEq(first, 0);
        assertEq(second, 1);
        bytes32 namespace = keccak256("statics.storage.lending");
        assertEq(uint256(vm.load(address(this), namespace)), 2);
        BasketCreditTestSupport.setPrincipal(first, ETH, 64 ether);
        BasketCreditTestSupport.setPrincipal(first, ETH, 72 ether);
        assertEq(LibLending.requireLoan(first).maturity, 1 days);
        assertEq(LibLending.requireLoan(second).maturity, 2 days);
        assertEq(LibLending.requireLoan(first).borrower, ALICE);
        assertEq(LibLending.requireLoan(first).basketId, 0);
    }

    function testWalletTotalsMatchIndependentLoanSumsAfterPrincipalChanges() public {
        uint256 first = LibLending.openLoan(0, ALICE, 1 days);
        uint256 second = LibLending.openLoan(0, ALICE, 2 days);
        uint256 third = LibLending.openLoan(0, BOB, 3 days);
        BasketCreditTestSupport.setPrincipal(first, ETH, 3);
        BasketCreditTestSupport.setPrincipal(second, ETH, 9);
        BasketCreditTestSupport.setPrincipal(second, USDG, 40_000e6);
        BasketCreditTestSupport.setPrincipal(third, ETH, 7);
        LibLending.LendingStorage storage ls = LibLending.lendingStorage();
        LibLending.WalletAsset storage aliceEth = ls.walletAssets[0][ALICE][ETH];
        aliceEth.entitlement = 21;
        assertEq(aliceEth.principal, ls.principals[first][ETH] + ls.principals[second][ETH]);
        assertEq(aliceEth.requiredBacking, 4 + 12);
        assertEq(ls.outstandingPrincipal[0][ETH], 3 + 9 + 7);

        BasketCreditTestSupport.setPrincipal(first, ETH, 2);
        BasketCreditTestSupport.setPrincipal(second, ETH, 0);
        assertEq(aliceEth.principal, ls.principals[first][ETH] + ls.principals[second][ETH]);
        assertEq(aliceEth.requiredBacking, 3);
        assertEq(aliceEth.entitlement, 21);
        assertEq(ls.walletAssets[0][ALICE][USDG].principal, 40_000e6);
        assertEq(ls.walletAssets[0][ALICE][USDG].requiredBacking, 50_000e6);
        assertEq(ls.walletAssets[0][BOB][ETH].principal, ls.principals[third][ETH]);
        assertEq(ls.walletAssets[0][BOB][ETH].requiredBacking, 9);
        assertEq(ls.outstandingPrincipal[0][ETH], 2 + 7);
    }

    function testUnallocatedIdIsNotAValidLoan() public {
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, 0));
        this.requireLoan(0);
    }

    function requireLoan(uint256 loanId) external view {
        LibLending.requireLoan(loanId);
    }
}
