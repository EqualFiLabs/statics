// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {StaticsLiquidityManager} from "../../src/liquidity/StaticsLiquidityManager.sol";
import {BasketConversionTestBase} from "./BasketConversionTestBase.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {SqrtPriceMath} from "@uniswap/v4-core/src/libraries/SqrtPriceMath.sol";
import {ModifyLiquidityParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IStaticsBasketMarkets} from "../../src/interfaces/IStaticsBasketMarkets.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {CanonicalV4Router} from "./CanonicalPoolTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {StaticsDiamond} from "../../src/diamond/StaticsDiamond.sol";
import {StaticsBasketConversionHook} from "../../src/liquidity/StaticsBasketConversionHook.sol";
import {StaticsBasketConversionZap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {StaticsBasketConversionRouter} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {IDiamondLoupe} from "../../src/interfaces/IDiamondLoupe.sol";
import {IERC173} from "../../src/interfaces/IERC173.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketAdmin} from "../../src/interfaces/IStaticsBasketAdmin.sol";
import {IStaticsBasketConversion} from "../../src/interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsFlashLoan} from "../../src/interfaces/IStaticsFlashLoan.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsGovernance} from "../../src/interfaces/IStaticsGovernance.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsPublicHookPolicy} from "../../src/interfaces/IStaticsPublicHookPolicy.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";

