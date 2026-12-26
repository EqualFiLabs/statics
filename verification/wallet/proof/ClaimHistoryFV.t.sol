// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {MaskFVHost} from "./MaskFV.t.sol";

/// @dev Reject one recipient and report an earlier beneficiary's balance at
/// that instant to witness that a successful transfer preceded this revert.
contract ClaimHistoryAsset is ERC20 {
    error RecipientBlocked(address receiver, uint256 earlierBalance);

    address private blocked;
    address private earlier;

    constructor() ERC20("Claim constituent", "CLAIM") {}

    function mint(address recipient, uint256 amount) external {
        _mint(recipient, amount);
    }

    function setBlockedRecipient(address receiver, address earlierRecipient) external {
        blocked = receiver;
        earlier = earlierRecipient;
    }

    function _update(address from, address to, uint256 amount) internal override {
        if (blocked != address(0) && to == blocked) revert RecipientBlocked(to, balanceOf(earlier));
        super._update(from, to, amount);
    }
}

/// @dev Direct basket installation bounds unrelated market code. The facet,
/// ledger, share transfers and custody all run production code.
contract ClaimHistoryFV is Test {
    uint256 private constant ID = 1;
    uint256 private constant START = 100 hours;
    uint256 private constant FIRST_MATURITY = START + 24 hours;
    uint256 private constant NEXT_MATURITY = FIRST_MATURITY + 24 hours;
    uint256 private constant BACKING = 41;
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant OPTED_OUT = address(0xDE11);
    address private constant SUBMITTER = address(0xDE12);

    MaskFVHost private host;
    StaticsBasketToken private shares;
    StaticsBasketRewardLedger private ledger;
    ClaimHistoryAsset private first;
    ClaimHistoryAsset private last;

    function setUp() public {
        vm.warp(START);
        host = new MaskFVHost();
        first = new ClaimHistoryAsset();
        last = new ClaimHistoryAsset();
        address[] memory assets = new address[](2);
        assets[0] = address(first);
        assets[1] = address(last);
        (shares, ledger) = host.configure(assets);
        for (uint256 i; i < assets.length; ++i) {
            ClaimHistoryAsset(assets[i]).mint(address(host), BACKING);
            host.seedBacking(assets[i], BACKING);
            ClaimHistoryAsset(assets[i]).approve(address(host), type(uint256).max);
        }

        host.mint(shares, ALICE, 2);
        host.mint(shares, BOB, 3);
        host.mint(shares, OPTED_OUT, 3);
        vm.warp(FIRST_MATURITY);
        host.seedRewardShares(shares, ledger, 20);
        _fund(first, 7);
        _fund(last, 11);
        host.mint(shares, ALICE, 2);
        host.mint(shares, BOB, 2);
        _fund(first, 8);
        _fund(last, 8);
        vm.prank(OPTED_OUT);
        host.setBasketHolderThirdPartyClaimsAllowed(false);
        vm.warp(NEXT_MATURITY);
    }

    function check_MaskedClaimAfterMaturity(bool recorded) public {
        // Turn an unexpected revert into a failing symbolic check.
        (bool reached,) = address(this).call(abi.encodeCall(this.path_MaskedClaimAfterMaturity, (recorded)));
        assert(reached);
    }

    function path_MaskedClaimAfterMaturity(bool recorded) external {
        if (recorded) _fund(first, 9);
        // First receives 15/8 * 2 plus, if recorded, 9/12 * 4. Its
        // three-quarter fractional unit must survive the whole claim.
        uint256 expectedFirst = recorded ? 6 : 3;
        assert(ledger.earned(ALICE, address(first)) == expectedFirst);
        uint256 firstReserve = host.basketHolderRewardReserve(ID, address(first));
        uint256 bobCredit = ledger.earned(BOB, address(first));
        vm.prank(ALICE);
        uint256[] memory paid = host.claimBasketHolderRewards(ID, 5);
        assert(paid.length == 3 && paid[0] == 5 && paid[1] == 0 && paid[2] == 4);
        assert(shares.balanceOf(ALICE) == 9 && first.balanceOf(ALICE) == 0 && last.balanceOf(ALICE) == 4);
        assert(ledger.earned(ALICE, address(first)) == expectedFirst);
        assert(ledger.earned(BOB, address(first)) == bobCredit);
        assert(host.basketHolderRewardReserve(ID, address(first)) == firstReserve);
        assert(first.balanceOf(address(host)) == BACKING + firstReserve);
        (uint256 mature, uint256 pending,, uint40 due) = ledger.walletEligibility(ALICE);
        assert(mature == 4 && pending == 5 && due == NEXT_MATURITY + 24 hours);

        vm.prank(ALICE);
        paid = host.claimBasketHolderRewards(ID, 5);
        assert(paid[0] == 0 && paid[1] == 0 && paid[2] == 0);
        _fund(first, 1);
        assert(ledger.earned(ALICE, address(first)) == expectedFirst + 1);
        vm.prank(ALICE);
        paid = host.claimBasketHolderRewards(ID, 2);
        assert(paid[0] == 0 && paid[1] == expectedFirst + 1 && paid[2] == 0);
        assert(first.balanceOf(ALICE) == expectedFirst + 1);
    }

    function check_BeneficiaryBatchRollback(bool reverse) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_BeneficiaryBatchRollback, (reverse)));
        assert(reached);
    }

    function path_BeneficiaryBatchRollback(bool reverse) external {
        address early = reverse ? BOB : ALICE;
        address late = reverse ? ALICE : BOB;
        uint256 earlyAmount = reverse ? 7 : 4;
        uint256 lateAmount = reverse ? 4 : 7;
        assert(ledger.earned(early, address(last)) == earlyAmount);
        assert(ledger.earned(late, address(last)) == lateAmount);
        address[] memory accounts = new address[](5);
        accounts[0] = early;
        accounts[1] = OPTED_OUT;
        accounts[2] = early;
        accounts[3] = SUBMITTER;
        accounts[4] = late;
        _assertLateRevert(accounts, earlyAmount);
        last.setBlockedRecipient(address(0), address(0));
        _assertBatchRetry(accounts, earlyAmount, lateAmount);
    }

    function test_MaskedClaimRollsMaturity() public {
        check_MaskedClaimAfterMaturity(false);
    }

    function test_MaskedClaimUsesRecordedMaturity() public {
        check_MaskedClaimAfterMaturity(true);
    }

    function test_BeneficiaryBatchRollbackForward() public {
        check_BeneficiaryBatchRollback(false);
    }

    function test_BeneficiaryBatchRollbackReverse() public {
        check_BeneficiaryBatchRollback(true);
    }

    function _assertLateRevert(address[] memory accounts, uint256 earlyAmount) private {
        bytes32 before = _batchState();
        address late = accounts[accounts.length - 1];
        last.setBlockedRecipient(late, accounts[0]);
        vm.prank(SUBMITTER);
        (bool ok, bytes memory reason) =
            address(host).call(abi.encodeCall(host.claimForMany, (ID, address(last), accounts)));
        assert(!ok);
        assert(
            keccak256(reason)
                == keccak256(abi.encodeWithSelector(ClaimHistoryAsset.RecipientBlocked.selector, late, earlyAmount))
        );
        assert(_batchState() == before);
    }

    function _assertBatchRetry(address[] memory accounts, uint256 earlyAmount, uint256 lateAmount) private {
        uint256 opening = host.basketHolderRewardReserve(ID, address(last));
        vm.prank(SUBMITTER);
        assert(host.claimForMany(ID, address(last), accounts) == earlyAmount + lateAmount);
        assert(last.balanceOf(accounts[0]) == earlyAmount && last.balanceOf(accounts[4]) == lateAmount);
        assert(last.balanceOf(OPTED_OUT) == 0 && last.balanceOf(SUBMITTER) == 0);
        assert(ledger.earned(OPTED_OUT, address(last)) == 7);
        assert(ledger.earned(ALICE, address(last)) == 0 && ledger.earned(BOB, address(last)) == 0);
        assert(host.basketHolderRewardReserve(ID, address(last)) == opening - earlyAmount - lateAmount);
        assert(last.balanceOf(address(host)) == BACKING + opening - earlyAmount - lateAmount);
        assert(ledger.earned(ALICE, address(first)) == 3 && ledger.earned(BOB, address(first)) == 5);
        assert(!host.basketHolderThirdPartyClaimsAllowed(OPTED_OUT));
        vm.prank(SUBMITTER);
        assert(host.claimForMany(ID, address(last), accounts) == 0);
    }

    function _batchState() private view returns (bytes32 digest) {
        address[3] memory currencies = [address(shares), address(first), address(last)];
        for (uint256 i; i < currencies.length; ++i) {
            address currency = currencies[i];
            uint256[4] memory indexState;
            (indexState[0], indexState[1], indexState[2], indexState[3]) = ledger.rewardIndexState(currency);
            digest = keccak256(
                abi.encode(
                    digest,
                    indexState,
                    ledger.treasuryDust(currency),
                    host.basketHolderRewardReserve(ID, currency),
                    host.accounts(currency),
                    IERC20(currency).balanceOf(address(host))
                )
            );
            digest = keccak256(abi.encode(digest, _actorState(ALICE, currency), _actorState(BOB, currency)));
            digest = keccak256(abi.encode(digest, _actorState(OPTED_OUT, currency), _actorState(SUBMITTER, currency)));
        }
    }

    function _actorState(address actor, address currency) private view returns (bytes32) {
        return keccak256(abi.encode(ledger.earned(actor, currency), IERC20(currency).balanceOf(actor)));
    }

    function _fund(ClaimHistoryAsset asset, uint256 amount) private {
        asset.mint(address(this), amount);
        assert(host.fundBasketHolderRewards(ID, address(asset), amount) == amount);
    }
}
