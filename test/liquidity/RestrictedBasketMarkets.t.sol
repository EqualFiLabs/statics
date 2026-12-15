// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {IUnlockCallback} from "@uniswap/v4-core/src/interfaces/callback/IUnlockCallback.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {CurrencySettler} from "@uniswap/v4-core/test/utils/CurrencySettler.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {BasketSettlementFacet} from "../../src/facets/BasketSettlementFacet.sol";
import {RangeGaugeCallbackFacet} from "../../src/facets/RangeGaugeCallbackFacet.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {LibBasketMarkets} from "../../src/libraries/LibBasketMarkets.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketLiquidity} from "../../src/libraries/LibBasketLiquidity.sol";
import {LibRangeGauge} from "../../src/libraries/LibRangeGauge.sol";
import {LibMarketTape} from "../../src/libraries/LibMarketTape.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {CanonicalV4Router} from "../helpers/CanonicalPoolTestBase.sol";

/// @dev Narrow registry/callback harness. Real v4 pools and boundary transfers execute below;
/// full Diamond creation, gauges, lending, and POL are covered at the creation integration gate.
contract RestrictedMarketProtocol is BasketSettlementFacet, RangeGaugeCallbackFacet {
    using PoolIdLibrary for PoolKey;

    address public constant weth = address(0xBEEF);
    uint16 private inputFee = 25;
    uint16 private outputFee = 25;

    // These focused settlement harnesses model an already active basket.
    function basketStatus(uint256) external pure returns (uint8) {
        return 0;
    }

    function isBasketDistributor(uint256, address) external pure returns (bool) {
        return false;
    }

    constructor(IPoolManager manager) {
        LibGlobalRewards.rewardStorage().stakingToken = address(new MockERC20("Statics", "STATICS", 18));
        LibBasketLiquidity.LiquidityStorage storage ls = LibBasketLiquidity.liquidityStorage();
        ls.poolManager = address(manager);
        ls.hook = address(0xBAD); // Must not authenticate per-pool callbacks through this legacy pointer.
        ls.integrationInstalled = true;
    }

    function deployToken(IPoolManager manager, uint256 basketId, address constituent)
        external
        returns (StaticsBasketToken token)
    {
        token = new StaticsBasketToken("Basket", "B", address(this), basketId, manager);
        address[] memory constituents = new address[](1);
        constituents[0] = constituent;
        StaticsBasketRewardLedger ledger = new StaticsBasketRewardLedger(
            address(this), address(manager), address(token), constituents, [address(0), address(0), address(0)]
        );
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());
        LibBasket.basketStorage().baskets[basketId].assets.push(constituent);
        LibBasket.registerToken(address(token), basketId);
        LibBasket.basketStorage().baskets[basketId].token = address(token);
    }

    function mint(StaticsBasketToken token, address receiver, uint256 amount) external {
        token.mint(receiver, amount);
    }

    function register(PoolKey calldata key, address creator) external {
        LibBasketMarkets.register(key, creator, 0, address(1));
        LibRangeGauge.initializePool(key.toId(), 0);
    }

    function decommissionMarket(PoolId id) external {
        LibBasketMarkets.decommission(id);
    }

    function basketStatus(uint256 basketId, uint256 status) external {
        require(status <= uint256(IStaticsBasket.BasketStatus.ExitOnly));
        LibBasket.basketStorage().baskets[basketId].status = IStaticsBasket.BasketStatus(status);
    }

    function market(PoolId id) external view returns (LibBasketMarkets.Market memory) {
        return LibBasketMarkets.requireMarket(id);
    }

    function sequence(PoolId id) external view returns (uint256) {
        return LibMarketTape.marketTapeStorage().canonical[id].sequence;
    }

    function protocolPolFundingConfig(PoolId) external pure returns (bool, bool, uint16) {
        return (true, false, 0);
    }

    function canAccrueStakerRewards(address) external pure returns (bool) {
        return false;
    }

    function protocolPoolSwapsBlocked(PoolId) external pure returns (bool) {
        return false;
    }

    function defaultFeeRate() external view returns (uint16, uint16) {
        return (inputFee, outputFee);
    }

    function setRate(IStaticsSwapFeeHook target, uint256 input, uint256 output) external {
        require(input + output <= 200);
        target.setDefaultFeeRate(uint16(input), uint16(output));
    }

    function basketFeeAllocation() external pure returns (IStaticsSwapFeeHook.BasketFeeAllocation memory) {
        return IStaticsSwapFeeHook.BasketFeeAllocation(1500, 3000, 3000, 2000);
    }

    function generalFeeAllocation() external pure returns (IStaticsSwapFeeHook.GeneralFeeAllocation memory) {
        return IStaticsSwapFeeHook.GeneralFeeAllocation(4000, 3500, 2000);
    }

    function harvest(IStaticsSwapFeeHook hook, PoolKey calldata key) external {
        hook.settleFeeDistribution(key, key.currency0, address(this));
        hook.settleFeeDistribution(key, key.currency1, address(this));
    }

    function feeRate(IStaticsSwapFeeHook hook, PoolId id, uint256 input, uint256 output) external {
        require(input <= type(uint16).max && output <= type(uint16).max);
        hook.setPoolFeeRate(id, uint16(input), uint16(output));
    }

    function decommission(IStaticsSwapFeeHook hook, PoolKey calldata key) external {
        hook.decommissionPool(key);
    }
}

