// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {PositionMarketFacet} from "../../src/facets/PositionMarketFacet.sol";
import {IDiamondLoupe} from "../../src/interfaces/IDiamondLoupe.sol";
import {IStaticsPositionMarket} from "../../src/interfaces/IStaticsPositionMarket.sol";
import {IStaticsPositionPortfolio} from "../../src/interfaces/IStaticsPositionPortfolio.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract PositionPortfolioTest is StaticsTestBase {
    function testGlobalRewardAssetPageUsesPositionMarketFacet() external view {
        IDiamondLoupe loupe = IDiamondLoupe(address(diamond));
        bytes4 selector = IStaticsPositionPortfolio.globalRewardAssetsOfPosition.selector;
        address marketFacet = loupe.facetAddress(PositionMarketFacet.positionRoyalty.selector);
        address portfolioFacet = loupe.facetAddress(IStaticsPositionPortfolio.positionPortfolioCounts.selector);

        assertEq(selector, IStaticsPositionMarket.globalRewardAssetsOfPosition.selector);
        assertEq(loupe.facetAddress(selector), marketFacet);
        assertNotEq(marketFacet, portfolioFacet);
    }

    function testPortfolioKeepsGlobalRewardPagesAcrossStakeLifecycle() external {
        address[] memory rewardAssets = new address[](2);
        rewardAssets[0] = address(assetA);
        rewardAssets[1] = address(assetB);
        stakingAsset.mint(alice, 1 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 1 ether);
        uint256 positionId = globalRewards.createAndStake(1 ether, alice, rewardAssets);
        vm.stopPrank();

        IStaticsPositionPortfolio.PositionPortfolioCounts memory counts =
            positionPortfolio.positionPortfolioCounts(positionId);
        assertEq(counts.globalRewardAssetCount, 2);
        assertEq(counts.riskSeriesCount, 0);
        assertEq(counts.morphoMarketCount, 0);

        (address[] memory firstRewardPage, uint256 rewardCursor) =
            positionPortfolio.globalRewardAssetsOfPosition(positionId, 0, 1);
        assertEq(firstRewardPage.length, 1);
        assertEq(firstRewardPage[0], rewardAssets[0]);
        (address[] memory secondRewardPage, uint256 rewardEnd) =
            positionPortfolio.globalRewardAssetsOfPosition(positionId, rewardCursor, 1);
        assertEq(secondRewardPage.length, 1);
        assertEq(secondRewardPage[0], rewardAssets[1]);
        assertEq(rewardEnd, 2);

        vm.prank(alice);
        globalRewards.optOutRewardAssets(positionId, rewardAssets);
        assertEq(positionPortfolio.positionPortfolioCounts(positionId).globalRewardAssetCount, 0);
    }

    function testPortfolioPageValidationAndEmptyCursorAreStable() external {
        stakingAsset.mint(alice, 1 ether);
        address[] memory rewardAssets = new address[](1);
        rewardAssets[0] = address(assetA);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 1 ether);
        uint256 positionId = globalRewards.createAndStake(1 ether, alice, rewardAssets);
        vm.stopPrank();

        vm.expectRevert(abi.encodeWithSelector(PositionMarketFacet.InvalidRewardAssetPageSize.selector, 0, 100));
        positionPortfolio.globalRewardAssetsOfPosition(positionId, 0, 0);

        vm.expectRevert(abi.encodeWithSelector(PositionMarketFacet.InvalidRewardAssetPageSize.selector, 101, 100));
        positionPortfolio.globalRewardAssetsOfPosition(positionId, 0, 101);

        (address[] memory emptyPage, uint256 nextCursor) =
            positionPortfolio.globalRewardAssetsOfPosition(positionId, 99, 1);
        assertEq(emptyPage.length, 0);
        assertEq(nextCursor, 1);
    }
}
