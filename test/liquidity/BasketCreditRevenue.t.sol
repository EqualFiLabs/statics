// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsNonSwapRevenue} from "../../src/interfaces/IStaticsNonSwapRevenue.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {LibBasketCreditRevenue} from "../../src/libraries/LibBasketCreditRevenue.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {SelectiveCreditTestFacet, SelectiveCreditTestTools} from "../helpers/SelectiveCreditTestFacet.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract RepaymentBonusToken is MockERC20 {
    address private bonusRecipient;

    constructor() MockERC20("Repayment Bonus", "BONUS", 18) {}

    function setBonusRecipient(address recipient) external {
        bonusRecipient = recipient;
    }

    function _update(address from, address to, uint256 amount) internal override {
        super._update(from, to, amount);
        if (from != address(0) && to != address(0) && to == bonusRecipient) {
            super._update(address(0), to, 1 ether);
        }
    }
}

contract BasketCreditRevenueTest is StaticsTestBase {
    struct Revenue {
        uint256 holderReserve;
        uint256 feeReserve;
        uint256 treasury;
    }

    function testSelectiveOriginationWithholdsFeesInKindAndLeavesUnselectedBackingIntact() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        address[] memory assets = _rewardAssets();
        _stake(assets);
        vm.warp(block.timestamp + 25 hours);
        SelectiveCreditTestFacet selective = SelectiveCreditTestTools.install(address(diamond));

        uint256[] memory gross = new uint256[](2);
        gross[0] = 10 ether;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), 20 ether, "");
        Revenue memory beforeA = _revenue(basketId, assets[0]);
        Revenue memory beforeB = _revenue(basketId, assets[1]);
        uint256 loanId = _drawAndCheckProceeds(selective, draw, token);
        _assertRevenue(basketId, assets[0], beforeA, 0.045 ether, 0.045 ether, 0.01 ether);
        _assertRevenue(basketId, assets[1], beforeB, 0, 0, 0);

        draw.increase = true;
        draw.loanId = loanId;
        gross[0] = 0;
        gross[1] = 5 ether;
        draw.gross = LibPackedAmounts.pack(gross);
        _increaseOtherConstituent(selective, draw, token);
        _assertRevenue(basketId, assets[1], beforeB, 0.0225 ether, 0.0225 ether, 0.005 ether);
    }

    function _drawAndCheckProceeds(SelectiveCreditTestFacet selective, IStaticsLending.Draw memory draw, address token)
        private
        returns (uint256 loanId)
    {
        IStaticsLending.SelectiveBorrowQuote memory quoted = selective.quoteSelectiveBorrow(alice, draw);
        uint256 supplyBefore = IERC20(token).totalSupply();
        uint256 vaultBefore = baskets.vaultBalance(draw.basketId, address(assetB));
        vm.prank(alice);
        uint256[] memory net;
        (loanId, net) = selective.borrowSelective(draw, bob);
        assertEq(net, quoted.net);
        assertEq(net[0], 9.9 ether);
        assertEq(net[1], 0);
        assertEq(assetA.balanceOf(bob), 9.9 ether);
        assertEq(assetB.balanceOf(bob), 0);
        assertEq(IERC20(token).totalSupply(), supplyBefore);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), quoted.resultingLockedShares);
        assertEq(quoted.creditIncrement, 1);
        assertEq(lending.outstandingPrincipal(draw.basketId, address(assetA)), 10 ether);
        assertEq(baskets.vaultBalance(draw.basketId, address(assetB)), vaultBefore);
    }

    function _increaseOtherConstituent(
        SelectiveCreditTestFacet selective,
        IStaticsLending.Draw memory draw,
        address token
    ) private {
        IStaticsLending.SelectiveBorrowQuote memory quoted = selective.quoteSelectiveBorrow(alice, draw);
        assertEq(quoted.maturity, lending.loan(draw.loanId).maturity);
        assertEq(quoted.resultingLockedShares, StaticsBasketToken(token).lockedBalanceOf(alice));
        vm.prank(alice);
        (uint256 loanId, uint256[] memory net) = selective.borrowSelective(draw, bob);
        assertEq(loanId, draw.loanId);
        assertEq(net[1], 4.95 ether);
        assertEq(lending.outstandingPrincipal(draw.basketId, address(assetA)), 10 ether);
        assertEq(lending.outstandingPrincipal(draw.basketId, address(assetB)), 5 ether);
    }

    function testSelectiveOriginationSendsUnavailableRewardAllocationsToTreasury() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        SelectiveCreditTestFacet selective = SelectiveCreditTestTools.install(address(diamond));
        address asset = address(assetA);
        Revenue memory beforeA = _revenue(basketId, asset);
        uint256[] memory gross = new uint256[](2);
        gross[0] = 10 ether;
        vm.prank(alice);
        selective.borrowSelective(
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), 20 ether, ""), alice
        );
        _assertRevenue(basketId, asset, beforeA, 0, 0, 0.1 ether);
    }

    function testDefaultOriginationAllocatesBothRewardsAndTreasuryInEachUnderlying() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        address[] memory assets = _rewardAssets();
        uint256 positionId = _stake(assets);
        vm.warp(block.timestamp + 25 hours);

        Revenue memory beforeA = _revenue(basketId, assets[0]);
        Revenue memory beforeB = _revenue(basketId, assets[1]);
        uint256 supplyBefore = IERC20(token).totalSupply();
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 5 ether, alice);
        assertEq(supplyBefore - IERC20(token).totalSupply(), 0.05 ether);
        assertEq(principals[0], 9.405 ether);
        assertEq(principals[1], 23.5125 ether);

        _assertRevenue(basketId, assets[0], beforeA, 0.045 ether, 0.045 ether, 0.01 ether);
        _assertRevenue(basketId, assets[1], beforeB, 0.1125 ether, 0.1125 ether, 0.025 ether);
        uint256[] memory pending = globalRewards.pendingRewards(positionId, assets);
        assertEq(pending[0], 0.045 ether);
        assertEq(pending[1], 0.1125 ether);
        assertGt(holderRewards.basketHolderEarned(basketId, alice, assets[0]), 0);

        beforeA = _revenue(basketId, assets[0]);
        beforeB = _revenue(basketId, assets[1]);
        vm.prank(alice);
        lending.repay(loanId);
        _assertRevenue(basketId, assets[0], beforeA, 0, 0, 0);
        _assertRevenue(basketId, assets[1], beforeB, 0, 0, 0);
    }

    function testBorrowerAndOtherHolderClaimUsingPostBurnSharesAndStaticsStakerClaimsUnderlying() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        _mintSharesFor(basketId, bob, 10 ether);
        address[] memory assets = _rewardAssets();
        uint256 positionId = _stake(assets);
        vm.warp(block.timestamp + 25 hours);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        uint256 aliceShares = IERC20(token).balanceOf(alice);
        uint256 bobShares = IERC20(token).balanceOf(bob);
        assertEq(aliceShares, 19.95 ether);
        assertEq(bobShares, 10 ether);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
        assertEq(StaticsBasketToken(token).rewardLedger().effectiveEligibleShares(), aliceShares + bobShares);

        uint256 vaultBefore = baskets.vaultBalance(basketId, assets[0]);
        uint256 alicePaid = _claimHolder(basketId, alice, assets[0]);
        uint256 bobPaid = _claimHolder(basketId, bob, assets[0]);
        assertApproxEqAbs(alicePaid, Math.mulDiv(0.045 ether, aliceShares, aliceShares + bobShares), 1);
        assertApproxEqAbs(bobPaid, Math.mulDiv(0.045 ether, bobShares, aliceShares + bobShares), 1);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, assets[0]), 0.045 ether - alicePaid - bobPaid);

        uint256 bobBefore = assetA.balanceOf(bob);
        vm.prank(bob);
        uint256[] memory paid = globalRewards.claimRewards(positionId, assets, bob, new uint256[](2));
        assertEq(paid[0], 0.045 ether);
        assertEq(assetA.balanceOf(bob) - bobBefore, paid[0]);
        assertEq(baskets.vaultBalance(basketId, assets[0]), vaultBefore);
        assertEq(lending.loan(loanId).principals[0], 9.405 ether);
        assertEq(StaticsBasketToken(token).lockedBalanceOf(alice), 4.95 ether);
        assertEq(custody.globalReservedByToken(assets[0]), assetA.balanceOf(address(diamond)));
    }

    function testRepaymentSurplusFollowsNonSwapAllocation() public {
        RepaymentBonusToken bonus = new RepaymentBonusToken();
        assetA = bonus;
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        address[] memory assets = _rewardAssets();
        uint256 positionId = _stake(assets);
        lending.setBasketCreditFeeAllocation(10_000, 0);
        IStaticsNonSwapRevenue(address(diamond)).setNonSwapStakerShareBps(6_000);
        vm.warp(block.timestamp + 25 hours);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory principals) = lending.borrow(basketId, 5 ether, alice);
        uint256 vaultBefore = baskets.vaultBalance(basketId, assets[0]);

        Revenue memory beforeA = _revenue(basketId, assets[0]);
        bonus.setBonusRecipient(address(diamond));
        vm.prank(alice);
        lending.repay(loanId);
        _assertRevenue(basketId, assets[0], beforeA, 0, 0.6 ether, 0.4 ether);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 0.6 ether);
        assertEq(baskets.vaultBalance(basketId, assets[0]) - vaultBefore, principals[0]);
        assertEq(lending.outstandingPrincipal(basketId, assets[0]), 0);
    }

    function testRevenueFallbackIsIndependentPerAssetAndRestrictedAssetFundsOnlyTreasury() public {
        address[] memory assets = _rewardAssets();
        address[] memory selected = new address[](1);
        selected[0] = assets[0];
        _stake(selected);
        vm.warp(block.timestamp + 25 hours);

        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        Revenue memory beforeA = _revenue(basketId, assets[0]);
        Revenue memory beforeB = _revenue(basketId, assets[1]);
        vm.prank(alice);
        lending.borrow(basketId, 5 ether, alice);
        _assertRevenue(basketId, assets[0], beforeA, 0, 0.045 ether, 0.055 ether);
        _assertRevenue(basketId, assets[1], beforeB, 0, 0, 0.25 ether);

        vm.warp(block.timestamp + 25 hours);
        IStaticsRewardPolicy(address(diamond)).addRewardRestriction(assets[0]);
        beforeA = _revenue(basketId, assets[0]);
        beforeB = _revenue(basketId, assets[1]);
        vm.prank(alice);
        lending.borrow(basketId, 5 ether, alice);
        _assertRevenue(basketId, assets[0], beforeA, 0, 0, 0.1 ether);
        _assertRevenue(basketId, assets[1], beforeB, 0.1125 ether, 0, 0.1375 ether);
    }

    function testOwnerConfiguresFutureFeesIndependentlyAndCanSetBothSharesToZero() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        address[] memory assets = _rewardAssets();
        uint256 positionId = _stake(assets);
        vm.warp(block.timestamp + 25 hours);

        vm.prank(guardian);
        vm.expectRevert(abi.encodeWithSelector(LibDiamond.NotContractOwner.selector, guardian, address(this)));
        lending.setBasketCreditFeeAllocation(0, 0);

        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditRevenue.InvalidBasketCreditFeeAllocation.selector, 1, 10_000)
        );
        lending.setBasketCreditFeeAllocation(1, 10_000);
        vm.expectRevert(
            abi.encodeWithSelector(LibBasketCreditRevenue.InvalidBasketCreditFeeAllocation.selector, 65_535, 65_535)
        );
        lending.setBasketCreditFeeAllocation(65_535, 65_535);

        vm.expectEmit(false, false, false, true, address(diamond));
        emit IStaticsLending.BasketCreditFeeAllocationSet(4_500, 4_500, 7_777, 2_223);
        lending.setBasketCreditFeeAllocation(7_777, 2_223);
        _assertConfiguredAllocation(7_777, 2_223);

        IStaticsNonSwapRevenue nonSwap = IStaticsNonSwapRevenue(address(diamond));
        assertEq(nonSwap.nonSwapStakerShareBps(), 9_000);
        assertEq(basketAdmin.basketMintRedemptionStakerShareBps(basketId), 10_000);
        nonSwap.setNonSwapStakerShareBps(0);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 0);

        Revenue memory beforeA = _revenue(basketId, assets[0]);
        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        _assertRevenue(basketId, assets[0], beforeA, 0.07777 ether, 0.02223 ether, 0);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 0.02223 ether);
        lending.setBasketCreditFeeAllocation(0, 0);
        _assertConfiguredAllocation(0, 0);

        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        beforeA = _revenue(basketId, assets[0]);
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsLending.BasketCreditFeeDistributed(
            loanId, basketId, assets[0], IStaticsLending.BasketCreditFeeKind.Extension, fees[0], 0, 0, fees[0]
        );
        vm.prank(alice);
        lending.extend(loanId, LibPackedAmounts.pack(fees));
        _assertRevenue(basketId, assets[0], beforeA, 0, 0, fees[0]);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 0.02223 ether);
    }

    function testFuzzSplitConservesFullWidthFees(
        uint256 grossFee,
        uint256 rawHolderBps,
        uint256 rawStaticsBps,
        bool holdersAvailable,
        bool stakersAvailable
    ) public pure {
        uint16 holderBps = uint16(bound(rawHolderBps, 0, 10_000));
        uint16 staticsBps = uint16(bound(rawStaticsBps, 0, 10_000 - holderBps));
        uint256 nominalHolder = LibBasketCreditRevenue.nominalHolderAmount(grossFee, holderBps, staticsBps);
        (uint256 holder, uint256 staker, uint256 remainder) =
            LibBasketCreditRevenue.split(grossFee, nominalHolder, staticsBps, holdersAvailable, stakersAvailable);
        uint256 whole = grossFee / 10_000;
        uint256 fraction = grossFee % 10_000;
        assertEq(holder, holdersAvailable ? whole * holderBps + fraction * holderBps / 10_000 : 0);
        assertEq(staker, stakersAvailable ? whole * staticsBps + fraction * staticsBps / 10_000 : 0);
        assertEq(holder + staker + remainder, grossFee);
    }

    function testExtensionRoundsEachRewardShareAndFallsBackPerAsset() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintBorrowerShares(basketId);
        address[] memory selected = new address[](1);
        selected[0] = address(assetA);
        _stake(selected);
        vm.warp(block.timestamp + 25 hours);
        lending.setBasketCreditFeeAllocation(3_500, 4_500);

        vm.prank(alice);
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        (address[] memory assets, uint256[] memory fees) = lending.quoteExtension(loanId);
        fees[0] += 3;
        fees[1] += 7;
        Revenue memory beforeA = _revenue(basketId, assets[0]);
        Revenue memory beforeB = _revenue(basketId, assets[1]);

        vm.prank(alice);
        assertEq(lending.extend(loanId, LibPackedAmounts.pack(fees)), fees);

        uint256 holderA = fees[0] * 35 / 100;
        uint256 staticsA = fees[0] * 45 / 100;
        uint256 holderB = fees[1] * 35 / 100;
        _assertRevenue(basketId, assets[0], beforeA, holderA, staticsA, fees[0] - holderA - staticsA);
        _assertRevenue(basketId, assets[1], beforeB, holderB, 0, fees[1] - holderB);
    }

    function _assertConfiguredAllocation(uint256 expectedHolderBps, uint256 expectedStaticsBps) private view {
        (uint16 holderBps, uint16 staticsBps) = lending.basketCreditFeeAllocation();
        assertEq(holderBps, expectedHolderBps);
        assertEq(staticsBps, expectedStaticsBps);
    }

    function _mintBorrowerShares(uint256 basketId) private {
        _mintSharesFor(basketId, alice, 20 ether);
    }

    function _mintSharesFor(uint256 basketId, address wallet, uint256 shares) private {
        uint256[] memory inputs = baskets.quoteMint(basketId, shares);
        _fundAndApprove(wallet, inputs[0], inputs[1]);
        vm.prank(wallet);
        baskets.mint(basketId, shares, wallet, LibPackedAmounts.pack(inputs));
    }

    function _claimHolder(uint256 basketId, address wallet, address asset) private returns (uint256 paid) {
        uint256 balanceBefore = IERC20(asset).balanceOf(wallet);
        vm.prank(wallet);
        paid = holderRewards.claimBasketHolderRewards(basketId, 2)[1];
        assertEq(IERC20(asset).balanceOf(wallet) - balanceBefore, paid);
    }

    function _rewardAssets() private view returns (address[] memory assets) {
        assets = new address[](2);
        assets[0] = address(assetA);
        assets[1] = address(assetB);
    }

    function _stake(address[] memory assets) private returns (uint256 positionId) {
        stakingAsset.mint(bob, 1 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 1 ether);
        positionId = globalRewards.createAndStake(1 ether, bob, assets);
        vm.stopPrank();
    }

    function _revenue(uint256 basketId, address asset) private view returns (Revenue memory revenue) {
        revenue.holderReserve = holderRewards.basketHolderRewardReserve(basketId, asset);
        revenue.feeReserve = custody.reservedByAccount(custody.feeCustodyAccount(), asset);
        revenue.treasury = globalRewards.treasuryAccrued(asset);
    }

    function _assertRevenue(
        uint256 basketId,
        address asset,
        Revenue memory before,
        uint256 holderAmount,
        uint256 staticsAmount,
        uint256 treasuryAmount
    ) private view {
        Revenue memory afterRevenue = _revenue(basketId, asset);
        assertEq(afterRevenue.holderReserve - before.holderReserve, holderAmount, "holder reserve");
        assertEq(afterRevenue.feeReserve - before.feeReserve, staticsAmount + treasuryAmount, "global fee reserve");
        assertEq(afterRevenue.treasury - before.treasury, treasuryAmount, "treasury accrued");
        assertEq(custody.globalReservedByToken(asset), IERC20(asset).balanceOf(address(diamond)), "physical custody");
    }
}
