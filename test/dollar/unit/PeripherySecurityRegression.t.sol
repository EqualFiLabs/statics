// SPDX-License-Identifier: BUSL-1.1
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {IERC1155Receiver} from "@openzeppelin/contracts/token/ERC1155/IERC1155Receiver.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";

import {
    DeployStaticsDollar,
    StaticsDollarLocalConfig,
    StaticsDollarStackDeployment
} from "script/dollar/DeployStaticsDollar.s.sol";
import {StaticsDollarRiskShares} from "src/dollar/StaticsDollarRiskShares.sol";
import {StaticsDollar} from "src/dollar/StaticsDollar.sol";
import {IStaticsDollarCore} from "src/dollar/core/interfaces/IStaticsDollarCore.sol";
import {IStaticsDollarCoreTypes} from "src/dollar/interfaces/IStaticsDollarCoreTypes.sol";
import {IStaticsDollarSeriesMigration} from "src/dollar/interfaces/IStaticsDollarSeriesMigration.sol";
import {CoreTransitionFacet} from "src/dollar/core/facets/CoreTransitionFacet.sol";
import {CoreGovernanceFacet} from "src/dollar/core/facets/CoreGovernanceFacet.sol";
import {CanonicalWETH9} from "src/dollar/mocks/CanonicalWETH9.sol";
import {MockETHUSDOracle} from "src/dollar/mocks/MockETHUSDOracle.sol";
import {PairingVaultFacet} from "src/dollar/periphery/facets/PairingVaultFacet.sol";
import {SeriesMigrationFacet} from "src/dollar/periphery/facets/SeriesMigrationFacet.sol";
import {StakingFacet} from "src/dollar/periphery/facets/StakingFacet.sol";
import {IStaticsGlobalRewards} from "src/interfaces/IStaticsGlobalRewards.sol";
import {MockERC20, MockFeeOnTransferERC20} from "test/mocks/MockERC20.sol";

