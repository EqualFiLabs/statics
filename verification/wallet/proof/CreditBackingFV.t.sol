// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsBasketErrors} from "../../src/interfaces/IStaticsBasketErrors.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {Test} from "forge-std/Test.sol";
import {BasketAdminFacet} from "../../src/facets/BasketAdminFacet.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {GovernanceFacet} from "../../src/facets/GovernanceFacet.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CreditFVAsset} from "./CreditFV.t.sol";
import {PackedSettlementHost} from "./PackedSettlementFV.t.sol";

/// @dev Direct basket installation leaves launch markets out of the bounded fixture. Credit,
/// reward funding, transfers, impairment, mint and redemption use their production entry points.
contract CreditBackingHost is PackedSettlementHost, BasketAdminFacet, BasketHolderRewardsFacet, GovernanceFacet {
    constructor(address first, address second) PackedSettlementHost(first, second) {
        LibDiamond.initializeOwnership(msg.sender);
        LibBasket.Basket storage basket = LibBasket.basketStorage().baskets[0];
        basket.bundleAmounts[0] = 3.25 ether;
        basket.bundleAmounts[1] = 5.5 ether;
        basket.originationFeeBps = 100;
        delete basket.mintFeeTiers;
        delete basket.redemptionFeeTiers;
    }

    function basketStatus(uint256 basketId) external view returns (IStaticsBasket.BasketStatus) {
        return LibBasket.basketStorage().baskets[basketId].status;
    }

    function loanStorageDigest(uint256 loanId) external view returns (bytes32) {
        LibLending.LendingStorage storage lending = LibLending.lendingStorage();
        address[] storage assets = LibBasket.basketStorage().baskets[0].assets;
        return keccak256(
            abi.encode(
                lending.loans[loanId], lending.principals[loanId][assets[0]], lending.principals[loanId][assets[1]]
            )
        );
    }
}

