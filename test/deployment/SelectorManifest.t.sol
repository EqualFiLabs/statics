// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";

import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBasketStaging} from "../../src/interfaces/IStaticsBasketStaging.sol";
import {IStaticsBasketPreparation} from "../../src/interfaces/IStaticsBasketPreparation.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {IStaticsBasketMarkets} from "../../src/interfaces/IStaticsBasketMarkets.sol";
import {IStaticsBasketArbitrage} from "../../src/interfaces/IStaticsBasketArbitrage.sol";
import {IStaticsBasketAdmin} from "../../src/interfaces/IStaticsBasketAdmin.sol";
import {IStaticsBasketLaunchModule} from "../../src/interfaces/IStaticsBasketLaunchModule.sol";
import {IStaticsBorrowLiquidity} from "../../src/interfaces/IStaticsBorrowLiquidity.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsAggregatedBatchRewards} from "../../src/interfaces/IStaticsAggregatedBatchRewards.sol";
import {IStaticsBatchRewards} from "../../src/interfaces/IStaticsBatchRewards.sol";
import {IStaticsNonSwapRevenue} from "../../src/interfaces/IStaticsNonSwapRevenue.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsGaugeIncentives} from "../../src/interfaces/IStaticsGaugeIncentives.sol";
import {IStaticsFlashLoan} from "../../src/interfaces/IStaticsFlashLoan.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsHookAdministration} from "../../src/interfaces/IStaticsHookAdministration.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {IStaticsMarketTape} from "../../src/interfaces/IStaticsMarketTape.sol";
import {IStaticsMarketObservations} from "../../src/interfaces/IStaticsMarketObservations.sol";
import {IStaticsSwapCallback} from "../../src/interfaces/IStaticsSwapCallback.sol";
import {IStaticsPermissionedPools} from "../../src/interfaces/IStaticsPermissionedPools.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {IModularPositionNFT} from "../../src/interfaces/IModularPositionNFT.sol";
import {IPositionOwnerIndex} from "../../src/interfaces/IPositionOwnerIndex.sol";
import {IERC5192} from "../../src/interfaces/IERC5192.sol";
import {IStaticsPositionPortfolio} from "../../src/interfaces/IStaticsPositionPortfolio.sol";
import {IStaticsPositionRoyalty} from "../../src/interfaces/IStaticsPositionRoyalty.sol";
import {IStaticsPositionMarket} from "../../src/interfaces/IStaticsPositionMarket.sol";
import {IStaticsRewardSelectionTiming} from "../../src/interfaces/IStaticsRewardSelectionTiming.sol";
import {IStaticsGenesisIntegration} from "../../src/interfaces/IStaticsGenesisIntegration.sol";
import {IStaticsGovernance} from "../../src/interfaces/IStaticsGovernance.sol";
import {IStaticsMorpho} from "../../src/interfaces/IStaticsMorpho.sol";
import {
    IStaticsPosition,
    IStaticsPositionFees,
    IStaticsPositionModule
} from "../../src/interfaces/IStaticsPosition.sol";
import {StaticsSelectors} from "../../src/libraries/StaticsSelectors.sol";

