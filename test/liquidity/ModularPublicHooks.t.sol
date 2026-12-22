// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsPublicHookPolicy} from "../../src/interfaces/IStaticsPublicHookPolicy.sol";
import {IStaticsHookAdministration} from "../../src/interfaces/IStaticsHookAdministration.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {RangeGaugeFeatureTestBase} from "../helpers/RangeGaugeFeatureTestBase.sol";
import {RangeGaugeLifecycleTestBase} from "../helpers/RangeGaugeLifecycleTestBase.sol";
import {StaticsSwapFeeHook} from "../../src/liquidity/StaticsSwapFeeHook.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";
import {StaticsPublicHookReleaseInit} from "../../src/diamond/StaticsPublicHookReleaseInit.sol";
import {LibDeploymentPhases} from "../../src/libraries/LibDeploymentPhases.sol";
import {LibSwapRewardSources} from "../../src/libraries/LibSwapRewardSources.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {PublicHookPolicyFacet} from "../../src/facets/PublicHookPolicyFacet.sol";
import {ProtocolPoolCreationFacet} from "../../src/facets/ProtocolPoolCreationFacet.sol";

contract ModularPublicHooksTest is RangeGaugeFeatureTestBase {
    using PoolIdLibrary for PoolKey;

    function testGeneralPoolsShareGeneralHookAndKeepPoolLocalRates() public {
        PoolId first = _createRangeGaugePool(alice, address(assetA), address(assetB));
        PoolId second = _createRangeGaugePool(alice, address(assetA), address(stakingAsset));
        IStaticsProtocolPools pools = IStaticsProtocolPools(address(diamond));
        assertEq(address(pools.protocolPool(first).key.hooks), address(swapFeeHook));
        assertEq(address(pools.protocolPool(second).key.hooks), address(swapFeeHook));
        pools.setProtocolPoolFeeRate(first, IStaticsProtocolPools.PoolSwapFeeRate(800, 900));
        assertEq(pools.protocolPoolFeeRate(first).inputFeePips, 800);
        assertEq(pools.protocolPoolFeeRate(second).inputFeePips, 2_500);
        assertFalse(
            IStaticsBasketSettlement(address(diamond)).canAccrueBasketCurrencyRewards(first, address(assetA), 1)
        );
    }

    function testGeneralCreationRejectsPoolAlreadyRegisteredInDeployedHook() public {
        IStaticsProtocolPools pools = IStaticsProtocolPools(address(diamond));
        IStaticsProtocolPools.CreatePoolParams memory params = _params(503);
        IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
        // Exercise a registration outside the Diamond registry; normal duplicate creation
        // is rejected by the Diamond before the hook-registration check.
        vm.prank(address(diamond));
        swapFeeHook.registerPool(quote.key, IStaticsSwapFeeHook.PoolKind.General, address(this));
        vm.expectRevert(
            abi.encodeWithSelector(ProtocolPoolCreationFacet.PoolAlreadyRegisteredInHook.selector, quote.poolId)
        );
        pools.createPool(params, "");
    }

    function testGeneralRegistrationRequiresDiamondAndUnregisteredInitializationFails() public {
        IStaticsProtocolPools.GeneralPoolQuote memory quote =
            IStaticsProtocolPools(address(diamond)).quotePool(_params(500));
        vm.expectPartialRevert(StaticsSwapFeeHook.OnlyStaticsDiamond.selector);
        vm.prank(alice);
        swapFeeHook.registerPool(quote.key, IStaticsSwapFeeHook.PoolKind.General, alice);
        vm.expectRevert();
        vm.prank(alice);
        IPoolManager(poolManager).initialize(quote.key, quote.sqrtPriceX96);
        IStaticsProtocolPools(address(diamond)).createPool(_params(500), "");
        vm.expectPartialRevert(StaticsSwapFeeHook.PoolAlreadyRegistered.selector);
        vm.prank(address(diamond));
        swapFeeHook.registerPool(quote.key, IStaticsSwapFeeHook.PoolKind.General, alice);
    }

    function testDuplicateCompletePoolKeyIsRejected() public {
        IStaticsProtocolPools.CreatePoolParams memory params = _params(501);
        IStaticsProtocolPools(address(diamond)).createPool(params, "");
        params.nonce = 502;
        vm.expectRevert();
        IStaticsProtocolPools(address(diamond)).createPool(params, "");
    }

    function testBasketPoolsShareBasketHookAndStaySeparateFromGeneral() public {
        PoolId general = _createRangeGaugePool(alice, address(assetA), address(assetB));
        IStaticsProtocolPools(address(diamond)).setPoolCreationFee(1 wei);
        (uint256 id,) = _createDefaultBasket(0, 0);
        IStaticsBasket.BasketView memory basket = baskets.basket(id);
        for (uint256 i; i < basket.assets.length; ++i) {
            IStaticsBasketLiquidity.CanonicalPoolView memory market =
                basketLiquidity.canonicalPool(id, basket.assets[i]);
            assertEq(market.hook, address(_localBasketHook));
            assertTrue(_localBasketHook.poolRegistration(market.poolId).registered);
            assertFalse(swapFeeHook.poolRegistration(market.poolId).registered);
        }
        assertEq(address(IStaticsProtocolPools(address(diamond)).protocolPool(general).key.hooks), address(swapFeeHook));
        assertFalse(_localBasketHook.poolRegistration(general).registered);
    }

    function testBasketFeesAreIndependentAndExistingSelectorsGovernGeneralHook() public {
        IStaticsHookAdministration admin = IStaticsHookAdministration(address(diamond));
        IStaticsProtocolPools pools = IStaticsProtocolPools(address(diamond));
        admin.setDefaultProtocolPoolFeeRate(address(_localBasketHook), IStaticsProtocolPools.PoolSwapFeeRate(700, 800));
        assertEq(admin.defaultProtocolPoolFeeRate(address(_localBasketHook)).inputFeePips, 700);
        assertEq(pools.defaultProtocolPoolFeeRate().inputFeePips, 25);
        pools.setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(900, 1000));
        assertEq(admin.defaultProtocolPoolFeeRate(address(swapFeeHook)).inputFeePips, 900);
        assertEq(admin.defaultProtocolPoolFeeRate(address(_localBasketHook)).inputFeePips, 700);
        admin.setGeneralFeeAllocation(
            address(swapFeeHook), IStaticsProtocolPools.GeneralFeeAllocation(3500, 4000, 2000)
        );
        assertEq(pools.generalFeeAllocation().staticsStakerShareBps, 4000);
        vm.expectRevert();
        admin.setGeneralFeeAllocation(
            address(_localBasketHook), IStaticsProtocolPools.GeneralFeeAllocation(3500, 4000, 2000)
        );
        vm.expectRevert();
        vm.prank(alice);
        admin.setDefaultProtocolPoolFeeRate(address(_localBasketHook), IStaticsProtocolPools.PoolSwapFeeRate(1, 1));
    }

    function testOwnerCanAdministerCompatibleFutureHookWithoutInstallingIt() public {
        StaticsBasketHook futureHook = _deployBasketHook(poolManager);
        IStaticsHookAdministration admin = IStaticsHookAdministration(address(diamond));
        admin.setDefaultProtocolPoolFeeRate(address(futureHook), IStaticsProtocolPools.PoolSwapFeeRate(600, 700));
        admin.setBasketFeeAllocation(
            address(futureHook), IStaticsProtocolPools.BasketFeeAllocation(3000, 1000, 3500, 2000)
        );
        assertEq(admin.defaultProtocolPoolFeeRate(address(futureHook)).inputFeePips, 600);
        assertEq(admin.basketFeeAllocation(address(futureHook)).staticsStakerShareBps, 3500);
        vm.prank(alice);
        vm.expectRevert();
        admin.setBasketFeeAllocation(
            address(futureHook), IStaticsProtocolPools.BasketFeeAllocation(3000, 1000, 3500, 2000)
        );
    }

    function testConfigurationAndOneTimeInstallation() public {
        (address basket, address factory) = IStaticsPublicHookPolicy(address(diamond)).basketHookConfiguration();
        assertEq(basket, address(_localBasketHook));
        assertEq(factory, address(_localBasketFactory));
        (, address general,) = basketLiquidity.liquidityIntegration();
        assertEq(general, address(swapFeeHook));
        assertEq(uint160(basket) & ((1 << 14) - 1), 0x1fec);
        vm.expectRevert(PublicHookPolicyFacet.BasketHookAlreadyInstalled.selector);
        IStaticsPublicHookPolicy(address(diamond)).installBasketHook(basket, factory);
    }

    function _params(uint256 nonce) private view returns (IStaticsProtocolPools.CreatePoolParams memory params) {
        params = IStaticsProtocolPools.CreatePoolParams(
            address(assetA),
            address(assetB),
            3000,
            10,
            SQRT_PRICE_1_1,
            IStaticsProtocolPools.PoolSwapFeeRate(2500, 2500),
            address(this),
            false,
            nonce,
            type(uint256).max
        );
    }
}

