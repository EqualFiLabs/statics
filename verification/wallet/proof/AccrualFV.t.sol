// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";

// Exercise the production token callback and ledger. AccrualFlowFV covers the separate custody mutations.
contract AccrualFV is Test {
    uint256 private constant RAY = 1e27;
    uint256 private constant MAX = type(uint256).max;
    address private constant ALICE = address(0xA001);
    address private constant BOB = address(0xB001);
    address private constant ASSET = address(0x1000);

    struct Book {
        Token token;
        Ledger ledger;
    }

    Book private book;

    function setUp() public {
        vm.warp(100 hours);
        book = _newBook();
    }

    function basketStatus(uint256) external pure returns (uint8) {
        return 0;
    }

    function isBasketDistributor(uint256, address) external pure returns (bool) {
        return true;
    }

    function check_CapacityAfterPendingActivation(bool indexedAmountBound) public {
        (bool reached,) =
            address(this).call(abi.encodeCall(this.path_CapacityAfterPendingActivation, (indexedAmountBound)));
        assert(reached);
    }

    function path_CapacityAfterPendingActivation(bool indexedAmountBound) external {
        if (indexedAmountBound) {
            _indexedAmountBoundary();
        } else {
            _cumulativeIndexBoundary();
        }
    }

    function _cumulativeIndexBoundary() private {
        Book memory b = book;
        b.token.mint(ALICE, 3);
        vm.warp(124 hours);
        uint256 prefix = MAX / RAY - 1;
        uint256 funded = 3 * prefix + 1;
        uint256 index = prefix * RAY + RAY / 3;
        b.ledger.accrueReserved(ASSET, funded);
        _assertBook(b, index, 1, funded);

        b.token.mint(BOB, 1);
        _assertWallet(b, BOB, 0, 1);
        vm.warp(148 hours);
        assert(b.ledger.effectiveEligibleShares() == 4);

        // After activation the old carry is discarded, and each raw reward adds exactly RAY / 4.
        uint256 capacity = (MAX - index) / (RAY / 4);
        assert(capacity > 0);
        _assertCapacityBoundary(b, capacity);
        _assertBook(b, index, 1, funded);
        b.ledger.accrueReserved(ASSET, capacity);
        _assertBook(b, index + capacity * (RAY / 4), 0, funded + capacity);
        _assertRejected(b, 1);

        b.token.burn(ALICE, 3);
        b.token.burn(BOB, 1);
        assert(b.ledger.effectiveEligibleShares() == 0);
        uint256 alice = b.ledger.takeReward(ALICE, ASSET);
        uint256 bob = b.ledger.takeReward(BOB, ASSET);
        assert(alice == funded - 1 + (3 * capacity + 3) / 4);
        assert(bob == capacity / 4);
        assert(b.ledger.takeTreasuryDust(ASSET) == 1);
        assert(alice + bob + 1 == funded + capacity);
    }

    function _indexedAmountBoundary() private {
        Book memory b = book;
        b.token.mint(ALICE, 2 * RAY);
        vm.warp(124 hours);
        b.ledger.accrueReserved(ASSET, MAX - 2);
        uint256 index = (MAX - 3) / 2;
        _assertBook(b, index, RAY, MAX - 2);

        // The claim leaves one unspent unit before adding three. Cumulative indexed amount does
        // not decrease when paid credit is withdrawn, even though the cash reserve would shrink.
        assert(b.ledger.takeReward(ALICE, ASSET) == MAX - 3);
        _assertBook(b, index, RAY, MAX - 2);
        b.token.mint(BOB, 2 * RAY);
        assert(b.ledger.canAccrueReserved(ASSET, 2));
        assert(!b.ledger.canAccrueReserved(ASSET, 3));

        vm.warp(148 hours);
        assert(b.ledger.effectiveEligibleShares() == 4 * RAY);
        // Activation converts one whole unit of carry to dust, opening one unit of indexed amount.
        _assertCapacityBoundary(b, 3);
        _assertBook(b, index, RAY, MAX - 2);
        b.ledger.accrueReserved(ASSET, 3);
        _assertBook(b, index, 3 * RAY, MAX);
        assert(b.ledger.treasuryDust(ASSET) == 1);
        _assertRejected(b, 1);

        b.token.burn(ALICE, 2 * RAY);
        b.token.burn(BOB, 2 * RAY);
        assert(b.ledger.effectiveEligibleShares() == 0);
        _assertPaidPair(b, 0, 0);
        assert(b.ledger.takeTreasuryDust(ASSET) == 4);
    }

    function check_SplitFundingInSamePeriod(bool reverse) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SplitFundingInSamePeriod, (reverse)));
        assert(reached);
    }

    function path_SplitFundingInSamePeriod(bool reverse) external {
        Book memory split = book;
        Book memory lump = _newBook();
        _mintPair(split, 1, 2);
        _mintPair(lump, 1, 2);
        vm.warp(124 hours);
        uint256 first;
        if (reverse) first = 2;
        else first = 1;
        assert(split.ledger.effectiveEligibleShares() == 3 && lump.ledger.effectiveEligibleShares() == 3);
        split.ledger.accrueReserved(ASSET, first);
        _assertBook(split, first * RAY / 3, first, first);
        split.ledger.accrueReserved(ASSET, 3 - first);
        lump.ledger.accrueReserved(ASSET, 3);
        _assertBook(split, RAY, 0, 3);
        _assertBook(lump, RAY, 0, 3);
        _assertPaidPair(split, 1, 2);
        _assertPaidPair(lump, 1, 2);
        assert(split.ledger.takeTreasuryDust(ASSET) == 0 && lump.ledger.takeTreasuryDust(ASSET) == 0);
    }

    function check_DeferredActivationAfterIdleAndReuse(bool debitMature) public {
        (bool reached,) =
            address(this).call(abi.encodeCall(this.path_DeferredActivationAfterIdleAndReuse, (debitMature)));
        assert(reached);
    }

    function path_DeferredActivationAfterIdleAndReuse(bool debitMature) external {
        Book memory deferred = book;
        Book memory eager = _newBook();
        deferred.token.mint(ALICE, 3);
        eager.token.mint(ALICE, 3);
        vm.warp(124 hours);
        deferred.ledger.accrueReserved(ASSET, 6);
        eager.ledger.accrueReserved(ASSET, 6);
        vm.warp(125 hours);
        deferred.token.mint(BOB, 2);
        eager.token.mint(BOB, 2);
        vm.warp(126 hours);
        uint256 mature;
        uint256 pending;
        if (debitMature) {
            mature = 2;
            pending = 1;
        } else {
            mature = 3;
            pending = 2;
        }
        _prepareDebit(deferred, mature, pending);
        _prepareDebit(eager, mature, pending);
        vm.warp(149 hours);
        assert(eager.ledger.takeReward(BOB, ASSET) == 0);
        vm.warp(150 hours);
        uint256 eagerPaid = 6 + mature;
        assert(eager.ledger.takeReward(ALICE, ASSET) == eagerPaid);

        // No funding occurs during the idle interval. The next pending cohort reuses Bob's old slot.
        vm.warp(1000 hours);
        _reuseSlot(deferred, mature + pending, 0);
        _reuseSlot(eager, mature + pending, eagerPaid);
        vm.warp(1024 hours - 1);
        assert(deferred.ledger.effectiveEligibleShares() == mature + pending + 2);
        assert(eager.ledger.effectiveEligibleShares() == mature + pending + 2);
        vm.warp(1024 hours);
        _finishReuse(deferred, mature, pending, 0);
        _finishReuse(eager, mature, pending, eagerPaid);
    }

    function _prepareDebit(Book memory b, uint256 mature, uint256 pending) private {
        b.token.mint(ALICE, 2);
        b.token.burn(ALICE, 6 - mature - pending);
        b.token.mint(ALICE, 1);
        _assertWallet(b, ALICE, mature, pending);
        _assertWallet(b, BOB, 0, 2);
        assert(b.ledger.effectiveEligibleShares() == mature);
        b.ledger.accrueReserved(ASSET, mature);
        assert(b.ledger.earned(ALICE, ASSET) == 6 + mature && b.ledger.earned(BOB, ASSET) == 0);
    }

    function _reuseSlot(Book memory b, uint256 aliceMature, uint256 priorPaid) private {
        _assertWallet(b, ALICE, aliceMature, 0);
        _assertWallet(b, BOB, 2, 0);
        assert(b.ledger.effectiveEligibleShares() == aliceMature + 2);
        uint256 earned = b.ledger.earned(ALICE, ASSET) + priorPaid;
        vm.prank(BOB);
        assert(b.token.transfer(ALICE, 0));
        vm.prank(BOB);
        assert(b.token.transfer(BOB, 1));
        assert(b.ledger.effectiveEligibleShares() == aliceMature + 2);
        assert(b.ledger.earned(ALICE, ASSET) + priorPaid == earned && b.ledger.earned(BOB, ASSET) == 0);

        b.token.mint(BOB, 1);
        _assertWallet(b, BOB, 2, 1);
        (,,, uint40 activation) = b.ledger.walletEligibility(BOB);
        assert(activation == 1024 hours);
        b.ledger.accrueReserved(ASSET, aliceMature + 2);
        assert(b.ledger.earned(ALICE, ASSET) + priorPaid == earned + aliceMature && b.ledger.earned(BOB, ASSET) == 2);
    }

    function _finishReuse(Book memory b, uint256 oldWeight, uint256 pending, uint256 priorPaid) private {
        uint256 aliceMature = oldWeight + pending;
        _assertWallet(b, ALICE, aliceMature, 0);
        _assertWallet(b, BOB, 3, 0);
        assert(b.ledger.effectiveEligibleShares() == aliceMature + 3);
        b.ledger.accrueReserved(ASSET, aliceMature + 3);
        _assertPaidPair(b, 6 + oldWeight + 2 * aliceMature - priorPaid, 5);
        assert(b.ledger.takeTreasuryDust(ASSET) == 0);
    }

    function check_ClosedPeriodFractionsStayDiscarded() public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_ClosedPeriodFractionsStayDiscarded, ()));
        assert(reached);
    }

    function path_ClosedPeriodFractionsStayDiscarded() external {
        Book memory b = book;
        _mintPair(b, 1, 2);
        vm.warp(124 hours);
        b.ledger.accrueReserved(ASSET, 5);
        assert(b.ledger.takeReward(ALICE, ASSET) == 1);
        b.token.burn(ALICE, 1);
        b.token.burn(BOB, 2);
        assert(b.ledger.effectiveEligibleShares() == 0);
        assert(b.ledger.takeTreasuryDust(ASSET) == 1);
        assert(b.ledger.earned(BOB, ASSET) == 3);
        _mintPair(b, 1, 1);
        vm.warp(148 hours);
        b.ledger.accrueReserved(ASSET, 1);
        // Alice's old fraction exceeded one half. The first new half must still pay zero.
        _assertPaidPair(b, 0, 3);
        b.ledger.accrueReserved(ASSET, 1);
        _assertPaidPair(b, 1, 1);
        b.token.burn(ALICE, 1);
        b.token.burn(BOB, 1);
        _assertPaidPair(b, 0, 0);
        assert(b.ledger.takeTreasuryDust(ASSET) == 0);
    }

    function testReachabilityIndexCapacityAfterActivation() public {
        this.path_CapacityAfterPendingActivation(false);
    }

    function testReachabilityIndexedAmountCapacityAfterActivation() public {
        this.path_CapacityAfterPendingActivation(true);
    }

    function testReachabilitySplitFundingSmallThenLarge() public {
        this.path_SplitFundingInSamePeriod(false);
    }

    function testReachabilitySplitFundingLargeThenSmall() public {
        this.path_SplitFundingInSamePeriod(true);
    }

    function testReachabilityDeferredActivationAfterPendingDebit() public {
        this.path_DeferredActivationAfterIdleAndReuse(false);
    }

    function testReachabilityDeferredActivationAfterMixedDebit() public {
        this.path_DeferredActivationAfterIdleAndReuse(true);
    }

    function testReachabilityClosedPeriodFractionsStayDiscarded() public {
        this.path_ClosedPeriodFractionsStayDiscarded();
    }

    function _newBook() private returns (Book memory b) {
        IPoolManager manager = IPoolManager(address(0x7231));
        b.token = new Token("Basket", "B", address(this), 1, manager);
        address[] memory constituents = new address[](1);
        constituents[0] = ASSET;
        address[3] memory excluded;
        b.ledger = new Ledger(address(this), address(manager), address(b.token), constituents, excluded);
        b.token.bindRewardLedger(b.ledger, b.ledger.rewardTermsHash());
    }

    function _assertBook(Book memory b, uint256 index, uint256 carry, uint256 funded) private view {
        (uint256 actualIndex, uint256 actualCarry, uint256 indexedAmount,) = b.ledger.rewardIndexState(ASSET);
        assert(actualIndex == index && actualCarry == carry && indexedAmount == funded);
    }

    function _assertCapacityBoundary(Book memory b, uint256 capacity) private {
        assert(b.ledger.canAccrueReserved(ASSET, capacity - 1));
        assert(b.ledger.canAccrueReserved(ASSET, capacity));
        _assertRejected(b, capacity + 1);
    }

    function _assertRejected(Book memory b, uint256 amount) private {
        assert(!b.ledger.canAccrueReserved(ASSET, amount));
        (bool ok, bytes memory data) = address(b.ledger).call(abi.encodeCall(b.ledger.accrueReserved, (ASSET, amount)));
        assert(
            !ok && keccak256(data) == keccak256(abi.encodeWithSelector(Ledger.RewardCapacityExceeded.selector, ASSET))
        );
    }

    function _assertWallet(Book memory b, address account, uint256 mature, uint256 pending) private view {
        (uint256 active, uint256 warming,,) = b.ledger.walletEligibility(account);
        assert(active == mature && warming == pending && b.token.balanceOf(account) == mature + pending);
    }

    function _mintPair(Book memory b, uint256 alice, uint256 bob) private {
        b.token.mint(ALICE, alice);
        b.token.mint(BOB, bob);
    }

    function _assertPaidPair(Book memory b, uint256 alice, uint256 bob) private {
        assert(b.ledger.takeReward(ALICE, ASSET) == alice);
        assert(b.ledger.takeReward(BOB, ASSET) == bob);
    }
}
