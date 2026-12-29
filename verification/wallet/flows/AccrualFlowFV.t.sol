// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract AccrualFlowFV is StaticsTestBase {
    uint256 private constant RAY = 1e27;
    uint256 private constant MAX = type(uint256).max;

    address private currency;
    uint256 private basketId;
    Token private shares;
    Ledger private ledger;
    uint256 private funded;
    uint256 private paid;
    uint256 private routed;
    uint256 private distributed;

    function setUp() public override {
        vm.warp(100 hours);
        super.setUp();
        currency = address(assetA);
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        IStaticsBasket.PoolLaunchParams[] memory pools = _defaultPoolLaunchParams(2);
        for (uint256 i; i < pools.length; ++i) {
            pools[i].pairedAssetAmount = 0;
            pools[i].activateManagedPol = false;
        }
        uint256 fee = basketAdmin.creationFee();
        address token;
        vm.prank(alice);
        (basketId, token) = baskets.createBasket{value: fee}(params, pools, new uint256[](2), type(uint256).max);
        shares = Token(token);
        ledger = Ledger(address(shares.rewardLedger()));
        basketAdmin.setBasketDistributor(basketId, bob, true);
        _assertCustody();
    }

    function test_EagerAndDeferredActivationAcrossIdleAndSlotReuse() public {
        _mint(alice, 3);
        vm.warp(124 hours);
        _fund(6, 0);
        vm.warp(125 hours);
        _mint(bob, 2);
        vm.warp(126 hours);
        _mint(alice, 2);
        _redeem(alice, 3);
        _mint(alice, 1);
        _assertWallet(alice, 2, 1);
        _assertWallet(bob, 0, 2);
        assertEq(ledger.effectiveEligibleShares(), 2);
        _fund(4, 0);

        uint256 checkpoint = vm.snapshotState();
        _finishActivation(true);
        assertTrue(vm.revertToStateAndDelete(checkpoint));
        _finishActivation(false);
    }

    function _finishActivation(bool eager) private {
        uint256 alreadyPaid;
        if (eager) {
            vm.warp(149 hours);
            _claim(bob, 0);
            assertEq(ledger.effectiveEligibleShares(), 4);
            vm.warp(150 hours);
            alreadyPaid = 10;
            _claim(alice, alreadyPaid);
        }
        vm.warp(1000 hours);
        assertEq(ledger.effectiveEligibleShares(), 5);
        _assertWallet(alice, 3, 0);
        _assertWallet(bob, 2, 0);
        vm.startPrank(bob);
        assertTrue(shares.transfer(alice, 0));
        assertTrue(shares.transfer(bob, 1));
        vm.stopPrank();
        assertEq(ledger.effectiveEligibleShares(), 5);
        assertEq(ledger.earned(alice, currency) + alreadyPaid, 10);
        assertEq(ledger.earned(bob, currency), 0);

        _mint(bob, 1);
        _assertWallet(bob, 2, 1);
        (,,, uint40 activation) = ledger.walletEligibility(bob);
        assertEq(activation, 1024 hours);
        _fund(10, 0);
        vm.warp(1024 hours - 1);
        assertEq(ledger.effectiveEligibleShares(), 5);
        assertEq(ledger.earned(bob, currency), 4);
        vm.warp(1024 hours);
        assertEq(ledger.effectiveEligibleShares(), 6);
        _fund(12, 0);
        _claim(alice, 22 - alreadyPaid);
        _claim(bob, 10);
        _redeem(alice, 3);
        _redeem(bob, 3);
        _routeDust(0);
        _assertClosed();
    }

    function test_MovesWholeCarryToTreasuryOnDenominatorChanges() public {
        _mint(alice, 2 * RAY);
        vm.warp(124 hours);
        _fund(3, 0);
        _mint(bob, 2 * RAY);
        assertEq(ledger.earned(alice, currency), 2);
        assertEq(ledger.earned(bob, currency), 0);

        vm.warp(148 hours);
        assertEq(ledger.effectiveEligibleShares(), 4 * RAY);
        _fund(5, 1);
        _claim(alice, 4);
        _claim(bob, 2);
        _redeem(alice, 2 * RAY);
        assertEq(ledger.effectiveEligibleShares(), 2 * RAY);
        assertEq(ledger.treasuryDust(currency), 1);
        _routeDust(1);
        _redeem(bob, 2 * RAY);
        _routeDust(0);
        _distribute(2);
        _assertClosed();
    }

    function test_ClosedPeriodDustAndRestartDoNotReviveFractions() public {
        _mint(alice, 1);
        _mint(bob, 2);
        vm.warp(124 hours);
        _fund(5, 0);
        _claim(alice, 1);
        _redeem(alice, 1);
        _redeem(bob, 2);
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(ledger.treasuryDust(currency), 1);
        assertEq(ledger.earned(bob, currency), 3);
        _routeDust(1);

        _mint(alice, 1);
        _mint(bob, 1);
        vm.warp(148 hours);
        _fund(1, 0);
        _claim(alice, 0);
        _claim(bob, 3);
        _fund(1, 0);
        _claim(alice, 1);
        _claim(bob, 1);
        _redeem(alice, 1);
        _redeem(bob, 1);
        _routeDust(0);
        _distribute(1);
        _assertClosed();
    }

    function test_SaturationAfterPendingActivationPreservesClaimsAndExit() public {
        _mint(alice, 3);
        vm.warp(124 hours);
        uint256 prefix = MAX / RAY - 1;
        uint256 initial = 3 * prefix + 1;
        _fund(initial, 0);
        _mint(bob, 1);
        _assertWallet(bob, 0, 1);
        vm.warp(148 hours);
        assertEq(ledger.effectiveEligibleShares(), 4);

        uint256 index = prefix * RAY + RAY / 3;
        uint256 capacity = (MAX - index) / (RAY / 4);
        assertGt(capacity, 0);
        assertTrue(ledger.canAccrueReserved(currency, capacity - 1));
        assertTrue(ledger.canAccrueReserved(currency, capacity));
        _rejectFunding(capacity + 1);
        _fund(capacity, 0);
        _rejectFunding(1);

        _claim(alice, initial - 1 + (3 * capacity + 3) / 4);
        _redeem(alice, 3);
        _redeem(bob, 1);
        _routeDust(1);
        _claim(bob, capacity / 4);
        _distribute(1);
        _assertClosed();
    }

    function _fund(uint256 amount, uint256 expectedDust) private {
        assetA.mint(address(this), amount);
        assetA.approve(address(diamond), amount);
        uint256 before = assetA.balanceOf(address(this));
        assertEq(holderRewards.fundBasketHolderRewards(basketId, currency, amount), amount);
        assertEq(before - assetA.balanceOf(address(this)), amount);
        funded += amount;
        routed += expectedDust;
        _assertCustody();
    }

    function _rejectFunding(uint256 amount) private {
        assertFalse(ledger.canAccrueReserved(currency, amount));
        assetA.mint(address(this), amount);
        assetA.approve(address(diamond), amount);
        uint256 funder = assetA.balanceOf(address(this));
        bytes32 before = _bookDigest();
        vm.expectRevert(abi.encodeWithSelector(Ledger.RewardCapacityExceeded.selector, currency));
        holderRewards.fundBasketHolderRewards(basketId, currency, amount);
        assertEq(assetA.balanceOf(address(this)), funder);
        assertEq(assetA.allowance(address(this), address(diamond)), amount);
        assertEq(_bookDigest(), before);
        _assertCustody();
    }

    function _claim(address holder, uint256 amount) private {
        uint256 before = assetA.balanceOf(holder);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, holder, currency), amount);
        assertEq(assetA.balanceOf(holder) - before, amount);
        paid += amount;
        _assertCustody();
    }

    function _routeDust(uint256 amount) private {
        uint256 physical = assetA.balanceOf(address(diamond));
        assertEq(holderRewards.syncBasketHolderRewardDust(basketId, currency), amount);
        assertEq(assetA.balanceOf(address(diamond)), physical);
        routed += amount;
        _assertCustody();
    }

    function _distribute(uint256 amount) private {
        uint256 before = assetA.balanceOf(treasury);
        assertEq(globalRewards.distributeTreasuryFees(currency), amount);
        assertEq(assetA.balanceOf(treasury) - before, amount);
        distributed += amount;
        _assertCustody();
    }

    function _mint(address holder, uint256 amount) private {
        uint256[] memory inputs = baskets.quoteMint(basketId, amount);
        _fundAndApprove(holder, inputs[0], inputs[1]);
        uint256 before = shares.balanceOf(holder);
        vm.prank(holder);
        baskets.mint(basketId, amount, holder, LibPackedAmounts.pack(inputs));
        assertEq(shares.balanceOf(holder) - before, amount);
        _assertCustody();
    }

    function _redeem(address holder, uint256 amount) private {
        uint256[] memory outputs = baskets.quoteRedeem(basketId, amount);
        uint256 beforeA = assetA.balanceOf(holder);
        uint256 beforeB = assetB.balanceOf(holder);
        uint256 sharesBefore = shares.balanceOf(holder);
        vm.prank(holder);
        baskets.redeem(basketId, amount, holder, LibPackedAmounts.pack(outputs));
        assertEq(assetA.balanceOf(holder) - beforeA, 2 * amount);
        assertEq(assetB.balanceOf(holder) - beforeB, 5 * amount);
        assertEq(sharesBefore - shares.balanceOf(holder), amount);
        _assertCustody();
    }

    function _assertWallet(address holder, uint256 mature, uint256 pending) private view {
        (uint256 effective, uint256 warming,,) = ledger.walletEligibility(holder);
        assertEq(effective, mature);
        assertEq(warming, pending);
        assertEq(shares.balanceOf(holder), mature + pending);
    }

    function _bookDigest() private view returns (bytes32) {
        (uint256 index, uint256 carry, uint256 indexedAmount, uint256 assigned) = ledger.rewardIndexState(currency);
        return keccak256(
            abi.encode(
                index,
                carry,
                indexedAmount,
                assigned,
                ledger.earned(alice, currency),
                ledger.earned(bob, currency),
                ledger.treasuryDust(currency)
            )
        );
    }

    function _assertCustody() private view {
        uint256 held = holderRewards.basketHolderRewardReserve(basketId, currency);
        uint256 treasuryReserve = routed - distributed;
        uint256 backing = 2 * shares.totalSupply();
        assertEq(funded, paid + routed + held);
        assertEq(globalRewards.treasuryAccrued(currency), treasuryReserve);
        assertEq(custody.reservedByAccount(custody.feeCustodyAccount(), currency), treasuryReserve);
        assertEq(baskets.vaultBalance(basketId, currency), backing);
        assertEq(custody.reservedByAccount(custody.basketCustodyAccount(basketId), currency), backing);
        assertEq(custody.globalReservedByToken(currency), backing + held + treasuryReserve);
        assertEq(assetA.balanceOf(address(diamond)), backing + held + treasuryReserve);

        uint256 otherBacking = 5 * shares.totalSupply();
        assertEq(baskets.vaultBalance(basketId, address(assetB)), otherBacking);
        assertEq(custody.globalReservedByToken(address(assetB)), otherBacking);
        assertEq(assetB.balanceOf(address(diamond)), otherBacking);
    }

    function _assertClosed() private view {
        assertEq(shares.totalSupply(), 0);
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, currency), 0);
        assertEq(ledger.earned(alice, currency), 0);
        assertEq(ledger.earned(bob, currency), 0);
        assertEq(ledger.treasuryDust(currency), 0);
        assertEq(routed, distributed);
        _assertCustody();
    }
}