contract ModularPublicHookLegacyContinuityTest is RangeGaugeLifecycleTestBase {
    PoolId private legacyPool;
    PoolId private generalPool;

    function _installBasketHook() internal pure override returns (bool) {
        return false;
    }

    function setUp() public override {
        super.setUp();
        legacyPool = _createRangeGaugePool(address(this), address(assetA), address(assetB));
        IStaticsProtocolPools(address(diamond))
            .setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(600, 700));
        _localBasketFactory = _deployTestBasketFactory(address(diamond), poolManager, swapFeeHook);
        _localBasketHook = _deployBasketHook(poolManager);
        PublicHookPolicyFacet(address(diamond))
            .installBasketHook(address(_localBasketHook), address(_localBasketFactory));
        generalPool = _createRangeGaugePool(address(this), address(assetA), address(stakingAsset));
    }

    function testBasketInstallationSeedsOnlyBasketPolicyAndPreservesGeneralIdentity() public {
        (uint16 generalInput, uint16 generalOutput) = swapFeeHook.defaultFeeRate();
        (uint16 basketInput, uint16 basketOutput) = _localBasketHook.defaultFeeRate();
        assertEq(generalInput, 600);
        assertEq(generalOutput, 700);
        assertEq(basketInput, generalInput);
        assertEq(basketOutput, generalOutput);
        assertEq(
            _localBasketHook.basketFeeAllocation().staticsStakerShareBps,
            swapFeeHook.basketFeeAllocation().staticsStakerShareBps
        );
        vm.expectRevert();
        vm.prank(alice);
        IStaticsPublicHookPolicy(address(diamond))
            .installBasketHook(address(_localBasketHook), address(_localBasketFactory));
    }

    function testExistingGeneralPoolKeyCannotBeCreatedAgainAfterBasketInstallation() public {
        vm.expectPartialRevert(bytes4(keccak256("ProtocolPoolAlreadyRegistered(bytes32,uint8)")));
        _createRangeGaugePool(address(this), address(assetA), address(assetB));
    }

    function testGeneralPoolsBeforeAndAfterBasketInstallationUseSameHook() public view {
        IStaticsProtocolPools pools = IStaticsProtocolPools(address(diamond));
        assertEq(address(pools.protocolPool(legacyPool).key.hooks), address(swapFeeHook));
        assertEq(address(pools.protocolPool(generalPool).key.hooks), address(swapFeeHook));
        assertTrue(swapFeeHook.poolRegistration(legacyPool).registered);
        assertTrue(swapFeeHook.poolRegistration(generalPool).registered);
    }
}

