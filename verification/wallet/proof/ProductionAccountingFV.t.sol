// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";
import {FundingArithmeticFacts} from "./FundingArithmeticFacts.sol";

/// @dev Production callbacks, funding, claims and burns refine an independent integer reference.
/// The ledger assumes protocol-reserved receipts. AccrualFlowFV separately exercises their custody.
/// Symbolic checks cover the stated prefixes and commits. Concrete witnesses retain full exit histories.
contract ProductionAccountingFV is Test {
    uint256 private constant RAY = 1e27;
    uint256 private constant MAX = type(uint256).max;
    uint256 private constant INDEX_BASE_PREFIX = MAX / RAY - 1;
    uint256 private constant INDEX_BASE_FUNDED = 3 * INDEX_BASE_PREFIX + 1;
    uint256 private constant INDEX_BASE_INDEX = INDEX_BASE_PREFIX * RAY + RAY / 3;
    uint256 private constant INDEX_BASE_CAPACITY = (MAX - INDEX_BASE_INDEX) / (RAY / 4);
    uint256 private constant AMOUNT_BASE_FUNDED = MAX - 2;
    uint256 private constant AMOUNT_BASE_INDEX = (MAX - 3) / 2;
    uint256 private constant MAX_HEADROOM = type(uint16).max;
    uint256 private constant INDEX_SEED_FUNDED = INDEX_BASE_FUNDED - 3 * MAX_HEADROOM;
    uint256 private constant AMOUNT_SEED_FUNDED = AMOUNT_BASE_FUNDED - 2 * MAX_HEADROOM;
    address private constant ALICE = address(0xA111);
    address private constant BOB = address(0xB111);
    address private constant ASSET = address(0xA551);
    address private constant NEIGHBOR = address(0xA552);

    Token private token;
    Ledger private ledger;
    bool private fundingSummaryMode;

    struct ClaimReference {
        uint256 total;
        uint256 alice;
        uint256 bob;
    }

    struct ClaimIndices {
        uint256 first;
        uint256 neighbor;
        uint256 current;
    }

    struct ClaimObservation {
        uint256 firstIndex;
        uint256 firstRemainder;
        uint256 currentIndex;
        uint256 delta;
    }

    struct ClaimInputs {
        uint256 first;
        uint256 second;
        bool numeric;
        bool frame;
    }

    struct MixedParts {
        uint256 thirdWhole;
        uint256 quarterWhole;
        uint256 thirdResidue;
        uint256 quarterResidue;
        uint256 whole;
    }

    struct Frontier {
        uint256 funded;
        uint256 index;
        uint256 capacity;
    }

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
        fundingSummaryMode = true;
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SymbolicClaimPrefix, (first, second)));
        fundingSummaryMode = false;
        assert(reached);
    }

    function check_SymbolicClaimFrame(uint16 first, uint16 second) public {
        vm.assume(first > 0 && second > 0);
        fundingSummaryMode = true;
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SymbolicClaimFrame, (first, second)));
        fundingSummaryMode = false;
        assert(reached);
    }

    function path_SymbolicClaimConservation(uint256 first, uint256 second) external {
        ClaimReference memory ref = _claimPrefix(first, second, true, true);
        assert(ref.alice == (first + second) / 3 && ref.bob == 2 * (first + second) / 3);
        _burnPair(1, 2);
        assert(ledger.takeReward(ALICE, ASSET) == 0);
        assert(ledger.takeReward(BOB, ASSET) == ref.bob);
        uint256 dust = ledger.takeTreasuryDust(ASSET);
        assert(ref.alice + ref.bob + dust == ref.total);
        assert(ledger.takeReward(ALICE, NEIGHBOR) == second / 3);
        assert(ledger.takeReward(BOB, NEIGHBOR) == 2 * second / 3);
        assert(second / 3 + 2 * second / 3 + ledger.takeTreasuryDust(NEIGHBOR) == second);
        _assertCleared(ASSET);
        _assertCleared(NEIGHBOR);
    }

    /// @dev The symbolic check stops before closure. The concrete path above continues through exit.
    function path_SymbolicClaimPrefix(uint256 first, uint256 second) external {
        _claimPrefix(first, second, true, false);
    }

    function path_SymbolicClaimFrame(uint256 first, uint256 second) external {
        _claimPrefix(first, second, false, true);
    }

    function _claimPrefix(uint256 first, uint256 second, bool numeric, bool frame)
        private
        returns (ClaimReference memory ref)
    {
        require(msg.sender == address(this));
        require(first > 0 && first <= type(uint16).max && second > 0 && second <= type(uint16).max);
        ClaimInputs memory input = ClaimInputs(first, second, numeric, frame);
        uint256 firstResidue = _smallAmount(first) % 3;
        uint256 secondResidue = _smallAmount(second) % 3;
        assert(firstResidue < 3);
        assert(secondResidue < 3);
        // The checked residues exhaust all nine cases over the unchanged input domain.
        if (firstResidue == 0) {
            if (secondResidue == 0) return _claimPartition(input, 0, 0);
            if (secondResidue == 1) return _claimPartition(input, 0, 1);
            return _claimPartition(input, 0, 2);
        }
        if (firstResidue == 1) {
            if (secondResidue == 0) return _claimPartition(input, 1, 0);
            if (secondResidue == 1) return _claimPartition(input, 1, 1);
            return _claimPartition(input, 1, 2);
        }
        if (secondResidue == 0) return _claimPartition(input, 2, 0);
        if (secondResidue == 1) return _claimPartition(input, 2, 1);
        return _claimPartition(input, 2, 2);
    }

    function _claimPartition(ClaimInputs memory input, uint256 firstResidue, uint256 secondResidue)
        private
        returns (ClaimReference memory ref)
    {
        (uint256 residueCarry,) = _assertThirdParts(_smallAmount(firstResidue + secondResidue));
        _assertClaimTotalBridge(input, firstResidue, secondResidue, residueCarry);
        _assertArithmeticCutpoint(input.first, 3);
        _assertArithmeticCutpoint(input.second, 3);
        _assertArithmeticCutpoint(input.first + input.second, 3);
        ClaimIndices memory indices = _assertClaimPayoutCutpoints(input, firstResidue, secondResidue, residueCarry);
        _assumeFundingCapacity(input.first, indices.first, 3);
        _assertOrdinaryCapacityCutpoint(indices.first, 3);
        _mintPair(1, 2);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, input.first);
        ledger.accrueReserved(NEIGHBOR, input.second);
        ClaimObservation memory observed;
        (observed.firstIndex, observed.firstRemainder,,) = ledger.rewardIndexState(ASSET);
        assert(observed.firstIndex == indices.first);
        _assumeFundingCapacity(input.first, observed.firstIndex, 3);
        _assumeFundingRemainder(input.first, observed.firstRemainder);
        _assertFundingPayoutCutpoint(1, observed.firstIndex, input.first, 0);
        if (input.frame) _assertFundingPayoutCutpoint(2, observed.firstIndex, input.first, 0);
        {
            (uint256 neighborIndex,,,) = ledger.rewardIndexState(NEIGHBOR);
            assert(neighborIndex == indices.neighbor);
            _assertFundingPayoutCutpoint(1, neighborIndex, input.second, 0);
            if (input.frame) _assertFundingPayoutCutpoint(2, neighborIndex, input.second, 0);
        }

        // The constant flags select obligations only. Both checks execute every funding and claim.
        // Their conjunction has the original numeric and frame obligations on the same mutations.
        uint256[3] memory prior;
        if (input.frame) {
            prior[0] = ledger.earned(BOB, ASSET);
            prior[1] = ledger.earned(ALICE, NEIGHBOR);
            prior[2] = ledger.earned(BOB, NEIGHBOR);
        }
        uint256 firstPaid = ledger.takeReward(ALICE, ASSET);
        {
            uint256 fraction = mulmod(1, observed.firstIndex, RAY);
            _assertAliceRewardState(observed.firstIndex, 0, 1, 0, fraction);
            assert(fraction / RAY == 0 && fraction % RAY == fraction);
        }
        if (input.numeric) _assertFloor(firstPaid, input.first, 3);
        if (input.frame) {
            assert(ledger.earned(BOB, ASSET) == prior[0]);
            assert(ledger.earned(ALICE, NEIGHBOR) == prior[1] && ledger.earned(BOB, NEIGHBOR) == prior[2]);
        }

        ledger.accrueReserved(ASSET, input.second);
        uint256 total = input.first + input.second;
        if (input.numeric) _assertThreeShareBook(total);
        {
            (observed.currentIndex,,,) = ledger.rewardIndexState(ASSET);
            assert(observed.currentIndex == indices.current);
            assert(observed.currentIndex >= observed.firstIndex);
            observed.delta = observed.currentIndex - observed.firstIndex;
            assert(observed.delta == indices.neighbor + residueCarry);
            _assertFundingPayoutCutpoint(1, observed.delta, input.second, residueCarry);
            if (input.numeric) _assertFundingPayoutCutpoint(2, observed.currentIndex, total, 0);
        }
        uint256 secondPaid = ledger.takeReward(ALICE, ASSET);
        if (input.numeric) {
            ref = ClaimReference(total, firstPaid + secondPaid, ledger.earned(BOB, ASSET));
            _assertFloor(ref.alice, total, 3);
            _assertFloor(ref.bob, 2 * total, 3);
        }
        if (input.frame) {
            assert(ledger.earned(ALICE, NEIGHBOR) == prior[1] && ledger.earned(BOB, NEIGHBOR) == prior[2]);
        }
    }

    function _assertClaimPayoutCutpoints(
        ClaimInputs memory input,
        uint256 firstResidue,
        uint256 secondResidue,
        uint256 residueCarry
    ) private view returns (ClaimIndices memory indices) {
        uint256 first = input.first;
        uint256 second = input.second;
        indices.first = _assertThirdIndex(first, firstResidue);
        indices.neighbor = _assertThirdIndex(second, secondResidue);
        // RAY = 3*q + 1. Only the two input residues can add one to the neighbor index.
        uint256 delta = indices.neighbor + residueCarry;
        indices.current = indices.first + delta;
        _assertClaimQuotientBridge(first, second, indices.current);
        assert(indices.current == _narrowProduct(RAY, first + second) / 3);
        assert(delta / RAY == _smallAmount(second) / 3);
        assert(delta % RAY == _narrowProduct(RAY / 3, secondResidue) + residueCarry);
        // Prove each payout fact before ledger branches, then assert the actual index bindings.
        _assertFundingPayoutCutpoint(1, indices.first, first, 0);
        _assertFundingPayoutCutpoint(1, indices.neighbor, second, 0);
        if (input.frame) {
            _assertFundingPayoutCutpoint(2, indices.first, first, 0);
            _assertFundingPayoutCutpoint(2, indices.neighbor, second, 0);
        }
        _assertFundingPayoutCutpoint(1, delta, second, residueCarry);
        if (input.numeric) _assertFundingPayoutCutpoint(2, indices.current, first + second, 0);
    }

    function _assertClaimTotalBridge(
        ClaimInputs memory input,
        uint256 firstResidue,
        uint256 secondResidue,
        uint256 residueCarry
    ) private pure {
        uint256 total = input.first + input.second;
        assert(total <= type(uint32).max);
        uint256 normalizedTotal = uint32(total);
        assert(normalizedTotal == total);
        uint256[3] memory whole;
        uint256[3] memory residue;
        (whole[0], residue[0]) = _assertThirdParts(_smallAmount(input.first));
        (whole[1], residue[1]) = _assertThirdParts(_smallAmount(input.second));
        (whole[2], residue[2]) = _assertThirdParts(normalizedTotal);
        uint256 smallFlags = 1;
        smallFlags &= _bit(whole[0] <= type(uint16).max);
        smallFlags &= _bit(whole[1] <= type(uint16).max);
        smallFlags &= _bit(whole[2] <= type(uint16).max);
        smallFlags &= _bit(residue[0] == firstResidue);
        smallFlags &= _bit(residue[1] == secondResidue);
        smallFlags &= _bit(whole[2] == whole[0] + whole[1] + residueCarry);
        smallFlags &= _bit(residue[2] == (firstResidue + secondResidue) % 3);
        assert(smallFlags == 1);
        uint256 flags = 1;
        flags &= _bit(total / 3 == input.first / 3 + input.second / 3 + residueCarry);
        flags &= _bit(total % 3 == (firstResidue + secondResidue) % 3);
        assert(flags == 1);
        {
            uint256[3] memory grid;
            grid[0] = _narrowProduct(RAY, whole[0]) + _narrowProduct(RAY / 3, firstResidue);
            grid[1] = _narrowProduct(RAY, whole[1]) + _narrowProduct(RAY / 3, secondResidue);
            grid[2] = _narrowProduct(RAY, whole[2]) + _narrowProduct(RAY / 3, residue[2]);
            assert(grid[0] + (grid[1] + residueCarry) == grid[2]);
        }
        // Match the original wide expression to the normalized operand covered by the funding facts.
        assert(_narrowProduct(RAY, input.first + input.second) == _narrowProduct(RAY, normalizedTotal));
    }

    function _assertThirdIndex(uint256 amount, uint256 knownResidue) private pure returns (uint256 index) {
        amount = _smallAmount(amount);
        (uint256 whole, uint256 residue) = _assertThirdParts(amount);
        assert(knownResidue == residue);
        uint256 fraction = _narrowProduct(RAY / 3, knownResidue);
        index = _narrowProduct(RAY, whole) + fraction;
        assert(index == _narrowProduct(RAY, amount) / 3);
        assert(index / RAY == whole && index % RAY == fraction);
    }

    function _assertClaimQuotientBridge(uint256 first, uint256 second, uint256 index) private pure {
        uint256 total = first + second;
        assert(total <= type(uint32).max);
        uint256 wideProduct = _narrowProduct(RAY, total);
        uint256 normalizedProduct = _narrowProduct(RAY, uint32(total));
        assert(normalizedProduct <= type(uint128).max);
        uint256 normalizedProduct128 = uint128(normalizedProduct);
        assert(wideProduct == normalizedProduct128);
        assert(wideProduct / 3 == normalizedProduct128 / 3);
        {
            (uint256 whole, uint256 residue) = _assertThirdParts(uint32(total));
            uint256 grid = _narrowProduct(RAY, whole) + _narrowProduct(RAY / 3, residue);
            assert(index == grid);
            assert(grid == normalizedProduct128 / 3);
        }
    }

    function _assertThirdParts(uint256 amount) private pure returns (uint256 whole, uint256 residue) {
        amount = _smallAmount(amount);
        whole = _smallAmount(amount / 3);
        residue = _smallAmount(amount % 3);
        assert(residue < 3);
        assert(_narrowProduct(whole, 3) + residue == amount);
    }

    function check_SymbolicDenominatorChange(uint16 first, uint16 second) public {
        vm.assume(first > 0 && second > 0);
        fundingSummaryMode = true;
        (bool reached,) = address(this).call(abi.encodeCall(this.path_SymbolicDenominatorPrefix, (first, second)));
        fundingSummaryMode = false;
        assert(reached);
    }

    function path_SymbolicDenominatorChange(uint256 first, uint256 second) external {
        ClaimReference memory ref = _denominatorPrefix(first, second);
        uint256 expectedIndex = _narrowProduct(RAY, first) / 3 + _narrowProduct(RAY / 4, second);
        assert(ref.alice == 3 * expectedIndex / RAY && ref.bob == second / 4);
        _burnPair(3, 1);
        assert(ledger.takeReward(ALICE, ASSET) == ref.alice);
        assert(ledger.takeReward(BOB, ASSET) == ref.bob);
        assert(ref.alice + ref.bob + ledger.takeTreasuryDust(ASSET) == ref.total);
        _assertCleared(ASSET);
    }

    function path_SymbolicDenominatorPrefix(uint256 first, uint256 second) external {
        _denominatorPrefix(first, second);
    }

    function _denominatorPrefix(uint256 first, uint256 second) private returns (ClaimReference memory ref) {
        require(msg.sender == address(this));
        require(first > 0 && first <= type(uint16).max && second > 0 && second <= type(uint16).max);
        MixedParts memory parts = _assertMixedParts(first, second);
        _assertArithmeticCutpoint(second, 4);
        uint256 secondIndex = _narrowProduct(RAY, second) / 4;
        _assertFloor(second / 4, secondIndex, RAY);
        assert(
            secondIndex
                == uint256(
                    FundingArithmeticFacts.mixedGrid128(uint128(parts.quarterWhole), 0, uint128(parts.quarterResidue))
                )
        );
        _assumeMixedPayout(parts.quarterWhole, 0, parts.quarterResidue, secondIndex);
        _assertArithmeticCutpoint(first, 3);
        uint256 referenceIndex = _assertThirdIndex(first, parts.thirdResidue);
        assert(
            referenceIndex
                == uint256(
                    FundingArithmeticFacts.mixedGrid128(uint128(parts.thirdWhole), uint128(parts.thirdResidue), 0)
                )
        );
        _assumeFundingCapacity(first, referenceIndex, 4);
        _assertOrdinaryCapacityCutpoint(referenceIndex, 4);
        token.mint(ALICE, 3);
        vm.warp(124 hours);
        ledger.accrueReserved(ASSET, first);
        uint256 firstIndex = _assertThreeShareBook(first);
        assert(firstIndex == referenceIndex);
        _assumeMixedPayout(parts.thirdWhole, parts.thirdResidue, 0, firstIndex);
        {
            (, uint256 remainder,,) = ledger.rewardIndexState(ASSET);
            _assumeFundingRemainder(first, remainder);
            assert(remainder >> 2 == 0);
        }
        _assumeFundingCapacity(first, firstIndex, 4);
        token.mint(BOB, 1);
        assert(ledger.effectiveEligibleShares() == 3);
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4 && ledger.canAccrueReserved(ASSET, second));

        ledger.accrueReserved(ASSET, second);
        // The denominator change discards the old sub-unit index remainder.
        uint256 index = firstIndex + secondIndex;
        _assertBook(ASSET, index, 0, first + second);
        (uint256 currentIndex,,,) = ledger.rewardIndexState(ASSET);
        assert(currentIndex == index);
        // Prove limb and remainder bounds for the pending-share payout deltas.
        _assumeMixedPayout(parts.whole, parts.thirdResidue, parts.quarterResidue, currentIndex);
        _assumeMixedPayout(parts.whole, parts.thirdResidue, parts.quarterResidue, index);
        _assertPayoutCutpoint(3, currentIndex);
        {
            assert(currentIndex >= firstIndex);
            uint256 delta = currentIndex - firstIndex;
            assert(delta == secondIndex);
            _assumeMixedPayout(parts.quarterWhole, 0, parts.quarterResidue, delta);
        }
        _assertPayoutCutpoint(1, currentIndex - firstIndex);
        uint256 alice = ledger.earned(ALICE, ASSET);
        uint256 bob = ledger.earned(BOB, ASSET);
        _assertFloor(alice, _narrowProduct(3, index), RAY);
        _assertFloor(bob, second, 4);
        assert(ledger.earned(ALICE, NEIGHBOR) == 0 && ledger.earned(BOB, NEIGHBOR) == 0);

        ref = ClaimReference(first + second, alice, bob);
    }

    function _assertMixedParts(uint256 first, uint256 second) private view returns (MixedParts memory parts) {
        first = _smallAmount(first);
        second = _smallAmount(second);
        (parts.thirdWhole, parts.thirdResidue) = _assertThirdParts(first);
        parts.quarterWhole = _smallAmount(second / 4);
        parts.quarterResidue = _smallAmount(second % 4);
        parts.whole = _smallAmount(parts.thirdWhole + parts.quarterWhole);
        uint256 flags = 1;
        flags &= _bit(parts.thirdWhole <= type(uint16).max);
        flags &= _bit(parts.quarterWhole <= type(uint16).max);
        flags &= _bit(parts.thirdResidue < 3);
        flags &= _bit(parts.quarterResidue < 4);
        flags &= _bit(_narrowProduct(4, parts.quarterWhole) + parts.quarterResidue == second);
        flags &= _bit(parts.whole <= type(uint16).max);
        assert(flags == 1);
        uint128[3] memory grid;
        {
            uint128 thirdWhole = uint128(parts.thirdWhole);
            uint128 quarterWhole = uint128(parts.quarterWhole);
            uint128 thirdResidue = uint128(parts.thirdResidue);
            uint128 quarterResidue = uint128(parts.quarterResidue);
            uint128 whole = thirdWhole + quarterWhole;
            assert(uint256(whole) == parts.whole);
            parts.whole = uint256(whole);
            grid[0] = FundingArithmeticFacts.mixedGrid128(thirdWhole, thirdResidue, 0);
            grid[1] = FundingArithmeticFacts.mixedGrid128(quarterWhole, 0, quarterResidue);
            grid[2] = FundingArithmeticFacts.mixedGrid128(whole, thirdResidue, quarterResidue);
        }
        uint128 additiveGrid = grid[0] + grid[1];
        assert(additiveGrid == grid[2]);
        assert(uint256(grid[0]) + uint256(grid[1]) == uint256(grid[2]));
        _assumeMixedPayout(parts.thirdWhole, parts.thirdResidue, 0, uint256(grid[0]));
        _assumeMixedPayout(parts.quarterWhole, 0, parts.quarterResidue, uint256(grid[1]));
        {
            uint128 t0;
            uint128 t1;
            uint128 weighted;
            unchecked {
                // The guarded grid and its triple fit below 2**108.
                t0 = uint128(3) * grid[0];
                t1 = uint128(3) * grid[1];
                weighted = uint128(3) * grid[2];
                assert(uint256(t0) == 3 * uint256(grid[0]));
                assert(uint256(t1) == 3 * uint256(grid[1]));
            }
            uint128 distributed = t0 + t1;
            assert(weighted == distributed);
            assert(uint256(weighted) == uint256(t0) + uint256(t1));
            unchecked {
                assert(uint256(weighted) == 3 * uint256(grid[0]) + 3 * uint256(grid[1]));
            }
        }
        assert(uint256(grid[1]) == _narrowProduct(RAY / 4, second));
    }

    function check_IndexCapacityFrontier(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexCapacityPrediction, (headroom)));
        assert(reached);
    }

    function path_IndexCapacityFrontier(uint256 headroom) external {
        Frontier memory ref = _prepareIndexFrontier(headroom);
        _assertCapacity(ref.capacity);
        _assertBook(ASSET, ref.index, 1, ref.funded);
        _commitIndexFrontier(ref);
        _assertRejected(1);

        _burnPair(3, 1);
        uint256 alice = ledger.takeReward(ALICE, ASSET);
        uint256 bob = ledger.takeReward(BOB, ASSET);
        assert(alice == ref.funded - 1 + (3 * ref.capacity + 3) / 4);
        assert(bob == ref.capacity / 4);
        assert(ledger.takeTreasuryDust(ASSET) == 1);
        assert(alice + bob + 1 == ref.funded + ref.capacity);
        _assertCleared(ASSET);
    }

    function path_IndexCapacityPrediction(uint256 headroom) external {
        Frontier memory ref = _prepareIndexFrontier(headroom);
        _assertCapacityPrediction(ref.capacity);
        _assertBook(ASSET, ref.index, 1, ref.funded);
    }

    function check_IndexCapacityCommit(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexCapacityCommit, (headroom)));
        assert(reached);
    }

    function path_IndexCapacityCommit(uint256 headroom) external {
        Frontier memory ref = _prepareIndexFrontier(headroom);
        _commitIndexFrontier(ref);
        _assertRejectedCall(1);
    }

    function _prepareIndexFrontier(uint256 headroom) private returns (Frontier memory ref) {
        require(msg.sender == address(this));
        require(headroom <= type(uint16).max);
        _assertIndexCapacityCutpoints(headroom);
        token.mint(ALICE, 3);
        vm.warp(124 hours);
        // Expanding prefix = INDEX_BASE_PREFIX - headroom gives these same references.
        // A uint16 headroom keeps both subtractions positive and headroom * RAY representable.
        uint256 funded = INDEX_BASE_FUNDED - _narrowProduct(3, headroom);
        uint256 index = INDEX_BASE_INDEX - _narrowProduct(RAY, headroom);
        // The constant seed and small top-up have the same denominator and accounting period.
        // They reach the original symbolic funding's exact index, carry and indexed amount.
        ledger.accrueReserved(ASSET, INDEX_SEED_FUNDED);
        ledger.accrueReserved(ASSET, _headroomTopUp(3, headroom));
        _assertBook(ASSET, index, 1, funded);
        (,,, uint256 assigned) = ledger.rewardIndexState(ASSET);
        assert(assigned == 0 && ledger.treasuryDust(ASSET) == 0);
        _assertAliceRewardState(0, 3, 0, uint256(100 hours) | (uint256(124 hours) << 40), 0);
        token.mint(BOB, 1);
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4);

        // RAY is divisible by four, so adding headroom * RAY to index room adds exactly 4*headroom.
        uint256 capacity = _smallAmount(INDEX_BASE_CAPACITY + _narrowProduct(4, headroom));
        ref = Frontier(funded, index, capacity);
    }

    function _commitIndexFrontier(Frontier memory ref) private {
        ledger.accrueReserved(ASSET, ref.capacity);
        _assertBook(ASSET, ref.index + _narrowProduct(RAY / 4, ref.capacity), 0, ref.funded + ref.capacity);
    }

    function check_IndexedAmountCapacityFrontier(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexedAmountCapacityPrediction, (headroom)));
        assert(reached);
    }

    function path_IndexedAmountCapacityFrontier(uint256 headroom) external {
        Frontier memory ref = _prepareIndexedAmountFrontier(headroom);
        _assertCapacity(ref.capacity);
        _assertBook(ASSET, ref.index, RAY, ref.funded);
        _commitIndexedAmountFrontier(ref);
        _assertRejected(1);
        _burnPair(2 * RAY, 2 * RAY);
        uint256 alice = ledger.takeReward(ALICE, ASSET);
        uint256 bob = ledger.takeReward(BOB, ASSET);
        assert(alice == 2 * (ref.capacity / 4) && bob == alice);
        uint256 dust = ledger.takeTreasuryDust(ASSET);
        assert(dust == ref.capacity % 4 + 1);
        // One unit of the initial funding remains after the first claim.
        // Reconcile the remaining reserve without forming a lifetime total of MAX+1.
        assert(alice + bob + dust == ref.capacity + 1);
        _assertCleared(ASSET);
    }

    function path_IndexedAmountCapacityPrediction(uint256 headroom) external {
        Frontier memory ref = _prepareIndexedAmountFrontier(headroom);
        _assertCapacityPrediction(ref.capacity);
        _assertBook(ASSET, ref.index, RAY, ref.funded);
    }

    function check_IndexedAmountCapacityCommit(uint16 headroom) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_IndexedAmountCapacityCommit, (headroom)));
        assert(reached);
    }

    function path_IndexedAmountCapacityCommit(uint256 headroom) external {
        Frontier memory ref = _prepareIndexedAmountFrontier(headroom);
        _commitIndexedAmountFrontier(ref);
        _assertRejectedCall(1);
    }

    function _prepareIndexedAmountFrontier(uint256 headroom) private returns (Frontier memory ref) {
        require(msg.sender == address(this));
        require(headroom <= type(uint16).max);
        _assertIndexedAmountCapacityCutpoints(headroom);
        token.mint(ALICE, 2 * RAY);
        vm.warp(124 hours);
        // funded = MAX - 2*(headroom+1), hence floor((funded-1)/2) = AMOUNT_BASE_INDEX-headroom.
        // The full uint16 headroom range fits below both compile-time bases.
        uint256 funded = AMOUNT_BASE_FUNDED - _narrowProduct(2, headroom);
        uint256 index = AMOUNT_BASE_INDEX - headroom;
        // Claiming the constant seed before the small top-up avoids a symbolic wide mulDiv.
        // The second claim restores the original single-funding claim's checkpoint and credit.
        ledger.accrueReserved(ASSET, AMOUNT_SEED_FUNDED);
        uint256 paid = ledger.takeReward(ALICE, ASSET);
        assert(paid == AMOUNT_SEED_FUNDED - 1);
        ledger.accrueReserved(ASSET, _headroomTopUp(2, headroom));
        paid += ledger.takeReward(ALICE, ASSET);
        assert(paid == funded - 1);
        _assertBook(ASSET, index, RAY, funded);
        (,,, uint256 assigned) = ledger.rewardIndexState(ASSET);
        assert(assigned == funded - 1 && ledger.treasuryDust(ASSET) == 0);
        assert(ledger.earned(ALICE, ASSET) == 0);
        _assertAliceRewardState(index, 0, 2 * RAY, 0, 0);

        token.mint(BOB, 2 * RAY);
        uint256 capacity = _smallAmount(_narrowProduct(2, headroom) + 3);
        assert(ledger.canAccrueReserved(ASSET, _smallAmount(capacity - 1)));
        assert(!ledger.canAccrueReserved(ASSET, capacity));
        vm.warp(148 hours);
        assert(ledger.effectiveEligibleShares() == 4 * RAY);
        ref = Frontier(funded, index, capacity);
    }

    function _commitIndexedAmountFrontier(Frontier memory ref) private {
        ledger.accrueReserved(ASSET, ref.capacity);
        _assertBook(ASSET, ref.index + ref.capacity / 4, _narrowProduct(RAY, ref.capacity % 4), MAX);
        assert(ledger.treasuryDust(ASSET) == 1);
    }

    function testReachabilitySymbolicClaimMinimum() public {
        _claimWrapperWitnesses(1, 2, vm.snapshotState());
        this.path_SymbolicClaimConservation(1, 2);
    }

    function testReachabilitySymbolicClaimMaximum() public {
        _claimWrapperWitnesses(type(uint16).max, type(uint16).max, vm.snapshotState());
        this.path_SymbolicClaimConservation(type(uint16).max, type(uint16).max);
    }

    function testReachabilitySymbolicClaimDust() public {
        this.path_SymbolicClaimConservation(1, 1);
    }

    function testReachabilitySymbolicClaimCarry() public {
        this.path_SymbolicClaimConservation(2, 2);
    }

    function testReachabilitySymbolicClaimPartitions() public {
        uint256 snapshot = vm.snapshotState();
        uint256 coverage;
        uint256 histories;
        for (uint256 first = 1; first <= 5; ++first) {
            for (uint256 second = 1; second <= 5; ++second) {
                _claimWrapperWitnesses(uint16(first), uint16(second), snapshot);
                this.path_SymbolicClaimConservation(first, second);
                assert(vm.revertToState(snapshot));
                uint256 bit = uint256(1) << ((first - 1) * 5 + second - 1);
                assert(bit != 0 && (coverage & bit) == 0);
                coverage |= bit;
                ++histories;
            }
        }
        assert(histories == 25);
        assert(coverage == 0x1ffffff);
        emit log_named_uint("claim partition histories", histories);
        emit log_named_uint("claim partition coverage", coverage);
    }

    function _claimWrapperWitnesses(uint16 first, uint16 second, uint256 snapshot) private {
        // Witness the actual conditional checks from the same independent fixture.
        vm.warp(100 hours);
        check_SymbolicClaimConservation(first, second);
        assert(vm.revertToState(snapshot));
        vm.warp(100 hours);
        check_SymbolicClaimFrame(first, second);
        assert(vm.revertToState(snapshot));
        vm.warp(100 hours);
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
        uint16[4] memory first = [uint16(1), type(uint16).max, uint16(3), uint16(2)];
        uint16[4] memory second = [uint16(1), type(uint16).max, uint16(4), uint16(2)];
        uint256 snapshot = vm.snapshotState();
        uint256 coverage;
        uint256 histories;
        for (uint256 i; i < first.length; ++i) {
            vm.warp(100 hours);
            check_SymbolicDenominatorChange(first[i], second[i]);
            assert(vm.revertToState(snapshot));
            uint256 bit;
            if (first[i] == 1 && second[i] == 1) {
                bit = 1;
            } else if (first[i] == type(uint16).max && second[i] == type(uint16).max) {
                bit = 2;
            } else if (first[i] == 3 && second[i] == 4) {
                bit = 4;
            } else {
                assert(first[i] == 2 && second[i] == 2);
                bit = 8;
            }
            assert(bit != 0 && (coverage & bit) == 0);
            coverage |= bit;
            ++histories;
        }
        assert(histories == 4 && coverage == 15);
        emit log_named_uint("denominator wrapper histories", histories);
        emit log_named_uint("denominator wrapper coverage", coverage);
        vm.warp(100 hours);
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

    function _assertIndexCapacityCutpoints(uint256 headroom) private view {
        uint256 index = INDEX_BASE_INDEX - _narrowProduct(RAY, headroom);
        uint256 capacity = _smallAmount(INDEX_BASE_CAPACITY + _narrowProduct(4, headroom));
        uint256 topUp = _headroomTopUp(3, headroom);
        uint256 scaledTopUp = _narrowProduct(RAY, topUp);
        assert(scaledTopUp / 3 == _narrowProduct(RAY, _headroomUnits(headroom)));
        assert(scaledTopUp % 3 == 0);
        _assertArithmeticCutpoint(topUp, 3);
        _assertArithmeticCutpoint(capacity - 1, 4);
        _assertArithmeticCutpoint(capacity, 4);
        _assertArithmeticCutpoint(capacity + 1, 4);
        uint256 room = MAX - index;
        (uint256 high, uint256 low) = Math.mul512(room, 4);
        // The uint16 headroom keeps this product within one limb.
        assert(high == 0 && low == _narrowProduct(4, room));
    }

    function _assertIndexedAmountCapacityCutpoints(uint256 headroom) private view {
        uint256 index = AMOUNT_BASE_INDEX - headroom;
        uint256 capacity = _smallAmount(_narrowProduct(2, headroom) + 3);
        uint256 topUp = _headroomTopUp(2, headroom);
        uint256 scaledTopUp = _narrowProduct(RAY, topUp);
        assert(scaledTopUp / (2 * RAY) == _headroomUnits(headroom));
        assert(scaledTopUp % (2 * RAY) == 0);
        assert(scaledTopUp / RAY == topUp && scaledTopUp % RAY == 0);
        assert(_narrowProduct(2 * RAY, _headroomUnits(headroom)) == scaledTopUp);
        _assertPayoutCutpoint(2 * RAY, _headroomUnits(headroom));
        _assertArithmeticCutpoint(topUp, 2 * RAY);
        _assertArithmeticCutpoint(topUp, RAY);
        _assertArithmeticCutpoint(capacity - 1, 4 * RAY);
        _assertArithmeticCutpoint(capacity, 4 * RAY);
        _assertArithmeticCutpoint(capacity + 1, 4 * RAY);
        uint256 room = MAX - index;
        // room = 2**255 + 1 + headroom fixes each high limb, with a representable low limb.
        (uint256 high, uint256 low) = Math.mul512(room, 2 * RAY);
        assert(high == RAY && low == _narrowProduct(2 * RAY, headroom + 1));
        (high, low) = Math.mul512(room, 4 * RAY);
        assert(high == 2 * RAY && low == _narrowProduct(4 * RAY, headroom + 1));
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

    function _assertThreeShareBook(uint256 funded) private view returns (uint256 index) {
        uint256 carry;
        uint256 indexedAmount;
        (index, carry, indexedAmount,) = ledger.rewardIndexState(ASSET);
        uint256 product = _narrowProduct(RAY, funded);
        // Exact quotient and residue are equivalent to the Euclidean equation and carry bound.
        assert(index == product / 3 && carry == product % 3 && indexedAmount == funded);
    }

    function _assertOrdinaryCapacityCutpoint(uint256 index, uint256 supply) private pure {
        assert(FundingArithmeticFacts.capacityHolds(index, supply));
    }

    function _assertArithmeticCutpoint(uint256 amount, uint256 denominator) private view {
        // Assert these arithmetic facts before production calls, so each is a checked obligation.
        // Guarded callers use fixed positive denominators and amounts within the uint32 range.
        amount = _smallAmount(amount);
        if (denominator == 3) _assertThirdParts(amount);
        uint256 product = _narrowProduct(RAY, amount);
        _assumeFundingSummary(amount, denominator, product);
        assert(product < MAX);
        assert(product <= type(uint128).max);
        product = uint128(product);
        assert(denominator > 0 && denominator <= type(uint128).max);
        uint256 rawProduct;
        unchecked {
            // The checked operand bounds above prove this multiplication cannot overflow.
            rawProduct = amount * RAY;
        }
        uint256 flags = 1;
        flags &= _bit(rawProduct == product);
        flags &= _bit(mulmod(amount, RAY, MAX) == rawProduct);
        assert(flags == 1);

        uint256 remainder = product % denominator;
        flags = 1;
        flags &= _bit(remainder < denominator);
        flags &= _bit(remainder / denominator == 0);
        flags &= _bit(remainder % denominator == remainder);
        flags &= _bit(mulmod(amount, RAY, denominator) == remainder);
        assert(flags == 1);

        uint256 quotient = product / denominator;
        // Couple the abstract quotient and both remainder forms before ledger arithmetic.
        flags = 1;
        flags &= _bit(_narrowProduct(quotient, denominator) + remainder == product);
        if (denominator == 3) {
            flags &= _bit(
                quotient
                    == _narrowProduct(RAY, _smallAmount(amount / 3)) + _narrowProduct(RAY / 3, _smallAmount(amount % 3))
            );
            flags &= _bit(remainder == amount % 3);
        } else if (denominator == 4) {
            flags &= _bit(quotient == _narrowProduct(RAY / 4, amount));
            flags &= _bit(remainder == 0);
        }
        assert(flags == 1);
    }

    function _assumeFundingSummary(uint256 amount, uint256 denominator, uint256 product) private view {
        if (!fundingSummaryMode || denominator != 3) return;
        assert(amount <= 196607);
        (uint256 whole, uint256 residue) = _assertThirdParts(amount);
        assert(whole <= type(uint16).max);
        assert(residue < 3);
        assert(_narrowProduct(3, whole) + residue == amount);
        assert(product == _narrowProduct(RAY, amount));
        // Conditional consumers require all three source-identical independent residue lemmas.
        // Complete concrete paths leave summary mode disabled and execute every original assertion.
        vm.assume(FundingArithmeticFacts.holds(amount, product));
    }

    function _assumeFundingCapacity(uint256 amount, uint256 index, uint256 supply) private view {
        if (!fundingSummaryMode) return;
        assert(amount <= 196607);
        uint256 normalizedAmount = _smallAmount(amount);
        assert(normalizedAmount == amount);
        (uint256 whole, uint256 residue) = _assertThirdParts(normalizedAmount);
        assert(whole <= type(uint16).max);
        assert(residue < 3);
        assert(_narrowProduct(3, whole) + residue == amount);
        uint256 product = _narrowProduct(RAY, normalizedAmount);
        assert(product == _narrowProduct(RAY, amount));
        assert(product <= type(uint128).max);
        assert(index == product / 3);
        assert(supply == 3 || supply == 4);
        // The index correspondence is checked; only its enumerated pure capacity facts are summarized.
        vm.assume(FundingArithmeticFacts.capacityHolds(index, supply));
    }

    function _assumeFundingRemainder(uint256 amount, uint256 remainder) private view {
        if (!fundingSummaryMode) return;
        assert(amount <= 196607);
        uint256 normalizedAmount = _smallAmount(amount);
        assert(normalizedAmount == amount);
        (uint256 whole, uint256 residue) = _assertThirdParts(normalizedAmount);
        assert(whole <= type(uint16).max);
        assert(residue < 3);
        assert(_narrowProduct(3, whole) + residue == amount);
        uint256 product = _narrowProduct(RAY, normalizedAmount);
        assert(product == _narrowProduct(RAY, amount));
        assert(product <= type(uint128).max);
        assert(remainder == mulmod(amount, RAY, 3));
        // The observed remainder is matched before applying its enumerated pure normalization facts.
        vm.assume(FundingArithmeticFacts.fundingRemainderHolds(amount, remainder));
    }

    function _assumeMixedPayout(uint256 whole, uint256 thirdResidue, uint256 quarterResidue, uint256 index)
        private
        view
    {
        if (!fundingSummaryMode) return;
        assert(whole <= type(uint16).max);
        assert(thirdResidue < 3);
        assert(quarterResidue < 4);
        uint256 grid = uint256(
            FundingArithmeticFacts.mixedGrid128(uint128(whole), uint128(thirdResidue), uint128(quarterResidue))
        );
        assert(grid <= type(uint128).max);
        assert(index == grid);
        vm.assume(FundingArithmeticFacts.mixedPayoutHolds(whole, thirdResidue, quarterResidue, index));
    }

    function _headroomTopUp(uint256 factor, uint256 headroom) private pure returns (uint256) {
        return _smallAmount(_narrowProduct(factor, _headroomUnits(headroom)));
    }

    function _headroomUnits(uint256 headroom) private pure returns (uint256) {
        uint256 units = MAX_HEADROOM - headroom;
        assert(units <= type(uint16).max);
        return uint16(units);
    }

    function _smallAmount(uint256 amount) private pure returns (uint256) {
        // Keep the proven bound explicit in the operands passed to production arithmetic.
        assert(amount <= type(uint32).max);
        return uint32(amount);
    }

    function _assertFloor(uint256 quotient, uint256 numerator, uint256 denominator) private pure {
        // The guard retains the representability required by both original interval endpoints.
        assert(denominator > 0);
        assert(quotient < MAX / denominator);
        assert(quotient == numerator / denominator);
    }

    function _assertFundingPayoutCutpoint(uint256 shares, uint256 delta, uint256 amount, uint256 offset) private view {
        if (fundingSummaryMode) {
            assert(amount <= 196607);
            uint256 normalizedAmount = _smallAmount(amount);
            assert(normalizedAmount == amount);
            (uint256 whole, uint256 residue) = _assertThirdParts(normalizedAmount);
            assert(whole <= type(uint16).max);
            assert(residue < 3);
            assert(_narrowProduct(3, whole) + residue == amount);
            uint256 product = _narrowProduct(RAY, normalizedAmount);
            assert(product == _narrowProduct(RAY, amount));
            assert(product <= type(uint128).max);
            assert((shares == 1 && offset <= 1) || (shares == 2 && offset == 0));
            assert(delta == product / 3 + offset);
            // The complete funding matrix checks these exact payout cases at its funding quotient.
            vm.assume(FundingArithmeticFacts.payoutHolds(shares, delta));
            vm.assume(FundingArithmeticFacts.payoutDetailsHolds(shares, delta, amount, offset));
        }
        _assertPayoutCutpoint(shares, delta);
    }

    function _assertPayoutCutpoint(uint256 shares, uint256 delta) private pure {
        uint256 product = _narrowProduct(shares, delta);
        assert(product <= type(uint128).max);
        product = uint128(product);
        uint256 normalizedShares = uint128(shares);
        uint256 normalizedDelta = uint128(delta);
        uint256 rawProduct;
        unchecked {
            // _narrowProduct has already proved both original factors fit uint128.
            rawProduct = shares * delta;
        }
        // Eager groups retain every fact without a separate panic branch for each clause.
        uint256 flags = 1;
        flags &= _bit(mulmod(normalizedShares, normalizedDelta, MAX) == product);
        flags &= _bit(rawProduct == product);
        flags &= _bit(mulmod(shares, delta, MAX) == rawProduct);
        assert(flags == 1);

        uint256 fraction = product % RAY;
        flags = 1;
        flags &= _bit(mulmod(normalizedShares, normalizedDelta, RAY) < RAY);
        flags &= _bit(mulmod(shares, delta, RAY) < RAY);
        flags &= _bit(fraction < RAY);
        flags &= _bit(fraction / RAY == 0);
        flags &= _bit(fraction % RAY == fraction);
        flags &= _bit(mulmod(shares, delta, RAY) == fraction);
        assert(flags == 1);

        uint256 quotient = product / RAY;
        flags = 1;
        flags &= _bit(_narrowProduct(quotient, RAY) + fraction == product);
        assert(flags == 1);
    }

    function _bit(bool condition) private pure returns (uint256 value) {
        assembly ("memory-safe") {
            value := iszero(iszero(condition))
        }
    }

    function _narrowProduct(uint256 left, uint256 right) private pure returns (uint256) {
        assert(left <= type(uint128).max && right <= type(uint128).max);
        // Normalize only after proving exact representability; retain a uint256 multiplication.
        left = uint128(left);
        right = uint128(right);
        unchecked {
            // (2**128 - 1)**2 < 2**256. These asserted bounds exclude modular overflow.
            return left * right;
        }
    }

    function _assertAliceRewardState(
        uint256 checkpoint,
        uint256 pending,
        uint256 mature,
        uint256 packedTimes,
        uint256 fraction
    ) private view {
        // Read-only inspection uses the pinned solc 0.8.33 layout of the production ledger.
        // wallets is slot 31. Wallet.rewards is offset 3, and pendingStart/eligibleAt pack at offset 2.
        // WalletReward stores checkpoint, unpaid, then packed uint96 fraction and uint64 period.
        bytes32 walletSlot = keccak256(abi.encode(ALICE, uint256(31)));
        assert(uint256(vm.load(address(ledger), walletSlot)) == pending);
        assert(uint256(vm.load(address(ledger), bytes32(uint256(walletSlot) + 1))) == mature);
        assert(uint256(vm.load(address(ledger), bytes32(uint256(walletSlot) + 2))) == packedTimes);
        bytes32 rewardSlot = keccak256(abi.encode(ASSET, uint256(walletSlot) + 3));
        assert(uint256(vm.load(address(ledger), rewardSlot)) == checkpoint);
        assert(vm.load(address(ledger), bytes32(uint256(rewardSlot) + 1)) == bytes32(0));
        // No period has closed in these histories. The packed word contains only the bounded fraction.
        assert(fraction < RAY);
        assert(vm.load(address(ledger), bytes32(uint256(rewardSlot) + 2)) == bytes32(fraction));
    }

    function _assertCapacity(uint256 capacity) private {
        assert(capacity > 0);
        assert(ledger.canAccrueReserved(ASSET, _smallAmount(capacity - 1)));
        assert(ledger.canAccrueReserved(ASSET, capacity));
        _assertRejected(capacity + 1);
    }

    function _assertCapacityPrediction(uint256 capacity) private {
        assert(capacity > 0);
        assert(ledger.canAccrueReserved(ASSET, _smallAmount(capacity - 1)));
        assert(ledger.canAccrueReserved(ASSET, capacity));
        _assertRejectedCall(capacity + 1);
    }

    function _assertRejected(uint256 amount) private {
        bytes32 before = _fingerprint();
        _assertRejectedCall(amount);
        assert(_fingerprint() == before);
    }

    function _assertRejectedCall(uint256 amount) private {
        amount = _smallAmount(amount);
        assert(!ledger.canAccrueReserved(ASSET, amount));
        (bool ok, bytes memory reason) = address(ledger).call(abi.encodeCall(ledger.accrueReserved, (ASSET, amount)));
        assert(
            !ok && keccak256(reason) == keccak256(abi.encodeWithSelector(Ledger.RewardCapacityExceeded.selector, ASSET))
        );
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
