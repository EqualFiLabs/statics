// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {IERC5192} from "../../src/interfaces/IERC5192.sol";
import {IModularPositionNFT} from "../../src/interfaces/IModularPositionNFT.sol";
import {IStaticsGenesisIntegration} from "../../src/interfaces/IStaticsGenesisIntegration.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsPosition} from "../../src/interfaces/IStaticsPosition.sol";
import {IStaticsPositionPortfolio} from "../../src/interfaces/IStaticsPositionPortfolio.sol";
import {GenesisCreditRecoveryQuote, GenesisPurchaseQuote} from "../../src/interfaces/IStaticsGenesisVault.sol";
import {GenesisNFTFacet} from "../../src/facets/GenesisNFTFacet.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {LibPosition} from "../../src/position/LibPosition.sol";
import {PositionNFTFacet} from "../../src/position/PositionNFTFacet.sol";
import {StaticsGenesis} from "../../src/tokens/StaticsGenesis.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {GenesisPositionIntegrationFixture} from "../helpers/GenesisPositionIntegrationFixture.sol";

contract GenesisPositionIntegrationTest is GenesisPositionIntegrationFixture {
    struct ComposedRecoverySnapshot {
        bytes32 collateralHash;
        bytes32 loanHash;
        bytes32 portfolioHash;
        uint256 rewardA;
        uint256 rewardB;
        uint40 pendingEligibleAt;
        uint256 positionNonce;
        uint256 positionObligations;
    }

    function testTierZeroLinkLocksBothNFTsWithoutChangingBaseWeight() external {
        _buyGenesis(alice, 1);
        uint256 positionId = _createPosition(alice);

        vm.prank(alice);
        integration.linkGenesis(positionId, 1);

        assertEq(integration.linkedPosition(1), positionId);
        assertEq(integration.linkedGenesis(positionId), 1);
        assertTrue(genesis.locked(1));
        assertTrue(IERC5192(address(diamond)).locked(positionId));
        assertTrue(
            IStaticsPosition(address(diamond)).isLegActive(positionId, LibPosition.genesisLegKey(address(diamond), 1))
        );
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).rewardMultiplierBps, 10_000);

        vm.prank(alice);
        IERC721(address(diamond)).transferFrom(alice, alice, positionId);
        vm.prank(alice);
        genesis.transferFrom(alice, alice, 1);

        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(PositionNFTFacet.PositionLocked.selector, positionId));
        IERC721(address(diamond)).transferFrom(alice, bob, positionId);
        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(StaticsGenesis.GenesisLocked.selector, 1));
        genesis.transferFrom(alice, bob, 1);
    }

    function testTierFourLinkUsesEffectiveWeightWithoutChangingPrincipal() external {
        _buyGenesis(alice, 2);
        _activate(alice, 2, 4);
        stakingAsset.mint(alice, 100 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 100 ether);
        uint256 positionId = globalRewards.createAndStake(100 ether, alice, _asset(address(assetA)));
        uint40 eligibleAt = globalRewards.rewardSelection(positionId, address(assetA)).eligibleAt;
        vm.warp(eligibleAt);
        globalRewards.checkpointRewardAssets(_asset(address(assetA)));
        integration.linkGenesis(positionId, 2);
        vm.stopPrank();

        IStaticsGlobalRewards.RewardAssetView memory book = globalRewards.rewardAsset(address(assetA));
        vm.prank(alice);
        IStaticsGlobalRewards.StakePositionView memory stake = globalRewards.stakePosition(positionId);
        assertEq(stake.stakedBalance, 100 ether);
        assertEq(stake.rewardMultiplierBps, 12_500);
        assertEq(globalRewards.totalStaked(), 100 ether);
        assertEq(book.eligibleStake, 100 ether);
        assertEq(book.eligibleWeight, 125 ether);
    }

    function testActivationWhileLinkedChangesOnlyFutureRewardWeight() external {
        _buyGenesis(alice, 3);
        _activate(alice, 3, 1);
        stakingAsset.mint(alice, 100 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 100 ether);
        uint256 positionId = globalRewards.createAndStake(100 ether, alice, _asset(address(assetA)));
        integration.linkGenesis(positionId, 3);
        uint40 eligibleAt = globalRewards.rewardSelection(positionId, address(assetA)).eligibleAt;
        vm.stopPrank();
        _fundActivation(alice, 90_000 ether);
        vm.prank(alice);
        activationRegistry.activate(3, 4);
        vm.prank(alice);
        IStaticsGlobalRewards.RewardSelectionView memory selection =
            globalRewards.rewardSelection(positionId, address(assetA));

        assertEq(selection.pendingStake, 100 ether);
        assertEq(selection.pendingWeight, 125 ether);
        assertEq(selection.eligibleAt, eligibleAt);
    }

    function testOnlyActualOwnersCanLinkEvenWhenOperatorApprovalsExist() external {
        _buyGenesis(alice, 4);
        uint256 positionId = _createPosition(alice);
        vm.startPrank(alice);
        genesis.approve(bob, 4);
        IERC721(address(diamond)).approve(bob, positionId);
        vm.stopPrank();

        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(GenesisNFTFacet.NotAssetOwner.selector, 4, bob, alice));
        integration.linkGenesis(positionId, 4);
    }

    function testUnlinkDuringActiveCreditRemovesBoostButPreservesCredit() external {
        _buyGenesis(alice, 5);
        _activate(alice, 5, 4);
        uint256 positionId = _createPosition(alice);
        vm.prank(alice);
        integration.linkGenesis(positionId, 5);
        vm.warp(epochEnd);
        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(5, 100_000 ether);

        vm.prank(alice);
        integration.unlinkGenesis(positionId, 5);

        assertTrue(vault.creditActive(5));
        assertEq(genesis.ownerOf(5), alice);
        assertEq(IERC721(address(diamond)).ownerOf(positionId), alice);
        assertEq(integration.linkedPosition(5), 0);
        assertEq(integration.linkedGenesis(positionId), 0);
        assertFalse(IERC5192(address(diamond)).locked(positionId));
        assertTrue(genesis.locked(5));
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).rewardMultiplierBps, 10_000);
    }

    function testCreditDrawExtensionAndRepayPreserveLinkMultiplierAndRewards() external {
        _buyGenesis(alice, 7);
        _activate(alice, 7, 4);
        uint256 positionId = _createPosition(alice);
        vm.prank(alice);
        integration.linkGenesis(positionId, 7);
        vm.warp(epochEnd);

        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(7, 100_000 ether);
        uint40 maturityBefore = vault.credit(7).maturity;
        uint256 pendingBefore = integration.pendingGenesisRewards(7, address(stakingAsset));
        vm.prank(alice);
        IStaticsGlobalRewards.StakePositionView memory stakeBefore = globalRewards.stakePosition(positionId);

        vm.prank(alice);
        vault.drawGenesisCredit{value: ORIGINATION_FEE}(7, 20_000 ether);

        assertEq(vault.credit(7).principal, 120_000 ether);
        assertEq(vault.credit(7).maturity, maturityBefore);
        assertEq(integration.linkedPosition(7), positionId);
        assertEq(integration.linkedGenesis(positionId), 7);
        assertEq(integration.pendingGenesisRewards(7, address(stakingAsset)), pendingBefore);
        assertTrue(genesis.locked(7));
        assertTrue(IERC5192(address(diamond)).locked(positionId));
        vm.prank(alice);
        IStaticsGlobalRewards.StakePositionView memory stakeAfterDraw = globalRewards.stakePosition(positionId);
        assertEq(stakeAfterDraw.stakedBalance, stakeBefore.stakedBalance);
        assertEq(stakeAfterDraw.rewardMultiplierBps, stakeBefore.rewardMultiplierBps);

        vm.startPrank(alice);
        vault.extendGenesisCredit{value: EXTENSION_FEE}(7);
        stakingAsset.approve(address(vault), 120_000 ether);
        vault.repayGenesisCredit(7, 120_000 ether);
        vm.stopPrank();

        assertFalse(vault.creditActive(7));
        assertEq(integration.linkedPosition(7), positionId);
        assertEq(integration.linkedGenesis(positionId), 7);
        assertTrue(genesis.locked(7));
        assertTrue(IERC5192(address(diamond)).locked(positionId));
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).rewardMultiplierBps, 12_500);
    }

    function testUnlinkRestoresIndependentTransfersWithoutMovingCustody() external {
        _buyGenesis(alice, 6);
        uint256 positionId = _createPosition(alice);
        vm.startPrank(alice);
        integration.linkGenesis(positionId, 6);
        integration.unlinkGenesis(positionId, 6);
        IERC721(address(diamond)).transferFrom(alice, bob, positionId);
        genesis.transferFrom(alice, bob, 6);
        vm.stopPrank();

        assertEq(IERC721(address(diamond)).ownerOf(positionId), bob);
        assertEq(genesis.ownerOf(6), bob);
        assertEq(activationRegistry.multiplierBps(6), 10_000);
    }

    function testRegistrationPersistsAcrossTransferAndRewardsFollowNewOwner() external {
        _buyAndRegister(alice, 8);
        _buyAndRegister(bob, 9);
        _queueRewards(2_000 ether, 200 ether);
        feeReceiver.harvest();

        assertEq(stakingAsset.balanceOf(address(diamond)), 0, "transfer setup pulled rewards");
        vm.prank(alice);
        genesis.transferFrom(alice, bob, 8);

        assertTrue(integration.genesisRegistered(8));
        assertEq(integration.genesisEffectiveWeight(8), 10_000);
        assertEq(integration.genesisOwnerClaimable(alice, address(stakingAsset)), 900 ether);
        assertEq(integration.genesisOwnerClaimable(alice, address(numeraire)), 90 ether);
        assertEq(stakingAsset.balanceOf(address(diamond)), 0, "transfer moved reward tokens");

        _queueRewards(2_000 ether, 200 ether);
        integration.accrueGenesisRewards();
        vm.prank(bob);
        assertEq(integration.claimGenesisRewards(8, address(stakingAsset), bob), 900 ether);
        vm.prank(alice);
        assertEq(integration.claimGenesisOwnerRewards(address(stakingAsset), alice), 900 ether);
    }

    function testClaimAllGenesisRewardsHarvestsBothAssetsAndPriorOwnerCredits() external {
        _buyAndRegister(alice, 20);
        _buyAndRegister(alice, 21);
        _buyAndRegister(alice, 22);
        _queueRewards(3_000 ether, 300 ether);
        integration.accrueGenesisRewards();
        vm.prank(alice);
        genesis.transferFrom(alice, bob, 22);
        _queueRewards(3_000 ether, 300 ether);

        uint256[] memory genesisIds = new uint256[](3);
        genesisIds[0] = 20;
        genesisIds[1] = 21;
        genesisIds[2] = 20;
        uint256 staticsBefore = stakingAsset.balanceOf(bob);
        uint256 numeraireBefore = numeraire.balanceOf(bob);
        vm.prank(alice);
        (uint256 staticsAmount, uint256 numeraireAmount) = integration.claimAllGenesisRewards(genesisIds, bob);

        assertEq(staticsAmount, 4_500 ether);
        assertEq(numeraireAmount, 450 ether);
        assertEq(stakingAsset.balanceOf(bob) - staticsBefore, staticsAmount);
        assertEq(numeraire.balanceOf(bob) - numeraireBefore, numeraireAmount);
        assertEq(integration.genesisOwnerClaimable(alice, address(stakingAsset)), 0);
        assertEq(integration.genesisOwnerClaimable(alice, address(numeraire)), 0);
        assertEq(integration.pendingGenesisRewards(20, address(stakingAsset)), 0);
        assertEq(integration.pendingGenesisRewards(21, address(stakingAsset)), 0);
        assertEq(integration.pendingGenesisRewards(22, address(stakingAsset)), 900 ether);
        assertEq(feeReceiver.cumulativeHarvested(address(stakingAsset)), 6_000 ether);
        assertEq(feeReceiver.cumulativeHarvested(address(numeraire)), 600 ether);
    }

    function testClaimAllGenesisTreasuryRewardsHarvestsBothAssets() external {
        _buyAndRegister(alice, 23);
        _queueRewards(1_000 ether, 100 ether);

        vm.prank(treasury);
        (uint256 staticsAmount, uint256 numeraireAmount) = integration.claimAllGenesisTreasuryRewards(treasury);

        assertEq(staticsAmount, 100 ether);
        assertEq(numeraireAmount, 10 ether);
        assertEq(integration.pendingGenesisRewards(23, address(stakingAsset)), 900 ether);
        assertEq(integration.pendingGenesisRewards(23, address(numeraire)), 90 ether);
    }

    function testGenesisOwnerClaimLazilyHarvestsBothAssets() external {
        _buyAndRegister(alice, 24);
        _buyAndRegister(bob, 25);
        _queueRewards(2_000 ether, 200 ether);
        integration.accrueGenesisRewards();
        vm.prank(alice);
        genesis.transferFrom(alice, bob, 24);
        _queueRewards(2_000 ether, 200 ether);

        vm.prank(alice);
        assertEq(integration.claimGenesisOwnerRewards(address(stakingAsset), alice), 900 ether);

        assertEq(feeReceiver.cumulativeHarvested(address(stakingAsset)), 4_000 ether);
        assertEq(feeReceiver.cumulativeHarvested(address(numeraire)), 400 ether);
        assertEq(integration.pendingGenesisRewards(24, address(stakingAsset)), 900 ether);
        assertEq(integration.pendingGenesisRewards(25, address(stakingAsset)), 1_800 ether);
        assertEq(integration.genesisOwnerClaimable(alice, address(numeraire)), 90 ether);
    }

    function testTransferResetsActivationWithoutResettingRegistration() external {
        _buyAndRegister(alice, 10);
        _activate(alice, 10, 4);
        assertEq(integration.genesisEffectiveWeight(10), 12_500);

        vm.prank(alice);
        genesis.transferFrom(alice, bob, 10);

        assertEq(activationRegistry.tierOf(10), 0);
        assertTrue(integration.genesisRegistered(10));
        assertEq(integration.genesisEffectiveWeight(10), 10_000);
    }

    function testRewardsUseIsolatedCustodyAndTreasuryReceivesConfiguredShare() external {
        _buyAndRegister(alice, 11);
        _queueRewards(1_000 ether, 100 ether);
        integration.accrueGenesisRewards();

        bytes32 account = custody.genesisRewardCustodyAccount();
        assertEq(custody.reservedByAccount(account, address(stakingAsset)), 1_000 ether);
        assertEq(custody.reservedByAccount(account, address(numeraire)), 100 ether);
        IStaticsGenesisIntegration.GenesisRewardBookView memory book =
            integration.genesisRewardBook(address(stakingAsset));
        assertEq(book.treasuryClaimable, 100 ether);
        assertEq(integration.pendingGenesisRewards(11, address(stakingAsset)), 900 ether);

        vm.prank(treasury);
        assertEq(integration.claimGenesisTreasuryRewards(address(stakingAsset), treasury), 100 ether);
        vm.prank(alice);
        assertEq(integration.claimGenesisRewards(11, address(stakingAsset), alice), 900 ether);
        assertEq(custody.reservedByAccount(account, address(stakingAsset)), 0);
    }

    function testRecoveryPreservesRegistrationButRemovesBothRewardWeights() external {
        _buyAndRegister(alice, 12);
        _activate(alice, 12, 4);
        uint256 positionId = _createPosition(alice);
        vm.prank(alice);
        integration.linkGenesis(positionId, 12);
        _queueRewards(1_000 ether, 0);
        integration.accrueGenesisRewards();

        vm.warp(epochEnd);
        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(12, 100_000 ether);
        vm.warp(uint256(vault.creditRecoverableAt(12)) + 1);
        vm.prank(bob);
        vault.recoverGenesisCredit(12);

        assertTrue(integration.genesisRegistered(12));
        assertEq(integration.genesisEffectiveWeight(12), 0);
        assertEq(integration.genesisTotalWeight(), 0);
        assertEq(integration.linkedPosition(12), 0);
        assertEq(integration.linkedGenesis(positionId), 0);
        assertEq(genesis.ownerOf(12), address(vault));
        assertEq(IERC721(address(diamond)).ownerOf(positionId), alice);
        assertEq(activationRegistry.tierOf(12), 0);
        assertGt(integration.pendingGenesisRecovery(), 0);
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).rewardMultiplierBps, 10_000);
        vm.prank(alice);
        assertEq(integration.claimGenesisOwnerRewards(address(stakingAsset), alice), 900 ether);
    }

    function testDeferredRecoveryIndexesWhenSameGenesisIsReacquired() external {
        _buyAndRegister(alice, 13);
        assertEq(integration.genesisTotalWeight(), 10_000);

        vm.warp(epochEnd);
        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(13, 100_000 ether);
        GenesisCreditRecoveryQuote memory recoveryQuote = vault.quoteGenesisCreditRecovery(13);
        vm.warp(uint256(recoveryQuote.recoverableAt) + 1);
        vm.prank(bob);
        vault.recoverGenesisCredit(13);

        assertTrue(integration.genesisRegistered(13));
        assertEq(integration.genesisEffectiveWeight(13), 0);
        assertEq(integration.genesisTotalWeight(), 0);
        assertEq(integration.pendingGenesisRecovery(), recoveryQuote.genesisDistribution);
        assertEq(genesis.ownerOf(13), address(vault));

        stakingAsset.mint(bob, GENESIS_PRICE);
        GenesisPurchaseQuote memory purchaseQuote = vault.quoteGenesisPurchase();
        vm.startPrank(bob);
        stakingAsset.approve(address(vault), GENESIS_PRICE);
        vault.buyGenesis{value: purchaseQuote.requiredNative}(13, bob);
        vm.stopPrank();

        assertEq(genesis.ownerOf(13), bob);
        assertTrue(integration.genesisRegistered(13));
        assertEq(integration.genesisEffectiveWeight(13), 10_000);
        assertEq(integration.genesisTotalWeight(), 10_000);
        assertEq(integration.pendingGenesisRecovery(), 0);
        assertEq(integration.pendingGenesisRewards(13, address(stakingAsset)), recoveryQuote.genesisDistribution);
        vm.prank(bob);
        assertEq(integration.claimGenesisRewards(13, address(stakingAsset), bob), recoveryQuote.genesisDistribution);
    }

    function testPermissionlessRecoveryPreservesComposedPositionState() external {
        (uint256 basketId, address basketToken) = _createDefaultBasket(0, 0);
        _buyAndRegister(alice, 14);
        _activate(alice, 14, 4);

        address[] memory rewardAssets = _assets(address(assetA), address(assetB));
        stakingAsset.mint(alice, 130 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 130 ether);
        uint256 positionId = globalRewards.createAndStake(100 ether, alice, rewardAssets);
        vm.warp(globalRewards.rewardSelection(positionId, address(assetA)).eligibleAt);
        globalRewards.checkpointRewardAssets(rewardAssets);
        integration.linkGenesis(positionId, 14);
        vm.stopPrank();

        uint256[] memory mintInputs = baskets.quoteMint(basketId, 5 ether);
        _fundAndApprove(alice, mintInputs[0], mintInputs[1]);
        vm.startPrank(alice);
        baskets.mint(basketId, 5 ether, alice, LibPackedAmounts.pack(mintInputs));
        (uint256 loanId,) = lending.borrow(basketId, 5 ether, alice);
        vm.stopPrank();

        vm.warp(epochEnd);
        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(14, 100_000 ether);
        uint256 recoverableAt = vault.creditRecoverableAt(14);
        vm.warp(recoverableAt - 25 hours);
        vm.prank(alice);
        globalRewards.stake(positionId, 10 ether);
        vm.warp(recoverableAt + 1);

        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibGlobalRewards.RewardBookNeedsCheckpoint.selector, address(assetA)));
        vault.recoverGenesisCredit(14);
        vm.prank(bob);
        globalRewards.checkpointRewardAssets(rewardAssets);

        vm.prank(alice);
        globalRewards.stake(positionId, 20 ether);
        ComposedRecoverySnapshot memory beforeRecovery =
            _composedRecoverySnapshot(positionId, basketToken, loanId, rewardAssets);
        assertGt(beforeRecovery.rewardA, 0);
        assertGt(beforeRecovery.rewardB, 0);

        vm.prank(bob);
        vault.recoverGenesisCredit(14);

        ComposedRecoverySnapshot memory afterRecovery =
            _composedRecoverySnapshot(positionId, basketToken, loanId, rewardAssets);
        assertEq(afterRecovery.collateralHash, beforeRecovery.collateralHash);
        assertEq(afterRecovery.loanHash, beforeRecovery.loanHash);
        assertEq(afterRecovery.portfolioHash, beforeRecovery.portfolioHash);
        assertEq(afterRecovery.rewardA, beforeRecovery.rewardA);
        assertEq(afterRecovery.rewardB, beforeRecovery.rewardB);
        assertEq(afterRecovery.pendingEligibleAt, beforeRecovery.pendingEligibleAt);
        assertEq(afterRecovery.positionObligations, beforeRecovery.positionObligations);
        assertGt(afterRecovery.positionNonce, beforeRecovery.positionNonce);
        assertEq(IERC721(address(diamond)).ownerOf(positionId), alice);
        assertEq(integration.linkedPosition(14), 0);
        assertEq(integration.linkedGenesis(positionId), 0);
        assertFalse(IERC5192(address(diamond)).locked(positionId));
        assertTrue(
            IStaticsPosition(address(diamond)).isLegActive(positionId, LibPosition.stakingLegKey(address(diamond)))
        );

        vm.prank(alice);
        IStaticsGlobalRewards.StakePositionView memory stake = globalRewards.stakePosition(positionId);
        vm.prank(alice);
        IStaticsGlobalRewards.RewardSelectionView memory selection =
            globalRewards.rewardSelection(positionId, address(assetA));
        assertEq(stake.stakedBalance, 130 ether);
        assertEq(stake.rewardMultiplierBps, 10_000);
        assertEq(selection.eligibleStake, 110 ether);
        assertEq(selection.eligibleWeight, 110 ether);
        assertEq(selection.pendingStake, 20 ether);
        assertEq(selection.pendingWeight, 20 ether);

        uint256[] memory minimums = new uint256[](2);
        minimums[0] = beforeRecovery.rewardA;
        minimums[1] = beforeRecovery.rewardB;
        vm.prank(alice);
        uint256[] memory claimed = globalRewards.claimRewards(positionId, rewardAssets, alice, minimums);
        assertEq(claimed[0], beforeRecovery.rewardA);
        assertEq(claimed[1], beforeRecovery.rewardB);
    }

    function testMaximumAssetRecoveryUsesPermissionlessCheckpointBatches() external {
        uint256 maximumGas = 16_000_000;
        globalRewards.increaseMaxRewardAssetsPerPosition(64);
        address[] memory rewardAssets = new address[](64);
        for (uint256 i; i < rewardAssets.length; ++i) {
            rewardAssets[i] = address(new MockERC20("Reward", "RWD", 18));
        }
        _buyAndRegister(alice, 15);
        _activate(alice, 15, 4);
        stakingAsset.mint(alice, 1 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 1 ether);
        uint256 positionId = globalRewards.createAndStake(1 ether, alice, rewardAssets);
        integration.linkGenesis(positionId, 15);
        vm.warp(epochEnd);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(15, 100_000 ether);
        vm.stopPrank();
        vm.warp(uint256(vault.creditRecoverableAt(15)) + 1);

        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(LibGlobalRewards.RewardBookNeedsCheckpoint.selector, rewardAssets[0]));
        vault.recoverGenesisCredit(15);
        _checkpointRewardAssetsInBatches(bob, rewardAssets);

        uint256 gasBefore = gasleft();
        vm.prank(bob);
        vault.recoverGenesisCredit(15);
        uint256 recoveryGas = gasBefore - gasleft();

        emit log_named_uint("64-asset composed Genesis recovery gas", recoveryGas);
        assertLt(recoveryGas, maximumGas);
        assertEq(genesis.ownerOf(15), address(vault));
        vm.prank(alice);
        assertEq(globalRewards.stakePosition(positionId).rewardMultiplierBps, 10_000);
        vm.prank(alice);
        assertEq(globalRewards.rewardSelection(positionId, rewardAssets[63]).eligibleWeight, 1 ether);
    }

    function _composedRecoverySnapshot(
        uint256 positionId,
        address basketToken,
        uint256 loanId,
        address[] memory rewardAssets
    ) private returns (ComposedRecoverySnapshot memory snapshot) {
        vm.startPrank(alice);
        uint256[] memory pending = globalRewards.pendingRewards(positionId, rewardAssets);
        IStaticsGlobalRewards.RewardSelectionView memory selection =
            globalRewards.rewardSelection(positionId, rewardAssets[0]);
        vm.stopPrank();
        IModularPositionNFT.PositionState memory structural =
            IModularPositionNFT(address(diamond)).positionState(positionId);
        IStaticsBasketToken walletShares = IStaticsBasketToken(basketToken);
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        IStaticsPositionPortfolio.PositionPortfolioCounts memory portfolio =
            positionPortfolio.positionPortfolioCounts(positionId);
        snapshot = ComposedRecoverySnapshot({
            collateralHash: keccak256(
                abi.encode(walletShares.lockedBalanceOf(alice), walletShares.spendableBalanceOf(alice))
            ),
            loanHash: keccak256(abi.encode(loan)),
            portfolioHash: keccak256(abi.encode(portfolio)),
            rewardA: pending[0],
            rewardB: pending[1],
            pendingEligibleAt: selection.eligibleAt,
            positionNonce: structural.stateNonce,
            positionObligations: structural.unresolvedObligationCount
        });
    }

    function _checkpointRewardAssetsInBatches(address caller, address[] memory assets) private {
        for (uint256 offset; offset < assets.length; offset += 8) {
            address[] memory batch = new address[](8);
            for (uint256 i; i < 8; ++i) {
                batch[i] = assets[offset + i];
            }
            vm.prank(caller);
            globalRewards.checkpointRewardAssets(batch);
        }
    }

    function _asset(address asset) private pure returns (address[] memory assets) {
        assets = new address[](1);
        assets[0] = asset;
    }

    function _assets(address first, address second) private pure returns (address[] memory assets) {
        assets = new address[](2);
        assets[0] = first;
        assets[1] = second;
    }

    function _installLocalLiquidityIntegration() internal pure override returns (bool) {
        return true;
    }
}