abstract contract BasketConversionForkBase is BasketConversionTestBase {
    using PoolIdLibrary for PoolKey;
    using StateLibrary for IPoolManager;
    IPoolManager internal constant PM = IPoolManager(0x8366a39CC670B4001A1121B8F6A443A643e40951);
    address internal constant USDG = 0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168;
    address internal constant AAPL = 0xaF3D76f1834A1d425780943C99Ea8A608f8a93f9;
    address internal constant META = 0xc0D6457C16Cc70d6790Dd43521C899C87ce02f35;
    string private constant ROUTE_MANIFEST = "test/fixtures/basket-conversion/routes-16.json";
    address internal safe;
    address internal basketHook;
    uint256 internal positionCreationFee;
    uint256 internal postCutBlock;
    bytes32 internal postCutBlockHash;
    IStaticsRangeGauge internal gauge;
    CanonicalV4Router internal marketRouter;

    function setUp() public virtual override {
        string memory endpoint = vm.envOr("STATICS_CONVERSION_POSTCUT_RPC", string(""));
        string memory candidatePath = vm.envOr("STATICS_CONVERSION_CANDIDATE", string(""));
        postCutBlockHash = vm.envOr("STATICS_CONVERSION_POSTCUT_HASH", bytes32(0));
        if (
            bytes(endpoint).length == 0 && bytes(candidatePath).length == 0 && postCutBlockHash == bytes32(0)
                && bytes(vm.envOr("CONVERSION_MODE", string(""))).length == 0
        ) {
            vm.skip(true);
            return;
        }
        _requireLoopback(endpoint);
        require(bytes(candidatePath).length != 0, "missing conversion candidate file");
        require(postCutBlockHash != bytes32(0), "missing post-cut block hash");

        postCutBlock = _verifyForkHeaders(endpoint);
        // Orbit exposes the L1 height to the EVM NUMBER opcode. The RPC header binds the L2 state.
        vm.createSelectFork(endpoint, postCutBlock);
        assertEq(block.chainid, 4663, "unexpected chain");
        assertEq(address(PM).codehash, 0xbd3881180b547f5fe817545743cfb4343e96b1bc6640dcd70c106b0066e95626);

        _bindPostCutDeployment(vm.readFile(candidatePath));
        pm = PM;
        liquidityRouter = new CanonicalV4Router(PM);
        marketRouter = liquidityRouter;
        vm.deal(alice, 100 ether);
        vm.deal(bob, 100 ether);
        deal(USDG, alice, 10_000_000e6);
        vm.startPrank(alice);
        IERC20(USDG).approve(address(conversionZap), type(uint256).max);
        IERC20(USDG).approve(address(conversionRouter), type(uint256).max);
        IERC20(USDG).approve(address(liquidityRouter), type(uint256).max);
        vm.stopPrank();
    }

    function _verifyForkHeaders(string memory endpoint) private returns (uint256 latestHeight) {
        uint256 forkBlock = vm.envUint("STATICS_REHEARSAL_FORK_BLOCK");
        bytes32 forkHash = vm.envBytes32("STATICS_REHEARSAL_FORK_HASH");
        assertNotEq(forkHash, bytes32(0), "missing rehearsal fork hash");
        string memory pinned =
            vm.rpcJson(endpoint, "eth_getBlockByHash", string.concat('["', vm.toString(forkHash), '", false]'));
        string memory number = vm.parseJsonString(pinned, ".number");
        assertEq(vm.parseUint(number), forkBlock, "unexpected rehearsal fork block");
        string memory canonical = vm.rpcJson(endpoint, "eth_getBlockByNumber", string.concat('["', number, '", false]'));
        assertEq(vm.parseJsonBytes32(canonical, ".hash"), forkHash, "unexpected rehearsal fork hash");
        string memory latest = vm.rpcJson(endpoint, "eth_getBlockByNumber", '["latest", false]');
        assertEq(vm.parseJsonBytes32(latest, ".hash"), postCutBlockHash, "unexpected Anvil tip");
        latestHeight = vm.parseUint(vm.parseJsonString(latest, ".number"));
        assertGt(latestHeight, forkBlock, "fork state predates Safe cut");
    }

    function _requireLoopback(string memory endpoint) private pure {
        bytes memory url = bytes(endpoint);
        bytes memory prefix = bytes("http://127.0.0.1:");
        require(url.length > prefix.length, "post-cut RPC must be a loopback URL with a port");
        for (uint256 i; i < prefix.length; ++i) {
            require(url[i] == prefix[i], "post-cut RPC must be a loopback URL with a port");
        }
        for (uint256 i = prefix.length; i < url.length; ++i) {
            require(url[i] >= 0x30 && url[i] <= 0x39, "invalid post-cut RPC port");
        }
    }

    function _bindPostCutDeployment(string memory candidate) private {
        string memory phaseOne = vm.readFile("test/fixtures/immutable-hooks-phase-one.json");
        address core = vm.parseJsonAddress(phaseOne, ".diamond");
        assertEq(vm.parseJsonAddress(candidate, ".diamond"), core, "candidate targets a different Diamond");
        diamond = StaticsDiamond(payable(core));
        safe = IERC173(core).owner();
        assertEq(safe, vm.parseJsonAddress(phaseOne, ".owner"), "Diamond owner changed");
        assertGt(safe.code.length, 0, "missing deployed Safe");

        baskets = IStaticsBasket(core);
        basketAdmin = IStaticsBasketAdmin(core);
        holderRewards = IStaticsBasketHolderRewards(core);
        globalRewards = IStaticsGlobalRewards(core);
        basketLiquidity = IStaticsBasketLiquidity(core);
        custody = IStaticsCustody(core);
        governance = IStaticsGovernance(core);
        lending = IStaticsLending(core);
        flashLoans = IStaticsFlashLoan(core);
        gauge = IStaticsRangeGauge(core);
        positionCreationFee = IStaticsPositionFees(core).positionCreationFee();
        guardian = governance.guardian();
        treasury = basketAdmin.treasury();
        assertEq(baskets.basketCount(), 0, "rehearsal must begin before any basket is created");
        address stakingToken = globalRewards.stakingToken();
        string memory genesis = vm.readFile("deployments/robinhood-mainnet-genesis.json");
        assertEq(stakingToken, vm.parseJsonAddress(genesis, ".contracts.staticsToken.address"), "staking token changed");
        assertGt(stakingToken.code.length, 0, "missing deployed staking token");
        _bindLiquidity(core, candidate);
        _bindConversion(core, candidate);
    }

    function _bindLiquidity(address core, string memory candidate) private {
        (address installedPoolManager, address generalHook, bool installed) = basketLiquidity.liquidityIntegration();
        assertTrue(installed);
        assertEq(installedPoolManager, address(PM), "PoolManager changed");
        assertEq(generalHook, vm.parseJsonAddress(candidate, ".generalHookV2"), "wrong installed General V2 hook");
        (address manager, bool active) = basketLiquidity.liquidityManager();
        assertTrue(active);
        assertEq(manager, vm.parseJsonAddress(candidate, ".manager"), "wrong installed liquidity manager");
        StaticsLiquidityManager liquidityManager = StaticsLiquidityManager(payable(manager));
        string memory deployment = vm.readFile("deployments/robinhood-chain-4663.json");
        assertEq(
            liquidityManager.positionManager(),
            vm.parseJsonAddress(deployment, ".contracts.positionManager.address"),
            "PositionManager changed"
        );
        assertEq(
            liquidityManager.permit2(), vm.parseJsonAddress(deployment, ".contracts.permit2.address"), "Permit2 changed"
        );
        address factory;
        (basketHook, factory) = IStaticsPublicHookPolicy(core).basketHookConfiguration();
        assertEq(basketHook, vm.parseJsonAddress(candidate, ".basketHook"), "wrong installed basket hook");
        assertEq(factory, vm.parseJsonAddress(candidate, ".basketTokenFactory"), "wrong installed basket factory");
        address weth = vm.parseJsonAddress(deployment, ".contracts.weth.address");
        assertGt(weth.code.length, 0, "missing deployed WETH");
        assertEq(IStaticsSwapFeeHook(basketHook).weth(), weth, "WETH changed");
    }

    function _bindConversion(address core, string memory candidate) private {
        conversion = IStaticsBasketConversion(core);
        IStaticsBasketConversion.Configuration memory cfg = conversion.basketConversionConfiguration();
        assertEq(cfg.poolManager, address(PM), "wrong conversion PoolManager");
        assertEq(cfg.hook, vm.parseJsonAddress(candidate, ".conversionHook"), "wrong installed conversion hook");
        assertEq(cfg.zap, vm.parseJsonAddress(candidate, ".conversionZap"), "wrong installed conversion zap");
        assertEq(cfg.router, vm.parseJsonAddress(candidate, ".conversionRouter"), "wrong installed conversion router");
        assertEq(
            IDiamondLoupe(core).facetAddress(IStaticsBasketConversion.mintBasketConversion.selector),
            vm.parseJsonAddress(candidate, ".conversionFacet"),
            "wrong installed conversion facet"
        );
        conversionHook = StaticsBasketConversionHook(cfg.hook);
        conversionZap = StaticsBasketConversionZap(cfg.zap);
        conversionRouter = StaticsBasketConversionRouter(cfg.router);
    }

    function _fixtureCreator() internal view override returns (address) {
        // The fork starts with production's owner-only pool and basket creation policy.
        return safe;
    }

    function _fixtureOwner() internal view override returns (address) {
        return safe;
    }

    function _setPrimaryFeeShare(uint256 basketId, uint16 bps) internal {
        vm.prank(safe);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, bps);
    }

    function _bundleAmount(address asset) internal pure override returns (uint256) {
        return asset == USDG ? 1e6 : 0.001 ether;
    }

    function _fixture(uint256 count) internal returns (Fixture memory f) {
        return _fixture(count, count == 4);
    }

    function _fixture(uint256 count, bool includeQuote) internal returns (Fixture memory f) {
        string memory config = vm.readFile(ROUTE_MANIFEST);
        address[] memory assets = new address[](count);
        for (uint256 i; i < count; ++i) {
            assets[i] = includeQuote && i == count - 1
                ? USDG
                : vm.parseJsonAddress(config, string.concat(".routes[", vm.toString(i), "].token"));
        }
        f = _fixtureAssets(assets, USDG);
        for (uint256 i; i < count; ++i) {
            if (assets[i] != USDG) {
                string memory route = string.concat(".routes[", vm.toString(i), "]");
                f.routes[i].pools[0] = _key(
                    USDG,
                    assets[i],
                    address(0),
                    uint24(vm.parseJsonUint(config, string.concat(route, ".fee"))),
                    int24(uint24(vm.parseJsonUint(config, string.concat(route, ".tickSpacing"))))
                );
                assertEq(
                    PoolId.unwrap(f.routes[i].pools[0].toId()),
                    vm.parseJsonBytes32(config, string.concat(route, ".poolId")),
                    "underlying PoolKey differs from route manifest"
                );
                assertGt(PM.getLiquidity(f.routes[i].pools[0].toId()), 0, "missing real underlying liquidity");
            }
        }
    }

    /// @dev Maximum-depth gas fixture: one pinned real hop and three locally funded
    /// ordinary ERC-20 hops per asset. Distinct bridges avoid overstating warm-slot savings.
    function _fourHopRoutes(Fixture memory f) internal returns (Fixture memory) {
        address[] memory assets = baskets.basket(f.basketId).assets;
        BasketConversionRoute[] memory direct = f.routes;
        f.routes = new BasketConversionRoute[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            if (assets[i] == USDG) {
                f.routes[i] = direct[i];
                continue;
            }
            uint256 first = assets[i] == assets[0] ? 1 : 0;
            address bridgeA = address(new MockERC20("Route bridge A", "RBA", 18));
            address bridgeB = address(new MockERC20("Route bridge B", "RBB", 18));
            _seedUnderlying(assets[first], bridgeA);
            _seedUnderlying(bridgeA, bridgeB);
            _seedUnderlying(bridgeB, assets[i]);
            BasketConversionRoute memory r;
            r.currencies = new address[](5);
            r.currencies[0] = USDG;
            r.currencies[1] = assets[first];
            r.currencies[2] = bridgeA;
            r.currencies[3] = bridgeB;
            r.currencies[4] = assets[i];
            r.pools = new PoolKey[](4);
            r.hookData = new bytes[](4);
            r.pools[0] = direct[first].pools[0];
            for (uint256 j = 1; j < 4; ++j) {
                r.pools[j] = _key(r.currencies[j], r.currencies[j + 1], address(0), 3000, 60);
            }
            f.routes[i] = r;
        }
        return f;
    }

    function _addPendingHolderCohorts(Fixture memory f) internal returns (uint256 firstEpoch) {
        firstEpoch = (block.timestamp / 1 hours + 1) * 1 hours;
        bool wasDistributor = basketAdmin.isBasketDistributor(f.basketId, alice);
        if (!wasDistributor) {
            vm.prank(safe);
            basketAdmin.setBasketDistributor(f.basketId, alice, true);
        }
        for (uint256 i; i < 24; ++i) {
            vm.warp(firstEpoch + i * 1 hours);
            vm.prank(alice);
            IERC20(f.token).transfer(address(uint160(0xE100 + i)), 1 ether);
        }
        if (!wasDistributor) {
            vm.prank(safe);
            basketAdmin.setBasketDistributor(f.basketId, alice, false);
        }
    }

    function _activateStakers(address[] memory assets) internal returns (uint256[] memory positions) {
        uint256 batches = (assets.length + 7) / 8;
        positions = new uint256[](batches);
        address[][] memory selections = new address[][](batches);
        address token = globalRewards.stakingToken();
        // Provision only the isolated test wallet. Staking and rewards run through the deployed protocol.
        deal(token, alice, batches * 100 ether);
        vm.prank(alice);
        IERC20(token).approve(address(diamond), batches * 100 ether);
        uint256 eligibleAt;
        for (uint256 i; i < batches; ++i) {
            uint256 length = assets.length - i * 8;
            if (length > 8) length = 8;
            address[] memory selection = new address[](length);
            selections[i] = selection;
            for (uint256 j; j < length; ++j) {
                selection[j] = assets[i * 8 + j];
            }
            vm.prank(alice);
            positions[i] = globalRewards.createAndStake{value: positionCreationFee}(100 ether, alice, selection);
            eligibleAt = globalRewards.rewardSelection(positions[i], selection[0]).eligibleAt;
        }
        vm.warp(eligibleAt + 1);
        for (uint256 i; i < batches; ++i) {
            globalRewards.checkpointRewardAssets(selections[i]);
        }
    }

    function _fundGauge(PoolId id) internal {
        vm.prank(safe);
        gauge.setGaugeRewardAssetAllowed(USDG, true);
        address creator = IStaticsProtocolPools(address(diamond)).protocolPoolCreator(id);
        vm.prank(creator);
        uint8 slot = gauge.appendPoolRewardAsset(id, USDG);
        assertEq(slot, 1);
        vm.startPrank(alice);
        IERC20(USDG).approve(address(diamond), 10e6);
        gauge.fundPoolReward(id, slot, 10e6, 0, 0);
        vm.stopPrank();
    }

    function _secondaryMarket(Fixture memory f, bool premium) internal returns (PoolKey memory k) {
        vm.prank(alice);
        uint256 cost = conversionZap.buy(f.poolId, 10 ether, alice, _request(f, true, false));
        uint256 price = cost / 10;
        price = premium ? price * 2 : price / 2;
        uint160 sqrtPrice = uint160(
            Math.sqrt(f.token < USDG ? Math.mulDiv(price, 1 << 192, 1 ether) : Math.mulDiv(1 ether, 1 << 192, price))
        );
        _seedSecondaryInventory(f, sqrtPrice);
        uint256 creationFee = IStaticsProtocolPools(address(diamond)).poolCreationFee();
        vm.prank(creationFee == 0 ? safe : alice);
        IStaticsBasketMarkets(address(diamond)).createBasketMarket{value: creationFee}(
            IStaticsBasketMarkets.MarketParams(
                f.token,
                USDG,
                500,
                10,
                uint160(Math.sqrt(Math.mulDiv(price, 1 << 192, 1 ether))),
                creationFee,
                block.timestamp,
                false
            )
        );
        (address a, address b) = f.token < USDG ? (f.token, USDG) : (USDG, f.token);
        k = PoolKey(Currency.wrap(a), Currency.wrap(b), 500, 10, IHooks(basketHook));
        vm.startPrank(alice);
        IERC20(f.token).approve(address(marketRouter), type(uint256).max);
        IERC20(USDG).approve(address(marketRouter), type(uint256).max);
        marketRouter.modifyLiquidity(
            k, ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), int256(1e15), bytes32(0))
        );
        vm.stopPrank();
    }

    function _seedSecondaryInventory(Fixture memory f, uint160 sqrtPrice) private {
        // Include the receipt fixture's 1e13 gauge leg alongside 1e15 market liquidity.
        uint256 required = f.token < USDG
            ? SqrtPriceMath.getAmount0Delta(
                sqrtPrice, TickMath.getSqrtPriceAtTick(TickMath.maxUsableTick(10)), 1_010_000_000_000_000, true
            )
            : SqrtPriceMath.getAmount1Delta(
                TickMath.getSqrtPriceAtTick(TickMath.minUsableTick(10)), sqrtPrice, 1_010_000_000_000_000, true
            );
        uint256 available = IStaticsBasketToken(f.token).spendableBalanceOf(alice);
        if (required > available) {
            vm.prank(alice);
            conversionZap.buy(f.poolId, required - available + 1 ether, alice, _request(f, true, false));
        }
    }
}
