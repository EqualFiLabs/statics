// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {LendingRecoveryFacet} from "../../src/facets/LendingRecoveryFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketMint} from "../../src/libraries/LibBasketMint.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";

contract CreditFVAsset is ERC20 {
    constructor(address holder) ERC20("Constituent", "ASSET") {
        _mint(holder, 10_000);
    }
}

/// @dev The fixture installs one active basket in the production storage namespace.
/// Its facets share the protocol address and custody as they would behind the Diamond.
contract CreditFVProtocol is LendingFacet, LendingRecoveryFacet, BasketHolderRewardsFacet {
    StaticsBasketToken public immutable token;
    StaticsBasketRewardLedger public immutable ledger;

    constructor(address asset) {
        address manager = address(0xB005);
        token = new StaticsBasketToken("Shares", "SHARES", address(this), 0, IPoolManager(manager));

        address[] memory constituents = new address[](1);
        constituents[0] = asset;
        address[3] memory conversionCustody;
        ledger = new StaticsBasketRewardLedger(address(this), manager, address(token), constituents, conversionCustody);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());

        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        baskets.basketCount = 1;
        LibBasket.registerToken(address(token), 0);
        LibBasket.Basket storage basket = baskets.baskets[0];
        basket.token = address(token);
        basket.creator = msg.sender;
        basket.status = IStaticsBasket.BasketStatus.Active;
        basket.assets.push(asset);
        basket.bundleAmounts.push(1 ether);
        basket.creditIncrement = 1;
        basket.originationFeeBps = 100;
        basket.ltvBps = 5_000;
        basket.recoveryPenaltyBps = 2_000;
        basket.loanDuration = 1 hours;
    }

    function mintFixtureShares(uint256 amount) external {
        uint256[] memory maximum = new uint256[](1);
        maximum[0] = amount;
        LibBasketMint.mintFromArray(0, amount, msg.sender, msg.sender, maximum, false);
    }

    function basketStatus(uint256 basketId) external view returns (IStaticsBasket.BasketStatus) {
        return LibBasket.basketStorage().baskets[basketId].status;
    }

    function custody(address asset)
        external
        view
        returns (uint256 vault, uint256 backing, uint256 fees, uint256 totalReserved)
    {
        vault = LibBasket.basketStorage().vaultBalances[0][asset];
        backing = LibCustody.accountReserved(LibCustody.basketAccount(0), asset);
        fees = LibCustody.accountReserved(LibCustody.feeAccount(), asset);
        totalReserved = LibCustody.globalReserved(asset);
    }

    function loanRecord(uint256 loanId, address asset) external view returns (address borrower, uint256 principal) {
        LibLending.LendingStorage storage lending = LibLending.lendingStorage();
        return (lending.loans[loanId].borrower, lending.principals[loanId][asset]);
    }
}

