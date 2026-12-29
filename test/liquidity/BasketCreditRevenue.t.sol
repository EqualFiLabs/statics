// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsNonSwapRevenue} from "../../src/interfaces/IStaticsNonSwapRevenue.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {LibBasketCreditRevenue} from "../../src/libraries/LibBasketCreditRevenue.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract BasketCreditRevenueTest is StaticsTestBase {
    struct Revenue {
        uint256 holderReserve;
        uint256 feeReserve;
        uint256 treasury;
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
        (uint256 holder, uint256 staker, uint256 remainder) =
            LibBasketCreditRevenue.split(grossFee, holderBps, staticsBps, holdersAvailable, stakersAvailable);
        uint256 whole = grossFee / 10_000;
        uint256 fraction = grossFee % 10_000;
        assertEq(holder, holdersAvailable ? whole * holderBps + fraction * holderBps / 10_000 : 0);
        assertEq(staker, stakersAvailable ? whole * staticsBps + fraction * staticsBps / 10_000 : 0);
        assertEq(holder + staker + remainder, grossFee);
    }

    function _assertConfiguredAllocation(uint256 expectedHolderBps, uint256 expectedStaticsBps) private view {
        (uint16 holderBps, uint16 staticsBps) = lending.basketCreditFeeAllocation();
        assertEq(holderBps, expectedHolderBps);
        assertEq(staticsBps, expectedStaticsBps);
    }

    function _mintBorrowerShares(uint256 basketId) private {
        uint256[] memory inputs = baskets.quoteMint(basketId, 20 ether);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, 20 ether, alice, LibPackedAmounts.pack(inputs));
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
