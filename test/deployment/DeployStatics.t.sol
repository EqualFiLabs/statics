// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {IAllowanceTransfer} from "permit2/src/interfaces/IAllowanceTransfer.sol";
import {IPositionManager} from "@uniswap/v4-periphery/src/interfaces/IPositionManager.sol";
import {IDiamondLoupe} from "../../src/interfaces/IDiamondLoupe.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IERC173} from "../../src/interfaces/IERC173.sol";
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketAdmin} from "../../src/interfaces/IStaticsBasketAdmin.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsBorrowLiquidity} from "../../src/interfaces/IStaticsBorrowLiquidity.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsPermissionedPools} from "../../src/interfaces/IStaticsPermissionedPools.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsGovernance} from "../../src/interfaces/IStaticsGovernance.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsGenesisIntegration} from "../../src/interfaces/IStaticsGenesisIntegration.sol";
import {IStaticsFlashLoan} from "../../src/interfaces/IStaticsFlashLoan.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
import {IModularPositionNFT} from "../../src/interfaces/IModularPositionNFT.sol";
import {IPositionOwnerIndex} from "../../src/interfaces/IPositionOwnerIndex.sol";
import {IStaticsPositionPortfolio} from "../../src/interfaces/IStaticsPositionPortfolio.sol";
import {IStaticsMorpho} from "../../src/interfaces/IStaticsMorpho.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {IStaticsDollarGateway} from "../../src/dollar/interfaces/IStaticsDollarGateway.sol";
import {IStaticsDollarRiskLiquidity} from "../../src/dollar/interfaces/IStaticsDollarRiskLiquidity.sol";
import {IStaticsDollarRiskIncentives} from "../../src/dollar/interfaces/IStaticsDollarRiskIncentives.sol";
import {StaticsDollar} from "../../src/dollar/StaticsDollar.sol";
import {StaticsDollarRiskShares} from "../../src/dollar/StaticsDollarRiskShares.sol";
import {CoreViewFacet} from "../../src/dollar/core/facets/CoreViewFacet.sol";
import {StaticsTimelock} from "../../src/governance/StaticsTimelock.sol";
import {BasketCreditConversionFacet} from "../../src/facets/BasketCreditConversionFacet.sol";
import {BasketCreditPaymentFacet} from "../../src/facets/BasketCreditPaymentFacet.sol";
import {MorphoFacet} from "../../src/facets/MorphoFacet.sol";
import {MorphoRecoveryFacet} from "../../src/facets/MorphoRecoveryFacet.sol";
import {OwnershipFacet} from "../../src/facets/OwnershipFacet.sol";
import {LibFlashLoan} from "../../src/libraries/LibFlashLoan.sol";
import {RobinhoodV4DeploymentConfig} from "../../script/RobinhoodV4DeploymentConfig.sol";
import {DeployStatics} from "../../script/DeployStatics.s.sol";
import {ConfigureStaticsLiquidity, StaticsLiquidityConfig} from "../../script/ConfigureStaticsLiquidity.s.sol";
import {StaticsDollarStackDeployment} from "../../script/dollar/DeployStaticsDollar.s.sol";
import {CanonicalWETH9} from "../../src/dollar/mocks/CanonicalWETH9.sol";
import {StaticsLiquidityManager} from "../../src/liquidity/StaticsLiquidityManager.sol";
import {StaticsSwapFeeHook} from "../../src/liquidity/StaticsSwapFeeHook.sol";