contract SelectorManifestTest is Test {
    function testBatchRewardsSelectors() public pure {
        bytes4[] memory actual = StaticsSelectors.batchRewards();
        assertEq(actual.length, 3);
        assertEq(actual[0], IStaticsBatchRewards.batchClaimRewards.selector);
        assertEq(actual[1], IStaticsBatchRewards.batchClaimLimits.selector);
        assertEq(actual[2], IStaticsAggregatedBatchRewards.batchClaimRewardsAggregated.selector);
    }

    function testPhaseOneSelectorSubsetsAreExactAndCollisionFree() public pure {
        bytes4[] memory governance = new bytes4[](15);
        governance[0] = IStaticsGovernance.guardian.selector;
        governance[1] = IStaticsGovernance.pausedActions.selector;
        governance[2] = IStaticsGovernance.isPaused.selector;
        governance[3] = IStaticsGovernance.setGuardian.selector;
        governance[4] = IStaticsGovernance.pause.selector;
        governance[5] = IStaticsGovernance.unpause.selector;
        governance[6] = IStaticsGovernance.pauseProtocolSwaps.selector;
        governance[7] = IStaticsGovernance.unpauseProtocolSwaps.selector;
        governance[8] = IStaticsGovernance.quarantineProtocolPool.selector;
        governance[9] = IStaticsGovernance.releaseProtocolPoolQuarantine.selector;
        governance[10] = IStaticsGovernance.protocolSwapsPaused.selector;
        governance[11] = IStaticsGovernance.isProtocolPoolQuarantined.selector;
        governance[12] = IStaticsGovernance.protocolPoolSwapsBlocked.selector;
        governance[13] = IStaticsNonSwapRevenue.nonSwapStakerShareBps.selector;
        governance[14] = IStaticsNonSwapRevenue.setNonSwapStakerShareBps.selector;
        _assertExact(StaticsSelectors.phaseOneGovernance(), governance);

        bytes4[] memory custody = new bytes4[](7);
        custody[0] = IStaticsCustody.globalReservedByToken.selector;
        custody[1] = IStaticsCustody.reservedByAccount.selector;
        custody[2] = IStaticsCustody.unreservedBalance.selector;
        custody[3] = IStaticsCustody.feeCustodyAccount.selector;
        custody[4] = IStaticsCustody.stakingCustodyAccount.selector;
        custody[5] = IStaticsCustody.gaugeReserveCustodyAccount.selector;
        custody[6] = IStaticsCustody.protocolPolCustodyAccount.selector;
        _assertExact(StaticsSelectors.phaseOneCustody(), custody);

        bytes4[] memory treasury = new bytes4[](2);
        treasury[0] = IStaticsBasketAdmin.setTreasury.selector;
        treasury[1] = IStaticsBasketAdmin.treasury.selector;
        _assertExact(StaticsSelectors.phaseOneTreasuryAdmin(), treasury);

        bytes4[] memory liquidity = new bytes4[](6);
        liquidity[0] = IStaticsBasketLiquidity.installCanonicalPoolIntegration.selector;
        liquidity[1] = IStaticsBasketLiquidity.installLiquidityManager.selector;
        liquidity[2] = IStaticsBasketLiquidity.liquidityIntegration.selector;
        liquidity[3] = IStaticsBasketLiquidity.liquidityManager.selector;
        liquidity[4] = IStaticsBasketLiquidity.installPermissionedPoolIntegration.selector;
        liquidity[5] = IStaticsBasketLiquidity.permissionedLiquidityIntegration.selector;
        _assertExact(StaticsSelectors.phaseOneLiquidityIntegration(), liquidity);

        bytes4[] memory admin = new bytes4[](8);
        admin[0] = IStaticsProtocolPools.setPoolCreationFee.selector;
        admin[1] = IStaticsProtocolPools.setDefaultProtocolPoolFeeRate.selector;
        admin[2] = IStaticsProtocolPools.setProtocolPoolFeeRate.selector;
        admin[3] = IStaticsProtocolPools.clearProtocolPoolFeeRate.selector;
        admin[4] = IStaticsProtocolPools.setGeneralFeeAllocation.selector;
        admin[5] = IStaticsProtocolPools.beginGeneralPoolDecommission.selector;
        admin[6] = IStaticsProtocolPools.finalizeGeneralPoolDecommission.selector;
        admin[7] = IStaticsProtocolPools.replaceLiquidityManager.selector;
        _assertExact(StaticsSelectors.phaseOneProtocolPoolAdmin(), admin);

        bytes4[] memory maintenance = new bytes4[](2);
        maintenance[0] = IStaticsProtocolPools.setProtocolPoolMaintenanceConfig.selector;
        maintenance[1] = IStaticsProtocolPools.settleProtocolPoolRevenue.selector;
        _assertExact(StaticsSelectors.protocolPoolMaintenance(), maintenance);

        bytes4[] memory pol = new bytes4[](12);
        pol[0] = IStaticsProtocolPools.setProtocolPolOperator.selector;
        pol[1] = IStaticsProtocolPools.setProtocolPolActivationFee.selector;
        pol[2] = IStaticsProtocolPools.activateProtocolPoolPol.selector;
        pol[3] = IStaticsProtocolPools.setProtocolPoolPolShare.selector;
        pol[4] = IStaticsProtocolPools.clearProtocolPoolPolShare.selector;
        pol[5] = IStaticsProtocolPools.settleProtocolPoolPol.selector;
        pol[6] = IStaticsProtocolPools.openProtocolPolPosition.selector;
        pol[7] = IStaticsProtocolPools.increaseProtocolPolPosition.selector;
        pol[8] = IStaticsProtocolPools.decreaseProtocolPolPosition.selector;
        pol[9] = IStaticsProtocolPools.collectProtocolPolFees.selector;
        pol[10] = IStaticsProtocolPools.closeProtocolPolPosition.selector;
        pol[11] = IStaticsProtocolPools.rebalanceProtocolPolPositions.selector;
        _assertExact(StaticsSelectors.protocolPol(), pol);

        bytes4[] memory views = new bytes4[](13);
        views[0] = IStaticsProtocolPools.protocolPool.selector;
        views[1] = IStaticsProtocolPools.isProtocolPool.selector;
        views[2] = IStaticsProtocolPools.poolCreationFee.selector;
        views[3] = IStaticsProtocolPools.isPoolCreationNonceUsed.selector;
        views[4] = IStaticsProtocolPools.generalFeeAllocation.selector;
        views[5] = IStaticsProtocolPools.defaultProtocolPoolFeeRate.selector;
        views[6] = IStaticsProtocolPools.protocolPoolFeeRate.selector;
        views[7] = IStaticsProtocolPools.protocolPoolCreator.selector;
        views[8] = IStaticsProtocolPools.protocolPoolMaintenanceConfig.selector;
        views[9] = IStaticsProtocolPools.protocolPolActivationFee.selector;
        views[10] = IStaticsProtocolPools.protocolPolOperator.selector;
        views[11] = IStaticsProtocolPools.protocolPolPosition.selector;
        views[12] = IStaticsProtocolPools.protocolPolPositionIds.selector;
        _assertExact(StaticsSelectors.phaseOneProtocolPoolView(), views);

        bytes4[] memory revenue = new bytes4[](9);
        revenue[0] = IStaticsProtocolRevenue.routeProtocolSwapFees.selector;
        revenue[1] = IStaticsProtocolRevenue.claimCreatorRevenue.selector;
        revenue[2] = IStaticsProtocolRevenue.creatorRevenue.selector;
        revenue[3] = IStaticsProtocolRevenue.totalCreatorRevenue.selector;
        revenue[4] = IStaticsProtocolRevenue.protocolPolFundingConfig.selector;
        revenue[5] = IStaticsProtocolRevenue.proposePoolCreator.selector;
        revenue[6] = IStaticsProtocolRevenue.acceptPoolCreator.selector;
        revenue[7] = IStaticsProtocolRevenue.setCreatorRevenueRecipient.selector;
        revenue[8] = IStaticsProtocolRevenue.poolCreatorConfiguration.selector;
        _assertExact(StaticsSelectors.phaseOneProtocolRevenue(), revenue);
    }

    function testRangeGaugeSelectorSubsetsAreExactAndCollisionFree() public pure {
        bytes4[] memory actions = new bytes4[](5);
        actions[0] = IStaticsRangeGauge.setGaugeRewardAssetAllowed.selector;
        actions[1] = IStaticsRangeGauge.setGaugeRewardDuration.selector;
        actions[2] = IStaticsRangeGauge.appendPoolRewardAsset.selector;
        actions[3] = IStaticsRangeGauge.setPoolRewardAllocatorShare.selector;
        actions[4] = IStaticsRangeGauge.fundPoolReward.selector;
        _assertExact(StaticsSelectors.rangeGaugeActions(), actions);

        bytes4[] memory ingress = new bytes4[](2);
        ingress[0] = IStaticsRangeGauge.provideLiquidity.selector;
        ingress[1] = IStaticsRangeGauge.attachLiquidity.selector;
        _assertExact(StaticsSelectors.rangeGaugePositionIngress(), ingress);

        bytes4[] memory positions = new bytes4[](4);
        positions[0] = IStaticsRangeGauge.increaseLiquidity.selector;
        positions[1] = IStaticsRangeGauge.decreaseLiquidity.selector;
        positions[2] = IStaticsRangeGauge.collectNativeFees.selector;
        positions[3] = IStaticsRangeGauge.rebalanceLiquidity.selector;
        _assertExact(StaticsSelectors.rangeGaugePositionManagement(), positions);

        bytes4[] memory liveness = new bytes4[](5);
        liveness[0] = IStaticsRangeGauge.exitLiquidity.selector;
        liveness[1] = IStaticsRangeGauge.claimLpRewards.selector;
        liveness[2] = IStaticsRangeGauge.forfeitLpReward.selector;
        liveness[3] = IStaticsRangeGauge.recoverUnboundPosm.selector;
        liveness[4] = IStaticsRangeGauge.reconcilePoolRewardSurplus.selector;
        _assertExact(StaticsSelectors.rangeGaugeLiveness(), liveness);

        bytes4[] memory views = new bytes4[](13);
        views[0] = IStaticsRangeGauge.gaugeRewardDuration.selector;
        views[1] = IStaticsRangeGauge.gaugeRewardAssetAllowed.selector;
        views[2] = IStaticsRangeGauge.poolRewardConfig.selector;
        views[3] = IStaticsRangeGauge.gaugePool.selector;
        views[4] = IStaticsRangeGauge.poolRewardStream.selector;
        views[5] = IStaticsRangeGauge.poolRewardCustodyAccount.selector;
        views[6] = IStaticsRangeGauge.gaugeBoundary.selector;
        views[7] = IStaticsRangeGauge.lpLeg.selector;
        views[8] = IStaticsRangeGauge.positionGaugePools.selector;
        views[9] = IStaticsRangeGauge.posmBinding.selector;
        views[10] = IStaticsRangeGauge.recordedLiquidityManager.selector;
        views[11] = IStaticsRangeGauge.previewLpRewards.selector;
        views[12] = IStaticsRangeGauge.previewNativeLpFees.selector;
        _assertExact(StaticsSelectors.rangeGaugeViews(), views);

        bytes4[] memory callback = new bytes4[](1);
        callback[0] = IStaticsSwapCallback.afterStaticsPoolSwap.selector;
        _assertExact(StaticsSelectors.rangeGaugeCallback(), callback);

        bytes4[] memory all = new bytes4[](30);
        uint256 cursor;
        cursor = _copy(actions, all, cursor);
        cursor = _copy(ingress, all, cursor);
        cursor = _copy(positions, all, cursor);
        cursor = _copy(liveness, all, cursor);
        cursor = _copy(views, all, cursor);
        _copy(callback, all, cursor);
        for (uint256 i; i < all.length; ++i) {
            for (uint256 j; j < i; ++j) {
                assertNotEq(all[i], all[j]);
            }
        }
    }

    function testMarketTapeSelectorSubsetIsExact() public pure {
        bytes4[] memory views = new bytes4[](1);
        views[0] = IStaticsMarketTape.canonicalMarketState.selector;
        _assertExact(StaticsSelectors.marketTapeViews(), views);

        bytes4[] memory observations = new bytes4[](5);
        observations[0] = IStaticsMarketObservations.setMarketObservationConfig.selector;
        observations[1] = IStaticsMarketObservations.recordMarketObservation.selector;
        observations[2] = IStaticsMarketObservations.marketObservationConfig.selector;
        observations[3] = IStaticsMarketObservations.marketObservation.selector;
        observations[4] = IStaticsMarketObservations.observeMarket.selector;
        _assertExact(StaticsSelectors.marketTapeObservations(), observations);
    }

    function testGaugeIncentiveSelectorSubsetsAreExact() public pure {
        bytes4[] memory actions = new bytes4[](10);
        actions[0] = IStaticsGaugeIncentives.fundGaugeReserve.selector;
        actions[1] = IStaticsGaugeIncentives.activateGaugeSchedule.selector;
        actions[2] = IStaticsGaugeIncentives.setGaugeAllocations.selector;
        actions[3] = IStaticsGaugeIncentives.checkpointGaugeSchedule.selector;
        actions[4] = IStaticsGaugeIncentives.checkpointGaugePool.selector;
        actions[5] = IStaticsGaugeIncentives.scheduleGaugeReleaseBps.selector;
        actions[6] = IStaticsGaugeIncentives.setGaugeAllocationCooldown.selector;
        actions[7] = IStaticsGaugeIncentives.syncGaugeAllocationsAfterStakeLoss.selector;
        actions[8] = IStaticsGaugeIncentives.claimGaugeAllocatorRewards.selector;
        actions[9] = IStaticsGaugeIncentives.forfeitGaugeAllocatorReward.selector;
        _assertExact(StaticsSelectors.gaugeIncentiveActions(), actions);

        bytes4[] memory views = new bytes4[](13);
        views[0] = IStaticsGaugeIncentives.currentGaugePeriod.selector;
        views[1] = IStaticsGaugeIncentives.gaugePeriodAt.selector;
        views[2] = IStaticsGaugeIncentives.gaugeReserve.selector;
        views[3] = IStaticsGaugeIncentives.gaugePoolWeight.selector;
        views[4] = IStaticsGaugeIncentives.gaugePositionAllocations.selector;
        views[5] = IStaticsGaugeIncentives.previewGaugePoolReward.selector;
        views[6] = IStaticsGaugeIncentives.maxGaugeAllocationsPerPosition.selector;
        views[7] = IStaticsGaugeIncentives.maxWeeklyGaugeReleaseBps.selector;
        views[8] = IStaticsGaugeIncentives.maxGaugeCatchupPeriods.selector;
        views[9] = IStaticsGaugeIncentives.gaugeAllocationCooldown.selector;
        views[10] = IStaticsGaugeIncentives.gaugeAllocatorReward.selector;
        views[11] = IStaticsGaugeIncentives.previewGaugeAllocatorRewards.selector;
        views[12] = IStaticsGaugeIncentives.positionGaugeAllocatorPools.selector;
        _assertExact(StaticsSelectors.gaugeIncentiveViews(), views);
    }

    function testPositionMarketSelectorManifestIsExact() public pure {
        bytes4[] memory expected = new bytes4[](10);
        expected[0] = IStaticsPositionRoyalty.royaltyInfo.selector;
        expected[1] = IStaticsPositionRoyalty.positionRoyalty.selector;
        expected[2] = IStaticsPositionRoyalty.setPositionRoyalty.selector;
        expected[3] = IStaticsGlobalRewards.pendingRewards.selector;
        expected[4] = IStaticsGlobalRewards.stakePosition.selector;
        expected[5] = IStaticsGlobalRewards.positionRewardAssets.selector;
        expected[6] = IStaticsGlobalRewards.isRewardAssetOptedIn.selector;
        expected[7] = IStaticsGlobalRewards.rewardSelection.selector;
        expected[8] = IStaticsPositionMarket.globalRewardAssetsOfPosition.selector;
        expected[9] = IStaticsRewardSelectionTiming.rewardSelectionWithTiming.selector;
        _assertExact(StaticsSelectors.positionMarket(), expected);
    }

    function testRewardSelectionTimingPreservesLegacyInterface() public pure {
        assertEq(type(IStaticsPositionMarket).interfaceId, bytes4(0x079c0632));
        assertEq(
            type(IStaticsRewardSelectionTiming).interfaceId,
            IStaticsRewardSelectionTiming.rewardSelectionWithTiming.selector
        );
    }

    function testPhaseTwoLiquidityDeltaExcludesPhaseOneManagerSelectors() public pure {
        bytes4[] memory liquidity = new bytes4[](4);
        liquidity[0] = IStaticsBasketLaunchModule.launchBasketPools.selector;
        liquidity[1] = IStaticsBasketLiquidity.canonicalPool.selector;
        liquidity[2] = IStaticsBasketLiquidity.basketLiquidityUnwound.selector;
        liquidity[3] = IStaticsBasketLaunchModule.launchBasketPoolBatch.selector;
        _assertExact(StaticsSelectors.phaseTwoBasketLiquidity(), liquidity);

        bytes4[] memory admin = new bytes4[](4);
        admin[0] = IStaticsProtocolPools.setBasketFeeAllocation.selector;
        admin[1] = IStaticsHookAdministration.setDefaultProtocolPoolFeeRate.selector;
        admin[2] = IStaticsHookAdministration.setBasketFeeAllocation.selector;
        admin[3] = IStaticsHookAdministration.setGeneralFeeAllocation.selector;
        _assertExact(StaticsSelectors.phaseTwoProtocolPoolAdmin(), admin);
    }

    function testBasketAdminSelectorsAreInstalledInPhaseTwo() public pure {
        bytes4[] memory expected = new bytes4[](6);
        expected[0] = IStaticsBasketAdmin.setCreationFee.selector;
        expected[1] = IStaticsBasketAdmin.creationFee.selector;
        expected[2] = IStaticsBasketAdmin.setBasketDistributor.selector;
        expected[3] = IStaticsBasketAdmin.isBasketDistributor.selector;
        expected[4] = IStaticsBasketAdmin.setBasketMintRedemptionStakerShareBps.selector;
        expected[5] = IStaticsBasketAdmin.basketMintRedemptionStakerShareBps.selector;
        _assertExact(StaticsSelectors.phaseTwoBasketAdmin(), expected);
        bytes4[] memory full = StaticsSelectors.basketAdmin();
        assertEq(full.length, 8);
        assertEq(full[4], expected[2]);
        assertEq(full[5], expected[3]);
        assertEq(full[6], expected[4]);
        assertEq(full[7], expected[5]);
    }

    function testRestrictedBasketSelectorManifestsAreExact() public pure {
        bytes4[] memory expected = new bytes4[](6);
        expected[0] = IStaticsBasket.createBasket.selector;
        expected[1] = IStaticsBasket.createBasketPrepared.selector;
        expected[2] = IStaticsBasketStaging.createBasketStaged.selector;
        expected[3] = IStaticsBasketStaging.continueBasketLaunch.selector;
        expected[4] = IStaticsBasketStaging.cancelBasketLaunch.selector;
        expected[5] = IStaticsBasketStaging.basketLaunchProgress.selector;
        _assertExact(StaticsSelectors.basketCreation(), expected);
        expected = new bytes4[](3);
        expected[0] = IStaticsBasketPreparation.basketCreationConfigurationHash.selector;
        expected[1] = IStaticsBasketPreparation.prepareBasketToken.selector;
        expected[2] = IStaticsBasketPreparation.preparedBasketContracts.selector;
        _assertExact(StaticsSelectors.basketPreparation(), expected);
        expected = new bytes4[](10);
        expected[0] = IStaticsBasketSettlement.validateBasketPool.selector;
        expected[1] = IStaticsBasketSettlement.authorizeBasketPoolSettlement.selector;
        expected[2] = IStaticsBasketSettlement.authorizeBasketPoolClaim.selector;
        expected[3] = IStaticsBasketSettlement.isBasketToken.selector;
        expected[4] = IStaticsBasketSettlement.settleBasketManagerDelivery.selector;
        expected[5] = IStaticsBasketArbitrage.beginBasketArbitrage.selector;
        expected[6] = IStaticsBasketArbitrage.settleBasketArbitrageInput.selector;
        expected[7] = IStaticsBasketArbitrage.settleBasketArbitrageOutput.selector;
        expected[8] = IStaticsBasketArbitrage.endBasketArbitrage.selector;
        expected[9] = IStaticsBasketSettlement.canAccrueBasketCurrencyRewards.selector;
        _assertExact(StaticsSelectors.basketSettlement(), expected);
        expected = new bytes4[](1);
        expected[0] = IStaticsBasketArbitrage.deployBasketArbitrageReceiver.selector;
        _assertExact(StaticsSelectors.basketArbitrageDeployment(), expected);
        expected = new bytes4[](1);
        expected[0] = IStaticsBasketMarkets.createBasketMarket.selector;
        _assertExact(StaticsSelectors.basketMarkets(), expected);
    }

    function testBasketHolderRewardSelectorManifestIsExact() public pure {
        bytes4[] memory expected = new bytes4[](9);
        expected[0] = IStaticsBasketHolderRewards.fundBasketHolderRewards.selector;
        expected[1] = IStaticsBasketHolderRewards.basketHolderEarned.selector;
        expected[2] = IStaticsBasketHolderRewards.claimBasketHolderRewards.selector;
        expected[3] = IStaticsBasketHolderRewards.claimBasketHolderRewardFor.selector;
        expected[4] = IStaticsBasketHolderRewards.claimForMany.selector;
        expected[5] = IStaticsBasketHolderRewards.basketHolderThirdPartyClaimsAllowed.selector;
        expected[6] = IStaticsBasketHolderRewards.setBasketHolderThirdPartyClaimsAllowed.selector;
        expected[7] = IStaticsBasketHolderRewards.basketHolderRewardReserve.selector;
        expected[8] = IStaticsBasketHolderRewards.syncBasketHolderRewardDust.selector;
        _assertExact(StaticsSelectors.basketHolderRewards(), expected);
    }

    function testGovernanceSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.governance();
        bytes4[] memory expected = new bytes4[](19);
        expected[0] = IStaticsGovernance.guardian.selector;
        expected[1] = IStaticsGovernance.pausedActions.selector;
        expected[2] = IStaticsGovernance.isPaused.selector;
        expected[3] = IStaticsGovernance.setGuardian.selector;
        expected[4] = IStaticsGovernance.pause.selector;
        expected[5] = IStaticsGovernance.unpause.selector;
        expected[6] = IStaticsGovernance.quarantineBasket.selector;
        expected[7] = IStaticsGovernance.releaseBasketQuarantine.selector;
        expected[8] = IStaticsGovernance.decommissionBasket.selector;
        expected[9] = IStaticsGovernance.pauseProtocolSwaps.selector;
        expected[10] = IStaticsGovernance.unpauseProtocolSwaps.selector;
        expected[11] = IStaticsGovernance.quarantineProtocolPool.selector;
        expected[12] = IStaticsGovernance.releaseProtocolPoolQuarantine.selector;
        expected[13] = IStaticsGovernance.protocolSwapsPaused.selector;
        expected[14] = IStaticsGovernance.isProtocolPoolQuarantined.selector;
        expected[15] = IStaticsGovernance.protocolPoolSwapsBlocked.selector;
        expected[16] = IStaticsNonSwapRevenue.nonSwapStakerShareBps.selector;
        expected[17] = IStaticsNonSwapRevenue.setNonSwapStakerShareBps.selector;
        expected[18] = IStaticsBasketImpairment.markBasketAssetImpaired.selector;
        _assertExact(actual, expected);
    }

    function testFlashLoanSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.flashLoan();
        bytes4[] memory expected = new bytes4[](7);
        expected[0] = IStaticsFlashLoan.flashLoan.selector;
        expected[1] = IStaticsFlashLoan.quoteFlashLoan.selector;
        expected[2] = IStaticsFlashLoan.flashLoanAsset.selector;
        expected[3] = IStaticsFlashLoan.quoteFlashLoanAsset.selector;
        expected[4] = IStaticsFlashLoan.maxFlashLoan.selector;
        expected[5] = IStaticsFlashLoan.singleAssetFlashFeeBps.selector;
        expected[6] = IStaticsFlashLoan.setSingleAssetFlashFeeBps.selector;
        _assertExact(actual, expected);
    }

    function testGenesisNFTSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.genesisNFT();
        bytes4[] memory expected = new bytes4[](34);
        expected[0] = IStaticsGenesisIntegration.linkGenesis.selector;
        expected[1] = IStaticsGenesisIntegration.unlinkGenesis.selector;
        expected[2] = IStaticsGenesisIntegration.linkedGenesis.selector;
        expected[3] = IStaticsGenesisIntegration.linkedPosition.selector;
        expected[4] = IStaticsGenesisIntegration.genesisCollection.selector;
        expected[5] = IStaticsGenesisIntegration.genesisRecoveryVault.selector;
        expected[6] = IStaticsGenesisIntegration.genesisRecoveryAsset.selector;
        expected[7] = IStaticsGenesisIntegration.genesisRecoveryReady.selector;
        expected[8] = IStaticsGenesisIntegration.genesisIntegrationReady.selector;
        expected[9] = IStaticsGenesisIntegration.genesisRecoveryCallback.selector;
        expected[10] = IStaticsGenesisIntegration.onGenesisRecovery.selector;
        expected[11] = IStaticsGenesisIntegration.onGenesisTransition.selector;
        expected[12] = IStaticsGenesisIntegration.acceptGenesisDistributorRole.selector;
        expected[13] = IStaticsGenesisIntegration.acceptGenesisConsumerRole.selector;
        expected[14] = IStaticsGenesisIntegration.registerGenesis.selector;
        expected[15] = IStaticsGenesisIntegration.accrueGenesisRewards.selector;
        expected[16] = IStaticsGenesisIntegration.claimGenesisRewards.selector;
        expected[17] = IStaticsGenesisIntegration.claimGenesisOwnerRewards.selector;
        expected[18] = IStaticsGenesisIntegration.claimGenesisTreasuryRewards.selector;
        expected[19] = IStaticsGenesisIntegration.setGenesisRewardShareBps.selector;
        expected[20] = IStaticsGenesisIntegration.checkpointGenesisRecovery.selector;
        expected[21] = IStaticsGenesisIntegration.accrueGenesisRecovery.selector;
        expected[22] = IStaticsGenesisIntegration.migratePendingGenesisRecovery.selector;
        expected[23] = IStaticsGenesisIntegration.acceptPendingGenesisRecovery.selector;
        expected[24] = IStaticsGenesisIntegration.pendingGenesisRewards.selector;
        expected[25] = IStaticsGenesisIntegration.genesisRewardBook.selector;
        expected[26] = IStaticsGenesisIntegration.genesisRegistered.selector;
        expected[27] = IStaticsGenesisIntegration.genesisEffectiveWeight.selector;
        expected[28] = IStaticsGenesisIntegration.genesisTotalWeight.selector;
        expected[29] = IStaticsGenesisIntegration.genesisRewardShareBps.selector;
        expected[30] = IStaticsGenesisIntegration.genesisOwnerClaimable.selector;
        expected[31] = IStaticsGenesisIntegration.pendingGenesisRecovery.selector;
        expected[32] = IStaticsGenesisIntegration.claimAllGenesisRewards.selector;
        expected[33] = IStaticsGenesisIntegration.claimAllGenesisTreasuryRewards.selector;
        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            assertEq(actual[i], expected[i]);
            for (uint256 j; j < i; ++j) {
                assertNotEq(actual[i], actual[j]);
            }
        }
    }

    function testPositionSelectorManifestIncludesFeesAndOwnerIndex() public pure {
        assertEq(type(IModularPositionNFT).interfaceId, bytes4(0x212b8e93));
        assertEq(type(IPositionOwnerIndex).interfaceId, bytes4(0x7ef5913d));
        bytes4[] memory selectors = StaticsSelectors.position();
        assertEq(selectors.length, 27);
        assertEq(selectors[12], IStaticsPosition.createPosition.selector);
        assertEq(selectors[17], IModularPositionNFT.positionState.selector);
        assertEq(selectors[18], IModularPositionNFT.isLegActive.selector);
        assertEq(selectors[26], IERC5192.locked.selector);
        assertEq(selectors[19], IModularPositionNFT.isPositionClosable.selector);
        assertEq(selectors[20], IStaticsPositionModule.createPositionForModule.selector);
        assertEq(selectors[21], IStaticsPositionFees.setPositionCreationFee.selector);
        assertEq(selectors[22], IStaticsPositionFees.positionCreationFee.selector);
        assertEq(selectors[23], IPositionOwnerIndex.positionCount.selector);
        assertEq(selectors[24], IPositionOwnerIndex.positionsOfOwner.selector);
        assertEq(selectors[25], IPositionOwnerIndex.syncPositionOwnerIndex.selector);
        for (uint256 i; i < selectors.length; ++i) {
            for (uint256 j; j < i; ++j) {
                assertNotEq(selectors[i], selectors[j]);
            }
        }
    }

    function testLiquiditySelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.basketLiquidity();
        bytes4[] memory expected = new bytes4[](10);
        expected[0] = IStaticsBasketLiquidity.installCanonicalPoolIntegration.selector;
        expected[1] = IStaticsBasketLiquidity.installLiquidityManager.selector;
        expected[2] = IStaticsBasketLaunchModule.launchBasketPools.selector;
        expected[3] = IStaticsBasketLiquidity.liquidityIntegration.selector;
        expected[4] = IStaticsBasketLiquidity.liquidityManager.selector;
        expected[5] = IStaticsBasketLiquidity.canonicalPool.selector;
        expected[6] = IStaticsBasketLiquidity.basketLiquidityUnwound.selector;
        expected[7] = IStaticsBasketLiquidity.installPermissionedPoolIntegration.selector;
        expected[8] = IStaticsBasketLiquidity.permissionedLiquidityIntegration.selector;
        expected[9] = IStaticsBasketLaunchModule.launchBasketPoolBatch.selector;

        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            assertEq(actual[i], expected[i]);
            for (uint256 j; j < i; ++j) {
                assertNotEq(actual[i], actual[j]);
            }
        }
    }

    function testLiquidityLifecycleSelectorManifestIsExact() public pure {
        bytes4[] memory selectors = StaticsSelectors.basketLiquidityLifecycle();
        assertEq(selectors.length, 2);
        assertEq(selectors[0], IStaticsBasketLiquidity.unwindBasketLiquidity.selector);
        assertEq(selectors[1], IStaticsBasketLiquidity.unwindBasketMarket.selector);
    }

    function testProtocolPoolCreationSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.protocolPoolCreation();
        bytes4[] memory expected = new bytes4[](3);
        expected[0] = IStaticsProtocolPools.quotePool.selector;
        expected[1] = IStaticsProtocolPools.createPool.selector;
        expected[2] = IStaticsProtocolPools.invalidatePoolCreationNonce.selector;
        _assertExact(actual, expected);

        bytes4[] memory phaseOne = new bytes4[](3);
        phaseOne[0] = IStaticsProtocolPools.quotePool.selector;
        phaseOne[1] = IStaticsProtocolPools.createPool.selector;
        phaseOne[2] = IStaticsProtocolPools.invalidatePoolCreationNonce.selector;
        _assertExact(StaticsSelectors.phaseOneProtocolPoolCreation(), phaseOne);
    }

    function testPermissionedAndRewardPolicySelectorManifestsAreExact() public pure {
        bytes4[] memory reward = new bytes4[](5);
        reward[0] = IStaticsRewardPolicy.addRewardRestriction.selector;
        reward[1] = IStaticsRewardPolicy.removeRewardRestriction.selector;
        reward[2] = IStaticsRewardPolicy.rewardRestricted.selector;
        reward[3] = IStaticsRewardPolicy.rewardRestrictionNonce.selector;
        reward[4] = IStaticsRewardPolicy.rewardRestrictionTimestamp.selector;
        _assertExact(StaticsSelectors.rewardPolicy(), reward);

        bytes4[] memory creation = new bytes4[](3);
        creation[0] = IStaticsPermissionedPools.quotePermissionedPool.selector;
        creation[1] = IStaticsPermissionedPools.createPermissionedPool.selector;
        creation[2] = IStaticsPermissionedPools.invalidatePermissionedAuthorizationNonce.selector;
        _assertExact(StaticsSelectors.permissionedPoolCreation(), creation);

        bytes4[] memory admin = new bytes4[](7);
        admin[0] = IStaticsPermissionedPools.applyPermissionedPoolTerms.selector;
        admin[1] = IStaticsPermissionedPools.replacePermissionedPoolController.selector;
        admin[2] = IStaticsPermissionedPools.invalidatePermissionedConfigurationNonce.selector;
        admin[3] = IStaticsPermissionedPools.decommissionPermissionedPool.selector;
        admin[4] = IStaticsPermissionedPools.setPermissionedTrustedPeriphery.selector;
        admin[5] = IStaticsPermissionedPools.permissionedTermsDigest.selector;
        admin[6] = IStaticsPermissionedPools.permissionedControllerReplacementDigest.selector;
        _assertExact(StaticsSelectors.permissionedPoolAdmin(), admin);

        bytes4[] memory views = new bytes4[](3);
        views[0] = IStaticsPermissionedPools.permissionedPool.selector;
        views[1] = IStaticsPermissionedPools.isPermissionedPool.selector;
        views[2] = IStaticsPermissionedPools.isPermissionedAuthorizationNonceUsed.selector;
        _assertExact(StaticsSelectors.permissionedPoolView(), views);
    }

    function testProtocolPoolAdminSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.protocolPoolAdmin();
        bytes4[] memory expected = new bytes4[](12);
        expected[0] = IStaticsProtocolPools.setPoolCreationFee.selector;
        expected[1] = IStaticsProtocolPools.setDefaultProtocolPoolFeeRate.selector;
        expected[2] = IStaticsProtocolPools.setProtocolPoolFeeRate.selector;
        expected[3] = IStaticsProtocolPools.clearProtocolPoolFeeRate.selector;
        expected[4] = IStaticsProtocolPools.setBasketFeeAllocation.selector;
        expected[5] = IStaticsProtocolPools.setGeneralFeeAllocation.selector;
        expected[6] = IStaticsProtocolPools.beginGeneralPoolDecommission.selector;
        expected[7] = IStaticsProtocolPools.finalizeGeneralPoolDecommission.selector;
        expected[8] = IStaticsProtocolPools.replaceLiquidityManager.selector;
        expected[9] = IStaticsHookAdministration.setDefaultProtocolPoolFeeRate.selector;
        expected[10] = IStaticsHookAdministration.setBasketFeeAllocation.selector;
        expected[11] = IStaticsHookAdministration.setGeneralFeeAllocation.selector;
        _assertExact(actual, expected);
    }

    function testProtocolPoolMaintenanceSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.protocolPoolMaintenance();
        bytes4[] memory expected = new bytes4[](2);
        expected[0] = IStaticsProtocolPools.setProtocolPoolMaintenanceConfig.selector;
        expected[1] = IStaticsProtocolPools.settleProtocolPoolRevenue.selector;
        _assertExact(actual, expected);
    }

    function testProtocolPoolViewSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.protocolPoolView();
        bytes4[] memory expected = new bytes4[](17);
        expected[0] = IStaticsProtocolPools.protocolPool.selector;
        expected[1] = IStaticsProtocolPools.isProtocolPool.selector;
        expected[2] = IStaticsProtocolPools.poolCreationFee.selector;
        expected[3] = IStaticsProtocolPools.isPoolCreationNonceUsed.selector;
        expected[4] = IStaticsProtocolPools.basketFeeAllocation.selector;
        expected[5] = IStaticsProtocolPools.generalFeeAllocation.selector;
        expected[6] = IStaticsProtocolPools.defaultProtocolPoolFeeRate.selector;
        expected[7] = IStaticsProtocolPools.protocolPoolFeeRate.selector;
        expected[8] = IStaticsProtocolPools.protocolPoolCreator.selector;
        expected[9] = IStaticsProtocolPools.protocolPoolMaintenanceConfig.selector;
        expected[10] = IStaticsProtocolPools.protocolPolActivationFee.selector;
        expected[11] = IStaticsProtocolPools.protocolPolOperator.selector;
        expected[12] = IStaticsProtocolPools.protocolPolPosition.selector;
        expected[13] = IStaticsProtocolPools.protocolPolPositionIds.selector;
        expected[14] = IStaticsHookAdministration.defaultProtocolPoolFeeRate.selector;
        expected[15] = IStaticsHookAdministration.basketFeeAllocation.selector;
        expected[16] = IStaticsHookAdministration.generalFeeAllocation.selector;
        _assertExact(actual, expected);
    }

    function testProtocolRevenueSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.protocolRevenue();
        bytes4[] memory expected = new bytes4[](10);
        expected[0] = IStaticsProtocolRevenue.routeProtocolSwapFees.selector;
        expected[1] = IStaticsProtocolRevenue.claimCreatorRevenue.selector;
        expected[2] = IStaticsProtocolRevenue.creatorRevenue.selector;
        expected[3] = IStaticsProtocolRevenue.totalCreatorRevenue.selector;
        expected[4] = IStaticsProtocolRevenue.canAccrueBasketRewards.selector;
        expected[5] = IStaticsProtocolRevenue.protocolPolFundingConfig.selector;
        expected[6] = IStaticsProtocolRevenue.proposePoolCreator.selector;
        expected[7] = IStaticsProtocolRevenue.acceptPoolCreator.selector;
        expected[8] = IStaticsProtocolRevenue.setCreatorRevenueRecipient.selector;
        expected[9] = IStaticsProtocolRevenue.poolCreatorConfiguration.selector;
        _assertExact(actual, expected);
    }

    function _assertExact(bytes4[] memory actual, bytes4[] memory expected) private pure {
        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            assertEq(actual[i], expected[i]);
            for (uint256 j; j < i; ++j) {
                assertNotEq(actual[i], actual[j]);
            }
        }
    }

    function _copy(bytes4[] memory source, bytes4[] memory destination, uint256 cursor) private pure returns (uint256) {
        for (uint256 i; i < source.length; ++i) {
            destination[cursor++] = source[i];
        }
        return cursor;
    }

    function testPositionPortfolioSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.positionPortfolio();
        bytes4[] memory expected = new bytes4[](3);
        expected[0] = IStaticsPositionPortfolio.positionPortfolioCounts.selector;
        expected[1] = IStaticsPositionPortfolio.riskSeriesIdsOfPosition.selector;
        expected[2] = IStaticsPositionPortfolio.morphoMarketIdsOfPosition.selector;
        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            assertEq(actual[i], expected[i]);
            for (uint256 j; j < i; ++j) {
                assertNotEq(actual[i], actual[j]);
            }
        }
    }

    function testMorphoSelectorManifestsAreExactAndCollisionFree() public pure {
        bytes4[] memory admin = StaticsSelectors.morphoAdmin();
        bytes4[] memory actions = StaticsSelectors.morphoActions();
        bytes4[] memory settlement = StaticsSelectors.morphoSettlement();
        bytes4[] memory recovery = StaticsSelectors.morphoRecovery();
        bytes4[] memory views = StaticsSelectors.morphoView();
        assertEq(admin.length, 5);
        assertEq(actions.length, 4);
        assertEq(settlement.length, 6);
        assertEq(recovery.length, 1);
        assertEq(views.length, 10);
        bytes4[] memory all = new bytes4[](26);
        for (uint256 i; i < admin.length; ++i) {
            all[i] = admin[i];
        }
        for (uint256 i; i < actions.length; ++i) {
            all[admin.length + i] = actions[i];
        }
        for (uint256 i; i < settlement.length; ++i) {
            all[admin.length + actions.length + i] = settlement[i];
        }
        for (uint256 i; i < recovery.length; ++i) {
            all[admin.length + actions.length + settlement.length + i] = recovery[i];
        }
        for (uint256 i; i < views.length; ++i) {
            all[admin.length + actions.length + settlement.length + recovery.length + i] = views[i];
        }
        for (uint256 i; i < all.length; ++i) {
            for (uint256 j; j < i; ++j) {
                assertNotEq(all[i], all[j]);
            }
        }
        assertEq(admin[0], IStaticsMorpho.initializeMorphoIntegration.selector);
        assertEq(admin[1], bytes4(keccak256("registerMorphoMarket((address,address,address,address,uint256),uint8)")));
        assertEq(actions[0], IStaticsMorpho.deployMorphoCollateral.selector);
        assertEq(settlement[2], IStaticsMorpho.recoverMorphoAccountToken.selector);
        assertEq(settlement[3], IStaticsMorpho.syncMorpho.selector);
        assertEq(settlement[4], IStaticsMorpho.syncMorphoForModule.selector);
        assertEq(settlement[5], IStaticsMorpho.liquidateMorphoAndSync.selector);
        assertEq(recovery[0], IStaticsMorpho.withdrawUntrackedMorphoCollateral.selector);
        assertEq(views[0], IStaticsMorpho.morpho.selector);
        assertEq(views[9], IStaticsMorpho.enforceMorphoAccountEmpty.selector);
    }

    function testBorrowLiquiditySelectorManifestIsExact() public pure {
        bytes4[] memory selectors = StaticsSelectors.borrowLiquidity();
        assertEq(selectors.length, 1);
        assertEq(selectors[0], IStaticsBorrowLiquidity.borrowAndProvideLiquidity.selector);
    }

    function testLendingSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory lending = StaticsSelectors.lending();
        bytes4[] memory recovery = StaticsSelectors.lendingRecovery();
        bytes4[] memory expectedLending = new bytes4[](7);
        expectedLending[0] = IStaticsLending.borrow.selector;
        expectedLending[1] = IStaticsLending.repay.selector;
        expectedLending[2] = IStaticsLending.extend.selector;
        expectedLending[3] = IStaticsLending.offset.selector;
        expectedLending[4] = IStaticsLending.claimReleased.selector;
        expectedLending[5] = 0xf234b152;
        expectedLending[6] = 0x9ebd0e8c;

        bytes4[] memory expectedRecovery = new bytes4[](11);
        expectedRecovery[0] = IStaticsLending.recover.selector;
        expectedRecovery[1] = IStaticsLending.quoteBorrow.selector;
        expectedRecovery[2] = IStaticsLending.quoteRecovery.selector;
        expectedRecovery[3] = IStaticsLending.quoteExtension.selector;
        expectedRecovery[4] = IStaticsLending.loan.selector;
        expectedRecovery[5] = IStaticsLending.outstandingPrincipal.selector;
        expectedRecovery[6] = IStaticsLending.recoveryGracePeriod.selector;
        expectedRecovery[7] = IStaticsLending.closeImpaired.selector;
        expectedRecovery[8] = IStaticsLending.syncCreditLock.selector;
        expectedRecovery[9] = IStaticsLending.walletCredit.selector;
        expectedRecovery[10] = IStaticsLending.requiredCreditLock.selector;
        _assertExact(lending, expectedLending);
        _assertExact(recovery, expectedRecovery);
        for (uint256 i; i < lending.length; ++i) {
            for (uint256 j; j < recovery.length; ++j) {
                assertNotEq(lending[i], recovery[j]);
            }
        }
    }

    function testGlobalRewardsSelectorManifestIsExactAndCollisionFree() public pure {
        bytes4[] memory actual = StaticsSelectors.globalRewards();
        bytes4[] memory expected = new bytes4[](23);
        expected[0] = IStaticsGlobalRewards.createAndStake.selector;
        expected[1] = IStaticsGlobalRewards.stake.selector;
        expected[2] = IStaticsGlobalRewards.unstake.selector;
        expected[3] = IStaticsGlobalRewards.optInRewardAssets.selector;
        expected[4] = IStaticsGlobalRewards.optOutRewardAssets.selector;
        expected[5] = IStaticsGlobalRewards.claimRewards.selector;
        expected[6] = IStaticsGlobalRewards.distributeTreasuryFees.selector;
        expected[7] = IStaticsGlobalRewards.rewardAsset.selector;
        expected[8] = IStaticsGlobalRewards.maxRewardAssetsPerPosition.selector;
        expected[9] = IStaticsGlobalRewards.rewardEligibilityDelay.selector;
        expected[10] = IStaticsGlobalRewards.rewardEligibilityBucketSize.selector;
        expected[11] = IStaticsGlobalRewards.stakingToken.selector;
        expected[12] = IStaticsGlobalRewards.totalStaked.selector;
        expected[13] = IStaticsGlobalRewards.treasuryAccrued.selector;
        expected[14] = IStaticsGlobalRewards.canAccrueStakerRewards.selector;
        expected[15] = IStaticsGlobalRewards.unfundedSwapRewards.selector;
        expected[16] = IStaticsGlobalRewards.fundedGlobalRewards.selector;
        expected[17] = IStaticsGlobalRewards.outstandingGlobalRewardLiability.selector;
        expected[18] = IStaticsGlobalRewards.settlePublicSwapRewards.selector;
        expected[19] = IStaticsGlobalRewards.checkpointRewardAssets.selector;
        expected[20] = IStaticsGlobalRewards.rewardBookNeedsCheckpoint.selector;
        expected[21] = IStaticsGlobalRewards.hardMaxRewardAssetsPerPosition.selector;
        expected[22] = IStaticsGlobalRewards.increaseMaxRewardAssetsPerPosition.selector;
        assertEq(actual.length, expected.length);
        for (uint256 i; i < actual.length; ++i) {
            assertEq(actual[i], expected[i]);
            for (uint256 j; j < i; ++j) {
                assertNotEq(actual[i], actual[j]);
            }
        }
    }
}
