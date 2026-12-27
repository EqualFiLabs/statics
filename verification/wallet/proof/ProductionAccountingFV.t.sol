// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";

/// @dev Production callbacks, funding, claims and burns refine an independent integer reference.
/// The ledger assumes protocol-reserved receipts. AccrualFlowFV separately exercises their custody.
contract ProductionAccountingFV is Test {
    uint256 private constant RAY = 1e27;
    uint256 private constant MAX = type(uint256).max;
    address private constant ALICE = address(0xA111);
    address private constant BOB = address(0xB111);
    address private constant ASSET = address(0xA551);
    address private constant NEIGHBOR = address(0xA552);

    Token private token;
    Ledger private ledger;

    function setUp() public {
        vm.warp(100 hours);
        IPoolManager manager = IPoolManager(address(0x7231));
        token = new Token("Accounting shares", "ACCOUNT", address(this), 1, manager);
        address[] memory constituents = new address[](2);
        constituents[0] = ASSET;
        constituents[1] = NEIGHBOR;
        address[3] memory excluded;
        ledger = new Ledger(address(this), address(manager), address(token), constituents, excluded);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());
    }

    function basketStatus(uint256) external pure returns (uint8) {
        return 0;
    }

    function isBasketDistributor(uint256, address) external pure returns (bool) {
        return true;
    }

    function check_SymbolicClaimConservation(uint16 first, uint16 second) public {
        vm.assume(first > 0 && second > 0);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SymbolicClaimConservation, (first, second)));
        assert(reached);
    }

    function path_SymbolicClaimConservation(uint256 first, uint256 second) external {
        require(msg.sender == address(this));
        require(first > 0 && first <= type(uint16).max && second > 0 && second <= type(uint16).max);
        _mintPair(1, 2);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, first);
        ledger.accrueReserved(NEIGHBOR, second);

        uint256 bobBefore = ledger.earned(BOB, ASSET);
        uint256 neighborAlice = ledger.earned(ALICE, NEIGHBOR);
        uint256 neighborBob = ledger.earned(BOB, NEIGHBOR);
        uint256 firstPaid = ledger.takeReward(ALICE, ASSET);
        assert(firstPaid == first / 3);
        assert(ledger.earned(BOB, ASSET) == bobBefore);
        assert(ledger.earned(ALICE, NEIGHBOR) == neighborAlice && ledger.earned(BOB, NEIGHBOR) == neighborBob);

        ledger.accrueReserved(ASSET, second);
        uint256 total = first + second;
        _assertBook(ASSET, total * RAY / 3, total % 3, total);
        uint256 alice = total / 3;
        uint256 bob = 2 * total / 3;
        uint256 secondPaid = ledger.takeReward(ALICE, ASSET);
        assert(firstPaid + secondPaid == alice);
        assert(ledger.earned(BOB, ASSET) == bob);
        assert(ledger.earned(ALICE, NEIGHBOR) == neighborAlice && ledger.earned(BOB, NEIGHBOR) == neighborBob);

        _burnPair(1, 2);
        assert(ledger.takeReward(ALICE, ASSET) == 0);
        assert(ledger.takeReward(BOB, ASSET) == bob);
        uint256 dust = ledger.takeTreasuryDust(ASSET);
        assert(firstPaid + secondPaid + bob + dust == total);
        assert(ledger.takeReward(ALICE, NEIGHBOR) == second / 3);
        assert(ledger.takeReward(BOB, NEIGHBOR) == 2 * second / 3);
        assert(second / 3 + 2 * second / 3 + ledger.takeTreasuryDust(NEIGHBOR) == second);
        _assertCleared(ASSET);
        _assertCleared(NEIGHBOR);
    }

    function check_SymbolicDenominatorChange(uint16 first, uint16 second) public {
        vm.assume(first > 0 && second > 0);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SymbolicDenominatorChange, (first, second)));
        assert(reached);
    }

    function path_SymbolicDenominatorChange(uint256 first, uint256 second) external {
        require(msg.sender == address(this));
        require(first > 0 && first <= type(uint16).max && second > 0 && second <= type(uint16).max);
        token.mint(ALICE, 3);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, first);
        token.mint(BOB, 1);
        assert(ledger.effectiveEligibleShares() == 3);
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4 && ledger.canAccrueReserved(ASSET, second));

        ledger.accrueReserved(ASSET, second);
        // The denominator change discards the old sub-unit index remainder.
        uint256 index = first * RAY / 3 + second * (RAY / 4);
        _assertBook(ASSET, index, 0, first + second);
        uint256 alice = 3 * index / RAY;
        uint256 bob = second / 4;
        assert(ledger.earned(ALICE, ASSET) == alice && ledger.earned(BOB, ASSET) == bob);
        assert(ledger.earned(ALICE, NEIGHBOR) == 0 && ledger.earned(BOB, NEIGHBOR) == 0);

        _burnPair(3, 1);
        assert(ledger.takeReward(ALICE, ASSET) == alice);
        assert(ledger.takeReward(BOB, ASSET) == bob);
        assert(alice + bob + ledger.takeTreasuryDust(ASSET) == first + second);
        _assertCleared(ASSET);
    }

    function check_IndexCapacityFrontier(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexCapacityFrontier, (headroom)));
        assert(reached);
    }

    function path_IndexCapacityFrontier(uint256 headroom) external {
        require(msg.sender == address(this));
        require(headroom <= type(uint16).max);
        token.mint(ALICE, 3);
        vm.warp(124 hours);
        uint256 prefix = MAX / RAY - headroom - 1;
        uint256 funded = 3 * prefix + 1;
        uint256 index = prefix * RAY + RAY / 3;
        ledger.accrueReserved(ASSET, funded);
        _assertBook(ASSET, index, 1, funded);
        token.mint(BOB, 1);
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4);

        uint256 capacity = (MAX - index) / (RAY / 4);
        _assertCapacity(capacity);
        _assertBook(ASSET, index, 1, funded);
        ledger.accrueReserved(ASSET, capacity);
        _assertBook(ASSET, index + capacity * (RAY / 4), 0, funded + capacity);
        _assertRejected(1);

        _burnPair(3, 1);
        uint256 alice = ledger.takeReward(ALICE, ASSET);
        uint256 bob = ledger.takeReward(BOB, ASSET);
        assert(alice == funded - 1 + (3 * capacity + 3) / 4);
        assert(bob == capacity / 4);
        assert(ledger.takeTreasuryDust(ASSET) == 1);
        assert(alice + bob + 1 == funded + capacity);
        _assertCleared(ASSET);
    }

    function check_IndexedAmountCapacityFrontier(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexedAmountCapacityFrontier, (headroom)));
        assert(reached);
    }

    function path_IndexedAmountCapacityFrontier(uint256 headroom) external {
        require(msg.sender == address(this));
        require(headroom <= type(uint16).max);
        token.mint(ALICE, 2 * RAY);
        vm.warp(124 hours);
        uint256 funded = MAX - 2 * (headroom + 1);
        uint256 index = (funded - 1) / 2;
        ledger.accrueReserved(ASSET, funded);
        _assertBook(ASSET, index, RAY, funded);
        assert(ledger.takeReward(ALICE, ASSET) == funded - 1);

        token.mint(BOB, 2 * RAY);
        uint256 capacity = 2 * headroom + 3;
        assert(ledger.canAccrueReserved(ASSET, capacity - 1));
        assert(!ledger.canAccrueReserved(ASSET, capacity));
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4 * RAY);
        _assertCapacity(capacity);
        _assertBook(ASSET, index, RAY, funded);

        ledger.accrueReserved(ASSET, capacity);
        _assertBook(ASSET, index + capacity / 4, (capacity % 4) * RAY, MAX);
        assert(ledger.treasuryDust(ASSET) == 1);
        _assertRejected(1);
        _burnPair(2 * RAY, 2 * RAY);
        uint256 alice = ledger.takeReward(ALICE, ASSET);
        uint256 bob = ledger.takeReward(BOB, ASSET);
        assert(alice == 2 * (capacity / 4) && bob == alice);
        uint256 dust = ledger.takeTreasuryDust(ASSET);
        assert(dust == capacity % 4 + 1);
        // One unit of the initial funding remains after the first claim.
        // Reconcile the remaining reserve without forming a lifetime total of MAX+1.
        assert(alice + bob + dust == capacity + 1);
        _assertCleared(ASSET);
    }

    function testReachabilitySymbolicClaimMinimum() public {
        this.path_SymbolicClaimConservation(1, 2);
    }

    function testReachabilitySymbolicClaimMaximum() public {
        this.path_SymbolicClaimConservation(type(uint16).max, type(uint16).max);
    }

    function testReachabilitySymbolicClaimDust() public {
        this.path_SymbolicClaimConservation(1, 1);
    }

    function testReachabilitySymbolicClaimCarry() public {
        this.path_SymbolicClaimConservation(2, 2);
    }

    function testReachabilitySymbolicDenominatorMinimum() public {
        this.path_SymbolicDenominatorChange(1, 1);
    }

    function testReachabilitySymbolicDenominatorMaximum() public {
        this.path_SymbolicDenominatorChange(type(uint16).max, type(uint16).max);
    }

    function testReachabilitySymbolicDenominatorExactSplit() public {
        this.path_SymbolicDenominatorChange(3, 4);
    }

    function testReachabilitySymbolicDenominatorMixedRemainders() public {
        this.path_SymbolicDenominatorChange(2, 2);
    }

    function testReachabilityIndexCapacityMinimum() public {
        this.path_IndexCapacityFrontier(0);
    }

    function testReachabilityIndexCapacityMaximum() public {
        this.path_IndexCapacityFrontier(type(uint16).max);
    }

    function testReachabilityIndexedAmountCapacityMinimum() public {
        this.path_IndexedAmountCapacityFrontier(0);
    }

    function testReachabilityIndexedAmountCapacityMaximum() public {
        this.path_IndexedAmountCapacityFrontier(type(uint16).max);
    }

    function _mintPair(uint256 alice, uint256 bob) private {
        token.mint(ALICE, alice);
        token.mint(BOB, bob);
    }

    function _burnPair(uint256 alice, uint256 bob) private {
        token.burn(ALICE, alice);
        token.burn(BOB, bob);
        assert(token.totalSupply() == 0 && ledger.effectiveEligibleShares() == 0);
    }

    function _assertBook(address asset, uint256 index, uint256 carry, uint256 funded) private view {
        (uint256 actualIndex, uint256 actualCarry, uint256 indexedAmount,) = ledger.rewardIndexState(asset);
        assert(actualIndex == index && actualCarry == carry && indexedAmount == funded);
    }

    function _assertCapacity(uint256 capacity) private {
        assert(capacity > 0);
        assert(ledger.canAccrueReserved(ASSET, capacity - 1));
        assert(ledger.canAccrueReserved(ASSET, capacity));
        _assertRejected(capacity + 1);
    }

    function _assertRejected(uint256 amount) private {
        bytes32 before = _fingerprint();
        assert(!ledger.canAccrueReserved(ASSET, amount));
        (bool ok, bytes memory reason) = address(ledger).call(abi.encodeCall(ledger.accrueReserved, (ASSET, amount)));
        assert(
            !ok && keccak256(reason) == keccak256(abi.encodeWithSelector(Ledger.RewardCapacityExceeded.selector, ASSET))
        );
        assert(_fingerprint() == before);
    }

    function _fingerprint() private view returns (bytes32) {
        uint256[8] memory values;
        (values[0], values[1], values[2], values[3]) = ledger.rewardIndexState(ASSET);
        values[4] = ledger.earned(ALICE, ASSET);
        values[5] = ledger.earned(BOB, ASSET);
        values[6] = ledger.treasuryDust(ASSET);
        values[7] = ledger.effectiveEligibleShares();
        return keccak256(abi.encode(values));
    }

    function _assertCleared(address asset) private {
        assert(ledger.takeReward(ALICE, asset) == 0 && ledger.takeReward(BOB, asset) == 0);
        assert(ledger.takeTreasuryDust(asset) == 0);
        (,, uint256 indexedAmount, uint256 assignedAmount) = ledger.rewardIndexState(asset);
        assert(indexedAmount == 0 && assignedAmount == 0);
    }
}
