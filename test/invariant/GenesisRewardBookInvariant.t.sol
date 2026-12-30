// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsGenesisIntegration} from "../../src/interfaces/IStaticsGenesisIntegration.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {GenesisCreditRecoveryQuote} from "../../src/interfaces/IStaticsGenesisVault.sol";
import {GenesisActivationRegistry} from "../../src/genesis/GenesisActivationRegistry.sol";
import {StaticsFeeReceiver} from "../../src/genesis/StaticsFeeReceiver.sol";
import {StaticsGenesis} from "../../src/tokens/StaticsGenesis.sol";
import {
    GenesisIntegrationFeeSource,
    GenesisPositionIntegrationFixture
} from "../helpers/GenesisPositionIntegrationFixture.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract GenesisRewardBookHandler is Test {
    struct AssetFlows {
        uint256 queued;
        uint256 indexedFees;
        uint256 treasuryEntitlement;
    }

    IStaticsGenesisIntegration private immutable integration;
    IStaticsCustody private immutable custody;
    IStaticsGlobalRewards private immutable globalRewards;
    StaticsGenesis private immutable genesis;
    GenesisActivationRegistry private immutable registry;
    StaticsFeeReceiver private immutable receiver;
    GenesisIntegrationFeeSource private immutable source;
    address private immutable treasury;
    address private immutable treasuryPayee = makeAddr("genesis-treasury-payee");

    MockERC20[2] private tokens;
    address[2] private owners;
    address[2] private payees = [makeAddr("genesis-payee-a"), makeAddr("genesis-payee-b")];
    uint256[2] private positions;
    uint256[2] private ownerIndex = [uint256(0), uint256(1)];
    uint256[2] private weights;
    AssetFlows[2] private flows;

    constructor(
        address diamond,
        StaticsGenesis genesis_,
        GenesisActivationRegistry registry_,
        StaticsFeeReceiver receiver_,
        GenesisIntegrationFeeSource source_,
        address treasury_,
        address[2] memory owners_,
        uint256[2] memory positions_,
        MockERC20[2] memory tokens_
    ) {
        integration = IStaticsGenesisIntegration(diamond);
        custody = IStaticsCustody(diamond);
        globalRewards = IStaticsGlobalRewards(diamond);
        genesis = genesis_;
        registry = registry_;
        receiver = receiver_;
        source = source_;
        treasury = treasury_;
        owners = owners_;
        positions = positions_;
        tokens = tokens_;
        for (uint256 i; i < 2; ++i) {
            tokens[i].approve(address(source), type(uint256).max);
            vm.prank(owners[i]);
            tokens[0].approve(address(registry), type(uint256).max);
        }
    }

    function queue(uint256 staticsSeed, uint256 numeraireSeed) external {
        uint256 staticsAmount = bound(staticsSeed, 1, 5 ether);
        uint256 numeraireAmount = bound(numeraireSeed, 1, 2 ether);
        tokens[0].mint(address(this), staticsAmount);
        tokens[1].mint(address(this), numeraireAmount);
        source.queue(staticsAmount, numeraireAmount);
        assertEq(tokens[0].balanceOf(address(this)), 0, "STATICS left at payer");
        assertEq(tokens[1].balanceOf(address(this)), 0, "numeraire left at payer");
        flows[0].queued += staticsAmount;
        flows[1].queued += numeraireAmount;
    }

    function harvest() external {
        receiver.harvest();
    }

    function accrue() external {
        _accrue();
    }

    function register(uint256 tokenSeed) external {
        uint256 index = tokenSeed % 2;
        if (weights[index] != 0) return;
        vm.prank(owners[ownerIndex[index]]);
        integration.registerGenesis(_id(index));
        _recordAllocation();
        _assertPulled();
        weights[index] = 10_000;
    }

    function activate(uint256 tokenSeed) external {
        uint256 index = tokenSeed % 2;
        if (weights[index] != 10_000) return;
        uint256 genesisId = _id(index);
        address owner = owners[ownerIndex[index]];
        tokens[0].mint(owner, 10_000 ether);
        vm.prank(owner);
        registry.activate(genesisId, 1);
        _recordAllocation();
        _assertPulled();
        weights[index] = 11_000;
        _assertLinkedWeight(genesisId, weights[index]);
    }

    function toggleLink(uint256 tokenSeed) external {
        uint256 index = tokenSeed % 2;
        uint256 genesisId = _id(index);
        if (weights[index] == 0) return;
        uint256 owner = ownerIndex[index];
        uint256 position = positions[owner];
        uint256 linked = integration.linkedGenesis(position);
        if (linked == genesisId) {
            vm.prank(owners[owner]);
            integration.unlinkGenesis(position, genesisId);
            assertEq(integration.linkedPosition(genesisId), 0, "Genesis unlink");
            assertEq(globalRewards.stakePosition(position).rewardMultiplierBps, 10_000, "unlinked weight");
        } else if (linked == 0) {
            vm.prank(owners[owner]);
            integration.linkGenesis(position, genesisId);
            assertEq(integration.linkedPosition(genesisId), position, "Genesis link");
            _assertLinkedWeight(genesisId, weights[index]);
        }
    }

    function transfer(uint256 tokenSeed) external {
        uint256 index = tokenSeed % 2;
        uint256 genesisId = _id(index);
        if (integration.linkedPosition(genesisId) != 0) return;
        uint256 prior = ownerIndex[index];
        uint256 next = 1 - prior;
        uint256[2] memory priorPending;
        uint256[2] memory priorCredit;
        for (uint256 i; i < 2; ++i) {
            address asset = address(tokens[i]);
            priorPending[i] = integration.pendingGenesisRewards(genesisId, asset);
            priorCredit[i] = integration.genesisOwnerClaimable(owners[prior], asset);
        }

        vm.prank(owners[prior]);
        genesis.transferFrom(owners[prior], owners[next], genesisId);
        ownerIndex[index] = next;
        if (weights[index] == 0) return;
        _recordAllocation();
        weights[index] = 10_000;

        for (uint256 i; i < 2; ++i) {
            address asset = address(tokens[i]);
            assertEq(integration.pendingGenesisRewards(genesisId, asset), 0, "old fees follow prior owner");
            assertGe(
                integration.genesisOwnerClaimable(owners[prior], asset),
                priorCredit[i] + priorPending[i],
                "transfer preserves earned credit"
            );
        }
    }

    function claimGenesis(uint256 tokenSeed, uint256 assetSeed) external {
        _accrue();
        _claimGenesis(tokenSeed % 2, assetSeed % 2);
    }

    function claimOwner(uint256 ownerSeed, uint256 assetSeed) external {
        _accrue();
        _claimOwner(ownerSeed % 2, assetSeed % 2);
    }

    function claimTreasury(uint256 assetSeed) external {
        _accrue();
        _claimTreasury(assetSeed % 2);
    }

    function assertBooks() external view {
        uint256 totalWeight;
        for (uint256 i; i < 2; ++i) {
            uint256 genesisId = _id(i);
            assertEq(genesis.ownerOf(genesisId), owners[ownerIndex[i]], "NFT owner");
            assertEq(integration.genesisRegistered(genesisId), weights[i] != 0, "registration");
            assertEq(integration.genesisEffectiveWeight(genesisId), weights[i], "registered weight");
            totalWeight += weights[i];
        }
        assertEq(integration.genesisTotalWeight(), totalWeight, "aggregate weight");
        _assertAsset(0);
        _assertAsset(1);
    }

    function drainClaims() external {
        _accrue();
        for (uint256 i; i < 2; ++i) {
            _claimGenesis(0, i);
            _claimGenesis(1, i);
            _claimOwner(0, i);
            _claimOwner(1, i);
            _claimTreasury(i);

            address asset = address(tokens[i]);
            assertEq(integration.genesisRewardBook(asset).totalClaimable, 0, "crystallized claims fully paid");
            // Remaining custody can only back fractional owner/NFT carry or the shared index remainder.
            assertLe(custody.globalReservedByToken(asset), 4, "whole units left after drain");
        }
    }

    function _assertAsset(uint256 i) private view {
        MockERC20 token = tokens[i];
        address asset = address(token);
        uint256 reserved = custody.reservedByAccount(custody.genesisRewardCustodyAccount(), asset);
        AssetFlows memory flow = flows[i];
        IStaticsGenesisIntegration.GenesisRewardBookView memory book = integration.genesisRewardBook(asset);
        uint256 claimantPaid = token.balanceOf(payees[0]) + token.balanceOf(payees[1]);
        uint256 treasuryPaid = token.balanceOf(treasuryPayee);
        uint256 heldAtReceiver = token.balanceOf(address(receiver));

        uint256 harvested = flow.queued - token.balanceOf(address(source));
        assertEq(receiver.cumulativeHarvested(asset), harvested, "source fees received");
        assertEq(receiver.distributorClaimable(address(integration), asset), heldAtReceiver, "receiver obligation");
        assertEq(harvested, heldAtReceiver + reserved + claimantPaid + treasuryPaid, "harvest cash flow");
        assertEq(custody.globalReservedByToken(asset), reserved, "isolated reserve");
        assertEq(token.balanceOf(address(integration)), reserved, "Diamond token custody");
        assertEq(book.treasuryClaimable + treasuryPaid, flow.treasuryEntitlement, "treasury share per accrual");
        assertEq(book.totalClaimed, claimantPaid, "claimant transfers");

        uint256 bookLiability = flow.indexedFees - treasuryPaid - claimantPaid;
        assertEq(
            bookLiability,
            book.treasuryClaimable + book.totalClaimable + book.indexedAmount - book.crystallizedAmount,
            "indexed obligation"
        );
        uint256 totalPending = integration.pendingGenesisRewards(_id(0), asset)
            + integration.pendingGenesisRewards(_id(1), asset) + integration.genesisOwnerClaimable(owners[0], asset)
            + integration.genesisOwnerClaimable(owners[1], asset);
        assertLe(book.treasuryClaimable + totalPending, bookLiability, "claims exceed allocated fees");
        // Two NFT carry variables and two owner carry variables are each below one unit.
        // The positive-weight book also carries less than one unit at its shared index.
        assertLe(bookLiability - book.treasuryClaimable - totalPending, 4, "fractional reward carry");
    }

    function _accrue() private {
        integration.accrueGenesisRewards();
        _recordAllocation();
        _assertPulled();
    }

    function _recordAllocation() private {
        for (uint256 i; i < 2; ++i) {
            AssetFlows storage flow = flows[i];
            uint256 harvested = flow.queued - tokens[i].balanceOf(address(source));
            uint256 newlyIndexed = harvested - flow.indexedFees;
            uint256 claimantShare = weights[0] + weights[1] == 0 ? 0 : newlyIndexed * 9_000 / 10_000;
            flow.treasuryEntitlement += newlyIndexed - claimantShare;
            flow.indexedFees = harvested;
        }
    }

    function _assertPulled() private view {
        for (uint256 i; i < 2; ++i) {
            assertEq(tokens[i].balanceOf(address(source)), 0, "source drained on accrual");
            assertEq(tokens[i].balanceOf(address(receiver)), 0, "receiver drained on accrual");
        }
    }

    function _claimGenesis(uint256 index, uint256 i) private {
        MockERC20 token = tokens[i];
        uint256 id = _id(index);
        uint256 pending = integration.pendingGenesisRewards(id, address(token));
        if (pending == 0) return;

        uint256 owner = ownerIndex[index];
        address payee = payees[owner];
        uint256 balanceBefore = token.balanceOf(payee);
        vm.prank(owners[owner]);
        assertEq(integration.claimGenesisRewards(id, address(token), payee), pending);
        assertEq(token.balanceOf(payee) - balanceBefore, pending, "NFT payout");
        assertEq(integration.pendingGenesisRewards(id, address(token)), 0, "NFT pending after payout");
    }

    function _claimOwner(uint256 owner, uint256 i) private {
        MockERC20 token = tokens[i];
        uint256 pending = integration.genesisOwnerClaimable(owners[owner], address(token));
        if (pending == 0) return;

        address payee = payees[owner];
        uint256 balanceBefore = token.balanceOf(payee);
        vm.prank(owners[owner]);
        assertEq(integration.claimGenesisOwnerRewards(address(token), payee), pending);
        assertEq(token.balanceOf(payee) - balanceBefore, pending, "prior owner payout");
        assertEq(integration.genesisOwnerClaimable(owners[owner], address(token)), 0, "owner pending after payout");
    }

    function _claimTreasury(uint256 i) private {
        MockERC20 token = tokens[i];
        uint256 pending = integration.genesisRewardBook(address(token)).treasuryClaimable;
        if (pending == 0) return;

        uint256 balanceBefore = token.balanceOf(treasuryPayee);
        vm.prank(treasury);
        assertEq(integration.claimGenesisTreasuryRewards(address(token), treasuryPayee), pending);
        assertEq(token.balanceOf(treasuryPayee) - balanceBefore, pending, "treasury payout");
        assertEq(integration.genesisRewardBook(address(token)).treasuryClaimable, 0, "treasury pending after payout");
    }

    function _assertLinkedWeight(uint256 genesisId, uint256 weight) private view {
        uint256 position = integration.linkedPosition(genesisId);
        if (position != 0) {
            assertEq(globalRewards.stakePosition(position).rewardMultiplierBps, weight, "linked weight");
        }
    }

    function _id(uint256 index) private pure returns (uint256) {
        return index + 1;
    }
}

