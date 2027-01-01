// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {LibBasketCreditQuote} from "../../src/libraries/LibBasketCreditQuote.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockImpairableERC20} from "../mocks/MockImpairableERC20.sol";

/// @dev Real Diamond histories over exact-transfer tokens. The default basket
/// backs each share with two units of A and five of B. Its LTV is 95%.
contract SelectiveCreditFlowFV is StaticsTestBase {
    uint256 private constant A_DEBT = 1.9 ether;
    uint256 private constant B_DEBT = 2.375 ether;
    uint256 private constant A_BURN = 0.9975 ether;
    uint256 private constant B_BURN = 0.49875 ether;
    uint256 private constant B_RELEASED = 4.9875 ether;

    uint256 private id;
    address private token;
    IStaticsBasketImpairment private impairment;
    MockImpairableERC20 private bad;

    function setUp() public override {
        super.setUp();
        bad = new MockImpairableERC20();
        assetB = bad;
        impairment = IStaticsBasketImpairment(address(diamond));
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        for (uint256 i; i < pools.length; ++i) {
            pools[i] = IStaticsBasket.PoolLaunchParams(3000, 10, DEFAULT_LAUNCH_SQRT_PRICE, 0, false);
        }
        // Keep the initial supply entirely in the borrower wallet so a full
        // exit exercises the zero-supply claim path alongside recovery custody.
        (id, token) =
            baskets.createBasket{value: basketAdmin.creationFee()}(params, pools, new uint256[](2), block.timestamp);
        _fundAndApprove(alice, 100 ether, 100 ether);
        _fundAndApprove(bob, 100 ether, 100 ether);
        bytes memory maximums = LibPackedAmounts.pack(baskets.quoteMint(id, 10 ether));
        vm.prank(alice);
        baskets.mint(id, 10 ether, alice, maximums);
        assertEq(_token().totalSupply(), 10 ether);
        assertEq(_token().balanceOf(alice), 10 ether);
    }

    function _impair() private {
        impairment.markBasketAssetImpaired(id, address(bad));
        bad.setFailures(true, true);
    }

    function test_SelectiveRecoveryOrdersPreserveBooks() public {
        (uint256 first, uint256 second) = _openPair(B_DEBT);
        IStaticsLending.WalletCredit memory opening = lending.walletCredit(id, alice);
        assertEq(opening.requiredLockedShares, 1 ether);
        assertEq(opening.recordedLockedShares, opening.requiredLockedShares);
        assertEq(opening.principals[0], A_DEBT);
        assertEq(opening.principals[1], B_DEBT);
        uint256 checkpoint = vm.snapshotState();

        _recover(first, A_BURN);
        IStaticsLending.WalletCredit memory surviving = lending.walletCredit(id, alice);
        assertEq(surviving.principals[1], B_DEBT);
        assertEq(surviving.entitlement[1], B_RELEASED);
        assertEq(surviving.freeBacking[1], B_RELEASED - 2.5 ether);
        assertEq(_reserve(address(bad)), B_RELEASED - B_DEBT);
        _recover(second, 0);
        bytes32 ending = _economicState();
        assertEq(lending.walletCredit(id, alice).entitlement[1], B_RELEASED - B_DEBT - B_DEBT / 20);
        _impair();
        bytes32 frozen = _frozenState();

        assertTrue(vm.revertToState(checkpoint));
        _recover(second, B_BURN);
        _recover(first, A_BURN - B_BURN);
        assertEq(_economicState(), ending);
        assertEq(_token().totalSupply(), 10 ether - A_BURN);
        _impair();
        assertEq(_frozenState(), frozen);
    }

    function test_SelectiveConsentAndSettlement() public {
        (uint256 first, uint256 second) = _openPair(B_DEBT);
        _recover(first, A_BURN);
        // Open a fresh ID with a requirement entirely covered by released B backing.
        IStaticsLending.Draw memory draw = _draw(false, 0, 0, 0.95 ether, 0, 1 ether - 1);
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(alice, draw);
        assertEq(quote.resultingLockedShares, 0);
        assertEq(quote.releasedBackingUsed[1], 1 ether);
        bytes32 beforeFailure = _economicState();
        _reject(
            alice,
            abi.encodeCall(lending.borrow, (draw, alice)),
            abi.encodeWithSelector(
                LibBasketCreditQuote.ReleasedBackingLimitExceeded.selector, address(bad), 1 ether, 1 ether - 1
            )
        );
        assertEq(_economicState(), beforeFailure);
        draw.maxReleasedBackingUsed = _pack(0, 1 ether);
        uint256 third = _open(draw);
        assertGt(third, second);
        assertEq(lending.loan(second).principals[1], B_DEBT);
        assertEq(lending.loan(third).principals[1], 0.95 ether);
        assertEq(lending.walletCredit(id, alice).freeBacking[1], B_RELEASED - 3.5 ether);

        _settleReleasedBacking(second, third);
        _claimAfterFinalRedemption();
    }

    function _settleReleasedBacking(uint256 second, uint256 third) private {
        bytes memory offset = _pack(0, 0.4 ether);
        bytes32 beforeFailure = _economicState();
        _reject(
            bob,
            abi.encodeCall(lending.offset, (second, offset)),
            abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, second, bob)
        );
        assertEq(_economicState(), beforeFailure);

        uint256 physical = bad.balanceOf(address(diamond));
        uint256 reserve = _reserve(address(bad));
        vm.prank(alice);
        lending.offset(second, offset);
        assertEq(bad.balanceOf(address(diamond)), physical);
        assertEq(_reserve(address(bad)), reserve);
        assertEq(lending.loan(second).principals[1], B_DEBT - 0.4 ether);
        assertEq(lending.walletCredit(id, alice).entitlement[1], B_RELEASED - 0.4 ether);

        bytes memory partialPayment = _pack(0, 0.5 ether);
        vm.prank(bob);
        lending.repay(second, partialPayment);
        assertEq(lending.loan(second).principals[1], B_DEBT - 0.9 ether);
        assertEq(_reserve(address(bad)), reserve + 0.5 ether);
        bytes memory closePayment = _pack(0, B_DEBT - 0.9 ether);
        vm.prank(bob);
        lending.repay(second, closePayment);

        IStaticsLending.Draw memory reopen = _draw(true, second, 0, 0.1 ether, 0, 1 ether);
        _reject(
            alice,
            abi.encodeCall(lending.borrow, (reopen, alice)),
            abi.encodeWithSelector(LibLending.LoanNotFound.selector, second)
        );
        closePayment = _pack(0, 0.95 ether);
        vm.prank(bob);
        lending.repay(third, closePayment);
        assertEq(lending.walletCredit(id, alice).principals[1], 0);
    }

    function test_SelectiveIncreaseMaintainsIndependentTermsAndFeeCarry() public {
        uint256 first = _open(_draw(false, 0, 101, 0, 1000, 0));
        uint256 second = _open(_draw(false, 0, 0, 52, 1000, 0));
        assertEq(first, 0);
        IStaticsLending.LoanView memory original = lending.loan(first);
        IStaticsLending.LoanView memory sibling = lending.loan(second);
        bytes memory repayment = _pack(17, 0);
        vm.prank(bob);
        lending.repay(first, repayment);

        IStaticsLending.Draw memory increase = _draw(true, first, 99, 96, 1000, 0);
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(alice, increase);
        assertEq(quote.fees[0], 0);
        assertEq(quote.fees[1], 1);
        uint256 availableA = assetA.balanceOf(alice);
        uint256 availableB = bad.balanceOf(alice);
        assertEq(_open(increase), first);
        assertEq(assetA.balanceOf(alice), availableA + 99);
        assertEq(bad.balanceOf(alice), availableB + 95);
        IStaticsLending.LoanView memory updated = lending.loan(first);
        assertEq(updated.principals[0], 183);
        assertEq(updated.principals[1], 96);
        assertEq(updated.maturity, original.maturity);
        assertEq(keccak256(abi.encode(lending.loan(second))), keccak256(abi.encode(sibling)));

        vm.warp(original.maturity);
        _reject(
            alice,
            abi.encodeCall(lending.borrow, (increase, alice)),
            abi.encodeWithSelector(LibBasketCreditQuote.LoanExpired.selector, first, original.maturity)
        );
        (, uint256[] memory fees) = lending.quoteExtension(first);
        bytes memory extension = LibPackedAmounts.pack(fees);
        vm.prank(alice);
        lending.extend(first, extension);
        assertGt(lending.loan(first).maturity, original.maturity);
        assertEq(lending.loan(second).maturity, sibling.maturity);
    }

    function test_SelectiveImpairmentFreezesReserveAndReleasesStaleLock() public {
        (uint256 first, uint256 second) = _openPair(4.8 ether);
        _recover(first, A_BURN);
        uint256 frozen = B_RELEASED - 4.8 ether;
        IStaticsLending.WalletCredit memory opening = lending.walletCredit(id, alice);
        assertEq(_reserve(address(bad)), frozen);
        assertGt(opening.recordedLockedShares, 0);
        _impair();

        IStaticsLending.WalletCredit memory marked = lending.walletCredit(id, alice);
        assertEq(marked.recordedLockedShares, opening.recordedLockedShares);
        assertEq(marked.requiredLockedShares, 0);
        assertEq(marked.principals[1], 0);
        assertEq(marked.frozenBacking[1], frozen);
        assertEq(lending.loan(second).impairedPrincipals[1], 4.8 ether);

        uint256 checkpoint = vm.snapshotState();
        vm.prank(bob);
        assertEq(lending.syncCreditLock(id, alice), 0);
        assertEq(_token().lockedBalanceOf(alice), 0);
        assertTrue(vm.revertToState(checkpoint));

        uint256 shares = _token().balanceOf(alice);
        bytes memory packed = _pack(0, 0);
        vm.prank(alice);
        impairment.redeemImpaired(id, shares, alice, packed);
        assertEq(_token().totalSupply(), 0);
        assertEq(_token().lockedBalanceOf(alice), 0);
        vm.prank(bob);
        lending.closeImpaired(second);
        assertEq(_reserve(address(bad)), frozen);
        assertEq(lending.walletCredit(id, alice).frozenBacking[1], frozen);
        _reject(
            alice,
            abi.encodeCall(lending.claimReleased, (id, address(bad), 1)),
            abi.encodeWithSelector(LibBasketCreditQuote.ImpairedCreditAsset.selector, address(bad))
        );
        _reject(
            bob,
            abi.encodeCall(lending.closeImpaired, (second)),
            abi.encodeWithSelector(LibLending.LoanNotFound.selector, second)
        );
    }

    function _claimAfterFinalRedemption() private {
        uint256 shares = _token().balanceOf(alice);
        bytes memory minimums = _pack(0, 0);
        vm.prank(alice);
        baskets.redeem(id, shares, alice, minimums);
        assertEq(_token().totalSupply(), 0);
        uint256 claim = B_RELEASED - 0.4 ether;
        assertEq(_reserve(address(bad)), claim);
        uint256 borrower = bad.balanceOf(alice);
        uint256 payer = bad.balanceOf(bob);
        _reject(
            bob,
            abi.encodeCall(lending.claimReleased, (id, address(bad), claim)),
            abi.encodeWithSelector(LibLoanSettlement.InsufficientReleasedBacking.selector, address(bad), claim, 0)
        );
        vm.prank(alice);
        lending.claimReleased(id, address(bad), claim);
        assertEq(bad.balanceOf(alice), borrower + claim);
        assertEq(bad.balanceOf(bob), payer);
        assertEq(_reserve(address(bad)), 0);
    }

    function _openPair(uint256 secondDebt) private returns (uint256 first, uint256 second) {
        first = _open(_draw(false, 0, A_DEBT, 0, 2 ether, 0));
        second = _open(_draw(false, 0, 0, secondDebt, 2 ether, 0));
        assertEq(first, 0);
        assertEq(second, 1);
    }

    function _open(IStaticsLending.Draw memory draw) private returns (uint256 loanId) {
        vm.prank(alice);
        (loanId,) = lending.borrow(draw, alice);
    }

    function _recover(uint256 loanId, uint256 expectedBurn) private {
        IStaticsLending.RecoveryQuote memory quote = lending.quoteRecovery(loanId);
        if (block.timestamp <= quote.recoverableAt) vm.warp(quote.recoverableAt + 1);
        assertEq(quote.burnShares, expectedBurn);
        uint256 supply = _token().totalSupply();
        vm.prank(bob);
        lending.recover(loanId);
        assertEq(_token().totalSupply(), supply - expectedBurn);
    }

    function _draw(bool increase, uint256 loanId, uint256 first, uint256 second, uint256 cap, uint256 releasedCap)
        private
        view
        returns (IStaticsLending.Draw memory)
    {
        return IStaticsLending.Draw(id, increase, loanId, _pack(first, second), cap, _pack(0, releasedCap));
    }

    function _pack(uint256 first, uint256 second) private pure returns (bytes memory) {
        uint256[] memory amounts = new uint256[](2);
        amounts[0] = first;
        amounts[1] = second;
        return LibPackedAmounts.pack(amounts);
    }

    function _frozenState() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                lending.walletCredit(id, alice),
                baskets.vaultBalance(id, address(bad)),
                _reserve(address(bad)),
                custody.globalReservedByToken(address(bad))
            )
        );
    }

    function _economicState() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                lending.walletCredit(id, alice),
                _token().totalSupply(),
                baskets.vaultBalance(id, address(assetA)),
                baskets.vaultBalance(id, address(bad)),
                custody.globalReservedByToken(address(assetA)),
                custody.globalReservedByToken(address(bad)),
                _reserve(address(assetA)),
                _reserve(address(bad)),
                assetA.balanceOf(bob),
                bad.balanceOf(bob)
            )
        );
    }

    function _reserve(address asset) private view returns (uint256) {
        return custody.reservedByAccount(LibCustody.basketRecoveryAccount(id), asset);
    }

    function _token() private view returns (StaticsBasketToken) {
        return StaticsBasketToken(token);
    }

    function _reject(address actor, bytes memory callData, bytes memory expected) private {
        vm.prank(actor);
        (bool ok, bytes memory failure) = address(lending).call(callData);
        assertFalse(ok);
        assertEq(failure, expected);
    }
}