contract PreQueueSwapRewardFixture {
    function removeFixtureSource(address asset) external {
        LibSwapRewardSources.SourceQueue storage queue = LibSwapRewardSources.sourceStorage().sources[asset];
        require(queue.entries.length == 1 && queue.head == 0 && queue.total != 0);
        LibSwapRewardSources.Source memory source = queue.entries[0];
        bytes32 id = LibSwapRewardSources.sourceId(source.hook, source.poolId, source.currency);
        LibSwapRewardSources.consume(queue, source, id, queue.total);
        delete queue.entries;
        queue.head = 0;
    }
}

contract GeneralHookV2ReleaseTest is RangeGaugeLifecycleTestBase {
    using PoolIdLibrary for PoolKey;

    uint160 private constant GENERAL_HOOK_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG;
    string private constant V2_ARTIFACT = "src/liquidity/StaticsSwapFeeHookV2.sol:StaticsSwapFeeHookV2:0.8.33";

    StaticsPublicHookReleaseInit private releaseInit;
    IStaticsSwapFeeHook private generalHookV2;
    IStaticsProtocolPools private pools;

    function _installBasketHook() internal pure override returns (bool) {
        return false;
    }

    function setUp() public override {
        super.setUp();
        // The modular fixture installs the complete local selector set up front. Rewind only its
        // phase marker to exercise the production Phase 2 initializer against that Diamond.
        vm.store(address(diamond), LibDeploymentPhases.STORAGE_POSITION, bytes32(uint256(1)));
        pools = IStaticsProtocolPools(address(diamond));
        releaseInit = new StaticsPublicHookReleaseInit();
        generalHookV2 = IStaticsSwapFeeHook(_deployV2(address(diamond), poolManager, address(wrappedNative)));
        _localBasketFactory = _deployTestBasketFactory(address(diamond), poolManager, swapFeeHook);
        _localBasketHook = _deployBasketHook(poolManager);
    }

    function testPhaseTwoSwitchesFutureGeneralPoolsAndSeedsIndependentDefaults() public {
        PoolId previousPool = _createRangeGaugePool(address(this));
        PoolKey memory previousKey = _poolKey(previousPool);
        pools.setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(600, 700));
        pools.setGeneralFeeAllocation(IStaticsProtocolPools.GeneralFeeAllocation(3_000, 4_500, 2_000));
        IStaticsHookAdministration(address(diamond))
            .setBasketFeeAllocation(
                address(swapFeeHook), IStaticsProtocolPools.BasketFeeAllocation(1_000, 2_000, 4_000, 2_500)
            );

        _upgrade(address(generalHookV2));

        (, address currentHook,) = basketLiquidity.liquidityIntegration();
        assertEq(currentHook, address(generalHookV2));
        assertEq(pools.defaultProtocolPoolFeeRate().inputFeePips, 600);
        assertEq(pools.defaultProtocolPoolFeeRate().outputFeePips, 700);
        assertEq(pools.generalFeeAllocation().staticsStakerShareBps, 4_500);
        (uint16 basketInput, uint16 basketOutput) = _localBasketHook.defaultFeeRate();
        assertEq(basketInput, 600);
        assertEq(basketOutput, 700);
        assertEq(_localBasketHook.basketFeeAllocation().treasuryShareBps, 2_500);

        PoolId nextPool = _createRangeGaugePool(address(this));
        assertEq(address(_poolKey(nextPool).hooks), address(generalHookV2));
        assertEq(PoolId.unwrap(_poolKey(previousPool).toId()), PoolId.unwrap(previousKey.toId()));
        assertTrue(PoolId.unwrap(nextPool) != PoolId.unwrap(previousPool));
        assertTrue(swapFeeHook.poolRegistration(previousPool).registered);
        assertFalse(swapFeeHook.poolRegistration(nextPool).registered);
        assertFalse(generalHookV2.poolRegistration(previousPool).registered);
        assertTrue(generalHookV2.poolRegistration(nextPool).registered);

        pools.setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(800, 900));
        pools.clearProtocolPoolFeeRate(previousPool);
        pools.clearProtocolPoolFeeRate(nextPool);
        assertEq(pools.protocolPoolFeeRate(previousPool).inputFeePips, 600);
        assertEq(pools.protocolPoolFeeRate(nextPool).inputFeePips, 800);
        (basketInput,) = _localBasketHook.defaultFeeRate();
        assertEq(basketInput, 600);
    }

    function testPhaseTwoRejectsV1AndBasketAsTheGeneralV2Hook() public {
        _assertRejected(address(swapFeeHook));
        _assertRejected(address(_localBasketHook));
        _assertRejected(address(v4Router));
        vm.expectRevert(abi.encodeWithSelector(StaticsPublicHookReleaseInit.InvalidBasketHook.selector, swapFeeHook));
        _upgrade(address(generalHookV2), address(swapFeeHook));
        (address basket, address factory) = IStaticsPublicHookPolicy(address(diamond)).basketHookConfiguration();
        assertEq(basket, address(0));
        assertEq(factory, address(0));

        _upgrade(address(generalHookV2));
        vm.expectRevert(abi.encodeWithSelector(LibDeploymentPhases.UnexpectedDeploymentPhase.selector, 1, 2));
        _upgrade(address(generalHookV2));
    }

    function testPreQueueTokenRewardsFundFromV1BeforeQueuedV2Rewards() public {
        PoolId previousPool = _createRangeGaugePool(address(this));
        PoolKey memory previousKey = _poolKey(previousPool);
        address reward = Currency.unwrap(previousKey.currency0);
        address[] memory rewards = new address[](1);
        rewards[0] = reward;
        stakingAsset.mint(alice, 10 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 10 ether);
        uint256 positionId = globalRewards.createAndStake(10 ether, alice, rewards);
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);
        vm.roll(block.number + 1);

        _provide(positionId, previousPool, alice);
        _swapTokenIn(previousKey);
        uint256 legacyReward = swapFeeHook.pendingStakerRewards(previousKey.currency0);
        assertGt(legacyReward, 0);
        assertEq(globalRewards.unfundedSwapRewards(reward), legacyReward);

        // The local fixture already uses the source-aware callback. Keep its real reward and
        // backing claim and remove only the queue record to model a pre-queue Phase 1 swap.
        IDiamondCut(address(diamond))
            .diamondCut(
                new IDiamondCut.FacetCut[](0),
                address(new PreQueueSwapRewardFixture()),
                abi.encodeCall(PreQueueSwapRewardFixture.removeFixtureSource, (reward))
            );

        _upgrade(address(generalHookV2));
        PoolId nextPool = _createRangeGaugePool(address(this));
        _provide(positionId, nextPool, alice);
        _swapTokenIn(_poolKey(nextPool));
        uint256 queuedReward = generalHookV2.pendingStakerRewards(previousKey.currency0);
        assertGt(queuedReward, 0);
        assertEq(globalRewards.unfundedSwapRewards(reward), legacyReward + queuedReward);

        assertEq(globalRewards.settlePublicSwapRewards(reward, legacyReward), legacyReward);
        assertEq(swapFeeHook.pendingStakerRewards(previousKey.currency0), 0);
        assertEq(generalHookV2.pendingStakerRewards(previousKey.currency0), queuedReward);
        assertEq(globalRewards.settlePublicSwapRewards(reward, type(uint256).max), queuedReward);
        assertEq(generalHookV2.pendingStakerRewards(previousKey.currency0), 0);
        assertEq(globalRewards.unfundedSwapRewards(reward), 0);
    }

    function testPhaseTwoRejectsMismatchedGeneralV2Bindings() public {
        _assertRejected(_deployV2(address(this), poolManager, address(wrappedNative)));
        _assertRejected(_deployV2(address(diamond), IPoolManager(address(v4Router)), address(wrappedNative)));
        _assertRejected(_deployV2(address(diamond), poolManager, address(assetA)));
        (, address currentHook,) = basketLiquidity.liquidityIntegration();
        assertEq(currentHook, address(swapFeeHook));
        assertEq(uint256(vm.load(address(diamond), LibDeploymentPhases.STORAGE_POSITION)), 1);
    }

    function _assertRejected(address hook) private {
        vm.expectRevert(abi.encodeWithSelector(StaticsPublicHookReleaseInit.InvalidGeneralHookV2.selector, hook));
        _upgrade(hook);
    }

    function _swapTokenIn(PoolKey memory key) private {
        address token = Currency.unwrap(key.currency0);
        MockERC20(token).mint(alice, 0.01 ether);
        _approveV4Router(alice, token);
        vm.prank(alice);
        v4Router.swap(key, SwapParams(true, -int256(0.01 ether), TickMath.MIN_SQRT_PRICE + 1));
    }

    function _upgrade(address hook) private {
        _upgrade(hook, address(_localBasketHook));
    }

    function _upgrade(address hook, address basketHook) private {
        IDiamondCut.FacetCut[] memory cut = new IDiamondCut.FacetCut[](0);
        bytes memory data = abi.encodeCall(
            StaticsPublicHookReleaseInit.initialize,
            (hook, basketHook, address(_localBasketFactory), address(rangeLiquidityManager), 1 ether, 5)
        );
        IDiamondCut(address(diamond)).diamondCut(cut, address(releaseInit), data);
    }

    function _deployV2(address boundDiamond, IPoolManager manager, address weth) private returns (address deployed) {
        bytes memory args = abi.encode(manager, boundDiamond, uint16(25), uint16(25), weth);
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), GENERAL_HOOK_FLAGS, vm.getCode(V2_ARTIFACT), args);
        deployed = vm.deployCode(V2_ARTIFACT, args, salt);
        assertEq(deployed, expected);
    }
}