contract GenesisRewardBookInvariantTest is StdInvariant, GenesisPositionIntegrationFixture {
    GenesisRewardBookHandler private handler;

    function setUp() public override {
        super.setUp();
        _buyGenesis(alice, 1);
        _buyGenesis(bob, 2);
        uint256[2] memory positions = [_createPosition(alice), _createPosition(bob)];
        handler = new GenesisRewardBookHandler(
            address(diamond),
            genesis,
            activationRegistry,
            feeReceiver,
            feeSource,
            treasury,
            [alice, bob],
            positions,
            [stakingAsset, numeraire]
        );

        bytes4[] memory actions = new bytes4[](10);
        actions[0] = handler.queue.selector;
        actions[1] = handler.harvest.selector;
        actions[2] = handler.accrue.selector;
        actions[3] = handler.register.selector;
        actions[4] = handler.activate.selector;
        actions[5] = handler.toggleLink.selector;
        actions[6] = handler.transfer.selector;
        actions[7] = handler.claimGenesis.selector;
        actions[8] = handler.claimOwner.selector;
        actions[9] = handler.claimTreasury.selector;
        targetSelector(FuzzSelector(address(handler), actions));
        targetContract(address(handler));
    }

    /// forge-config: default.invariant.runs = 64
    /// forge-config: default.invariant.depth = 24
    /// forge-config: default.invariant.fail-on-revert = true
    function invariantHarvestedFeesReconcileWithBothRewardBooks() external view {
        handler.assertBooks();
    }

    function afterInvariant() external {
        handler.drainClaims();
        handler.assertBooks();
    }

    function testRegistrationAndTransferDoNotReassignPriorRevenue() external {
        handler.queue(100, 70);
        handler.register(0);
        handler.register(1);
        handler.queue(120, 30);
        handler.harvest();
        handler.transfer(0);
        assertEq(integration.genesisOwnerClaimable(alice, address(stakingAsset)), 54);
        assertEq(integration.genesisOwnerClaimable(alice, address(numeraire)), 13);
        assertEq(custody.globalReservedByToken(address(stakingAsset)), 100, "harvested fees still at receiver");
        handler.assertBooks();

        handler.queue(200, 40);
        handler.claimOwner(0, 0);
        handler.claimOwner(0, 1);
        assertEq(integration.pendingGenesisRewards(1, address(stakingAsset)), 90);
        assertEq(integration.pendingGenesisRewards(1, address(numeraire)), 18);
        handler.assertBooks();
        handler.drainClaims();
        handler.assertBooks();
        assertEq(custody.globalReservedByToken(address(stakingAsset)), 0);
        assertEq(custody.globalReservedByToken(address(numeraire)), 1, "one unit held in fractional carry");
    }

    function testLinkedRecoveryBooksSeparatePriorOwnersFromDeferredPrincipal() external {
        vm.prank(alice);
        integration.registerGenesis(1);
        _activate(alice, 1, 4);
        uint256 position = _createPosition(alice);
        vm.prank(alice);
        integration.linkGenesis(position, 1);
        _queueRewards(1_000, 100);
        integration.accrueGenesisRewards();

        vm.warp(epochEnd);
        vm.prank(alice);
        vault.openGenesisCredit{value: ORIGINATION_FEE}(1, 100_000 ether);
        GenesisCreditRecoveryQuote memory quote = vault.quoteGenesisCreditRecovery(1);
        vm.warp(uint256(quote.recoverableAt) + 1);
        vm.prank(bob);
        vault.recoverGenesisCredit(1);

        assertGt(quote.genesisDistribution, 0);
        assertEq(integration.pendingGenesisRecovery(), quote.genesisDistribution);
        assertEq(integration.genesisOwnerClaimable(alice, address(stakingAsset)), 900);
        assertEq(integration.genesisOwnerClaimable(alice, address(numeraire)), 90);
        assertEq(globalRewards.stakePosition(position).rewardMultiplierBps, 10_000);
        assertEq(integration.linkedGenesis(position), 0);
        assertEq(custody.globalReservedByToken(address(stakingAsset)), 1_000 + quote.genesisDistribution);
        assertEq(custody.globalReservedByToken(address(numeraire)), 100);

        vm.prank(bob);
        integration.registerGenesis(2);
        assertEq(integration.pendingGenesisRecovery(), 0);
        assertEq(integration.pendingGenesisRewards(2, address(stakingAsset)), quote.genesisDistribution);
        assertEq(integration.pendingGenesisRewards(2, address(numeraire)), 0);

        uint256 bobBefore = stakingAsset.balanceOf(bob);
        vm.prank(bob);
        integration.claimGenesisRewards(2, address(stakingAsset), bob);
        assertEq(stakingAsset.balanceOf(bob) - bobBefore, quote.genesisDistribution);
        assertEq(custody.globalReservedByToken(address(stakingAsset)), 1_000);
        assertEq(custody.globalReservedByToken(address(numeraire)), 100);
    }
}