contract PeripherySecurityRegressionTest is Test, IERC1155Receiver {
    uint256 internal constant PROFILE_ID = 1;
    uint256 internal constant SERIES_ID = 1;

    address internal owner = makeAddr("owner");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal redeemer = makeAddr("redeemer");

    StaticsDollarStackDeployment internal deployment;
    IStaticsDollarCore internal core;
    CoreTransitionFacet internal transition;
    StaticsDollar internal staticsDollar;
    StaticsDollarRiskShares internal staticsDollarRisk;
    CanonicalWETH9 internal weth;
    MockETHUSDOracle internal oracle;
    StakingFacet internal staking;
    SeriesMigrationFacet internal seriesMigration;
    PairingVaultFacet internal vault;
    MockERC20 internal statics;

    function setUp() public {
        vm.warp(30 days);
        StaticsDollarLocalConfig memory config;
        config.owner = owner;
        config.profileGuardian = owner;
        config.deployMockWeth = true;
        config.deployMockOracle = true;
        config.mockOraclePriceWad = 2_500e18;
        config.riskUri = "ipfs://risk/{id}.json";
        statics = new MockERC20("Statics", "STATICS", 18);
        config.stakingToken = address(statics);
        deployment = new DeployStaticsDollar().deployLocal(config);
        core = IStaticsDollarCore(deployment.core);
        transition = CoreTransitionFacet(deployment.core);
        staticsDollar = StaticsDollar(deployment.staticsDollar);
        staticsDollarRisk = StaticsDollarRiskShares(deployment.staticsDollarRisk);
        weth = CanonicalWETH9(payable(deployment.weth));
        oracle = MockETHUSDOracle(deployment.oracle);
        staking = StakingFacet(deployment.diamond);
        seriesMigration = SeriesMigrationFacet(deployment.diamond);
        vault = PairingVaultFacet(deployment.diamond);
        statics.mint(alice, 1_000 ether);
    }

    function test_PermissionlessFundingReservesCanonicalRiskIncentivesWithoutLiquidity() public {
        (uint256 dollars,) = _deposit(alice, 1 ether);
        vm.deal(alice, alice.balance + 1 ether);
        vm.startPrank(alice);
        weth.deposit{value: 1 ether}();
        weth.approve(deployment.diamond, 1 ether);
        staticsDollar.approve(deployment.diamond, dollars);
        statics.approve(deployment.diamond, 100 ether);

        assertEq(staking.fundRiskCollateralIncentives(SERIES_ID, 1 ether), 1 ether);
        assertEq(staking.fundRiskDollarIncentives(SERIES_ID, dollars), dollars);
        assertEq(staking.fundRiskStaticsIncentives(SERIES_ID, 100 ether), 100 ether);
        vm.stopPrank();

        StakingFacet.RiskIncentiveView memory incentives = staking.riskIncentives(SERIES_ID);
        assertEq(incentives.collateralToken, address(weth));
        assertEq(incentives.staticsToken, address(statics));
        assertEq(incentives.collateralReserve, 1 ether);
        assertEq(incentives.staticsDollarReserve, dollars);
        assertEq(incentives.staticsReserve, 100 ether);
        assertFalse(incentives.finalized);
        assertEq(staking.totalRiskLiquidity(SERIES_ID), 0);
        assertEq(staking.reservedBalance(address(weth)), 1 ether);
        assertEq(staking.reservedBalance(address(staticsDollar)), dollars);
        assertEq(staking.reservedBalance(address(statics)), 100 ether);
    }

    function test_RiskFundingCreditsMeasuredReceipt() public {
        MockFeeOnTransferERC20 taxedStatics = new MockFeeOnTransferERC20();
        StaticsDollarLocalConfig memory config;
        config.owner = owner;
        config.profileGuardian = owner;
        config.deployMockWeth = true;
        config.deployMockOracle = true;
        config.mockOraclePriceWad = 2_500e18;
        config.riskUri = "ipfs://risk/{id}.json";
        config.stakingToken = address(taxedStatics);
        StaticsDollarStackDeployment memory taxedDeployment = new DeployStaticsDollar().deployLocal(config);
        StakingFacet taxedStaking = StakingFacet(taxedDeployment.diamond);

        taxedStatics.mint(alice, 10 ether);
        vm.startPrank(alice);
        taxedStatics.approve(taxedDeployment.diamond, 10 ether);
        uint256 received = taxedStaking.fundRiskStaticsIncentives(SERIES_ID, 10 ether);
        vm.stopPrank();

        assertEq(received, 9.9 ether);
        assertEq(taxedStaking.riskIncentives(SERIES_ID).staticsReserve, received);
        assertEq(taxedStaking.reservedBalance(address(taxedStatics)), received);
    }

    function test_RiskFundingRejectsTransitioningSeries() public {
        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);

        vm.expectRevert(abi.encodeWithSelector(StakingFacet.SeriesNotIncentiveEligible.selector, SERIES_ID));
        staking.fundRiskStaticsIncentives(SERIES_ID, 1 ether);
    }

    function test_RiskFundingRemainsAvailableInReduceOnlyMode() public {
        vm.prank(owner);
        CoreGovernanceFacet(deployment.core).enterReduceOnly(PROFILE_ID);

        vm.startPrank(alice);
        statics.approve(deployment.diamond, 1 ether);
        assertEq(staking.fundRiskStaticsIncentives(SERIES_ID, 1 ether), 1 ether);
        vm.stopPrank();
    }

    function test_UnusedIncentivesRollToCurrentHealthySuccessorWithoutRiskLiquidity() public {
        vm.startPrank(alice);
        statics.approve(deployment.diamond, 100 ether);
        staking.fundRiskStaticsIncentives(SERIES_ID, 100 ether);
        vm.stopPrank();

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        uint256 successorSeriesId = transition.finalizeSeriesTransition(SERIES_ID);

        (uint256 destinationSeriesId, bool routedGlobal) = staking.finalizeRiskIncentives(SERIES_ID);
        assertEq(destinationSeriesId, successorSeriesId);
        assertFalse(routedGlobal);

        StakingFacet.RiskIncentiveView memory oldIncentives = staking.riskIncentives(SERIES_ID);
        assertTrue(oldIncentives.finalized);
        assertFalse(oldIncentives.routedGlobal);
        assertEq(oldIncentives.destinationSeriesId, successorSeriesId);
        assertEq(oldIncentives.staticsReserve, 0);
        assertEq(staking.riskIncentives(successorSeriesId).staticsReserve, 100 ether);
        assertEq(staking.reservedBalance(address(statics)), 100 ether);

        (uint256 repeatedDestination, bool repeatedGlobal) = staking.finalizeRiskIncentives(SERIES_ID);
        assertEq(repeatedDestination, successorSeriesId);
        assertFalse(repeatedGlobal);
        assertEq(staking.riskIncentives(successorSeriesId).staticsReserve, 100 ether);
    }

    function test_CancelledTransitionKeepsOriginalIncentiveCampaignOpen() public {
        vm.startPrank(alice);
        statics.approve(deployment.diamond, 10 ether);
        staking.fundRiskStaticsIncentives(SERIES_ID, 10 ether);
        vm.stopPrank();

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        oracle.setPriceWad(2_500e18);
        transition.cancelSeriesTransition(SERIES_ID);

        vm.expectRevert(abi.encodeWithSelector(StakingFacet.SeriesIncentivesNotFinalizable.selector, SERIES_ID));
        staking.finalizeRiskIncentives(SERIES_ID);
        StakingFacet.RiskIncentiveView memory incentives = staking.riskIncentives(SERIES_ID);
        assertFalse(incentives.finalized);
        assertEq(incentives.staticsReserve, 10 ether);
    }

    function test_PermanentRetirementRoutesUnusedIncentivesToGlobalStaticsLedger() public {
        (uint256 dollars,) = _deposit(alice, 1 ether);
        vm.deal(alice, alice.balance + 0.5 ether);
        vm.startPrank(alice);
        weth.deposit{value: 0.5 ether}();
        weth.approve(deployment.diamond, 0.5 ether);
        staticsDollar.approve(deployment.diamond, dollars);
        statics.approve(deployment.diamond, 25 ether);
        staking.fundRiskCollateralIncentives(SERIES_ID, 0.5 ether);
        staking.fundRiskDollarIncentives(SERIES_ID, dollars);
        staking.fundRiskStaticsIncentives(SERIES_ID, 25 ether);
        vm.stopPrank();

        vm.startPrank(owner);
        CoreGovernanceFacet(deployment.core).enterReduceOnly(PROFILE_ID);
        CoreGovernanceFacet(deployment.core).setProfileMode(PROFILE_ID, IStaticsDollarCoreTypes.ProfileMode.Retired);
        vm.stopPrank();

        (uint256 destinationSeriesId, bool routedGlobal) = staking.finalizeRiskIncentives(SERIES_ID);
        assertEq(destinationSeriesId, 0);
        assertTrue(routedGlobal);
        StakingFacet.RiskIncentiveView memory incentives = staking.riskIncentives(SERIES_ID);
        assertTrue(incentives.finalized);
        assertTrue(incentives.routedGlobal);
        assertEq(incentives.collateralReserve, 0);
        assertEq(incentives.staticsDollarReserve, 0);
        assertEq(incentives.staticsReserve, 0);
        assertEq(staking.reservedBalance(address(weth)), 0);
        assertEq(staking.reservedBalance(address(staticsDollar)), 0);
        assertEq(staking.reservedBalance(address(statics)), 0);

        IStaticsGlobalRewards rewards = IStaticsGlobalRewards(deployment.diamond);
        assertEq(rewards.treasuryAccrued(address(weth)), 0.5 ether);
        assertEq(rewards.treasuryAccrued(address(staticsDollar)), dollars);
        assertEq(rewards.treasuryAccrued(address(statics)), 25 ether);
    }

    struct SharedTokenStack {
        StaticsDollarStackDeployment deployment;
        CanonicalWETH9 token;
        IStaticsDollarCore core;
        StakingFacet staking;
        PairingVaultFacet vault;
        StaticsDollar dollar;
        StaticsDollarRiskShares risk;
        uint256 positionId;
        uint256 aliceShares;
    }

    function test_ClaimsAggregateWhenCollateralAndStaticsAreTheSameToken() public {
        CanonicalWETH9 sharedToken = new CanonicalWETH9();
        SharedTokenStack memory stack = _deploySharedTokenStack(sharedToken);
        uint256 aliceDollars = _stakeSharedIncentives(stack);
        _redeemSharedStack(stack);
        uint256 beforeClaim = sharedToken.balanceOf(bob);
        vm.prank(alice);
        (uint256 collateralClaimed, uint256 dollarClaimed, uint256 staticsClaimed) =
            stack.staking.claimRiskProceeds(stack.positionId, SERIES_ID, bob);
        assertEq(dollarClaimed, 0);
        assertEq(sharedToken.balanceOf(bob) - beforeClaim, collateralClaimed + staticsClaimed);
        assertEq(aliceDollars, stack.dollar.balanceOf(alice));
    }

    function _deploySharedTokenStack(CanonicalWETH9 sharedToken) private returns (SharedTokenStack memory stack) {
        StaticsDollarLocalConfig memory config;
        config.owner = owner;
        config.profileGuardian = owner;
        config.weth = address(sharedToken);
        config.stakingToken = address(sharedToken);
        config.deployMockOracle = true;
        config.mockOraclePriceWad = 2_500e18;
        config.riskUri = "ipfs://risk/{id}.json";
        stack.deployment = new DeployStaticsDollar().deployLocal(config);
        stack.token = sharedToken;
        stack.core = IStaticsDollarCore(stack.deployment.core);
        stack.staking = StakingFacet(stack.deployment.diamond);
        stack.vault = PairingVaultFacet(stack.deployment.diamond);
        stack.dollar = StaticsDollar(stack.deployment.staticsDollar);
        stack.risk = StaticsDollarRiskShares(stack.deployment.staticsDollarRisk);
    }

    function _stakeSharedIncentives(SharedTokenStack memory stack) private returns (uint256 aliceDollars) {
        vm.deal(alice, 2 ether);
        vm.startPrank(alice);
        stack.token.deposit{value: 2 ether}();
        stack.token.approve(stack.deployment.core, 1 ether);
        (, aliceDollars, stack.aliceShares) = stack.core.depositCollateral(PROFILE_ID, 1 ether, 0, 0, alice, alice);
        stack.risk.setApprovalForAll(stack.deployment.diamond, true);
        stack.positionId = stack.staking.createAndStakeRiskShares(SERIES_ID, stack.aliceShares / 2, alice);
        stack.token.approve(stack.deployment.diamond, 1 ether);
        stack.staking.fundRiskCollateralIncentives(SERIES_ID, 0.4 ether);
        stack.staking.fundRiskStaticsIncentives(SERIES_ID, 0.6 ether);
        vm.stopPrank();
    }

    function _redeemSharedStack(SharedTokenStack memory stack) private {
        vm.deal(redeemer, 1 ether);
        vm.startPrank(redeemer);
        stack.token.deposit{value: 1 ether}();
        stack.token.approve(stack.deployment.core, 1 ether);
        (, uint256 redeemerDollars,) = stack.core.depositCollateral(PROFILE_ID, 1 ether, 0, 0, redeemer, redeemer);
        stack.dollar.approve(stack.deployment.diamond, redeemerDollars);
        stack.vault.redeem(SERIES_ID, stack.aliceShares / 2, stack.aliceShares / 2, 0, block.timestamp, redeemer);
        vm.stopPrank();
    }

    function test_RiskSharesAreImmediatelyConsumableAndUnconsumedSharesWithdraw() public {
        (, uint256 shares) = _deposit(alice, 1 ether);
        uint256 amount = shares / 2;
        uint256 positionId = _createAndStake(alice, amount);

        assertEq(staking.riskLiquidity(positionId, SERIES_ID).effectiveShares, amount);
        assertEq(staking.totalRiskLiquidity(SERIES_ID), amount);

        vm.prank(alice);
        uint256 withdrawn = staking.unstakeRiskShares(positionId, SERIES_ID, amount, alice);

        assertEq(withdrawn, amount);
        assertEq(staking.totalRiskLiquidity(SERIES_ID), 0);
        assertEq(staticsDollarRisk.balanceOf(alice, SERIES_ID), shares);
    }

    function test_PairingConsumptionCreatesTheOnlyRiskProceeds() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (uint256 redeemerDollar,) = _deposit(redeemer, 1 ether);
        uint256 supplied = aliceShares / 2;
        uint256 fill = supplied / 2;
        uint256 positionId = _createAndStake(alice, supplied);

        StakingFacet.RiskLiquidityView memory beforeFill = staking.riskLiquidity(positionId, SERIES_ID);
        assertEq(beforeFill.claimableCollateral, 0);
        assertEq(beforeFill.claimableStaticsDollar, 0);

        PairingVaultFacet.RedeemPreview memory preview = vault.previewRedeem(SERIES_ID, fill);
        IStaticsDollarCoreTypes.StableCollateralProfile memory profileBefore = core.collateralProfile(PROFILE_ID);
        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollar);
        (, uint256 filled,) = vault.redeem(SERIES_ID, fill, fill, 0, block.timestamp, redeemer);
        vm.stopPrank();

        assertEq(filled, fill);
        StakingFacet.RiskLiquidityView memory afterFill = staking.riskLiquidity(positionId, SERIES_ID);
        assertApproxEqAbs(afterFill.effectiveShares, supplied - fill, 1);
        assertApproxEqAbs(afterFill.claimableCollateral, preview.collateralToRiskSuppliers, 1);
        assertEq(afterFill.claimableStaticsDollar, 0);
        assertEq(
            core.collateralProfile(PROFILE_ID).insuranceReserve - profileBefore.insuranceReserve,
            preview.collateralToInsurance
        );

        uint256 beforeClaim = weth.balanceOf(bob);
        vm.prank(alice);
        (uint256 collateralClaimed, uint256 dollarClaimed, uint256 staticsClaimed) =
            staking.claimRiskProceeds(positionId, SERIES_ID, bob);
        assertApproxEqAbs(collateralClaimed, preview.collateralToRiskSuppliers, 1);
        assertEq(dollarClaimed, 0);
        assertEq(staticsClaimed, 0);
        assertEq(weth.balanceOf(bob) - beforeClaim, collateralClaimed);
    }

    function test_ReduceOnlyPairingInsuranceReachesCurrentRunoff() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (uint256 redeemerDollars,) = _deposit(redeemer, 1 ether);
        uint256 supplied = aliceShares / 2;
        uint256 fill = supplied / 2;
        _createAndStake(alice, supplied);

        vm.prank(owner);
        CoreGovernanceFacet(deployment.core).enterReduceOnly(PROFILE_ID);
        PairingVaultFacet.RedeemPreview memory preview = vault.previewRedeem(SERIES_ID, fill);
        IStaticsDollarCoreTypes.StableCollateralProfile memory beforeFill = core.collateralProfile(PROFILE_ID);
        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollars);
        vault.redeem(SERIES_ID, fill, fill, 0, block.timestamp, redeemer);
        vm.stopPrank();

        IStaticsDollarCoreTypes.StableCollateralProfile memory afterFill = core.collateralProfile(PROFILE_ID);
        assertEq(afterFill.insuranceReserve - beforeFill.insuranceReserve, preview.collateralToInsurance);
        IStaticsDollarCoreTypes.RiskSeries memory seriesBeforeRetirement = core.riskSeries(SERIES_ID);
        vm.prank(owner);
        CoreGovernanceFacet(deployment.core).setProfileMode(PROFILE_ID, IStaticsDollarCoreTypes.ProfileMode.Retired);

        IStaticsDollarCoreTypes.StableCollateralProfile memory retired = core.collateralProfile(PROFILE_ID);
        IStaticsDollarCoreTypes.RiskSeries memory retiredSeries = core.riskSeries(SERIES_ID);
        assertEq(retired.insuranceReserve, 0);
        assertEq(
            retiredSeries.accountedCollateral, seriesBeforeRetirement.accountedCollateral + afterFill.insuranceReserve
        );
    }

    function test_PairingConsumptionReleasesCanonicalRiskIncentivesProportionally() public {
        (uint256 aliceDollars, uint256 aliceShares) = _deposit(alice, 1 ether);
        (uint256 redeemerDollars,) = _deposit(redeemer, 1 ether);
        uint256 supplied = aliceShares / 2;
        uint256 fill = supplied / 2;
        uint256 positionId = _createAndStake(alice, supplied);
        uint256 dollarFunding = aliceDollars / 4;
        _fundAllRiskIncentives(alice, dollarFunding);

        PairingVaultFacet.RedeemPreview memory preview = vault.previewRedeem(SERIES_ID, fill);
        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollars);
        vault.redeem(SERIES_ID, fill, fill, 0, block.timestamp, redeemer);
        vm.stopPrank();

        _assertReleasedReserves(dollarFunding, supplied, fill);
        _assertClaimableAccrued(positionId, preview.collateralToRiskSuppliers, dollarFunding, supplied, fill);
        _claimAndAssertPayout(positionId);
    }

    uint256 internal constant INCENTIVE_COLLATERAL_FUNDING = 0.2 ether;
    uint256 internal constant INCENTIVE_STATICS_FUNDING = 40 ether;

    function _fundAllRiskIncentives(address funder, uint256 dollarFunding) private {
        vm.deal(funder, funder.balance + INCENTIVE_COLLATERAL_FUNDING);
        vm.startPrank(funder);
        weth.deposit{value: INCENTIVE_COLLATERAL_FUNDING}();
        weth.approve(deployment.diamond, INCENTIVE_COLLATERAL_FUNDING);
        staticsDollar.approve(deployment.diamond, dollarFunding);
        statics.approve(deployment.diamond, INCENTIVE_STATICS_FUNDING);
        staking.fundRiskCollateralIncentives(SERIES_ID, INCENTIVE_COLLATERAL_FUNDING);
        staking.fundRiskDollarIncentives(SERIES_ID, dollarFunding);
        staking.fundRiskStaticsIncentives(SERIES_ID, INCENTIVE_STATICS_FUNDING);
        vm.stopPrank();
    }

    function _assertReleasedReserves(uint256 dollarFunding, uint256 supplied, uint256 fill) private view {
        StakingFacet.RiskIncentiveView memory incentives = staking.riskIncentives(SERIES_ID);
        assertEq(
            incentives.collateralReserve,
            INCENTIVE_COLLATERAL_FUNDING - Math.mulDiv(INCENTIVE_COLLATERAL_FUNDING, fill, supplied)
        );
        assertEq(incentives.staticsDollarReserve, dollarFunding - Math.mulDiv(dollarFunding, fill, supplied));
        assertEq(
            incentives.staticsReserve,
            INCENTIVE_STATICS_FUNDING - Math.mulDiv(INCENTIVE_STATICS_FUNDING, fill, supplied)
        );
    }

    function _assertClaimableAccrued(
        uint256 positionId,
        uint256 supplierProceeds,
        uint256 dollarFunding,
        uint256 supplied,
        uint256 fill
    ) private view {
        StakingFacet.RiskLiquidityView memory position = staking.riskLiquidity(positionId, SERIES_ID);
        assertApproxEqAbs(
            position.claimableCollateral,
            supplierProceeds + Math.mulDiv(INCENTIVE_COLLATERAL_FUNDING, fill, supplied),
            2
        );
        assertApproxEqAbs(position.claimableStaticsDollar, Math.mulDiv(dollarFunding, fill, supplied), 1);
        assertApproxEqAbs(position.claimableStatics, Math.mulDiv(INCENTIVE_STATICS_FUNDING, fill, supplied), 1);
    }

    function _claimAndAssertPayout(uint256 positionId) private {
        uint256 collateralBefore = weth.balanceOf(bob);
        uint256 dollarBefore = staticsDollar.balanceOf(bob);
        uint256 staticsBefore = statics.balanceOf(bob);
        vm.prank(alice);
        (uint256 collateralClaimed, uint256 dollarClaimed, uint256 staticsClaimed) =
            staking.claimRiskProceeds(positionId, SERIES_ID, bob);
        assertEq(weth.balanceOf(bob) - collateralBefore, collateralClaimed);
        assertEq(staticsDollar.balanceOf(bob) - dollarBefore, dollarClaimed);
        assertEq(statics.balanceOf(bob) - staticsBefore, staticsClaimed);
    }

    function test_LaterSupplierCannotClaimEarlierPairingProceeds() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (, uint256 bobShares) = _deposit(bob, 1 ether);
        (uint256 redeemerDollar,) = _deposit(redeemer, 1 ether);
        uint256 alicePosition = _createAndStake(alice, aliceShares / 2);
        uint256 firstFill = aliceShares / 8;

        vm.startPrank(alice);
        statics.approve(deployment.diamond, 40 ether);
        staking.fundRiskStaticsIncentives(SERIES_ID, 40 ether);
        vm.stopPrank();

        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollar);
        vault.redeem(SERIES_ID, firstFill, firstFill, 0, block.timestamp, redeemer);
        vm.stopPrank();
        uint256 aliceEarlierProceeds = staking.riskLiquidity(alicePosition, SERIES_ID).claimableCollateral;
        uint256 aliceEarlierStatics = staking.riskLiquidity(alicePosition, SERIES_ID).claimableStatics;
        assertGt(aliceEarlierProceeds, 0);
        assertGt(aliceEarlierStatics, 0);

        uint256 bobPosition = _createAndStake(bob, bobShares / 2);
        assertEq(staking.riskLiquidity(bobPosition, SERIES_ID).claimableCollateral, 0);
        assertEq(staking.riskLiquidity(bobPosition, SERIES_ID).claimableStatics, 0);

        uint256 secondFill = bobShares / 8;
        vm.prank(redeemer);
        vault.redeem(SERIES_ID, secondFill, secondFill, 0, block.timestamp, redeemer);

        assertGt(staking.riskLiquidity(bobPosition, SERIES_ID).claimableCollateral, 0);
        assertGt(staking.riskLiquidity(bobPosition, SERIES_ID).claimableStatics, 0);
        assertGt(staking.riskLiquidity(alicePosition, SERIES_ID).claimableCollateral, aliceEarlierProceeds);
        assertGt(staking.riskLiquidity(alicePosition, SERIES_ID).claimableStatics, aliceEarlierStatics);
    }

    function test_FullConsumptionRollsEpochAndAcceptsFreshLiquidity() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (uint256 redeemerDollar,) = _deposit(redeemer, 1 ether);
        uint256 supplied = aliceShares / 2;
        uint256 alicePosition = _createAndStake(alice, supplied);

        vm.startPrank(alice);
        statics.approve(deployment.diamond, 10 ether);
        staking.fundRiskStaticsIncentives(SERIES_ID, 10 ether);
        vm.stopPrank();

        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollar);
        vault.redeem(SERIES_ID, supplied, supplied, 0, block.timestamp, redeemer);
        vm.stopPrank();
        assertEq(staking.totalRiskLiquidity(SERIES_ID), 0);
        StakingFacet.RiskIncentiveView memory incentives = staking.riskIncentives(SERIES_ID);
        assertEq(incentives.collateralReserve, 0);
        assertEq(incentives.staticsDollarReserve, 0);
        assertEq(incentives.staticsReserve, 0);
        assertEq(staking.riskLiquidity(alicePosition, SERIES_ID).effectiveShares, 0);

        (, uint256 bobShares) = _deposit(bob, 1 ether);
        uint256 bobPosition = _createAndStake(bob, bobShares / 2);
        assertEq(staking.riskLiquidity(bobPosition, SERIES_ID).effectiveShares, bobShares / 2);
        assertEq(staking.riskLiquidity(alicePosition, SERIES_ID).claimableStaticsDollar, 0);
    }

    function test_FinalSupplierClaimDrainsNondivisibleEpochResidue() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (, uint256 bobShares) = _deposit(bob, 1 ether);
        (uint256 redeemerDollar,) = _deposit(redeemer, 1 ether);
        uint256 riskUnit = 1 ether;
        assertGe(aliceShares, riskUnit);
        assertGe(bobShares, 2 * riskUnit);
        uint256 alicePosition = _createAndStake(alice, riskUnit);
        uint256 bobPosition = _createAndStake(bob, 2 * riskUnit);

        vm.startPrank(alice);
        statics.approve(deployment.diamond, 1);
        staking.fundRiskStaticsIncentives(SERIES_ID, 1);
        vm.stopPrank();
        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollar);
        vault.redeem(SERIES_ID, 3 * riskUnit, 3 * riskUnit, 0, block.timestamp, redeemer);
        vm.stopPrank();

        vm.prank(alice);
        (,, uint256 aliceStatics) = staking.claimRiskProceeds(alicePosition, SERIES_ID, alice);
        assertEq(aliceStatics, 0);
        vm.prank(alice);
        staking.closeRiskLiquidity(alicePosition, SERIES_ID);
        assertEq(staking.riskLiquidity(bobPosition, SERIES_ID).claimableStatics, 1);
        uint256 beforeBalance = statics.balanceOf(bob);
        vm.prank(bob);
        (,, uint256 claimed) = staking.claimRiskProceeds(bobPosition, SERIES_ID, bob);

        assertEq(claimed, 1);
        assertEq(statics.balanceOf(bob) - beforeBalance, 1);
        assertEq(staking.reservedBalance(address(statics)), 0);
    }

    function test_ZeroEffectiveLiquidityCanCloseWithoutStrandingRemainingShares() public {
        (, uint256 aliceShares) = _deposit(alice, 1 ether);
        (, uint256 bobShares) = _deposit(bob, 1 ether);
        (uint256 redeemerDollar,) = _deposit(redeemer, 1 ether);
        uint256 bobSupply = 1e12;
        assertGe(aliceShares, 1);
        assertGe(bobShares, bobSupply);

        uint256 alicePosition = _createAndStake(alice, 1);
        uint256 bobPosition = _createAndStake(bob, bobSupply);

        vm.startPrank(redeemer);
        staticsDollar.approve(deployment.diamond, redeemerDollar);
        vault.redeem(SERIES_ID, bobSupply, bobSupply, 0, block.timestamp, redeemer);
        vm.stopPrank();

        assertEq(staking.riskLiquidity(alicePosition, SERIES_ID).effectiveShares, 0);
        vm.prank(alice);
        staking.closeRiskLiquidity(alicePosition, SERIES_ID);
        assertFalse(staking.riskLiquidity(alicePosition, SERIES_ID).exists);

        assertEq(staking.riskLiquidity(bobPosition, SERIES_ID).effectiveShares, 1);
        vm.prank(bob);
        assertEq(staking.unstakeRiskShares(bobPosition, SERIES_ID, 1, bob), 1);
    }

    function test_UnmatchedRiskTransfersAreRejected() public {
        (, uint256 shares) = _deposit(alice, 1 ether);
        vm.startPrank(alice);
        vm.expectPartialRevert(StakingFacet.UnexpectedRiskIngress.selector);
        staticsDollarRisk.safeTransferFrom(alice, deployment.diamond, SERIES_ID, shares, "");

        uint256[] memory ids = new uint256[](1);
        uint256[] memory amounts = new uint256[](1);
        ids[0] = SERIES_ID;
        amounts[0] = shares;
        vm.expectRevert(StakingFacet.RiskBatchIngressUnsupported.selector);
        staticsDollarRisk.safeBatchTransferFrom(alice, deployment.diamond, ids, amounts, "");
        vm.stopPrank();
    }

    function test_CancelledMigrationBlocksStakeUntilReturnedSharesAreReclaimed() public {
        (, uint256 shares) = _deposit(alice, 3 ether);
        uint256 supplied = shares / 2;
        uint256 positionId = _createAndStake(alice, supplied);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        oracle.setPriceWad(2_500e18);
        transition.cancelSeriesTransition(SERIES_ID);

        vm.prank(alice);
        vm.expectRevert(abi.encodeWithSelector(StakingFacet.SeriesMigrationReclaimPending.selector, SERIES_ID));
        staking.stakeRiskShares(positionId, SERIES_ID, shares - supplied);

        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.prank(alice);
        staking.stakeRiskShares(positionId, SERIES_ID, shares - supplied);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), shares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        (uint256 noSeriesId, uint256 noPrincipal) = seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(noSeriesId, 0);
        assertEq(noPrincipal, 0);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        transition.finalizeSeriesTransition(SERIES_ID);
        (uint256 successorSeriesId,) = seriesMigration.processSeriesTransition(SERIES_ID);

        vm.prank(alice);
        (, uint256 successorPrincipal) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), 0);
        assertEq(staking.riskLiquidity(positionId, SERIES_ID).effectiveShares, 0);
        assertEq(staking.riskLiquidity(positionId, successorSeriesId).effectiveShares, successorPrincipal);
    }

    function test_RestartWithoutSecondReturnStillSettlesPriorEscrow() public {
        (, uint256 shares) = _deposit(alice, 3 ether);
        uint256 positionId = _createAndStake(alice, shares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        oracle.setPriceWad(2_500e18);
        transition.cancelSeriesTransition(SERIES_ID);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        transition.finalizeSeriesTransition(SERIES_ID);
        (uint256 successorSeriesId,) = seriesMigration.processSeriesTransition(SERIES_ID);

        vm.prank(alice);
        (, uint256 successorPrincipal) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);
        assertGt(successorPrincipal, 0);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), 0);
        assertEq(staking.riskLiquidity(positionId, successorSeriesId).effectiveShares, successorPrincipal);
    }

    function test_MigratedStakeAddsToExistingSuccessorLeg() public {
        (, uint256 shares) = _deposit(alice, 3 ether);
        uint256 positionId = _createAndStake(alice, shares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        uint256 successorSeriesId = transition.finalizeSeriesTransition(SERIES_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);

        (, uint256 directShares) = _deposit(alice, 1 ether);
        vm.startPrank(alice);
        staking.stakeRiskShares(positionId, successorSeriesId, directShares);
        assertEq(staking.riskLiquidity(positionId, successorSeriesId).effectiveShares, directShares);
        (, uint256 migratedShares) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);
        vm.stopPrank();

        assertGt(migratedShares, 0);
        assertEq(staking.riskLiquidity(positionId, SERIES_ID).effectiveShares, 0);
        assertEq(staking.riskLiquidity(positionId, successorSeriesId).effectiveShares, directShares + migratedShares);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, successorSeriesId), directShares + migratedShares);
    }

    function test_CancelledSuccessorMigrationMustReclaimBeforeLatePredecessorRecovery() public {
        (uint256 aliceDollars, uint256 aliceShares) = _deposit(alice, 3 ether);
        uint256 alicePosition = _createAndStake(alice, aliceShares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        uint256 secondSeriesId = transition.finalizeSeriesTransition(SERIES_ID);

        (, uint256 bobShares) = _deposit(bob, 3 ether);
        vm.startPrank(bob);
        staticsDollarRisk.setApprovalForAll(deployment.diamond, true);
        uint256 bobPosition = staking.createAndStakeRiskShares(secondSeriesId, bobShares, bob);
        vm.stopPrank();

        oracle.setPriceWad(6_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(secondSeriesId);
        oracle.setPriceWad(4_000e18);
        transition.cancelSeriesTransition(secondSeriesId);

        vm.startPrank(alice);
        staticsDollar.approve(deployment.diamond, aliceDollars);
        vm.expectRevert(
            abi.encodeWithSelector(SeriesMigrationFacet.SeriesMigrationReclaimPending.selector, secondSeriesId)
        );
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.stopPrank();
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), aliceShares);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), 0);

        seriesMigration.processSeriesTransition(secondSeriesId);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), bobShares);

        vm.prank(alice);
        (uint256 recoveredSeriesId, uint256 recoveredPrincipal) = seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(recoveredSeriesId, secondSeriesId);
        assertGt(recoveredPrincipal, 0);
        vm.prank(alice);
        (, uint256 aliceSecondPrincipal) = seriesMigration.settleSeriesMigration(alicePosition, SERIES_ID);
        assertEq(aliceSecondPrincipal, recoveredPrincipal);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), 0);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), bobShares + recoveredPrincipal);

        oracle.setPriceWad(6_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(secondSeriesId);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        uint256 thirdSeriesId = transition.finalizeSeriesTransition(secondSeriesId);
        seriesMigration.processSeriesTransition(secondSeriesId);

        vm.prank(alice);
        (, uint256 aliceThirdPrincipal) = seriesMigration.settleSeriesMigration(alicePosition, secondSeriesId);
        vm.prank(bob);
        (, uint256 bobThirdPrincipal) = seriesMigration.settleSeriesMigration(bobPosition, secondSeriesId);

        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), 0);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), 0);
        assertEq(
            staticsDollarRisk.balanceOf(deployment.diamond, thirdSeriesId), aliceThirdPrincipal + bobThirdPrincipal
        );
        assertEq(seriesMigration.seriesMigration(secondSeriesId).remainingOldPrincipal, 0);
    }

    function test_CancelledSuccessorMigrationBlocksLateReturnedPredecessorClaim() public {
        (, uint256 aliceShares) = _deposit(alice, 3 ether);
        _createAndStake(alice, aliceShares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        uint256 secondSeriesId = transition.finalizeSeriesTransition(SERIES_ID);

        (, uint256 bobShares) = _deposit(bob, 3 ether);
        vm.startPrank(bob);
        staticsDollarRisk.setApprovalForAll(deployment.diamond, true);
        staking.createAndStakeRiskShares(secondSeriesId, bobShares, bob);
        vm.stopPrank();

        oracle.setPriceWad(6_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(secondSeriesId);
        oracle.setPriceWad(4_000e18);
        transition.cancelSeriesTransition(secondSeriesId);

        vm.expectRevert(
            abi.encodeWithSelector(SeriesMigrationFacet.SeriesMigrationReclaimPending.selector, secondSeriesId)
        );
        seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, SERIES_ID), 0);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), 0);

        seriesMigration.processSeriesTransition(secondSeriesId);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), bobShares);

        (uint256 recoveredSeriesId, uint256 recoveredPrincipal) = seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(recoveredSeriesId, secondSeriesId);
        assertGt(recoveredPrincipal, 0);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, secondSeriesId), bobShares + recoveredPrincipal);
    }

    function test_SuppliedRiskSharesRemainSuppliedThroughSeriesRecovery() public {
        (, uint256 shares) = _deposit(alice, 3 ether);
        uint256 supplied = shares / 2;
        uint256 positionId = _createAndStake(alice, supplied);
        vm.startPrank(alice);
        statics.approve(deployment.diamond, 10 ether);
        staking.fundRiskStaticsIncentives(SERIES_ID, 10 ether);
        vm.stopPrank();

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        transition.finalizeSeriesTransition(SERIES_ID);
        (uint256 successorSeriesId,) = seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(staking.riskIncentives(successorSeriesId).staticsReserve, 10 ether);

        vm.prank(alice);
        (, uint256 successorPrincipal) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);

        assertGt(successorSeriesId, SERIES_ID);
        assertGt(successorPrincipal, 0);
        assertEq(staking.riskLiquidity(positionId, SERIES_ID).effectiveShares, 0);
        assertEq(staking.riskLiquidity(positionId, successorSeriesId).effectiveShares, successorPrincipal);
        assertEq(staking.totalRiskLiquidity(successorSeriesId), successorPrincipal);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, successorSeriesId), successorPrincipal);
        assertEq(staking.riskLiquidity(positionId, SERIES_ID).claimableStaticsDollar, successorPrincipal);
    }

    function test_ReduceOnlyExpiredTransitionSettlesCollateralWithoutSuccessorIssuance() public {
        (uint256 dollars, uint256 shares) = _deposit(alice, 3 ether);
        uint256 positionId = _createAndStake(alice, shares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        transition.finalizeSeriesTransition(SERIES_ID);
        vm.prank(owner);
        CoreGovernanceFacet(address(deployment.core)).enterReduceOnly(PROFILE_ID);

        assertFalse(seriesMigration.seriesMigration(SERIES_ID).returned);

        vm.startPrank(alice);
        staticsDollar.approve(deployment.diamond, dollars);
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.stopPrank();

        IStaticsDollarSeriesMigration.SeriesMigrationView memory migration = seriesMigration.seriesMigration(SERIES_ID);
        assertEq(migration.remainingNewPrincipal, 0);
        assertEq(migration.remainingStaticsDollar, 0);
        assertGt(migration.remainingCollateral, 0);
        assertEq(staticsDollarRisk.balanceOf(alice, SERIES_ID), 0);

        vm.prank(alice);
        (, uint256 successorPrincipal) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);
        assertEq(successorPrincipal, 0);
        uint256 collateralBefore = weth.balanceOf(alice);
        vm.prank(alice);
        (uint256 collateralClaimed,,) = staking.claimRiskProceeds(positionId, SERIES_ID, alice);
        assertGt(collateralClaimed, 0);
        assertEq(weth.balanceOf(alice) - collateralBefore, collateralClaimed);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, migration.newSeriesId), 0);
    }

    function test_ReduceOnlyReturnedTransitionSettlesCollateralWithoutSuccessorIssuance() public {
        (, uint256 shares) = _deposit(alice, 3 ether);
        uint256 positionId = _createAndStake(alice, shares);

        oracle.setPriceWad(4_000e18);
        transition.startSeriesTransition(PROFILE_ID);
        seriesMigration.processSeriesTransition(SERIES_ID);
        vm.warp(block.timestamp + transition.SERIES_TRANSITION_DELAY());
        transition.finalizeSeriesTransition(SERIES_ID);
        vm.prank(owner);
        CoreGovernanceFacet(address(deployment.core)).enterReduceOnly(PROFILE_ID);

        (uint256 successorSeriesId, uint256 successorPrincipal) = seriesMigration.processSeriesTransition(SERIES_ID);
        assertEq(successorPrincipal, 0);
        IStaticsDollarSeriesMigration.SeriesMigrationView memory migration = seriesMigration.seriesMigration(SERIES_ID);
        assertEq(migration.remainingNewPrincipal, 0);
        assertGt(migration.remainingCollateral, 0);

        vm.prank(alice);
        (, successorPrincipal) = seriesMigration.settleSeriesMigration(positionId, SERIES_ID);
        assertEq(successorPrincipal, 0);
        uint256 collateralBefore = weth.balanceOf(alice);
        vm.prank(alice);
        (uint256 collateralClaimed,,) = staking.claimRiskProceeds(positionId, SERIES_ID, alice);
        assertGt(collateralClaimed, 0);
        assertEq(weth.balanceOf(alice) - collateralBefore, collateralClaimed);
        assertEq(staticsDollarRisk.balanceOf(deployment.diamond, successorSeriesId), 0);
    }

    function _deposit(address account, uint256 collateralAmount) internal returns (uint256 dollars, uint256 shares) {
        vm.deal(account, collateralAmount);
        vm.startPrank(account);
        weth.deposit{value: collateralAmount}();
        weth.approve(deployment.core, collateralAmount);
        (, dollars, shares) = core.depositCollateral(PROFILE_ID, collateralAmount, 0, 0, account, account);
        vm.stopPrank();
    }

    function _createAndStake(address account, uint256 amount) internal returns (uint256 positionId) {
        vm.startPrank(account);
        staticsDollarRisk.setApprovalForAll(deployment.diamond, true);
        positionId = staking.createAndStakeRiskShares(SERIES_ID, amount, account);
        vm.stopPrank();
    }

    function onERC1155Received(address, address, uint256, uint256, bytes calldata) external pure returns (bytes4) {
        return IERC1155Receiver.onERC1155Received.selector;
    }

    function onERC1155BatchReceived(address, address, uint256[] calldata, uint256[] calldata, bytes calldata)
        external
        pure
        returns (bytes4)
    {
        return IERC1155Receiver.onERC1155BatchReceived.selector;
    }

    function supportsInterface(bytes4 interfaceId) external pure returns (bool) {
        return interfaceId == type(IERC1155Receiver).interfaceId;
    }
}
