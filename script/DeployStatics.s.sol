// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";

import {
    DeployStaticsDollarBase,
    StaticsDollarLocalConfig,
    StaticsDollarProductionConfig,
    StaticsDollarStackDeployment
} from "./dollar/DeployStaticsDollar.s.sol";
import {StaticsTimelock} from "../src/governance/StaticsTimelock.sol";
import {StaticsLiquidityManager} from "../src/liquidity/StaticsLiquidityManager.sol";
import {DeployGeneralHookV2} from "./libraries/DeployGeneralHookV2.sol";
import {IPositionManagerBindings, RobinhoodV4DeploymentConfig} from "./RobinhoodV4DeploymentConfig.sol";

contract DeployStatics is DeployStaticsDollarBase, RobinhoodV4DeploymentConfig {
    struct Config {
        address multisig;
        address guardian;
        address treasury;
        address stakingToken;
        uint256 creationFeeAmount;
        uint256 positionCreationFeeAmount;
        uint256 poolCreationFeeAmount;
        uint256 singleAssetFlashFeeBps;
    }

    error InvalidConfig();

    address public constant FOUNDRY_CREATE2_DEPLOYER = 0x4e59b44847b379578588920cA78FbF26c0B4956C;

    function run() external returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock) {
        uint256 privateKey = vm.envUint("PRIVATE_KEY");
        Config memory config = Config({
            multisig: vm.envAddress("MULTISIG"),
            guardian: vm.envAddress("GUARDIAN"),
            treasury: vm.envAddress("TREASURY"),
            stakingToken: vm.envAddress("STAKING_TOKEN"),
            creationFeeAmount: vm.envUint("BASKET_CREATION_FEE_AMOUNT"),
            positionCreationFeeAmount: vm.envUint("POSITION_CREATION_FEE_AMOUNT"),
            poolCreationFeeAmount: vm.envUint("POOL_CREATION_FEE_AMOUNT"),
            singleAssetFlashFeeBps: vm.envUint("STATICS_SINGLE_ASSET_FLASH_FEE_BPS")
        });
        StaticsDollarProductionConfig memory production = StaticsDollarProductionConfig({
            owner: address(0),
            profileGuardian: address(0),
            treasury: address(0),
            stakingToken: address(0),
            creationFeeAmount: 0,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0,
            singleAssetFlashFeeBps: 0,
            weth: vm.envAddress("WETH_ADDRESS"),
            ethUsdFeed: vm.envAddress("ETH_USD_FEED"),
            sequencerUptimeFeed: vm.envAddress("SEQUENCER_UPTIME_FEED"),
            oracleMaxStaleness: vm.envUint("STATICS_DOLLAR_ORACLE_MAX_STALENESS"),
            oracleMinPriceWad: vm.envUint("STATICS_DOLLAR_ORACLE_MIN_PRICE_WAD"),
            oracleMaxPriceWad: vm.envUint("STATICS_DOLLAR_ORACLE_MAX_PRICE_WAD"),
            sequencerGracePeriod: vm.envUint("SEQUENCER_GRACE_PERIOD"),
            collateralRatioBps: vm.envUint("STATICS_DOLLAR_COLLATERAL_RATIO_BPS"),
            priceBandBps: vm.envUint("STATICS_DOLLAR_PRICE_BAND_BPS"),
            debtCeiling: vm.envUint("STATICS_DOLLAR_DEBT_CEILING"),
            riskUri: vm.envString("STATICS_DOLLAR_RISK_URI")
        });

        V4Config memory v4 = _loadRobinhoodV4Config();
        vm.startBroadcast(privateKey);
        (deployment, timelock) = _deployProductionStack(config, production, vm.addr(privateKey));
        _deployLiquidityContracts(deployment, v4, FOUNDRY_CREATE2_DEPLOYER);
        vm.stopBroadcast();
        _logLocalDeployment(deployment);
    }

    /// @notice Local full-stack deployment with repository WETH and oracle fixtures.
    function deploy(Config memory config)
        public
        returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock)
    {
        return _deployLocalReference(config, address(0));
    }

    function _deployLocalReference(Config memory config, address weth)
        private
        returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock)
    {
        timelock = _deployTimelock(config);
        StaticsDollarLocalConfig memory local;
        local.owner = address(timelock);
        local.profileGuardian = config.guardian;
        local.treasury = config.treasury;
        local.stakingToken = config.stakingToken;
        local.creationFeeAmount = config.creationFeeAmount;
        local.positionCreationFeeAmount = config.positionCreationFeeAmount;
        local.poolCreationFeeAmount = config.poolCreationFeeAmount;
        local.singleAssetFlashFeeBps = config.singleAssetFlashFeeBps;
        local.weth = weth;
        local.deployMockWeth = true;
        local.deployMockOracle = true;
        local.mockOraclePriceWad = 2_500e18;
        local.mockOracleMaxStaleness = 30 days;
        local.collateralRatioBps = 15_000;
        local.priceBandBps = 15_000;
        local.debtCeiling = 1_000_000e18;
        local.riskUri = "ipfs://local-statics-dollar-risk/{id}.json";
        deployment = _deployLocal(local, address(this));
    }

    /// @notice Local full-stack deployment bound to caller-supplied real v4 contracts.
    function deployWithLiquidity(Config memory config, V4Config memory v4)
        public
        returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock)
    {
        (deployment, timelock) = _deployLocalReference(config, IPositionManagerBindings(v4.positionManager).WETH9());
        _deployLiquidityContracts(deployment, v4, address(this));
    }

    function deployProduction(Config memory config, StaticsDollarProductionConfig memory production)
        public
        returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock)
    {
        return _deployProductionStack(config, production, address(this));
    }

    function _deployProductionStack(
        Config memory config,
        StaticsDollarProductionConfig memory production,
        address deploymentCreator
    ) private returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock) {
        timelock = _deployTimelock(config);
        production.owner = address(timelock);
        production.profileGuardian = config.guardian;
        production.treasury = config.treasury;
        production.stakingToken = config.stakingToken;
        production.creationFeeAmount = config.creationFeeAmount;
        production.positionCreationFeeAmount = config.positionCreationFeeAmount;
        production.poolCreationFeeAmount = config.poolCreationFeeAmount;
        production.singleAssetFlashFeeBps = config.singleAssetFlashFeeBps;
        deployment = _deployProduction(production, deploymentCreator);
    }

    function deployProduction(
        Config memory config,
        StaticsDollarProductionConfig memory production,
        V4Config memory v4,
        address create2Deployer
    ) public returns (StaticsDollarStackDeployment memory deployment, StaticsTimelock timelock) {
        (deployment, timelock) = deployProduction(config, production);
        _deployLiquidityContracts(deployment, v4, create2Deployer);
    }

    function _deployLiquidityContracts(
        StaticsDollarStackDeployment memory deployment,
        V4Config memory config,
        address create2Deployer
    ) private {
        _validateV4(config, deployment.weth);
        address hook = DeployGeneralHookV2.deploy(
            deployment.diamond,
            IPoolManager(config.poolManager),
            config.inputFeePips,
            config.outputFeePips,
            deployment.weth,
            create2Deployer
        );
        StaticsLiquidityManager manager =
            new StaticsLiquidityManager(deployment.diamond, config.positionManager, config.poolManager, config.permit2);

        deployment.poolManager = config.poolManager;
        deployment.positionManager = config.positionManager;
        deployment.permit2 = config.permit2;
        deployment.swapFeeHook = hook;
        deployment.liquidityManager = address(manager);
    }

    function _deployTimelock(Config memory config) private returns (StaticsTimelock timelock) {
        if (config.multisig == address(0) || config.guardian == address(0) || config.treasury == address(0)) {
            revert InvalidConfig();
        }
        address[] memory proposers = new address[](1);
        proposers[0] = config.multisig;
        address[] memory executors = new address[](1);
        executors[0] = address(0);
        address[] memory cancellers = new address[](1);
        cancellers[0] = config.guardian;
        timelock = new StaticsTimelock(proposers, executors, cancellers, address(0));
    }
}
