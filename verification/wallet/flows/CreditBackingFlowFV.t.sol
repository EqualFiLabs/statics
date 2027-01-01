// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {BasketImpairmentTestBase} from "../helpers/BasketImpairmentTestBase.sol";

contract CreditBackingFlowFV is BasketImpairmentTestBase {
    address private other;
    StaticsBasketToken private shares;
    IStaticsBasketRewardLedger private ledger;
    uint256[3] private loanIds;
    IStaticsLending.LoanView[3] private opened;
    uint256[3] private loanLocks;
    uint256[3][2] private earnedBefore;
    uint256[2] private reservesBefore;
    uint256[2] private bundle;
    uint256 private passiveId;
    uint256[2] private passiveBacking;
    uint256[2] private passivePoolReserve;

    struct Residual {
        uint256 vault;
        uint256 reserved;
        uint256 physical;
        uint256 fees;
        uint256 receiverBalance;
    }

    struct PayoutState {
        uint256 borrowerBalance;
        uint256 callerBalance;
        uint256 treasuryBalance;
        uint256 physical;
        uint256 reserved;
        uint256 backing;
        uint256 fees;
        uint256 holderRewards;
    }

    function setUp() public override {
        super.setUp();
        shares = StaticsBasketToken(token);
        ledger = shares.rewardLedger();
        other = makeAddr("independent credit owner");
        uint256[] memory amounts = baskets.basket(id).bundleAmounts;
        bundle = [amounts[0], amounts[1]];
        (passiveId,) = _createDefaultBasket(0, 0);
        _mintTestShares(passiveId, 4 ether);
        assertNotEq(passiveId, id);
        for (uint256 leg; leg < 2; ++leg) {
            address currency = address(_asset(leg));
            passiveBacking[leg] = baskets.vaultBalance(passiveId, currency);
            passivePoolReserve[leg] = _polReserve(passiveId, currency);
            assertGt(passiveBacking[leg], 0);
        }
        basketAdmin.setBasketDistributor(id, bob, true);
        _mintHolder(bob, 8 ether);
        _mintHolder(other, 6 ether);
        _fundAndApprove(alice, 100 ether, 100 ether);
        vm.warp(block.timestamp + 25 hours);

        uint256 eligible = ledger.effectiveEligibleShares();
        for (uint256 leg; leg < 2; ++leg) {
            address currency = address(_asset(leg));
            vm.prank(alice);
            reservesBefore[leg] = holderRewards.fundBasketHolderRewards(id, currency, eligible * (leg + 1));
            for (uint256 i; i < 3; ++i) {
                earnedBefore[leg][i] = ledger.earned(_actor(i), currency);
                assertGt(earnedBefore[leg][i], 0);
            }
        }
        _open(0, alice, 2 ether);
        _open(1, alice, 3 ether);
        _open(2, other, 2 ether);
        _reconcile(7, false);
    }

    function test_RepayThenRecoverWithHealthyRedemption() public {
        _extendAfterLateFailure();
        _repay(0, false);
        _reconcile(6, false);
        _payoutsWhileCreditLive();

        uint256 spendable = shares.spendableBalanceOf(alice);
        vm.startPrank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                StaticsBasketToken.InsufficientSpendableBalance.selector, alice, spendable + 1, spendable
            )
        );
        shares.transfer(bob, spendable + 1);
        assertTrue(shares.transfer(bob, 1 ether));
        vm.stopPrank();
        _redeem(1 ether, false);
        _reconcile(6, false);

        _recover(1, false);
        _reconcile(4, false);
        assertEq(shares.lockedBalanceOf(alice), 0);
    }

    function test_RecoverThenRepayWithImpairedRedemption() public {
        Residual memory residual = _residual();
        _impair();
        _recover(1, true);
        _assertResidual(residual);
        _reconcile(5, true);

        uint256 supply = shares.totalSupply();
        _redeem(1 ether, true);
        assertEq(_backing(1, supply) - _backing(1, shares.totalSupply()), 5 ether);
        _assertResidual(residual);
        _reconcile(5, true);

        _repay(0, true);
        _assertResidual(residual);
        _reconcile(4, true);

        bad.setFailures(false, false);
        assertEq(bad.balanceOf(address(diamond)), residual.physical);
        assertGe(residual.physical, custody.globalReservedByToken(address(bad)));
        assertEq(bad.balanceOf(alice), residual.receiverBalance);
        assertEq(shares.lockedBalanceOf(alice), 0);
    }

    function _mintHolder(address owner, uint256 amount) private {
        uint256[] memory maximum = baskets.quoteMint(id, amount);
        _fundAndApprove(owner, maximum[0] + 100 ether, maximum[1] + 100 ether);
        vm.prank(owner);
        baskets.mint(id, amount, owner, LibPackedAmounts.pack(maximum));
    }

    function _open(uint256 index, address owner, uint256 amount) private {
        uint256 supply = shares.totalSupply();
        uint256[] memory gross = new uint256[](2);
        gross[0] = _backing(0, amount * 9500 / 10_000);
        gross[1] = _backing(1, amount * 9500 / 10_000);
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(id, false, 0, LibPackedAmounts.pack(gross), shares.balanceOf(owner), "");
        vm.prank(owner);
        (uint256 loanId, uint256[] memory net) = lending.borrow(draw, owner);
        loanIds[index] = loanId;
        loanLocks[index] = amount;
        opened[index] = lending.loan(loanId);
        assertEq(opened[index].principals, gross);
        assertGt(shares.spendableBalanceOf(owner), 0);
        assertEq(shares.totalSupply(), supply);
        for (uint256 leg; leg < 2; ++leg) {
            uint256 fee = (gross[leg] + 99) / 100;
            assertEq(gross[leg], net[leg] + fee);
            _recordCreditRevenue(leg, fee);
        }
    }

    function _recordCreditRevenue(uint256 leg, uint256 gross) private {
        address currency = address(_asset(leg));
        uint256 allocated = gross * 4500 / 10_000;
        reservesBefore[leg] += allocated;
        assertEq(holderRewards.basketHolderRewardReserve(id, currency), reservesBefore[leg]);
        for (uint256 i; i < 3; ++i) {
            uint256 earned = ledger.earned(_actor(i), currency);
            assertGe(earned, earnedBefore[leg][i]);
            assertLe(earned, earnedBefore[leg][i] + allocated + 1);
            earnedBefore[leg][i] = earned;
        }
    }

    function _extendAfterLateFailure() private {
        uint256 loanId = loanIds[0];
        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        assertGt(fees[1], 0);
        bytes memory valid = LibPackedAmounts.pack(fees);
        fees[1] -= 1;
        bytes memory shortSecond = LibPackedAmounts.pack(fees);
        vm.startPrank(alice);
        assetA.approve(address(diamond), fees[0]);
        bad.approve(address(diamond), fees[1] + 1);
        vm.stopPrank();
        bytes32 before = _state();
        vm.expectRevert(
            abi.encodeWithSelector(
                LibLoanSettlement.InexactLoanPayment.selector, address(bad), fees[1] + 1, fees[1]
            )
        );
        vm.prank(alice);
        lending.extend(loanId, shortSecond);
        assertEq(_state(), before);

        vm.prank(alice);
        uint256[] memory received = lending.extend(loanId, valid);
        assertEq(received[0], fees[0]);
        assertEq(received[1], fees[1] + 1);
        opened[0].maturity += 30 days;
        opened[0].recoverableAt += 30 days;
        _recordCreditRevenue(0, received[0]);
        _recordCreditRevenue(1, received[1]);
        _reconcile(7, false);
    }

    function _repay(uint256 index, bool impaired) private {
        uint256 beforeA = assetA.balanceOf(bob);
        uint256 beforeB = impaired ? 0 : bad.balanceOf(bob);
        uint256 supply = shares.totalSupply();
        uint256[] memory payment = new uint256[](2);
        payment[0] = opened[index].principals[0];
        payment[1] = impaired ? 0 : opened[index].principals[1];
        bytes memory packed = LibPackedAmounts.pack(payment);
        vm.prank(bob);
        lending.repay(loanIds[index], packed);
        assertEq(assetA.balanceOf(bob) + opened[index].principals[0], beforeA);
        if (!impaired) assertEq(bad.balanceOf(bob) + opened[index].principals[1], beforeB);
        assertEq(shares.totalSupply(), supply);
        _assertTerminal(loanIds[index]);
    }

    function _payoutsWhileCreditLive() private {
        address currency = address(assetA);
        bytes32 otherLeg = _legState(bad);
        PayoutState memory initial = _payoutState();
        uint256 reward = earnedBefore[0][0];
        assertGt(reward, 0);
        vm.prank(bob);
        assertEq(holderRewards.claimBasketHolderRewardFor(id, alice, currency), reward);

        PayoutState memory claimed = _payoutState();
        assertEq(claimed.borrowerBalance, initial.borrowerBalance + reward);
        assertEq(claimed.callerBalance, initial.callerBalance);
        assertEq(claimed.treasuryBalance, initial.treasuryBalance);
        assertEq(claimed.physical + reward, initial.physical);
        assertEq(claimed.reserved + reward, initial.reserved);
        assertEq(claimed.holderRewards + reward, initial.holderRewards);
        assertEq(claimed.backing, initial.backing);
        assertEq(claimed.fees, initial.fees);
        assertGt(claimed.holderRewards, 0);
        earnedBefore[0][0] = 0;
        reservesBefore[0] -= reward;
        _reconcile(6, false);
        assertEq(_legState(bad), otherLeg);

        uint256 fee = globalRewards.treasuryAccrued(currency);
        assertGt(fee, 0);
        vm.prank(bob);
        assertEq(globalRewards.distributeTreasuryFees(currency), fee);

        PayoutState memory distributed = _payoutState();
        assertEq(distributed.borrowerBalance, claimed.borrowerBalance);
        assertEq(distributed.callerBalance, claimed.callerBalance);
        assertEq(distributed.treasuryBalance, claimed.treasuryBalance + fee);
        assertEq(distributed.physical + fee, claimed.physical);
        assertEq(distributed.reserved + fee, claimed.reserved);
        assertEq(distributed.fees + fee, claimed.fees);
        assertEq(distributed.backing, claimed.backing);
        assertEq(distributed.holderRewards, claimed.holderRewards);
        assertEq(globalRewards.treasuryAccrued(currency), 0);

        vm.startPrank(bob);
        assertEq(holderRewards.claimBasketHolderRewardFor(id, alice, currency), 0);
        assertEq(globalRewards.distributeTreasuryFees(currency), 0);
        vm.stopPrank();
        assertEq(keccak256(abi.encode(_payoutState())), keccak256(abi.encode(distributed)));
        _reconcile(6, false);
        assertEq(_legState(bad), otherLeg);
    }

    function _payoutState() private view returns (PayoutState memory current) {
        address currency = address(assetA);
        current.borrowerBalance = assetA.balanceOf(alice);
        current.callerBalance = assetA.balanceOf(bob);
        current.treasuryBalance = assetA.balanceOf(treasury);
        current.physical = assetA.balanceOf(address(diamond));
        current.reserved = custody.globalReservedByToken(currency);
        current.backing = custody.reservedByAccount(custody.basketCustodyAccount(id), currency);
        current.fees = custody.reservedByAccount(custody.feeCustodyAccount(), currency);
        current.holderRewards = holderRewards.basketHolderRewardReserve(id, currency);
    }

    function _recover(uint256 index, bool impaired) private {
        uint256 loanId = loanIds[index];
        uint256 deadline = uint256(opened[index].maturity) + lending.recoveryGracePeriod();
        vm.warp(deadline);
        vm.expectRevert(abi.encodeWithSelector(LibLoanRecovery.LoanNotRecoverable.selector, loanId, deadline));
        vm.prank(bob);
        lending.recover(loanId);
        vm.warp(deadline + 1);

        uint256 supply = shares.totalSupply();
        uint256 burned = loanLocks[index] * 9975 / 10_000;
        uint256 penaltyA = _backing(0, supply) - _backing(0, supply - burned) - opened[index].principals[0];
        uint256 bountyA = penaltyA / 5;
        uint256 priorA = assetA.balanceOf(bob);
        uint256 priorB = impaired ? 0 : bad.balanceOf(bob);
        vm.prank(bob);
        lending.recover(loanId);
        assertEq(shares.totalSupply(), supply - burned);
        assertGt(bountyA, 0);
        assertEq(assetA.balanceOf(bob), priorA + bountyA);
        _recordCreditRevenue(0, penaltyA - bountyA);
        if (!impaired) {
            uint256 penaltyB = _backing(1, supply) - _backing(1, supply - burned) - opened[index].principals[1];
            uint256 bountyB = penaltyB / 5;
            assertEq(bad.balanceOf(bob), priorB + bountyB);
            _recordCreditRevenue(1, penaltyB - bountyB);
        }
        _assertTerminal(loanId);
    }

    function _redeem(uint256 amount, bool impaired) private {
        uint256 supply = shares.totalSupply();
        uint256 beforeA = assetA.balanceOf(alice);
        uint256 beforeB = impaired ? 0 : bad.balanceOf(alice);
        uint256[] memory minimums = new uint256[](2);
        minimums[0] = _backing(0, supply) - _backing(0, supply - amount);
        if (impaired) {
            minimums[1] = 1;
            bytes memory wrong = LibPackedAmounts.pack(minimums);
            vm.expectRevert(
                abi.encodeWithSelector(BasketRedemptionFacet.MinimumOutputNotMet.selector, address(bad), 0, 1)
            );
            vm.prank(alice);
            impairment.redeemImpaired(id, amount, alice, wrong);
            minimums[1] = 0;
        } else {
            minimums[1] = _backing(1, supply) - _backing(1, supply - amount);
        }
        bytes memory packed = LibPackedAmounts.pack(minimums);
        vm.prank(alice);
        uint256[] memory paid =
            impaired ? impairment.redeemImpaired(id, amount, alice, packed) : baskets.redeem(id, amount, alice, packed);
        assertEq(paid, minimums);
        assertEq(shares.totalSupply(), supply - amount);
        assertEq(assetA.balanceOf(alice), beforeA + minimums[0]);
        if (!impaired) assertEq(bad.balanceOf(alice), beforeB + minimums[1]);
    }

    function _assertTerminal(uint256 loanId) private {
        bytes memory errorData = abi.encodeWithSelector(LibLending.LoanNotFound.selector, loanId);
        vm.expectRevert(errorData);
        lending.repay(loanId, hex"010100");
        vm.expectRevert(errorData);
        lending.recover(loanId);
    }

    function _reconcile(uint256 live, bool impaired) private view {
        uint256[3] memory locks;
        uint256[2] memory principal;
        for (uint256 i; i < 3; ++i) {
            if (live & (1 << i) == 0) continue;
            IStaticsLending.LoanView memory loan = lending.loan(loanIds[i]);
            IStaticsLending.LoanView memory original = opened[i];
            assertEq(loan.borrower, original.borrower);
            assertEq(loan.basketId, original.basketId);
            assertEq(loan.maturity, original.maturity);
            assertEq(loan.principals[0], original.principals[0]);
            assertEq(loan.principals[1], impaired ? 0 : original.principals[1]);
            assertEq(loan.impairedPrincipals[1], impaired ? original.principals[1] : 0);
            locks[i < 2 ? 0 : 2] += loanLocks[i];
            principal[0] += loan.principals[0];
            principal[1] += loan.principals[1];
        }
        uint256 weight;
        for (uint256 i; i < 3; ++i) {
            address holder = _actor(i);
            assertEq(shares.lockedBalanceOf(holder), locks[i]);
            assertEq(shares.spendableBalanceOf(holder) + locks[i], shares.balanceOf(holder));
            (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(holder);
            assertEq(eligible + pending, shares.balanceOf(holder));
            weight += eligible;
        }
        assertEq(ledger.effectiveEligibleShares(), weight);
        for (uint256 leg; leg < 2; ++leg) {
            _reconcileLeg(leg, principal[leg], impaired && leg == 1);
        }
    }

    function _reconcileLeg(uint256 leg, uint256 principal, bool impaired) private view {
        IERC20 asset = _asset(leg);
        address currency = address(asset);
        assertEq(lending.outstandingPrincipal(id, currency), principal);
        uint256 vault = baskets.vaultBalance(id, currency);
        uint256 reserved = custody.globalReservedByToken(currency);
        assertEq(reserved, _reservationSum(leg, vault));
        if (!impaired) {
            assertEq(vault + principal, _backing(leg, shares.totalSupply()));
            assertGe(asset.balanceOf(address(diamond)), reserved);
        }
        for (uint256 i; i < 3; ++i) {
            assertEq(ledger.earned(_actor(i), currency), earnedBefore[leg][i]);
        }
    }

    function _reservationSum(uint256 leg, uint256 vault) private view returns (uint256) {
        address currency = address(_asset(leg));
        assertEq(custody.reservedByAccount(custody.basketCustodyAccount(id), currency), vault);
        assertEq(baskets.vaultBalance(passiveId, currency), passiveBacking[leg]);
        assertEq(custody.reservedByAccount(custody.basketCustodyAccount(passiveId), currency), passiveBacking[leg]);
        uint256 passiveRewards = holderRewards.basketHolderRewardReserve(passiveId, currency);
        uint256 passivePol = _polReserve(passiveId, currency);
        assertEq(passiveRewards, 0);
        assertEq(passivePol, passivePoolReserve[leg]);
        uint256 activeRewards = holderRewards.basketHolderRewardReserve(id, currency);
        assertEq(activeRewards, reservesBefore[leg]);
        return vault + passiveBacking[leg] + activeRewards + passiveRewards + passivePol + _polReserve(id, currency)
            + custody.reservedByAccount(custody.feeCustodyAccount(), currency);
    }

    function _polReserve(uint256 basketId, address currency) private view returns (uint256) {
        PoolId poolId = basketLiquidity.canonicalPool(basketId, currency).poolId;
        return custody.reservedByAccount(custody.protocolPolCustodyAccount(PoolId.unwrap(poolId)), currency);
    }

    function _residual() private view returns (Residual memory) {
        address currency = address(bad);
        return Residual(
            baskets.vaultBalance(id, currency),
            custody.globalReservedByToken(currency),
            bad.balanceOf(address(diamond)),
            globalRewards.treasuryAccrued(currency),
            bad.balanceOf(alice)
        );
    }

    function _assertResidual(Residual memory residual) private view {
        address currency = address(bad);
        assertEq(baskets.vaultBalance(id, currency), residual.vault);
        assertEq(custody.globalReservedByToken(currency), residual.reserved);
        assertEq(globalRewards.treasuryAccrued(currency), residual.fees);
    }

    function _state() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                shares.totalSupply(),
                shares.lockedBalanceOf(alice),
                shares.lockedBalanceOf(other),
                ledger.effectiveEligibleShares(),
                lending.loan(loanIds[0]),
                lending.loan(loanIds[1]),
                lending.loan(loanIds[2]),
                _legState(assetA),
                _legState(bad)
            )
        );
    }

    function _legState(IERC20 asset) private view returns (bytes32) {
        address currency = address(asset);
        return keccak256(
            abi.encode(
                asset.balanceOf(alice),
                asset.allowance(alice, address(diamond)),
                asset.balanceOf(address(diamond)),
                custody.globalReservedByToken(currency),
                globalRewards.treasuryAccrued(currency),
                baskets.vaultBalance(id, currency),
                lending.outstandingPrincipal(id, currency),
                holderRewards.basketHolderRewardReserve(id, currency),
                ledger.earned(alice, currency)
            )
        );
    }

    function _actor(uint256 i) private view returns (address) {
        return i == 0 ? alice : (i == 1 ? bob : other);
    }

    function _asset(uint256 leg) private view returns (IERC20) {
        return leg == 0 ? IERC20(address(assetA)) : IERC20(address(bad));
    }

    function _backing(uint256 leg, uint256 supply) private view returns (uint256) {
        return Math.mulDiv(bundle[leg], supply, 1 ether, Math.Rounding.Ceil);
    }
}
