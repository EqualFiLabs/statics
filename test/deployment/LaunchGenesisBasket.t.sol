// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {TimelockController} from "@openzeppelin/contracts/governance/TimelockController.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IAllowanceTransfer} from "permit2/src/interfaces/IAllowanceTransfer.sol";
import {IPositionManager} from "@uniswap/v4-periphery/src/interfaces/IPositionManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {Test} from "forge-std/Test.sol";

import {ConfigureStaticsLiquidity, StaticsLiquidityConfig} from "../../script/ConfigureStaticsLiquidity.s.sol";
import {GenesisBasketLaunchConfig, LaunchGenesisBasket} from "../../script/LaunchGenesisBasket.s.sol";
import {RobinhoodV4DeploymentConfig} from "../../script/RobinhoodV4DeploymentConfig.sol";
import {DeployStatics} from "../../script/DeployStatics.s.sol";
import {StaticsDollarStackDeployment} from "../../script/dollar/DeployStaticsDollar.s.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {StaticsTimelock} from "../../src/governance/StaticsTimelock.sol";
import {CanonicalWETH9} from "../../src/dollar/mocks/CanonicalWETH9.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {BasketFactoryTestTools} from "../helpers/BasketFactoryTestTools.sol";
import {PublicHookPolicyFacet} from "../../src/facets/PublicHookPolicyFacet.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {StaticsBasketTokenFactory} from "../../src/liquidity/StaticsBasketTokenFactory.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";

contract LaunchGenesisBasketBatchTest is Test {
    function testBatchApprovesEveryAssetBeforeTypedBasketCreation() public {
        LaunchGenesisBasket ceremony = new LaunchGenesisBasket();
        address diamond = makeAddr("diamond");
        vm.mockCall(diamond, abi.encodeCall(IStaticsProtocolPools.protocolPolActivationFee, ()), abi.encode(0));
        GenesisBasketLaunchConfig memory config = _config(makeAddr("assetA"), makeAddr("assetB"));

        (address[] memory targets, uint256[] memory values, bytes[] memory payloads) =
            ceremony.buildBatch(diamond, config);

        assertEq(targets.length, 3);
        assertEq(values.length, 3);
        assertEq(payloads.length, 3);
        assertEq(targets[0], config.basket.assets[0]);
        assertEq(targets[1], config.basket.assets[1]);
        assertEq(targets[2], diamond);
        assertEq(values[0], 0);
        assertEq(values[1], 0);
        assertEq(values[2], 0);
        assertEq(_selector(payloads[0]), IERC20.approve.selector);
        assertEq(_selector(payloads[1]), IERC20.approve.selector);
        assertEq(_selector(payloads[2]), IStaticsBasket.createBasket.selector);
        assertEq(_addressArgument(payloads[0], 0), diamond);
        assertEq(_addressArgument(payloads[1], 0), diamond);
        assertEq(_uintArgument(payloads[0], 1), config.maxAmountsIn[0]);
        assertEq(_uintArgument(payloads[1], 1), config.maxAmountsIn[1]);
    }

    function testExampleManifestLoadsCompleteLaunchConfiguration() public {
        LaunchGenesisBasket ceremony = new LaunchGenesisBasket();
        GenesisBasketLaunchConfig memory config = ceremony.loadConfig("script/config/genesis-basket.example.json");

        assertEq(config.basket.name, "Statics Operators Basket");
        assertEq(config.basket.symbol, "sGEN");
        assertEq(config.basket.assets.length, 2);
        assertEq(config.basket.bundleAmounts.length, 2);
        assertEq(config.basket.mintFeeTiers.length, 1);
        assertEq(config.basket.redemptionFeeTiers.length, 1);
        assertEq(config.pools.length, 2);
        assertEq(config.pools[0].lpFee, 3_000);
        assertEq(config.pools[0].tickSpacing, 10);
        assertEq(config.pools[1].lpFee, 500);
        assertEq(config.pools[1].tickSpacing, 20);
        assertEq(config.maxAmountsIn.length, 2);
        assertEq(config.expectedBasketId, 0);
        assertEq(config.launchDeadline, 2_000_000_000);
    }

    function testRobinhoodRehearsalPreservesGeometryWithBoundedInventory() public {
        LaunchGenesisBasket ceremony = new LaunchGenesisBasket();
        GenesisBasketLaunchConfig memory config =
            ceremony.loadConfig("script/config/robinhood-testnet-rehearsal-tpa1.json");
        GenesisBasketLaunchConfig memory referenceConfig =
            ceremony.loadConfig("script/config/robinhood-testnet-tpa1.json");

        assertEq(config.basket.name, "Tesla-Palantir-AMD-1");
        assertEq(config.basket.symbol, "TPA1");
        assertEq(config.basket.assets.length, 3);
        assertEq(config.pools.length, 3);
        assertEq(config.maxAmountsIn.length, 3);
        for (uint256 i; i < 3; ++i) {
            assertEq(config.basket.bundleAmounts[i], 0.00025 ether);
            assertEq(config.pools[i].pairedAssetAmount, 0.25 ether);
            assertEq(config.pools[i].lpFee, 3_000);
            assertEq(config.pools[i].tickSpacing, 10);
            assertEq(config.pools[i].sqrtPriceAssetPerBasketX96, referenceConfig.pools[i].sqrtPriceAssetPerBasketX96);
            assertEq(config.maxAmountsIn[i], 0.50025 ether);
        }
        assertEq(config.expectedBasketId, 0);
        assertGt(config.launchDeadline, 1_800_000_000);
    }

    function _config(address assetA, address assetB) private pure returns (GenesisBasketLaunchConfig memory config) {
        address[] memory assets = new address[](2);
        assets[0] = assetA;
        assets[1] = assetB;
        uint256[] memory bundleAmounts = new uint256[](2);
        bundleAmounts[0] = 1 ether;
        bundleAmounts[1] = 2 ether;
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        pools[0] = IStaticsBasket.PoolLaunchParams({
            lpFee: 3_000,
            tickSpacing: 10,
            sqrtPriceAssetPerBasketX96: 1 << 96,
            pairedAssetAmount: 1 ether,
            activateManagedPol: true
        });
        pools[1] = IStaticsBasket.PoolLaunchParams({
            lpFee: 500,
            tickSpacing: 20,
            sqrtPriceAssetPerBasketX96: 1 << 96,
            pairedAssetAmount: 2 ether,
            activateManagedPol: true
        });
        uint256[] memory maximums = new uint256[](2);
        maximums[0] = 10 ether;
        maximums[1] = 20 ether;
        config = GenesisBasketLaunchConfig({
            basket: IStaticsBasket.CreateBasketParams({
                name: "Genesis Basket",
                symbol: "sGEN",
                assets: assets,
                bundleAmounts: bundleAmounts,
                mintFeeTiers: new IStaticsBasket.FeeTier[](0),
                redemptionFeeTiers: new IStaticsBasket.FeeTier[](0),
                flashFeeBps: 0,
                originationFeeBps: 0,
                extensionFeeBps: 0,
                ltvBps: 9_000,
                recoveryPenaltyBps: 500,
                loanDuration: 30 days
            }),
            pools: pools,
            maxAmountsIn: maximums,
            expectedBasketId: 0,
            launchDeadline: 2_000_000_000
        });
    }

    function _selector(bytes memory payload) private pure returns (bytes4 selector) {
        assembly ("memory-safe") {
            selector := mload(add(payload, 0x20))
        }
    }

    function _addressArgument(bytes memory payload, uint256 index) private pure returns (address value) {
        assembly ("memory-safe") {
            value := mload(add(add(payload, 0x24), mul(index, 0x20)))
        }
    }

    function _uintArgument(bytes memory payload, uint256 index) private pure returns (uint256 value) {
        assembly ("memory-safe") {
            value := mload(add(add(payload, 0x24), mul(index, 0x20)))
        }
    }
}