contract CreditFV is Test {
    address private constant HOLDER = address(0xCA11);
    address private constant KEEPER = address(0xCA12);
    uint256 private constant INITIAL_SHARES = 1_000;
    uint256 private constant INITIAL_REWARD = 1_000;
    uint256 private constant RAY = 1e27;
    uint256 private constant START = 1 hours;
    uint256 private constant MATURE = START + 24 hours;

    CreditFVAsset private asset;
    CreditFVProtocol private protocol;
    StaticsBasketToken private token;
    StaticsBasketRewardLedger private ledger;

    struct ExpectedLoan {
        uint256 id;
        uint256 fee;
        uint256 collateral;
        uint256 principal;
        uint256 penalty;
    }

    function setUp() public {
        vm.warp(START);
        asset = new CreditFVAsset(HOLDER);
        protocol = new CreditFVProtocol(address(asset));
        token = protocol.token();
        ledger = protocol.ledger();

        vm.startPrank(HOLDER);
        asset.approve(address(protocol), type(uint256).max);
        protocol.mintFixtureShares(INITIAL_SHARES);
        vm.stopPrank();
    }

    function check_WarmupBorrowAndRepay(bool larger) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_WarmupBorrowAndRepay, (larger)));
        assert(reached);
    }

    function path_WarmupBorrowAndRepay(bool larger) external {
        ExpectedLoan memory opened = _borrow(larger ? 201 : 100);
        uint256 balance = INITIAL_SHARES;
        (uint256 eligible, uint256 pending, uint40 started, uint40 maturity) = ledger.walletEligibility(HOLDER);
        assert(eligible == 0 && pending == balance && started == START && maturity == MATURE);
        assert(token.balanceOf(HOLDER) == balance);
        assert(token.lockedBalanceOf(HOLDER) == opened.collateral);
        _checkAccounting(balance, opened.principal, opened.fee, 0);

        vm.prank(HOLDER);
        protocol.repay(opened.id, _pack(opened.principal));
        _checkDeleted(opened.id);
        (eligible, pending, started, maturity) = ledger.walletEligibility(HOLDER);
        assert(eligible == 0 && pending == balance && started == START && maturity == MATURE);
        assert(token.lockedBalanceOf(HOLDER) == 0);
        assert(token.spendableBalanceOf(HOLDER) == balance);
        _checkAccounting(balance, 0, opened.fee, 0);

        vm.warp(MATURE);
        assert(ledger.effectiveEligibleShares() == balance);
    }

    function check_RecoveryAndSiblingRepaymentPreserveOwedRewards(bool larger) public {
        (bool reached,) =
            address(this).call(abi.encodeCall(this.path_RecoveryAndSiblingRepaymentPreserveOwedRewards, (larger)));
        assert(reached);
    }

    function path_RecoveryAndSiblingRepaymentPreserveOwedRewards(bool larger) external {
        vm.warp(MATURE);
        _fund(INITIAL_REWARD);
        ExpectedLoan memory first = _borrow(larger ? 201 : 100);
        ExpectedLoan memory sibling = _borrow(100);
        uint256 routedRewards = _holderPart(first.fee) + _holderPart(sibling.fee);
        uint256 fees = first.fee + sibling.fee - routedRewards;
        uint256 balance = INITIAL_SHARES;
        uint256 scaledOwed = INITIAL_REWARD * RAY + _scaledReward(routedRewards, balance);
        assert(token.lockedBalanceOf(HOLDER) == first.collateral + sibling.collateral);
        assert(token.spendableBalanceOf(HOLDER) == balance - first.collateral - sibling.collateral);
        _checkWeightAndEarned(balance, scaledOwed / RAY);
        _checkAccounting(balance, first.principal + sibling.principal, fees, INITIAL_REWARD + routedRewards);

        // One reward unit per eligible share. Locked shares participate in the denominator.
        _fund(balance);
        uint256 funded = INITIAL_REWARD + routedRewards + balance;
        scaledOwed += balance * RAY;
        _checkWeightAndEarned(balance, scaledOwed / RAY);
        vm.warp(MATURE + 2 hours + 1);

        vm.prank(KEEPER);
        protocol.recover(first.id);
        _checkDeleted(first.id);
        (address borrower, uint256 principal) = protocol.loanRecord(sibling.id, address(asset));
        assert(borrower == HOLDER && principal == sibling.principal);
        uint256 bounty = first.penalty / 5;
        assert(asset.balanceOf(KEEPER) == bounty);
        uint256 holderPart = _holderPart(first.penalty - bounty);
        fees += first.penalty - bounty - holderPart;
        funded += holderPart;
        balance -= first.principal + first.penalty;
        assert(token.lockedBalanceOf(HOLDER) == sibling.collateral);
        assert(token.spendableBalanceOf(HOLDER) == balance - sibling.collateral);
        scaledOwed += _scaledReward(holderPart, balance);
        uint256 owed = scaledOwed / RAY;
        _checkWeightAndEarned(balance, owed);
        _checkAccounting(balance, sibling.principal, fees, funded);

        vm.prank(HOLDER);
        protocol.repay(sibling.id, _pack(sibling.principal));
        _checkDeleted(sibling.id);
        assert(token.lockedBalanceOf(HOLDER) == 0);
        assert(token.spendableBalanceOf(HOLDER) == balance);
        _checkWeightAndEarned(balance, owed);
        _checkAccounting(balance, 0, fees, funded);

        _claim(owed);
        _checkWeightAndEarned(balance, 0);
        _checkAccounting(balance, 0, fees, funded - owed);
    }

    // Concrete witnesses execute both bounded branches to their terminal assertions.
    function testReachabilityWarmupSmall() public {
        check_WarmupBorrowAndRepay(false);
    }

    function testReachabilityWarmupLarge() public {
        check_WarmupBorrowAndRepay(true);
    }

    function testReachabilityRecoverySmall() public {
        check_RecoveryAndSiblingRepaymentPreserveOwedRewards(false);
    }

    function testReachabilityRecoveryLarge() public {
        check_RecoveryAndSiblingRepaymentPreserveOwedRewards(true);
    }

    function _borrow(uint256 gross) private returns (ExpectedLoan memory expected) {
        expected.fee = (gross + 99) / 100;
        expected.collateral = 2 * gross;
        expected.principal = gross;
        expected.penalty = (expected.principal + 4) / 5;

        uint256 holderBefore = asset.balanceOf(HOLDER);
        uint256 previousLock = token.lockedBalanceOf(HOLDER);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(0, false, 0, _pack(gross), INITIAL_SHARES, "");
        IStaticsLending.BorrowQuote memory quote = protocol.quoteBorrow(HOLDER, draw);
        assert(quote.fees[0] == expected.fee && quote.resultingLockedShares == previousLock + expected.collateral);
        vm.prank(HOLDER);
        (uint256 id, uint256[] memory received) = protocol.borrow(draw, HOLDER);
        expected.id = id;
        assert(received.length == 1 && received[0] == gross - expected.fee);
        assert(asset.balanceOf(HOLDER) == holderBefore + received[0]);
        IStaticsLending.LoanView memory opened = protocol.loan(id);
        assert(opened.borrower == HOLDER && opened.basketId == 0);
        assert(opened.principals.length == 1 && opened.principals[0] == expected.principal);
    }

    function _pack(uint256 amount) private pure returns (bytes memory) {
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = amount;
        return LibPackedAmounts.pack(amounts);
    }

    function _checkDeleted(uint256 loanId) private view {
        (address borrower, uint256 principal) = protocol.loanRecord(loanId, address(asset));
        assert(borrower == address(0) && principal == 0);
    }

    function _fund(uint256 amount) private {
        vm.prank(HOLDER);
        uint256 received = protocol.fundBasketHolderRewards(0, address(asset), amount);
        assert(received == amount);
    }

    function _claim(uint256 owed) private {
        uint256 holderBefore = asset.balanceOf(HOLDER);
        vm.prank(HOLDER);
        uint256 paid = protocol.claimBasketHolderRewards(0, 2)[1];
        assert(paid == owed && asset.balanceOf(HOLDER) == holderBefore + owed);
    }

    // The sole mature wallet receives the index increment at the post-burn
    // weight. Individual burns clear the book remainder before the next fee,
    // while the wallet carries its fraction across each denominator change.
    function _scaledReward(uint256 gross, uint256 weight) private pure returns (uint256) {
        return weight * (gross * RAY / weight);
    }

    function _holderPart(uint256 gross) private pure returns (uint256) {
        return gross * 4500 / 10_000;
    }

    function _checkWeightAndEarned(uint256 weight, uint256 owed) private view {
        (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(HOLDER);
        assert(eligible == weight && pending == 0);
        assert(ledger.effectiveEligibleShares() == weight);
        assert(protocol.basketHolderEarned(0, HOLDER, address(asset)) == owed);
    }

    function _checkAccounting(uint256 supply, uint256 principal, uint256 fees, uint256 reward) private view {
        (uint256 vault, uint256 backing, uint256 feeReserved, uint256 totalReserved) = protocol.custody(address(asset));
        assert(token.totalSupply() == supply);
        assert(token.balanceOf(HOLDER) == supply);
        assert(protocol.outstandingPrincipal(0, address(asset)) == principal);
        assert(vault + principal == supply);
        assert(vault == backing && feeReserved == fees);
        assert(protocol.basketHolderRewardReserve(0, address(asset)) == reward);
        assert(totalReserved == backing + fees + reward);
        assert(asset.balanceOf(address(protocol)) == totalReserved);
    }
}