contract RestrictedBasketMarketsTest is Test, IUnlockCallback {
    using PoolIdLibrary for PoolKey;
    using CurrencySettler for Currency;
    uint160 private constant MASK = 0x1fec;
    IPoolManager private manager;
    RestrictedMarketProtocol private protocol;
    CanonicalV4Router private router;
    StaticsBasketToken private token;
    MockERC20 private asset;
    StaticsBasketHook private hook;
    PoolKey private key;

    function setUp() public {
        manager = IPoolManager(deployCode("out/PoolManager.sol/PoolManager.json", abi.encode(address(this))));
        protocol = new RestrictedMarketProtocol(manager);
        router = new CanonicalV4Router(manager);
        hook = _deployHook();
        asset = new MockERC20("Underlying", "U", 18);
        token = protocol.deployToken(manager, 0, address(asset));
        key = _deployMarket(address(token), address(asset));
        protocol.register(key, address(this));
        vm.prank(address(protocol));
        manager.initialize(key, uint160(1 << 96));
        protocol.mint(token, address(this), 100 ether);
        asset.mint(address(this), 100 ether);
        token.approve(address(router), 100 ether);
        asset.approve(address(router), 100 ether);
        _liquidity(10 ether);
    }

    function testRealSwapsInBothDirectionsSettleFinalFeeAdjustedDeltas() public {
        _swap(true, -int256(0.1 ether));
        _swap(false, -int256(0.1 ether));
        _swap(true, int256(0.05 ether));
        _swap(false, int256(0.05 ether));
        assertEq(protocol.sequence(key.toId()), 4);
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        assertEq(inbound, 0);
        assertEq(outbound, 0);
        assertGt(hook.claimLiability(Currency.wrap(address(token))), 0);
        uint256 beforeClaims = token.balanceOf(address(protocol));
        protocol.harvest(IStaticsSwapFeeHook(address(hook)), key);
        assertGt(token.balanceOf(address(protocol)), beforeClaims);
        assertLe(
            hook.claimLiability(Currency.wrap(address(token))),
            hook.pendingProtocolPol(key.toId(), Currency.wrap(address(token)))
        );
    }

    function testExitOnlyAllowsActualRemovalAndCollectionButBlocksSwapAndIngress() public {
        _swap(true, -int256(0.1 ether));
        protocol.basketStatus(0, uint256(IStaticsBasket.BasketStatus.ExitOnly));
        vm.expectRevert();
        _swap(false, -int256(0.1 ether));
        vm.expectRevert();
        _liquidity(1 ether);
        BalanceDelta collected = _liquidity(0);
        assertTrue(collected.amount0() >= 0 && collected.amount1() >= 0);
        BalanceDelta removed = _liquidity(-int256(10 ether));
        assertGt(removed.amount0(), 0);
        assertGt(removed.amount1(), 0);
        protocol.decommissionMarket(key.toId());
        protocol.decommission(IStaticsSwapFeeHook(address(hook)), key);
        protocol.harvest(IStaticsSwapFeeHook(address(hook)), key);
        assertEq(address(protocol.market(key.toId()).key.hooks), address(hook));
        vm.expectRevert();
        protocol.decommissionMarket(key.toId());
    }

    function testIndependentPoolsWithIdenticalConfigurationKeepPermanentRecords() public {
        PoolKey memory secondKey = _marketKey(address(token), address(asset), 3000);
        assertEq(PoolId.unwrap(secondKey.toId()), PoolId.unwrap(key.toId()));
        assertEq(address(protocol.market(key.toId()).key.hooks), address(hook));
        vm.expectRevert();
        vm.prank(address(protocol));
        hook.registerPool(secondKey, StaticsBasketHook.PoolKind.BasketCanonical, address(this));
    }

    function testBothRestrictedCurrenciesAndLifecycleRelationships() public {
        StaticsBasketToken other = protocol.deployToken(manager, 1, address(asset));
        PoolKey memory bothKey = _deployMarket(address(token), address(other));
        protocol.register(bothKey, address(this));
        vm.prank(address(protocol));
        manager.initialize(bothKey, uint160(1 << 96));
        protocol.mint(other, address(this), 100 ether);
        other.approve(address(router), 100 ether);
        router.modifyLiquidity(bothKey, _params(2 ether));
        router.swap(bothKey, SwapParams(true, -int256(0.01 ether), TickMath.MIN_SQRT_PRICE + 1));
        assertTrue(protocol.market(bothKey.toId()).basket0);
        assertTrue(protocol.market(bothKey.toId()).basket1);
        protocol.basketStatus(1, uint256(IStaticsBasket.BasketStatus.ExitOnly));
        vm.expectRevert();
        router.swap(bothKey, SwapParams(false, -int256(0.01 ether), TickMath.MAX_SQRT_PRICE - 1));
        router.modifyLiquidity(bothKey, _params(-int256(2 ether)));
        protocol.harvest(IStaticsSwapFeeHook(address(hook)), bothKey);
    }

    function testNoRebindingWrongPoolCallbackOrUnregisteredAuthority() public {
        vm.expectRevert();
        hook.registerPool(key, StaticsBasketHook.PoolKind.BasketCanonical, address(this));
        vm.expectRevert();
        protocol.authorizeBasketPoolSettlement(key.toId(), BalanceDelta.wrap(0), 0);
        PoolKey memory different = key;
        different.fee = 500;
        vm.expectRevert();
        manager.initialize(different, uint160(1 << 96));
        vm.prank(address(hook));
        vm.expectRevert();
        protocol.authorizeBasketPoolClaim(key.toId(), Currency.wrap(address(1234)), address(this), 1);
        vm.prank(address(hook));
        vm.expectRevert();
        protocol.authorizeBasketPoolSettlement(key.toId(), BalanceDelta.wrap(0), 3);
    }

    function testScopedStakerSettlementRequiresDiamondRegisteredPoolAndCurrency() public {
        PoolId id = key.toId();
        Currency currency = Currency.wrap(address(token));
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketHook.OnlyStaticsDiamond.selector, address(this)));
        hook.settleStakerRewardsForPool(id, currency, address(this), 0);

        vm.startPrank(address(protocol));
        vm.expectRevert(StaticsBasketHook.PoolNotRegistered.selector);
        hook.settleStakerRewardsForPool(PoolId.wrap(bytes32(0)), currency, address(this), 0);
        vm.expectRevert(StaticsBasketHook.PoolNotRegistered.selector);
        hook.settleStakerRewardsForPool(PoolId.wrap(bytes32(uint256(123))), currency, address(this), 0);
        Currency unrelated = Currency.wrap(address(1234));
        vm.expectRevert(abi.encodeWithSelector(StaticsBasketHook.InvalidSettlementCurrency.selector, unrelated));
        hook.settleStakerRewardsForPool(id, unrelated, address(this), 0);
        assertEq(hook.settleStakerRewardsForPool(id, currency, address(this), 0), 0);
        vm.stopPrank();
    }

    function testMarketLookupStillRejectsMissingMarketsAndUnauthorizedCallbacks() public {
        PoolId missing = PoolId.wrap(bytes32(uint256(123)));
        vm.expectRevert(abi.encodeWithSelector(LibBasketMarkets.InvalidBasketMarket.selector, missing));
        protocol.market(missing);
        PoolId id = key.toId();
        vm.expectRevert(
            abi.encodeWithSelector(LibBasketMarkets.OnlyRegisteredBasketHook.selector, address(this), address(hook))
        );
        protocol.validateBasketPool(id, 2, address(this));
    }

    function testDonationsAndInitializationBeforeRegistryBindingAreRejected() public {
        vm.expectRevert();
        manager.unlock("");
        PoolKey memory unregistered = _marketKey(address(token), address(asset), 500);
        vm.expectRevert();
        manager.initialize(unregistered, uint160(1 << 96));
    }

    function testUnregisteredBoundaryTransfersFailButInternalNettingIsNotPoolGated() public {
        PoolKey memory unregistered = _unregisteredPool();
        vm.expectRevert();
        router.modifyLiquidity(unregistered, _params(1 ether));
        // This caller owns a real registered position, separate from the setup router's position.
        manager.unlock(abi.encode(uint256(1), key));
        manager.unlock(abi.encode(uint256(2), unregistered));
        // A registered withdrawal can fund an internally netted unregistered addition.
        // That is deliberately outside the ERC-20 boundary invariant, not a forbidden operation.
        vm.expectRevert();
        router.swap(
            unregistered,
            SwapParams(
                address(token) == Currency.unwrap(key.currency0),
                -int256(0.01 ether),
                address(token) == Currency.unwrap(key.currency0)
                    ? TickMath.MIN_SQRT_PRICE + 1
                    : TickMath.MAX_SQRT_PRICE - 1
            )
        );
    }

    function testRawPoolManagerClaimsCannotRedeemWithoutExactBoundaryAuthority() public {
        manager.unlock(abi.encode(uint256(1), key));
        manager.unlock(abi.encode(uint256(3), key));
        uint256 claims = manager.balanceOf(address(this), uint256(uint160(address(token))));
        assertGt(claims, 0);
        uint256 beforeBalance = token.balanceOf(address(this));
        vm.expectRevert();
        manager.unlock(abi.encode(uint256(4), key));
        assertEq(manager.balanceOf(address(this), uint256(uint160(address(token)))), claims);
        assertEq(token.balanceOf(address(this)), beforeBalance);
    }

    function testMultipleUnlocksConsumeBudgetsWithoutAuthorizingUnrelatedIngress() public {
        PoolKey memory unregistered = _unregisteredPool();
        this.exerciseMultipleUnlocks(unregistered);
    }

    /// @dev One outer transaction tests transient consumption across separate unlocks.
    function exerciseMultipleUnlocks(PoolKey calldata unregistered) external {
        require(msg.sender == address(this));
        manager.unlock(abi.encode(uint256(1), key));
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        assertEq(inbound, 0);
        assertEq(outbound, 0);
        (bool success,) =
            address(manager).call(abi.encodeCall(IPoolManager.unlock, (abi.encode(uint256(1), unregistered))));
        assertFalse(success);
        manager.unlock(abi.encode(uint256(1), key));
        (inbound, outbound) = token.settlementBudgets();
        assertEq(inbound, 0);
        assertEq(outbound, 0);
    }

    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        require(msg.sender == address(manager));
        if (data.length == 0) {
            manager.donate(key, 1, 1, "");
            return "";
        }
        (uint256 action, PoolKey memory target) = abi.decode(data, (uint256, PoolKey));
        BalanceDelta delta;
        if (action == 1) {
            (delta,) = manager.modifyLiquidity(target, _params(1 ether), "");
        } else if (action == 2) {
            (delta,) = manager.modifyLiquidity(key, _params(-int256(1 ether)), "");
            (BalanceDelta added,) = manager.modifyLiquidity(target, _params(0.5 ether), "");
            delta = delta + added;
        } else if (action == 3) {
            (delta,) = manager.modifyLiquidity(key, _params(-int256(1 ether)), "");
            key.currency0.take(manager, address(this), uint256(uint128(delta.amount0())), true);
            key.currency1.take(manager, address(this), uint256(uint128(delta.amount1())), true);
            return "";
        } else if (action == 4) {
            Currency currency = Currency.wrap(address(token));
            uint256 claims = manager.balanceOf(address(this), currency.toId());
            manager.burn(address(this), currency.toId(), claims);
            manager.take(currency, address(this), claims);
            return "";
        } else {
            revert();
        }
        _settleBoundary(key.currency0, delta.amount0());
        _settleBoundary(key.currency1, delta.amount1());
        if (action == 2) {
            (, uint256 outbound) = token.settlementBudgets();
            assertGt(outbound, 0); // Netted liquidity does not consume an ERC-20 boundary budget.
            (bool success,) = address(manager)
                .call(abi.encodeCall(IPoolManager.take, (Currency.wrap(address(token)), address(this), outbound + 1)));
            assertFalse(success);
            (, uint256 afterAttempt) = token.settlementBudgets();
            assertEq(afterAttempt, outbound);
        }
        return "";
    }

    function _unregisteredPool() private returns (PoolKey memory target) {
        target = key;
        target.hooks = IHooks(address(0));
        manager.initialize(target, uint160(1 << 96));
    }

    function _settleBoundary(Currency currency, int128 delta) private {
        if (delta < 0) currency.settle(manager, address(this), uint256(-int256(delta)), false);
        if (delta > 0) currency.take(manager, address(this), uint256(uint128(delta)), false);
    }

    function testHookLocalDefaultsAndPoolOverride() public {
        protocol.setRate(IStaticsSwapFeeHook(address(hook)), 10, 15);
        StaticsBasketHook.PoolFeeRate memory rate = hook.poolFeeRate(key.toId());
        assertEq(rate.inputFeePips, 10);
        assertEq(rate.outputFeePips, 15);
        assertFalse(rate.overridden);
        protocol.feeRate(IStaticsSwapFeeHook(address(hook)), key.toId(), 20, 30);
        protocol.setRate(IStaticsSwapFeeHook(address(hook)), 5, 5);
        rate = hook.poolFeeRate(key.toId());
        assertEq(rate.inputFeePips, 20);
        assertEq(rate.outputFeePips, 30);
        _swap(true, -int256(0.1 ether));
    }

    function testPublicHookRuntimeHasEip170Headroom() public view {
        assertLt(address(hook).code.length, 24_576);
        assertEq(uint160(address(hook)) & ((1 << 14) - 1), MASK);
    }

    function _deployHook() private returns (StaticsBasketHook deployed) {
        bytes memory args = abi.encode(manager, address(protocol), uint16(25), uint16(25), address(0xBEEF));
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), MASK, type(StaticsBasketHook).creationCode, args);
        deployed =
            new StaticsBasketHook{salt: salt}(manager, address(protocol), uint16(25), uint16(25), address(0xBEEF));
        assertEq(address(deployed), expected);
    }

    function _deployMarket(address first, address second) private returns (PoolKey memory poolKey) {
        poolKey = _marketKey(first, second, 3000);
        vm.prank(address(protocol));
        hook.registerPool(poolKey, StaticsBasketHook.PoolKind.BasketCanonical, address(this));
    }

    function _marketKey(address first, address second, uint24 fee) private view returns (PoolKey memory poolKey) {
        (Currency c0, Currency c1) = first < second
            ? (Currency.wrap(first), Currency.wrap(second))
            : (Currency.wrap(second), Currency.wrap(first));
        poolKey = PoolKey(c0, c1, fee, 10, IHooks(hook));
    }

    function _params(int256 liquidity) private pure returns (ModifyLiquidityParams memory) {
        return ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), liquidity, bytes32(0));
    }

    function _liquidity(int256 liquidity) private returns (BalanceDelta) {
        return router.modifyLiquidity(key, _params(liquidity));
    }

    function _swap(bool direction, int256 specified) private returns (BalanceDelta) {
        return router.swap(
            key, SwapParams(direction, specified, direction ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1)
        );
    }
}