contract LaunchGenesisBasketIntegrationTest is BasketFactoryTestTools {
    uint160 private constant PUBLIC_HOOK_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG | Hooks.BEFORE_ADD_LIQUIDITY_FLAG | Hooks.AFTER_ADD_LIQUIDITY_FLAG
        | Hooks.BEFORE_REMOVE_LIQUIDITY_FLAG | Hooks.AFTER_REMOVE_LIQUIDITY_FLAG;
    LaunchGenesisBasket private ceremony;
    StaticsTimelock private timelock;
    StaticsDollarStackDeployment private deployment;

    function setUp() public {
        ceremony = new LaunchGenesisBasket();
        DeployStatics deployer = new DeployStatics();
        DeployStatics.Config memory config = DeployStatics.Config({
            multisig: address(ceremony),
            guardian: makeAddr("guardian"),
            treasury: makeAddr("treasury"),
            stakingToken: address(deployer),
            creationFeeAmount: 0,
            positionCreationFeeAmount: 0,
            poolCreationFeeAmount: 0,
            singleAssetFlashFeeBps: 5
        });
        RobinhoodV4DeploymentConfig.V4Config memory v4 = _v4Config();
        (deployment, timelock) = deployer.deployWithLiquidity(config, v4);
        _installLiquidity(v4);
        StaticsBasketTokenFactory factory = _deployTestBasketFactory(
            deployment.diamond, IPoolManager(v4.poolManager), IStaticsSwapFeeHook(deployment.swapFeeHook)
        );
        address weth = IStaticsSwapFeeHook(deployment.swapFeeHook).weth();
        bytes memory constructorArgs =
            abi.encode(IPoolManager(v4.poolManager), deployment.diamond, uint16(25), uint16(25), weth);
        (address expected, bytes32 hookSalt) =
            HookMiner.find(address(this), PUBLIC_HOOK_FLAGS, type(StaticsBasketHook).creationCode, constructorArgs);
        StaticsBasketHook publicHook =
            new StaticsBasketHook{salt: hookSalt}(IPoolManager(v4.poolManager), deployment.diamond, 25, 25, weth);
        assertEq(address(publicHook), expected);
        address[] memory targets = new address[](1);
        uint256[] memory values = new uint256[](1);
        bytes[] memory payloads = new bytes[](1);
        targets[0] = deployment.diamond;
        payloads[0] = abi.encodeCall(PublicHookPolicyFacet.installBasketHook, (address(publicHook), address(factory)));
        bytes32 salt = keccak256("install restricted basket factory before genesis");
        uint256 delay = timelock.getMinDelay();
        vm.prank(address(ceremony));
        timelock.scheduleBatch(targets, values, payloads, bytes32(0), salt, delay);
        vm.warp(block.timestamp + delay);
        timelock.executeBatch(targets, values, payloads, bytes32(0), salt);
    }

    function testTimelockFundsAndLaunchesAllGenesisPoolsInOneBatch() public {
        MockERC20 assetA = new MockERC20("Genesis A", "GENA", 18);
        MockERC20 assetB = new MockERC20("Genesis B", "GENB", 18);
        assetA.mint(address(timelock), 10 ether);
        assetB.mint(address(timelock), 10 ether);
        GenesisBasketLaunchConfig memory config = _launchConfig(address(assetA), address(assetB));
        bytes32 salt = keccak256("launch Statics genesis basket");

        uint256 earliestExecution = block.timestamp + timelock.getMinDelay();
        GenesisBasketLaunchConfig memory expiringConfig = config;
        expiringConfig.launchDeadline = earliestExecution - 1;
        vm.expectPartialRevert(LaunchGenesisBasket.LaunchDeadlineTooSoon.selector);
        ceremony.schedule(deployment.diamond, expiringConfig, keccak256("expired genesis launch"));
        config.launchDeadline = block.timestamp + 1 days;

        vm.deal(address(timelock), 0.2 ether);
        bytes32 operationId = ceremony.schedule(deployment.diamond, config, salt);

        assertTrue(timelock.isOperationPending(operationId));
        assertEq(IStaticsBasket(deployment.diamond).basketCount(), 0);
        assertEq(assetA.allowance(address(timelock), deployment.diamond), 0);
        assertEq(assetB.allowance(address(timelock), deployment.diamond), 0);

        vm.warp(block.timestamp + timelock.getMinDelay());
        ceremony.execute(deployment.diamond, config, salt);

        IStaticsBasket baskets = IStaticsBasket(deployment.diamond);
        IStaticsBasket.BasketView memory launched = baskets.basket(0);
        assertEq(baskets.basketCount(), 1);
        assertEq(launched.creator, address(timelock));
        assertGt(IERC20(launched.token).totalSupply(), 0);
        assertGt(baskets.vaultBalance(0, address(assetA)), 0);
        assertGt(baskets.vaultBalance(0, address(assetB)), 0);
        _assertLaunchedPool(launched.token, address(assetA));
        _assertLaunchedPool(launched.token, address(assetB));
    }

    function testTimelockLaunchesUnseededBasketWithoutAssetsOrActivationFee() public {
        MockERC20 assetA = new MockERC20("Unseeded A", "UNA", 18);
        MockERC20 assetB = new MockERC20("Unseeded B", "UNB", 18);
        GenesisBasketLaunchConfig memory config = _launchConfig(address(assetA), address(assetB));
        for (uint256 i; i < 2; ++i) {
            config.pools[i].pairedAssetAmount = 0;
            config.pools[i].activateManagedPol = false;
            config.maxAmountsIn[i] = 0;
        }
        bytes32 salt = keccak256("unseeded genesis basket");
        ceremony.schedule(deployment.diamond, config, salt);
        vm.warp(block.timestamp + timelock.getMinDelay());
        ceremony.execute(deployment.diamond, config, salt);
        IStaticsBasket.BasketView memory launched = IStaticsBasket(deployment.diamond).basket(0);
        assertEq(IERC20(launched.token).totalSupply(), 0);
        assertEq(address(timelock).balance, 0);
        assertEq(assetA.balanceOf(address(timelock)), 0);
        for (uint256 i; i < 2; ++i) {
            IStaticsBasketLiquidity.CanonicalPoolView memory pool =
                IStaticsBasketLiquidity(deployment.diamond).canonicalPool(0, config.basket.assets[i]);
            assertFalse(IStaticsProtocolPools(deployment.diamond).protocolPool(pool.poolId).polActivated);
        }
    }

    function _installLiquidity(RobinhoodV4DeploymentConfig.V4Config memory v4) private {
        ConfigureStaticsLiquidity installer = new ConfigureStaticsLiquidity();
        StaticsLiquidityConfig memory liquidity = StaticsLiquidityConfig({
            poolManager: v4.poolManager,
            positionManager: v4.positionManager,
            permit2: v4.permit2,
            hook: deployment.swapFeeHook,
            manager: deployment.liquidityManager,
            revenueMaintenanceTipBps: 500,
            inputFeePips: v4.inputFeePips,
            outputFeePips: v4.outputFeePips,
            protocolPolOperator: address(ceremony),
            protocolPolActivationFee: 0.1 ether,
            poolManagerCodeHash: v4.poolManagerCodeHash,
            positionManagerCodeHash: v4.positionManagerCodeHash,
            permit2CodeHash: v4.permit2CodeHash,
            hookCodeHash: deployment.swapFeeHook.codehash,
            managerCodeHash: deployment.liquidityManager.codehash
        });
        (address[] memory targets, uint256[] memory values, bytes[] memory payloads) =
            installer.buildBatch(deployment.diamond, liquidity);
        bytes32 salt = keccak256("install liquidity before genesis");
        uint256 delay = timelock.getMinDelay();
        vm.prank(address(ceremony));
        timelock.scheduleBatch(targets, values, payloads, bytes32(0), salt, delay);
        vm.warp(block.timestamp + delay);
        timelock.executeBatch(targets, values, payloads, bytes32(0), salt);
    }

    function _launchConfig(address assetA, address assetB)
        private
        view
        returns (GenesisBasketLaunchConfig memory config)
    {
        address[] memory assets = new address[](2);
        assets[0] = assetA;
        assets[1] = assetB;
        uint256[] memory bundleAmounts = new uint256[](2);
        bundleAmounts[0] = 1 ether;
        bundleAmounts[1] = 1 ether;
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        pools[0] = IStaticsBasket.PoolLaunchParams({
            lpFee: 3_000,
            tickSpacing: 10,
            sqrtPriceAssetPerBasketX96: 1 << 96,
            pairedAssetAmount: 1 ether,
            activateManagedPol: true
        });
        pools[1] = IStaticsBasket.PoolLaunchParams({
            lpFee: 3_000,
            tickSpacing: 10,
            sqrtPriceAssetPerBasketX96: 1 << 96,
            pairedAssetAmount: 1 ether,
            activateManagedPol: true
        });
        uint256[] memory maximums = new uint256[](2);
        maximums[0] = 10 ether;
        maximums[1] = 10 ether;
        config = GenesisBasketLaunchConfig({
            basket: IStaticsBasket.CreateBasketParams({
                name: "Statics Operators Basket",
                symbol: "sGEN",
                assets: assets,
                bundleAmounts: bundleAmounts,
                mintFeeTiers: new IStaticsBasket.FeeTier[](0),
                redemptionFeeTiers: new IStaticsBasket.FeeTier[](0),
                flashFeeBps: 5,
                originationFeeBps: 25,
                extensionFeeBps: 10,
                ltvBps: 9_000,
                recoveryPenaltyBps: 500,
                loanDuration: 30 days
            }),
            pools: pools,
            maxAmountsIn: maximums,
            expectedBasketId: 0,
            launchDeadline: block.timestamp + 1 days
        });
    }

    function _assertLaunchedPool(address basketToken, address asset) private view {
        IStaticsBasketLiquidity liquidity = IStaticsBasketLiquidity(deployment.diamond);
        IStaticsBasketLiquidity.CanonicalPoolView memory pool = liquidity.canonicalPool(0, asset);
        assertEq(pool.basketToken, basketToken);
        assertEq(pool.asset, asset);
        assertNotEq(pool.hook, deployment.swapFeeHook);
        assertEq(address(IStaticsProtocolPools(deployment.diamond).protocolPool(pool.poolId).key.hooks), pool.hook);
        IStaticsProtocolPools.ProtocolPoolView memory protocolPool =
            IStaticsProtocolPools(deployment.diamond).protocolPool(pool.poolId);
        assertEq(uint256(protocolPool.kind), uint256(IStaticsProtocolPools.ProtocolPoolKind.BasketCanonical));
        assertEq(protocolPool.basketId, 0);
        assertEq(protocolPool.basketAsset, asset);
        assertEq(protocolPool.activePolPositions, 1);
        assertFalse(protocolPool.decommissioned);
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
            inputFeePips: 2_500,
            outputFeePips: 2_500,
            poolManagerCodeHash: address(poolManager).codehash,
            positionManagerCodeHash: address(positionManager).codehash,
            permit2CodeHash: address(permit2Contract).codehash
        });
    }
}