contract DeployStaticsTest is Test {
    uint256 private constant EIP170_RUNTIME_LIMIT = 24_576;
    uint256 private constant MIN_MORPHO_FACET_HEADROOM = 1_024;

    /// @dev Excluded from coverage runs: instrumentation inflates runtime bytecode,
    /// so the EIP-170 ceiling only holds against a normal build.
    function testCanonicalLauncherCreatesOnlyDeployableContracts() public {
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: makeAddr("multisig"),
            guardian: makeAddr("guardian"),
            treasury: makeAddr("treasury"),
            stakingToken: address(deployer),
            creationFeeAmount: 0,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0,
            singleAssetFlashFeeBps: 5
        });
        uint64 firstCreationNonce = vm.getNonce(address(deployer));

        deployer.deploy(config);

        uint64 nextCreationNonce = vm.getNonce(address(deployer));
        assertGt(nextCreationNonce, firstCreationNonce);
        for (uint64 nonce = firstCreationNonce; nonce < nextCreationNonce; ++nonce) {
            address created = vm.computeCreateAddress(address(deployer), nonce);
            assertGt(created.code.length, 0, "launcher creation has no runtime code");
            assertLe(created.code.length, EIP170_RUNTIME_LIMIT, "launcher created oversized runtime");
        }
        assertLe(type(BasketCreditConversionFacet).runtimeCode.length, EIP170_RUNTIME_LIMIT);
        assertLe(type(BasketCreditPaymentFacet).runtimeCode.length, EIP170_RUNTIME_LIMIT);
        assertLe(
            type(MorphoFacet).runtimeCode.length,
            EIP170_RUNTIME_LIMIT - MIN_MORPHO_FACET_HEADROOM,
            "Morpho action facet lacks maintenance headroom"
        );
        assertLe(
            type(MorphoRecoveryFacet).runtimeCode.length,
            EIP170_RUNTIME_LIMIT - MIN_MORPHO_FACET_HEADROOM,
            "Morpho recovery facet lacks maintenance headroom"
        );
    }

    function testLocalLaunchPreservesClosedBasketCreationConfiguration() public {
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: makeAddr("multisig"),
            guardian: makeAddr("guardian"),
            treasury: makeAddr("treasury"),
            stakingToken: address(deployer),
            creationFeeAmount: 0,
            positionCreationFeeAmount: 0.001 ether,
            poolCreationFeeAmount: 0.05 ether,
            singleAssetFlashFeeBps: 5
        });

        (StaticsDollarStackDeployment memory deployment,) = deployer.deploy(config);

        assertEq(IStaticsBasketAdmin(deployment.diamond).creationFee(), 0);
        assertEq(IStaticsPositionFees(deployment.diamond).positionCreationFee(), 0.001 ether);
        assertEq(IStaticsProtocolPools(deployment.diamond).poolCreationFee(), 0.05 ether);
        assertEq(IStaticsFlashLoan(deployment.diamond).singleAssetFlashFeeBps(), 5);
    }

    function testLaunchInstallsFullProtocolBehindTimelockedDiamond() public {
        address guardian = makeAddr("guardian");
        address treasury = makeAddr("treasury");
        ConfigureStaticsLiquidity ceremony = new ConfigureStaticsLiquidity();
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: address(ceremony),
            guardian: guardian,
            treasury: treasury,
            stakingToken: address(deployer),
            creationFeeAmount: 0.01 ether,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0.02 ether,
            singleAssetFlashFeeBps: 5
        });
        RobinhoodV4DeploymentConfig.V4Config memory v4 = _v4Config();

        (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock) =
            deployer.deployWithLiquidity(config, v4);
        address diamond = deployment.diamond;

        StaticsLiquidityConfig memory liquidityConfig = StaticsLiquidityConfig({
            poolManager: deployment.poolManager,
            positionManager: deployment.positionManager,
            permit2: deployment.permit2,
            hook: deployment.swapFeeHook,
            manager: deployment.liquidityManager,
            revenueMaintenanceTipBps: 500,
            inputFeePips: 25,
            outputFeePips: 25,
            protocolPolOperator: config.multisig,
            protocolPolActivationFee: 0.1 ether,
            poolManagerCodeHash: deployment.poolManager.codehash,
            positionManagerCodeHash: deployment.positionManager.codehash,
            permit2CodeHash: deployment.permit2.codehash,
            hookCodeHash: deployment.swapFeeHook.codehash,
            managerCodeHash: deployment.liquidityManager.codehash
        });
        _assertLiquidityConfigRejectsUntrustedDependencies(ceremony, diamond, deployment, liquidityConfig);

        bytes32 salt = keccak256("install Statics liquidity");
        bytes32 operationId = ceremony.schedule(diamond, liquidityConfig, salt);
        assertTrue(timelock.isOperationPending(operationId));
        vm.warp(block.timestamp + timelock.getMinDelay());
        ceremony.execute(diamond, liquidityConfig, salt);

        assertEq(IERC173(diamond).owner(), address(timelock));
        assertEq(OwnershipFacet(deployment.core).owner(), address(timelock));
        assertEq(timelock.getMinDelay(), 2 minutes);
        _assertManifest(deployment.core, 11, 95);
        _assertManifest(diamond, 61, 446);
        _assertBasketRoutes(diamond);
        _assertMorphoRoutes(diamond);
        assertEq(
            IDiamondLoupe(diamond)
                .facetAddress(
                    bytes4(
                        keccak256("registerMorphoMarket((address,address,address,address,uint256),uint8,uint256,uint8)")
                    )
                ),
            address(0)
        );
        _assertRetiredLiquiditySelectorsAbsent(diamond);
        assertEq(IStaticsGovernance(diamond).guardian(), guardian);
        assertEq(IStaticsBasketAdmin(diamond).treasury(), treasury);
        assertEq(IStaticsBasketAdmin(diamond).creationFee(), 0.01 ether);
        assertEq(IStaticsPositionFees(diamond).positionCreationFee(), 0);
        assertEq(IStaticsProtocolPools(diamond).poolCreationFee(), 0.02 ether);
        assertEq(deployment.gateway, diamond);
        assertEq(deployment.positionNFT, diamond);
        assertEq(StaticsDollar(deployment.staticsDollar).symbol(), "USDstx");
        assertEq(StaticsDollarRiskShares(deployment.staticsDollarRisk).symbol(), "ethLEV");
        assertEq(IStaticsDollarGateway(diamond).pool(), deployment.core);
        assertEq(CoreViewFacet(deployment.core).periphery(), diamond);
        assertEq(CoreViewFacet(deployment.core).positionNFT(), diamond);
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsCustody).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsBasketHolderRewards).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsBasketLiquidity).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsBorrowLiquidity).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsProtocolPools).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsPermissionedPools).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsRewardPolicy).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsGlobalRewards).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsFlashLoan).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsGenesisIntegration).interfaceId));
        assertFalse(IStaticsGenesisIntegration(diamond).genesisIntegrationReady());
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsPositionFees).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IModularPositionNFT).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IPositionOwnerIndex).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsPositionPortfolio).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsMorpho).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsDollarGateway).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsDollarRiskLiquidity).interfaceId));
        assertTrue(IERC165(diamond).supportsInterface(type(IStaticsDollarRiskIncentives).interfaceId));
        (address poolManager, address hook, bool integrationInstalled) =
            IStaticsBasketLiquidity(diamond).liquidityIntegration();
        (address manager, bool managerInstalled) = IStaticsBasketLiquidity(diamond).liquidityManager();
        assertTrue(integrationInstalled);
        assertTrue(managerInstalled);
        assertEq(poolManager, deployment.poolManager);
        assertEq(hook, deployment.swapFeeHook);
        assertEq(manager, deployment.liquidityManager);
        assertEq(StaticsSwapFeeHook(payable(hook)).staticsDiamond(), diamond);
        assertEq(address(StaticsSwapFeeHook(payable(hook)).poolManager()), deployment.poolManager);
        (uint16 inputFeePips, uint16 outputFeePips) = StaticsSwapFeeHook(payable(hook)).defaultFeeRate();
        assertEq(inputFeePips, 25);
        assertEq(outputFeePips, 25);
        assertEq(
            uint160(hook) & Hooks.ALL_HOOK_MASK,
            Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG
                | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG | Hooks.BEFORE_DONATE_FLAG
        );
        assertEq(StaticsLiquidityManager(payable(manager)).staticsDiamond(), diamond);
        assertEq(StaticsLiquidityManager(payable(manager)).poolManager(), deployment.poolManager);
        assertEq(StaticsLiquidityManager(payable(manager)).positionManager(), deployment.positionManager);
        assertEq(StaticsLiquidityManager(payable(manager)).permit2(), deployment.permit2);
    }

    function _assertLiquidityConfigRejectsUntrustedDependencies(
        ConfigureStaticsLiquidity ceremony,
        address diamond,
        StaticsDollarStackDeployment memory deployment,
        StaticsLiquidityConfig memory liquidityConfig
    ) private {
        StaticsLiquidityConfig memory invalidHashConfig = liquidityConfig;
        invalidHashConfig.hookCodeHash = bytes32(0);
        vm.expectRevert(
            abi.encodeWithSelector(
                ConfigureStaticsLiquidity.InvalidCodeHash.selector,
                deployment.swapFeeHook,
                bytes32(0),
                deployment.swapFeeHook.codehash
            )
        );
        ceremony.schedule(diamond, invalidHashConfig, keccak256("reject missing hook hash"));

        invalidHashConfig.hookCodeHash = deployment.swapFeeHook.codehash;
        invalidHashConfig.managerCodeHash = keccak256("wrong manager runtime");
        vm.expectRevert(
            abi.encodeWithSelector(
                ConfigureStaticsLiquidity.InvalidCodeHash.selector,
                deployment.liquidityManager,
                invalidHashConfig.managerCodeHash,
                deployment.liquidityManager.codehash
            )
        );
        ceremony.schedule(diamond, invalidHashConfig, keccak256("reject wrong manager hash"));
        invalidHashConfig.managerCodeHash = deployment.liquidityManager.codehash;
    }

    function _assertBasketRoutes(address diamond) private view {
        IDiamondLoupe loupe = IDiamondLoupe(diamond);
        address creation = loupe.facetAddress(IStaticsBasket.createBasket.selector);
        address minting = loupe.facetAddress(IStaticsBasket.mint.selector);
        address redemption = loupe.facetAddress(IStaticsBasket.redeem.selector);
        address views = loupe.facetAddress(IStaticsBasket.basket.selector);

        assertTrue(creation != address(0));
        assertTrue(minting != address(0));
        assertTrue(redemption != address(0));
        assertTrue(views != address(0));
        assertTrue(creation != minting && creation != redemption && creation != views);
        assertTrue(minting != redemption && minting != views && redemption != views);

        assertEq(loupe.facetAddress(IStaticsBasket.quoteMint.selector), minting);

        assertEq(loupe.facetAddress(IStaticsBasket.quoteRedeem.selector), redemption);

        assertEq(loupe.facetAddress(IStaticsBasket.basketStatus.selector), views);
        assertEq(loupe.facetAddress(IStaticsBasket.basketCount.selector), views);
        assertEq(loupe.facetAddress(IStaticsBasket.basketIdOf.selector), views);
        assertEq(loupe.facetAddress(IStaticsBasket.vaultBalance.selector), views);
        assertEq(loupe.facetAddress(IStaticsBasket.feeSharesFor.selector), views);
    }

    function _assertMorphoRoutes(address diamond) private view {
        IDiamondLoupe loupe = IDiamondLoupe(diamond);
        address actions = loupe.facetAddress(IStaticsMorpho.deployMorphoCollateral.selector);
        address settlement = loupe.facetAddress(IStaticsMorpho.recoverMorphoAccountToken.selector);
        address recovery = loupe.facetAddress(IStaticsMorpho.withdrawUntrackedMorphoCollateral.selector);

        assertTrue(actions != address(0));
        assertTrue(settlement != address(0));
        assertTrue(recovery != address(0));
        assertTrue(actions != settlement && actions != recovery && settlement != recovery);
        assertEq(loupe.facetAddress(IStaticsMorpho.borrowMorphoUsd.selector), actions);
        assertEq(loupe.facetAddress(IStaticsMorpho.claimMorphoSyncBounties.selector), settlement);
        assertEq(loupe.facetAddress(IStaticsMorpho.syncMorpho.selector), settlement);
        assertEq(loupe.facetAddress(IStaticsMorpho.syncMorphoForModule.selector), settlement);
    }

    function _assertRetiredLiquiditySelectorsAbsent(address diamond) private view {
        IDiamondLoupe loupe = IDiamondLoupe(diamond);
        bytes4[] memory retired = new bytes4[](12);
        retired[0] = bytes4(keccak256("stakeLiquidityPosition(uint256,uint256)"));
        retired[1] = bytes4(keccak256("activateLiquidityPosition(uint256)"));
        retired[2] =
            bytes4(keccak256("increaseStakedLiquidity(uint256,uint256,(uint256,uint256,uint256,uint256),address)"));
        retired[3] = bytes4(keccak256("unstakeLiquidityPosition(uint256,uint256,address)"));
        retired[4] = bytes4(keccak256("claimLiquidityRewards(uint256,uint256,address,uint256,uint256)"));
        retired[5] = bytes4(keccak256("stakedLiquidityPosition(uint256)"));
        retired[6] = bytes4(keccak256("poolLiquidityRewards(bytes32)"));
        retired[7] = bytes4(keccak256("pendingLiquidityRewards(uint256,uint256)"));
        retired[8] = bytes4(keccak256("canAccrueLiquidityRewards(bytes32)"));
        retired[9] = bytes4(
            keccak256(
                "borrowAndStakeLiquidity(uint256,uint256,uint256,(address,int24,int24,uint256,uint256,uint256,uint256)[])"
            )
        );
        retired[10] = bytes4(keccak256("liquidityPositionIdsOfPosition(uint256,uint256,uint256)"));
        retired[11] = bytes4(keccak256("routeSwapFees(address,uint256,uint256)"));
        for (uint256 i; i < retired.length; ++i) {
            assertEq(loupe.facetAddress(retired[i]), address(0));
        }
    }

    function _v4Config() private returns (RobinhoodV4DeploymentConfig.V4Config memory config) {
        IPoolManager poolManager =
            IPoolManager(deployCode("out/PoolManager.sol/PoolManager.json", abi.encode(address(this))));
        IAllowanceTransfer permit2Contract = IAllowanceTransfer(deployCode("out/Permit2.sol/Permit2.json"));
        IPositionManager positionManager = IPositionManager(
            deployCode(
                "out/PositionManager.sol/PositionManager.json",
                abi.encode(
                    address(poolManager),
                    address(permit2Contract),
                    uint256(100_000),
                    address(0),
                    address(new CanonicalWETH9())
                )
            )
        );
        config = RobinhoodV4DeploymentConfig.V4Config({
            poolManager: address(poolManager),
            positionManager: address(positionManager),
            permit2: address(permit2Contract),
            inputFeePips: 25,
            outputFeePips: 25,
            poolManagerCodeHash: address(poolManager).codehash,
            positionManagerCodeHash: address(positionManager).codehash,
            permit2CodeHash: address(permit2Contract).codehash
        });
    }

    function testLaunchRejectsMissingGuardian() public {
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: makeAddr("multisig"),
            guardian: address(0),
            treasury: makeAddr("treasury"),
            stakingToken: address(deployer),
            creationFeeAmount: 1 ether,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0,
            singleAssetFlashFeeBps: 5
        });
        vm.expectRevert(DeployStatics.InvalidConfig.selector);
        deployer.deploy(config);
    }

    function testLaunchRejectsInvalidSingleAssetFlashFee() public {
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: makeAddr("multisig"),
            guardian: makeAddr("guardian"),
            treasury: makeAddr("treasury"),
            stakingToken: address(deployer),
            creationFeeAmount: 0,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0,
            singleAssetFlashFeeBps: 10_001
        });

        vm.expectRevert(abi.encodeWithSelector(LibFlashLoan.InvalidSingleAssetFlashFeeBps.selector, 10_001));
        deployer.deploy(config);
    }

    function testProductionHookMiningUsesFoundryCreate2Deployer() public {
        DeployStatics deployer = new DeployStatics();
        assertEq(deployer.FOUNDRY_CREATE2_DEPLOYER(), 0x4e59b44847b379578588920cA78FbF26c0B4956C);
    }

    function _assertManifest(address diamond, uint256 expectedFacets, uint256 expectedSelectors) private view {
        IDiamondLoupe loupe = IDiamondLoupe(diamond);
        address[] memory facets = loupe.facetAddresses();
        assertEq(facets.length, expectedFacets);
        uint256 selectorCount;
        for (uint256 i; i < facets.length; ++i) {
            bytes4[] memory selectors = loupe.facetFunctionSelectors(facets[i]);
            assertTrue(facets[i].code.length > 0);
            for (uint256 j; j < selectors.length; ++j) {
                assertEq(loupe.facetAddress(selectors[j]), facets[i]);
            }
            selectorCount += selectors.length;
        }
        assertEq(selectorCount, expectedSelectors);
    }
}