contract CreditBackingFV is Test {
    uint256 private constant START = 1 hours;
    uint256 private constant MATURE = START + 24 hours;
    uint256 private constant BORROWER = 0;
    uint256 private constant PAYER = 1;
    uint256 private constant OTHER = 2;

    CreditFVAsset[2] private assets;
    address[3] private actors = [address(0xCA11), address(0xCA12), address(0xCA13)];
    uint256[3] private openingShares = [uint256(300), 210, 190];
    CreditBackingHost private host;
    IStaticsLending private credit;
    StaticsBasketToken private shares;
    StaticsBasketRewardLedger private ledger;

    struct Loan {
        uint256 owner;
        uint256 collateral;
        uint256 debt;
        uint256 penalty;
        uint256 fee;
        uint256 maturity;
    }

    struct Expected {
        Loan[3] loans;
        uint256[3] balances;
        uint256[3] pending;
        uint256[2] fees;
        uint256[2] routedRewards;
        uint256 retainedImpairedVault;
        bool impaired;
    }

    struct CustodyState {
        uint256 vault;
        uint256 backing;
        uint256 fees;
        uint256 rewards;
        uint256 treasury;
        uint256 reserved;
    }

    function setUp() public {
        vm.warp(START);
        assets[0] = new CreditFVAsset(address(this));
        assets[1] = new CreditFVAsset(address(this));
        host = new CreditBackingHost(address(assets[0]), address(assets[1]));
        credit = IStaticsLending(address(host));
        shares = host.token();
        ledger = StaticsBasketRewardLedger(address(shares.rewardLedger()));
        host.setBasketDistributor(0, actors[PAYER], true);

        for (uint256 i; i < 3; ++i) {
            for (uint256 leg; leg < 2; ++leg) {
                assets[leg].transfer(actors[i], 2500);
            }
            vm.startPrank(actors[i]);
            assets[0].approve(address(host), 2500);
            assets[1].approve(address(host), 2500);
            host.mint(0, openingShares[i], actors[i], _packed(2500, 2500));
            vm.stopPrank();
        }
        vm.warp(MATURE);
        for (uint256 leg; leg < 2; ++leg) {
            assets[leg].approve(address(host), 1400);
            assert(host.fundBasketHolderRewards(0, address(assets[leg]), _reward(leg)) == _reward(leg));
            assets[leg].transfer(address(host), _donation(leg));
        }
    }

    function check_CloseOrder(bool recoverFirst) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_CloseOrder, (recoverFirst)));
        assert(reached);
    }

    function path_CloseOrder(bool recoverFirst) external {
        Expected memory expected = _openLoans();
        if (recoverFirst) {
            _reachRecoveryBoundary();
            _close(expected, 1, true);
            _close(expected, 0, false);
        } else {
            _close(expected, 0, false);
            _reachRecoveryBoundary();
            _close(expected, 1, true);
        }
        assert(shares.lockedBalanceOf(actors[BORROWER]) == 0);
        assert(shares.lockedBalanceOf(actors[OTHER]) == 79);
    }

    function check_ExtensionRollback() public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_ExtensionRollback, ()));
        assert(reached);
    }

    function path_ExtensionRollback() external {
        Expected memory expected = _openLoans();
        uint256 firstFee = (_principal(expected.loans[0], 0) + 4) / 5;
        uint256 secondFee = (_principal(expected.loans[0], 1) + 4) / 5;
        vm.warp(expected.loans[0].maturity);
        _mustFail(
            actors[PAYER],
            address(host),
            abi.encodeCall(credit.extend, (0, _packed(firstFee, secondFee))),
            abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, 0, actors[PAYER])
        );

        bytes32 before = _snapshot();
        _mustFail(
            actors[BORROWER],
            address(host),
            abi.encodeCall(credit.extend, (0, _packed(firstFee, secondFee - 1))),
            abi.encodeWithSelector(
                IStaticsBasketErrors.InsufficientTransferReceived.selector, address(assets[1]), secondFee, secondFee - 1
            )
        );
        assert(_snapshot() == before);

        uint256[2] memory balanceBefore = _assetBalances(actors[BORROWER]);
        vm.prank(actors[BORROWER]);
        uint256[] memory received = credit.extend(0, _packed(firstFee, secondFee));
        assert(received.length == 2 && received[0] == firstFee && received[1] == secondFee);
        assert(assets[0].balanceOf(actors[BORROWER]) + firstFee == balanceBefore[0]);
        assert(assets[1].balanceOf(actors[BORROWER]) + secondFee == balanceBefore[1]);
        expected.loans[0].maturity += 1 hours;
        _creditRevenue(expected, 0, firstFee);
        _creditRevenue(expected, 1, secondFee);
        _assertState(expected);
    }

    function check_LockedRedemption(bool impaired) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_LockedRedemption, (impaired)));
        assert(reached);
    }

    function path_LockedRedemption(bool impaired) external {
        Expected memory expected = _openLoans();
        uint256 spendable = expected.balances[BORROWER] - expected.loans[0].collateral - expected.loans[1].collateral;
        _mustFail(
            actors[BORROWER],
            address(shares),
            abi.encodeCall(shares.transfer, (actors[PAYER], spendable + 1)),
            _spendableError(spendable + 1, spendable)
        );
        _mustFail(
            actors[BORROWER],
            address(host),
            abi.encodeCall(host.redeem, (0, spendable + 1, actors[BORROWER], _packed(0, 0))),
            _spendableError(spendable + 1, spendable)
        );
        vm.prank(actors[BORROWER]);
        assert(shares.transfer(actors[PAYER], 7));
        expected.balances[BORROWER] -= 7;
        expected.balances[PAYER] += 7;
        expected.pending[PAYER] = 7;
        _assertState(expected);

        if (impaired) {
            expected.impaired = true;
            expected.retainedImpairedVault = _account(1).vault;
            host.markBasketAssetImpaired(0, address(assets[1]));
        }
        _redeem(expected);
    }

    function testReachabilityRepayThenRecover() public {
        check_CloseOrder(false);
    }

    function testReachabilityRecoverThenRepay() public {
        check_CloseOrder(true);
    }

    function testReachabilityExtensionRollbackAndRetry() public {
        check_ExtensionRollback();
    }

    function testReachabilityHealthyLockedRedemption() public {
        check_LockedRedemption(false);
    }

    function testReachabilityImpairedLockedRedemption() public {
        check_LockedRedemption(true);
    }

    function _openLoans() private returns (Expected memory expected) {
        expected.balances = openingShares;
        _open(expected, 0, BORROWER, 100);
        _open(expected, 1, BORROWER, 121);
        _open(expected, 2, OTHER, 80);
    }

    function _open(Expected memory expected, uint256 id, uint256 owner, uint256 quantity) private {
        uint256 fee = (quantity + 99) / 100;
        uint256 collateral = quantity - fee;
        uint256 debt = (collateral + 1) / 2;
        Loan memory opened = Loan(owner, collateral, debt, (debt + 4) / 5, fee, MATURE + 1 hours);
        uint256[2] memory balanceBefore = _assetBalances(actors[owner]);
        vm.prank(actors[owner]);
        (uint256 loanId, uint256[] memory received) = credit.borrow(0, quantity, actors[owner]);
        assert(loanId == id && received.length == 2);
        uint256 priorSupply = _supply(expected);
        for (uint256 leg; leg < 2; ++leg) {
            assert(received[leg] == _principal(opened, leg));
            assert(assets[leg].balanceOf(actors[owner]) == balanceBefore[leg] + received[leg]);
            _creditRevenue(expected, leg, _cap(leg, priorSupply) - _cap(leg, priorSupply - fee));
        }
        expected.loans[id] = opened;
        expected.balances[owner] -= fee;
        _assertState(expected);
    }

    function _creditRevenue(Expected memory expected, uint256 leg, uint256 gross) private pure {
        uint256 holder = gross * 4500 / 10_000;
        expected.fees[leg] += gross - holder;
        expected.routedRewards[leg] += holder;
    }

    function _reachRecoveryBoundary() private {
        uint256 boundary = MATURE + 2 hours;
        vm.warp(boundary);
        _mustFail(
            actors[PAYER],
            address(host),
            abi.encodeCall(credit.recover, (1)),
            abi.encodeWithSelector(LendingFacet.LoanNotRecoverable.selector, 1, boundary)
        );
        vm.warp(boundary + 1);
    }

    function _close(Expected memory expected, uint256 id, bool recovery) private {
        Loan memory closed = expected.loans[id];
        uint256[2] memory balanceBefore = _assetBalances(actors[PAYER]);
        uint256 priorSupply = _supply(expected);
        vm.prank(actors[PAYER]);
        if (recovery) {
            credit.recover(id);
            expected.balances[closed.owner] -= closed.debt + closed.penalty;
        } else {
            credit.repay(id);
        }
        for (uint256 leg; leg < 2; ++leg) {
            uint256 principal = _principal(closed, leg);
            uint256 payerBalance = assets[leg].balanceOf(actors[PAYER]);
            if (recovery) {
                uint256 penalty = _cap(leg, priorSupply) - _cap(leg, _supply(expected)) - principal;
                uint256 bounty = penalty / 5;
                assert(payerBalance == balanceBefore[leg] + bounty);
                _creditRevenue(expected, leg, penalty - bounty);
            } else {
                assert(payerBalance + principal == balanceBefore[leg]);
            }
        }
        delete expected.loans[id];
        bytes memory missing = abi.encodeWithSelector(LibLoanSettlement.LoanNotFound.selector, id);
        _mustFail(actors[PAYER], address(host), abi.encodeCall(credit.repay, (id)), missing);
        _mustFail(actors[PAYER], address(host), abi.encodeCall(credit.recover, (id)), missing);
        _assertState(expected);
    }

    function _redeem(Expected memory expected) private {
        uint256 priorSupply = _supply(expected);
        uint256 first = _cap(0, priorSupply) - _cap(0, priorSupply - 11);
        uint256 second = expected.impaired ? 0 : _cap(1, priorSupply) - _cap(1, priorSupply - 11);
        bytes4 selector = expected.impaired ? host.redeemImpaired.selector : host.redeem.selector;
        bytes32 before = _snapshot();
        _mustFail(
            actors[BORROWER],
            address(host),
            abi.encodeWithSelector(selector, 0, 11, actors[BORROWER], _packed(first, second + 1)),
            abi.encodeWithSelector(
                BasketRedemptionFacet.MinimumOutputNotMet.selector, address(assets[1]), second, second + 1
            )
        );
        assert(_snapshot() == before);

        uint256[2] memory balanceBefore = _assetBalances(actors[BORROWER]);
        vm.prank(actors[BORROWER]);
        uint256[] memory actual = expected.impaired
            ? host.redeemImpaired(0, 11, actors[BORROWER], _packed(first, second))
            : host.redeem(0, 11, actors[BORROWER], _packed(first, second));
        assert(actual.length == 2 && actual[0] == first && actual[1] == second);
        assert(assets[0].balanceOf(actors[BORROWER]) == balanceBefore[0] + first);
        assert(assets[1].balanceOf(actors[BORROWER]) == balanceBefore[1] + second);
        expected.balances[BORROWER] -= 11;
        _assertState(expected);
        if (expected.impaired) {
            uint256 lost = _cap(1, priorSupply) - _cap(1, _supply(expected));
            assert(lost > 0 && _account(1).vault == expected.retainedImpairedVault);
        }
    }

    function _assertState(Expected memory expected) private view {
        assert(shares.totalSupply() == _supply(expected));
        assert(ledger.effectiveEligibleShares() == _supply(expected) - expected.pending[PAYER]);
        uint256[3] memory locks;
        uint256[2] memory principal;
        for (uint256 id; id < 3; ++id) {
            Loan memory current = expected.loans[id];
            _assertLoan(id, current);
            locks[current.owner] += current.collateral;
            principal[0] += _principal(current, 0);
            principal[1] += _principal(current, 1);
        }
        for (uint256 i; i < 3; ++i) {
            address actor = actors[i];
            assert(shares.balanceOf(actor) == expected.balances[i] && shares.lockedBalanceOf(actor) == locks[i]);
            assert(shares.spendableBalanceOf(actor) + locks[i] == expected.balances[i]);
            (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(actor);
            assert(eligible + pending == expected.balances[i] && pending == expected.pending[i]);
            for (uint256 leg; leg < 2; ++leg) {
                uint256 initial = openingShares[i] * (leg + 1);
                uint256 earned = ledger.earned(actor, address(assets[leg]));
                assert(earned >= initial && earned <= initial + expected.routedRewards[leg]);
            }
        }
        for (uint256 leg; leg < 2; ++leg) {
            _assertAccount(expected, leg, principal[leg]);
        }
    }

    function _assertLoan(uint256 id, Loan memory expected) private view {
        if (expected.collateral == 0) {
            LibLending.Loan memory cleared;
            assert(host.loanStorageDigest(id) == keccak256(abi.encode(cleared, uint256(0), uint256(0))));
            return;
        }
        IStaticsLending.LoanView memory actual = credit.loan(id);
        assert(actual.borrower == actors[expected.owner] && actual.basketId == 0);
        assert(actual.collateralShares == expected.collateral && actual.feeShares == expected.fee);
        assert(actual.debtShares == expected.debt && actual.penaltyShares == expected.penalty);
        assert(uint256(actual.maturity) == expected.maturity);
        for (uint256 leg; leg < 2; ++leg) {
            assert(actual.assets[leg] == address(assets[leg]) && actual.principals[leg] == _principal(expected, leg));
        }
    }

    function _assertAccount(Expected memory expected, uint256 leg, uint256 principal) private view {
        CreditFVAsset asset = assets[leg];
        CustodyState memory state = _account(leg);
        assert(credit.outstandingPrincipal(0, address(asset)) == principal);
        if (expected.impaired && leg == 1) assert(state.vault == expected.retainedImpairedVault);
        else assert(state.vault + principal == _cap(leg, _supply(expected)));
        assert(state.vault == state.backing && state.fees == expected.fees[leg] && state.treasury == state.fees);
        assert(state.rewards == _reward(leg) + expected.routedRewards[leg]);
        assert(state.reserved == state.backing + state.fees + state.rewards);
        uint256 physical = asset.balanceOf(address(host));
        assert(state.reserved + _donation(leg) == physical);
        uint256 outside = asset.balanceOf(address(this));
        for (uint256 i; i < 3; ++i) {
            outside += asset.balanceOf(actors[i]);
        }
        assert(physical + outside == 10_000);
    }

    function _account(uint256 leg) private view returns (CustodyState memory state) {
        (state.vault, state.backing, state.fees, state.rewards, state.treasury, state.reserved) =
            host.accounting(address(assets[leg]));
    }

    function _snapshot() private view returns (bytes32 digest) {
        digest = keccak256(abi.encode(shares.totalSupply(), ledger.effectiveEligibleShares()));
        for (uint256 i; i < 3; ++i) {
            address actor = actors[i];
            digest = keccak256(abi.encode(digest, host.loanStorageDigest(i), _walletDigest(actor)));
        }
        for (uint256 leg; leg < 2; ++leg) {
            digest = keccak256(abi.encode(digest, _legDigest(leg)));
        }
    }

    function _walletDigest(address actor) private view returns (bytes32) {
        (uint256 eligible, uint256 pending, uint40 start, uint40 at) = ledger.walletEligibility(actor);
        return
            keccak256(abi.encode(shares.balanceOf(actor), shares.lockedBalanceOf(actor), eligible, pending, start, at));
    }

    function _legDigest(uint256 leg) private view returns (bytes32 digest) {
        CreditFVAsset asset = assets[leg];
        address currency = address(asset);
        digest = keccak256(
            abi.encode(_account(leg), credit.outstandingPrincipal(0, currency), asset.balanceOf(address(host)))
        );
        (uint256 index, uint256 remainder, uint256 indexedAmount, uint256 assigned) = ledger.rewardIndexState(currency);
        digest = keccak256(abi.encode(digest, index, remainder, indexedAmount, assigned, ledger.treasuryDust(currency)));
        for (uint256 i; i < 3; ++i) {
            address actor = actors[i];
            digest = keccak256(
                abi.encode(
                    digest,
                    asset.balanceOf(actor),
                    asset.allowance(actor, address(host)),
                    ledger.earned(actor, currency)
                )
            );
        }
    }

    function _mustFail(address caller, address target, bytes memory data, bytes memory expected) private {
        vm.prank(caller);
        (bool ok, bytes memory failure) = target.call(data);
        assert(!ok && keccak256(failure) == keccak256(expected));
    }

    function _spendableError(uint256 request, uint256 available) private view returns (bytes memory) {
        return abi.encodeWithSelector(
            StaticsBasketToken.InsufficientSpendableBalance.selector, actors[BORROWER], request, available
        );
    }

    function _assetBalances(address actor) private view returns (uint256[2] memory) {
        return [assets[0].balanceOf(actor), assets[1].balanceOf(actor)];
    }

    function _supply(Expected memory expected) private pure returns (uint256) {
        return expected.balances[0] + expected.balances[1] + expected.balances[2];
    }

    function _cap(uint256 leg, uint256 supply) private pure returns (uint256) {
        return leg == 0 ? (13 * supply + 3) / 4 : (11 * supply + 1) / 2;
    }

    function _principal(Loan memory loan, uint256 leg) private pure returns (uint256) {
        return leg == 0 ? 13 * loan.debt / 4 : 11 * loan.debt / 2;
    }

    function _reward(uint256 leg) private pure returns (uint256) {
        return 700 * (leg + 1);
    }

    function _donation(uint256 leg) private pure returns (uint256) {
        return 7 + 4 * leg;
    }

    function _packed(uint256 first, uint256 second) private pure returns (bytes memory) {
        if (first <= 255 && second <= 255) return abi.encodePacked(bytes1(0x01), uint8(first), uint8(second));
        return abi.encodePacked(bytes1(0x02), uint16(first), uint16(second));
    }
}
