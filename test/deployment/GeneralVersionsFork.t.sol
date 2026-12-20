// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {CustomRevert} from "@uniswap/v4-core/src/libraries/CustomRevert.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {IWETH9} from "@uniswap/v4-periphery/src/interfaces/external/IWETH9.sol";

import {ProtocolPoolAdminFacet} from "../../src/facets/ProtocolPoolAdminFacet.sol";
import {ProtocolPoolCreationFacet} from "../../src/facets/ProtocolPoolCreationFacet.sol";
import {IStaticsLiquidityManager} from "../../src/interfaces/IStaticsLiquidityManager.sol";
import {IStaticsMarketTape} from "../../src/interfaces/IStaticsMarketTape.sol";
import {IStaticsPosition, IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsRangeGauge} from "../../src/interfaces/IStaticsRangeGauge.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {StaticsSwapFeeHook} from "../../src/liquidity/StaticsSwapFeeHook.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import {CombinedPhaseTwoForkBase} from "../helpers/CombinedPhaseTwoForkBase.sol";
import {MockERC1271Wallet} from "../mocks/MockERC1271Wallet.sol";

contract GeneralVersionsForkTest is CombinedPhaseTwoForkBase {
    using StateLibrary for IPoolManager;

    IStaticsRangeGauge private constant GAUGES = IStaticsRangeGauge(DIAMOND);
    IStaticsMarketTape private constant TAPE = IStaticsMarketTape(DIAMOND);
    IStaticsProtocolRevenue private constant REVENUE = IStaticsProtocolRevenue(DIAMOND);
    uint128 private constant INITIAL_LIQUIDITY = 10 ether;
    uint256 private constant MAX_ETH = 30 ether;
    uint256 private constant MAX_STATICS = 100_000 ether;
    uint16 private constant V2_POL_SHARE_BPS = 3_000;
    uint256 private constant PAID_OPENING_FEE = 0.01 ether;

    struct SignedOpening {
        IStaticsProtocolPools.CreatePoolParams params;
        IStaticsProtocolPools.GeneralPoolQuote legacyQuote;
        bytes legacySignature;
        uint256 key;
    }

    PoolId private legacy;
    PoolId private next;
    uint256 private position;
    uint256 private migrationPosition;
    address private legacyManager;
    address private nextManager;

    function testSamePairVersionsTradeAndSettleIndependently() public {
        _openSamePair(false, true);
        uint16 legacyPolShare = pools.protocolPool(legacy).polShareBps;
        assertGt(legacyPolShare, 0);
        assertNotEq(legacyPolShare, V2_POL_SHARE_BPS);
        _configureIndependentFees();
        _tradeWithNativeAllocation(legacy, next, true, legacyPolShare);
        _tradeWithNativeAllocation(next, legacy, false, V2_POL_SHARE_BPS);
        _tradeWithNativeAllocation(next, legacy, true, V2_POL_SHARE_BPS);
        _tradeWithNativeAllocation(legacy, next, false, legacyPolShare);

        _settleRevenueAndPol(legacy, next);
        _settleRevenueAndPol(next, legacy);
        _claimIndependentGaugeRewards();
    }

    function testSamePairManagedPositionsSurviveOneGenerationDecommission() public {
        _openSamePair(true, false);
        uint256 firstLegacyToken = GAUGES.lpLeg(position, legacy).posmTokenId;
        uint256 nextToken = GAUGES.lpLeg(position, next).posmTokenId;
        _tradeWithoutChangingOtherPool(legacy, next, true);
        _tradeWithoutChangingOtherPool(next, legacy, true);

        _harvestAndResize(legacy, next, legacyManager, firstLegacyToken);
        _harvestAndResize(next, legacy, nextManager, nextToken);
        _rebalance(migrationPosition, legacy, next, legacyManager);
        _rebalance(position, next, legacy, nextManager);

        bytes32 nextBefore = _versionState(next);
        vm.prank(owner);
        pools.beginGeneralPoolDecommission(legacy);
        assertTrue(pools.protocolPool(legacy).decommissioned);
        assertTrue(GAUGES.gaugePool(legacy).stopped);
        assertFalse(pools.protocolPool(next).decommissioned);
        assertFalse(GAUGES.gaugePool(next).stopped);
        assertEq(_versionState(next), nextBefore);
        _expectClosedForIngress();
        _tradeWithoutChangingOtherPool(next, legacy, false);

        nextBefore = _versionState(next);
        _exitRetiredPositions();
        vm.prank(owner);
        pools.finalizeGeneralPoolDecommission(legacy);
        vm.prank(owner);
        vm.expectPartialRevert(ProtocolPoolAdminFacet.PoolDecommissionAlreadyFinalized.selector);
        pools.finalizeGeneralPoolDecommission(legacy);
        assertEq(_versionState(next), nextBefore, "V2 is unchanged by V1 exits and finalization");

        _tradeWithoutChangingOtherPool(next, legacy, true);
        _exit(position, next, nextManager);
    }

    function testCreatorApprovalsCrossTheCombinedCut() public {
        vm.deal(bob, 10 ether);
        uint256 paidFee = pools.poolCreationFee();
        if (paidFee == 0) {
            paidFee = PAID_OPENING_FEE;
            vm.prank(owner);
            pools.setPoolCreationFee(paidFee);
        }

        (address eoa, uint256 eoaKey) = makeAddrAndKey("general EOA creator");
        (address controller, uint256 walletKey) = makeAddrAndKey("general ERC1271 controller");
        address wallet = address(new MockERC1271Wallet(controller));
        SignedOpening memory eoaOpening = _signedOpening(eoa, eoaKey, 500, 1);
        SignedOpening memory walletOpening = _signedOpening(wallet, walletKey, 1_000, 1);
        _exercisePreCutAuthorizations(eoaOpening, walletOpening, paidFee);
        _upgradeCombined();

        _assertPostCutOwnerOnlyMode(eoa, eoaKey);
        vm.prank(owner);
        pools.setPoolCreationFee(paidFee);
        _retryWithFreshApproval(eoaOpening, paidFee);
        _retryWithFreshApproval(walletOpening, paidFee);
        _assertPreCutNoncesStillUsed(eoa, eoaKey, paidFee);
        _assertDirectCreatorOpening(eoa, paidFee);
    }

    function _openSamePair(bool migrateAdditionalLeg, bool activatePol) private {
        legacy = _oldId(4);
        IStaticsProtocolPools.ProtocolPoolView memory legacyPool = pools.protocolPool(legacy);
        PoolKey memory key = legacyPool.key;
        address statics = globalRewards.stakingToken();
        assertEq(Currency.unwrap(key.currency0), address(0));
        assertEq(Currency.unwrap(key.currency1), statics);
        assertEq(key.fee, 500);
        assertEq(key.tickSpacing, 10);
        assertEq(address(key.hooks), address(swapFeeHook));

        // Seed only local test wallets with the actual fork token. All funding and trades use normal entry points.
        deal(statics, alice, 1_000_000 ether);
        deal(statics, bob, 1_000_000 ether);
        vm.deal(bob, 100 ether);
        vm.prank(alice);
        IERC20(statics).approve(DIAMOND, type(uint256).max);
        vm.prank(bob);
        IERC20(statics).approve(address(v4Router), type(uint256).max);
        position = _createPosition();
        _provide(position, legacy);
        legacyManager = GAUGES.lpLeg(position, legacy).manager;
        if (migrateAdditionalLeg) {
            migrationPosition = _createPosition();
            _provide(migrationPosition, legacy);
        }
        if (activatePol && !legacyPool.polActivated) {
            uint256 fee = pools.protocolPolActivationFee();
            vm.deal(legacyPool.creator, legacyPool.creator.balance + fee);
            vm.prank(legacyPool.creator);
            pools.activateProtocolPoolPol{value: fee}(legacy);
        }

        bytes32 beforeCut = _versionState(legacy);
        _upgradeCombined();
        // The cut preserves the original leg and market state. Legacy tape carries the same sequence.
        assertEq(_versionState(legacy), beforeCut);
        (uint160 price,,,) = poolManager.getSlot0(legacy);
        IStaticsProtocolPools.CreatePoolParams memory params =
            _opening(address(0), statics, bob, key.fee, key.tickSpacing, price, 0);
        params.activateManagedPol = activatePol;
        IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
        next = _ownerOpening(params, quote.totalNativeFee);
        assertEq(PoolId.unwrap(next), PoolId.unwrap(quote.poolId));
        assertNotEq(PoolId.unwrap(legacy), PoolId.unwrap(next));
        assertEq(address(quote.key.hooks), address(generalHookV2));
        assertEq(Currency.unwrap(quote.key.currency0), Currency.unwrap(key.currency0));
        assertEq(Currency.unwrap(quote.key.currency1), Currency.unwrap(key.currency1));
        assertEq(quote.key.fee, key.fee);
        assertEq(quote.key.tickSpacing, key.tickSpacing);
        assertFalse(swapFeeHook.poolRegistration(next).registered);
        assertFalse(generalHookV2.poolRegistration(legacy).registered);
        assertEq(pools.protocolPoolCreator(next), bob);
        _provide(position, next);
        (nextManager,) = GAUGES.liquidityManager();
        assertNotEq(legacyManager, nextManager);
        _assertPositionCustody(position, next, nextManager, GAUGES.lpLeg(position, next).posmTokenId);
    }

    function _createPosition() private returns (uint256) {
        uint256 fee = IStaticsPositionFees(DIAMOND).positionCreationFee();
        vm.prank(alice);
        return IStaticsPosition(DIAMOND).createPosition{value: fee}(alice);
    }

    function _provide(uint256 positionId, PoolId id) private {
        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory opened = GAUGES.provideLiquidity{value: MAX_ETH}(
            positionId,
            IStaticsRangeGauge.ProvideLiquidityParams(
                id,
                TickMath.minUsableTick(10),
                TickMath.maxUsableTick(10),
                INITIAL_LIQUIDITY,
                MAX_ETH,
                MAX_STATICS,
                block.timestamp
            )
        );
        assertGt(opened.spent0, 0);
        assertGt(opened.spent1, 0);
        assertEq(opened.liquidity, INITIAL_LIQUIDITY);
        assertGe(GAUGES.gaugePool(id).activeGaugeLiquidity, INITIAL_LIQUIDITY);
    }

    function _configureIndependentFees() private {
        IStaticsProtocolPools.PoolFeeRateView memory original = pools.protocolPoolFeeRate(legacy);
        bytes32 legacyAllocation = keccak256(abi.encode(swapFeeHook.generalFeeAllocation()));
        vm.startPrank(owner);
        pools.setDefaultProtocolPoolFeeRate(IStaticsProtocolPools.PoolSwapFeeRate(900, 700));
        pools.setGeneralFeeAllocation(IStaticsProtocolPools.GeneralFeeAllocation(V2_POL_SHARE_BPS, 3_500, 3_000));
        assertEq(keccak256(abi.encode(pools.protocolPoolFeeRate(legacy))), keccak256(abi.encode(original)));
        assertEq(keccak256(abi.encode(swapFeeHook.generalFeeAllocation())), legacyAllocation);
        _assertRate(next, 900, 700, false);

        pools.setProtocolPoolFeeRate(legacy, IStaticsProtocolPools.PoolSwapFeeRate(2_200, 1_700));
        _assertRate(next, 900, 700, false);
        pools.setProtocolPoolFeeRate(next, IStaticsProtocolPools.PoolSwapFeeRate(3_300, 2_300));
        _assertRate(legacy, 2_200, 1_700, true);
        _assertRate(next, 3_300, 2_300, true);
        pools.clearProtocolPoolFeeRate(next);
        _assertRate(legacy, 2_200, 1_700, true);
        _assertRate(next, 900, 700, false);
        vm.stopPrank();
    }

    function _assertRate(PoolId id, uint16 input, uint16 output, bool overridden) private view {
        IStaticsProtocolPools.PoolFeeRateView memory rate = pools.protocolPoolFeeRate(id);
        assertEq(rate.inputFeePips, input);
        assertEq(rate.outputFeePips, output);
        assertEq(rate.overridden, overridden);
    }

    function _tradeWithNativeAllocation(PoolId id, PoolId other, bool exactInput, uint16 polShare) private {
        IStaticsSwapFeeHook hook = IStaticsSwapFeeHook(address(pools.protocolPool(id).key.hooks));
        Currency native = Currency.wrap(address(0));
        uint256 pendingPol = hook.pendingProtocolPol(id, native);
        uint256 pendingCreator = hook.pendingFeeDistribution(id, native).creator;
        uint256 fee = _tradeWithoutChangingOtherPool(id, other, exactInput);
        assertEq(hook.pendingProtocolPol(id, native) - pendingPol, fee * polShare / 10_000);
        assertEq(hook.pendingFeeDistribution(id, native).creator - pendingCreator, fee * 500 / 10_000);
    }

    function _tradeWithoutChangingOtherPool(PoolId id, PoolId other, bool exactInput)
        private
        returns (uint256 expectedEthFee)
    {
        bytes32 otherBefore = _versionState(other);
        PoolKey memory key = pools.protocolPool(id).key;
        IStaticsMarketTape.CanonicalMarketState memory before = TAPE.canonicalMarketState(id);
        IStaticsProtocolPools.PoolFeeRateView memory rate = pools.protocolPoolFeeRate(id);
        uint256 amount = 0.001 ether;
        uint256 ethBefore = bob.balance;
        uint256 staticsBefore = key.currency1.balanceOf(bob);
        vm.prank(bob);
        // The exact-in leg spends ETH; the exact-out leg buys exactly the requested ETH with STATICS.
        BalanceDelta delta = v4Router.swap{value: exactInput ? amount : 0}(
            key,
            SwapParams(
                exactInput,
                exactInput ? -int256(amount) : int256(amount),
                exactInput ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
        assertEq(int256(bob.balance) - int256(ethBefore), delta.amount0());
        assertEq(int256(key.currency1.balanceOf(bob)) - int256(staticsBefore), delta.amount1());
        assertEq(delta.amount0(), exactInput ? -int256(amount) : int256(amount));
        assertTrue(exactInput ? delta.amount1() > 0 : delta.amount1() < 0);
        expectedEthFee = exactInput
            ? Math.ceilDiv(amount * rate.inputFeePips, 1_000_000)
            : Math.ceilDiv(amount * rate.outputFeePips, 1_000_000 - rate.outputFeePips);
        IStaticsMarketTape.CanonicalMarketState memory afterSwap = TAPE.canonicalMarketState(id);
        assertEq(afterSwap.staticsFees0 - before.staticsFees0, expectedEthFee);
        assertGt(afterSwap.staticsFees1, before.staticsFees1);
        assertEq(afterSwap.externalSwapCount - before.externalSwapCount, 1);
        assertEq(afterSwap.sequence - before.sequence, 1);
        assertEq(afterSwap.lastFlags & 3, exactInput ? 1 : 2);
        assertEq(_versionState(other), otherBefore, "other generation is unchanged by swap");
    }

    function _versionState(PoolId id) private view returns (bytes32) {
        IStaticsProtocolPools.ProtocolPoolView memory market = pools.protocolPool(id);
        PoolKey memory key = market.key;
        IStaticsSwapFeeHook hook = IStaticsSwapFeeHook(address(key.hooks));
        return keccak256(
            abi.encode(
                market,
                pools.protocolPoolFeeRate(id),
                TAPE.canonicalMarketState(id),
                GAUGES.gaugePool(id),
                _poolLiquidityState(id),
                _currencyState(id, hook, key.currency0),
                _currencyState(id, hook, key.currency1)
            )
        );
    }

    function _poolLiquidityState(PoolId id) private view returns (bytes32) {
        (uint160 price, int24 tick, uint24 protocolFee, uint24 lpFee) = poolManager.getSlot0(id);
        return keccak256(abi.encode(price, tick, protocolFee, lpFee, poolManager.getLiquidity(id)));
    }

    function _currencyState(PoolId id, IStaticsSwapFeeHook hook, Currency currency) private view returns (bytes32) {
        address asset = Currency.unwrap(currency);
        return keccak256(
            abi.encode(
                hook.claimLiability(currency),
                poolManager.balanceOf(address(hook), currency.toId()),
                hook.pendingFeeDistribution(id, currency),
                hook.pendingProtocolPol(id, currency),
                custody.reservedByAccount(custody.protocolPolCustodyAccount(PoolId.unwrap(id)), asset),
                REVENUE.creatorRevenue(id, currency.isAddressZero() ? hook.weth() : asset)
            )
        );
    }

    function _settleRevenueAndPol(PoolId id, PoolId other) private {
        bytes32 otherBefore = _versionState(other);
        PoolKey memory key = pools.protocolPool(id).key;
        (,, address recipient) = REVENUE.poolCreatorConfiguration(id);
        _settleRevenue(id, IStaticsSwapFeeHook(address(key.hooks)), key.currency0, recipient);
        _settleRevenue(id, IStaticsSwapFeeHook(address(key.hooks)), key.currency1, recipient);
        _settlePol(id, IStaticsSwapFeeHook(address(key.hooks)), key.currency0);
        _settlePol(id, IStaticsSwapFeeHook(address(key.hooks)), key.currency1);
        assertEq(_versionState(other), otherBefore, "other generation is unchanged by settlement");
    }

    function _settleRevenue(PoolId id, IStaticsSwapFeeHook hook, Currency currency, address recipient) private {
        IStaticsSwapFeeHook.FeeDistribution memory due = hook.pendingFeeDistribution(id, currency);
        address asset = currency.isAddressZero() ? hook.weth() : Currency.unwrap(currency);
        IERC20 token = IERC20(asset);
        uint256 liability = hook.claimLiability(currency);
        uint256 credit = REVENUE.creatorRevenue(id, asset);
        uint256 balance = token.balanceOf(DIAMOND);
        uint256 reserves = custody.globalReservedByToken(asset);
        assertGt(due.creator, 0);
        (uint256 gross, uint256 tip) = pools.settleProtocolPoolRevenue(id, Currency.unwrap(currency));
        assertEq(gross, due.creator + due.treasury);
        assertEq(token.balanceOf(DIAMOND) - balance, gross - tip);
        assertEq(custody.globalReservedByToken(asset) - reserves, gross - tip);
        assertEq(hook.claimLiability(currency), liability - gross);
        assertEq(poolManager.balanceOf(address(hook), currency.toId()), liability - gross);
        credit += due.creator;
        assertEq(REVENUE.creatorRevenue(id, asset), credit);
        _claimRevenue(id, token, recipient, credit);
    }

    function _claimRevenue(PoolId id, IERC20 token, address recipient, uint256 credit) private {
        uint256 receivedBefore = token.balanceOf(recipient);
        uint256 balance = token.balanceOf(DIAMOND);
        uint256 reserves = custody.globalReservedByToken(address(token));
        (uint256 amount, uint256 received) = REVENUE.claimCreatorRevenue(id, address(token), recipient, credit);
        assertEq(amount, credit);
        assertEq(received, credit);
        assertEq(token.balanceOf(recipient) - receivedBefore, credit);
        assertEq(balance - token.balanceOf(DIAMOND), credit);
        assertEq(reserves - custody.globalReservedByToken(address(token)), credit);
        assertEq(REVENUE.creatorRevenue(id, address(token)), 0);
    }

    function _settlePol(PoolId id, IStaticsSwapFeeHook hook, Currency currency) private {
        address asset = Currency.unwrap(currency);
        bytes32 account = custody.protocolPolCustodyAccount(PoolId.unwrap(id));
        uint256 reserved = custody.reservedByAccount(account, asset);
        uint256 balance = currency.balanceOf(DIAMOND);
        uint256 liability = hook.claimLiability(currency);
        uint256 pending = hook.pendingProtocolPol(id, currency);
        assertGt(pending, 0);
        assertEq(pools.settleProtocolPoolPol(id, asset, 0), pending);
        assertEq(custody.reservedByAccount(account, asset) - reserved, pending);
        assertEq(currency.balanceOf(DIAMOND) - balance, pending);
        assertEq(hook.pendingProtocolPol(id, currency), 0);
        assertEq(hook.claimLiability(currency), liability - pending);
        assertEq(poolManager.balanceOf(address(hook), currency.toId()), liability - pending);
    }

    function _claimIndependentGaugeRewards() private {
        address weth = swapFeeHook.weth();
        vm.prank(owner);
        GAUGES.setGaugeRewardAssetAllowed(weth, true);
        vm.startPrank(alice);
        IWETH9(weth).deposit{value: 21 ether}();
        IERC20(weth).approve(DIAMOND, 21 ether);
        vm.stopPrank();
        uint8 oldSlot = _fundGauge(legacy, weth, 7 ether);
        uint8 newSlot = _fundGauge(next, weth, 14 ether);
        vm.warp(block.timestamp + 1 days);

        (bytes32 oldAccount,) = GAUGES.poolRewardCustodyAccount(legacy, oldSlot);
        (bytes32 newAccount,) = GAUGES.poolRewardCustodyAccount(next, newSlot);
        assertNotEq(oldAccount, newAccount);
        _claimGauge(legacy, oldSlot, weth);
        assertEq(custody.reservedByAccount(newAccount, weth), 14 ether);
        uint256 oldRemaining = custody.reservedByAccount(oldAccount, weth);
        _claimGauge(next, newSlot, weth);
        assertEq(custody.reservedByAccount(oldAccount, weth), oldRemaining);
    }

    function _fundGauge(PoolId id, address weth, uint256 amount) private returns (uint8 slot) {
        address creator = pools.protocolPoolCreator(id);
        vm.prank(creator);
        slot = GAUGES.appendPoolRewardAsset(id, weth);
        vm.prank(alice);
        assertEq(GAUGES.fundPoolReward(id, slot, amount, 0, 0), amount);
    }

    function _claimGauge(PoolId id, uint8 slot, address asset) private {
        (bytes32 account,) = GAUGES.poolRewardCustodyAccount(id, slot);
        uint256 reserved = custody.reservedByAccount(account, asset);
        uint8[] memory slots = new uint8[](1);
        slots[0] = slot;
        uint256[] memory minimum = new uint256[](1);
        minimum[0] = GAUGES.previewLpRewards(position, id).amounts[slot];
        assertGt(minimum[0], 0);
        uint256 before = IERC20(asset).balanceOf(alice);
        vm.prank(alice);
        uint256[] memory received = GAUGES.claimLpRewards(position, id, slots, minimum, alice);
        assertEq(received[0], minimum[0]);
        assertEq(IERC20(asset).balanceOf(alice) - before, minimum[0]);
        assertEq(reserved - custody.reservedByAccount(account, asset), minimum[0]);
    }

    function _harvestAndResize(PoolId id, PoolId other, address manager, uint256 tokenId) private {
        bytes32 otherBefore = _versionState(other);
        _harvest(id);
        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory increased = GAUGES.increaseLiquidity{value: MAX_ETH}(
            position, id, IStaticsRangeGauge.IncreaseLiquidityParams(1 ether, MAX_ETH, MAX_STATICS, block.timestamp)
        );
        assertGt(increased.spent0, 0);
        assertGt(increased.spent1, 0);
        assertEq(GAUGES.lpLeg(position, id).liquidity, INITIAL_LIQUIDITY + 1 ether);
        _assertPositionCustody(position, id, manager, tokenId);

        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory decreased = GAUGES.decreaseLiquidity(
            position, id, IStaticsRangeGauge.DecreaseLiquidityParams(0.5 ether, 1, 1, block.timestamp)
        );
        assertGt(decreased.received0, 0);
        assertGt(decreased.received1, 0);
        assertEq(GAUGES.lpLeg(position, id).liquidity, INITIAL_LIQUIDITY + 0.5 ether);
        _assertPositionCustody(position, id, manager, tokenId);
        assertEq(_versionState(other), otherBefore, "other generation is unchanged by liquidity adjustment");
    }

    function _harvest(PoolId id) private {
        (uint256 fees0, uint256 fees1) = GAUGES.previewNativeLpFees(position, id);
        assertGt(fees0 + fees1, 0);
        uint256 nativeBefore = alice.balance;
        IERC20 statics = IERC20(globalRewards.stakingToken());
        uint256 tokenBefore = statics.balanceOf(alice);
        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory harvest =
            GAUGES.collectNativeFees(position, id, fees0, fees1, block.timestamp);
        assertEq(harvest.received0, fees0);
        assertEq(harvest.received1, fees1);
        assertEq(alice.balance - nativeBefore, fees0);
        assertEq(statics.balanceOf(alice) - tokenBefore, fees1);
    }

    function _rebalance(uint256 positionId, PoolId id, PoolId other, address originalManager) private {
        bytes32 otherBefore = _versionState(other);
        uint256 oldTokenId = GAUGES.lpLeg(positionId, id).posmTokenId;
        _assertPositionCustody(positionId, id, originalManager, oldTokenId);
        (, int24 tick,,) = poolManager.getSlot0(id);
        int24 midpoint = tick / 10 * 10;
        // Retain enough ETH depth for a complete fill at the higher recent ETH/STATICS price.
        int24 lower = midpoint - 5_000;
        int24 upper = midpoint + 5_000;
        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory moved = GAUGES.rebalanceLiquidity{value: MAX_ETH}(
            positionId,
            id,
            IStaticsRangeGauge.RebalanceLiquidityParams(
                lower, upper, INITIAL_LIQUIDITY, MAX_ETH, MAX_STATICS, 1, 1, block.timestamp
            )
        );
        assertNotEq(moved.posmTokenId, oldTokenId);
        IStaticsRangeGauge.LpLegView memory replacement = GAUGES.lpLeg(positionId, id);
        assertEq(replacement.liquidity, INITIAL_LIQUIDITY);
        assertEq(replacement.tickLower, lower);
        assertEq(replacement.tickUpper, upper);
        _assertPositionCustody(positionId, id, nextManager, moved.posmTokenId);
        assertEq(GAUGES.posmBinding(oldTokenId), bytes32(0));
        _assertPositionBurned(originalManager, oldTokenId);
        assertEq(_versionState(other), otherBefore, "other generation is unchanged by rebalance");
    }

    function _assertPositionCustody(uint256 positionId, PoolId id, address manager, uint256 tokenId) private view {
        IStaticsRangeGauge.LpLegView memory leg = GAUGES.lpLeg(positionId, id);
        assertEq(leg.manager, manager);
        assertEq(leg.posmTokenId, tokenId);
        assertEq(IERC721(IStaticsLiquidityManager(manager).positionManager()).ownerOf(tokenId), manager);
        assertNotEq(GAUGES.posmBinding(tokenId), bytes32(0));
    }

    function _assertPositionBurned(address manager, uint256 tokenId) private {
        IERC721 posm = IERC721(IStaticsLiquidityManager(manager).positionManager());
        vm.expectRevert();
        posm.ownerOf(tokenId);
    }

    function _expectClosedForIngress() private {
        PoolKey memory key = pools.protocolPool(legacy).key;
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(
                CustomRevert.WrappedError.selector,
                address(key.hooks),
                IHooks.beforeSwap.selector,
                abi.encodeWithSelector(StaticsSwapFeeHook.PoolIsDecommissioned.selector),
                abi.encodePacked(Hooks.HookCallFailed.selector)
            )
        );
        v4Router.swap{value: 0.001 ether}(key, SwapParams(true, -0.001 ether, TickMath.MIN_SQRT_PRICE + 1));
        vm.prank(alice);
        vm.expectPartialRevert(IStaticsRangeGauge.GaugeStopped.selector);
        GAUGES.increaseLiquidity{value: MAX_ETH}(
            position, legacy, IStaticsRangeGauge.IncreaseLiquidityParams(1 ether, MAX_ETH, MAX_STATICS, block.timestamp)
        );
    }

    function _exitRetiredPositions() private {
        IStaticsRangeGauge.GaugePoolView memory before = GAUGES.gaugePool(legacy);
        IStaticsRangeGauge.LpLegView memory original = GAUGES.lpLeg(position, legacy);
        IStaticsRangeGauge.LpLegView memory migrated = GAUGES.lpLeg(migrationPosition, legacy);
        assertTrue(original.tickLower <= before.referenceTick && before.referenceTick < original.tickUpper);
        assertTrue(migrated.tickLower <= before.referenceTick && before.referenceTick < migrated.tickUpper);
        _exit(position, legacy, legacyManager);
        _exit(migrationPosition, legacy, nextManager);
        // Later snapshots may include other users' positions.
        IStaticsRangeGauge.GaugePoolView memory remaining = GAUGES.gaugePool(legacy);
        assertEq(before.managedLegCount - remaining.managedLegCount, 2);
        assertEq(before.activeGaugeLiquidity - remaining.activeGaugeLiquidity, original.liquidity + migrated.liquidity);
    }

    function _exit(uint256 positionId, PoolId id, address manager) private {
        uint256 tokenId = GAUGES.lpLeg(positionId, id).posmTokenId;
        _assertPositionCustody(positionId, id, manager, tokenId);
        PoolKey memory key = pools.protocolPool(id).key;
        uint256 nativeBefore = alice.balance;
        uint256 staticsBefore = key.currency1.balanceOf(alice);
        vm.prank(alice);
        IStaticsRangeGauge.LiquidityMovement memory exited = GAUGES.exitLiquidity(positionId, id, 1, 1, block.timestamp);
        assertGt(exited.received0, 0);
        assertGt(exited.received1, 0);
        assertEq(alice.balance - nativeBefore, exited.received0);
        assertEq(key.currency1.balanceOf(alice) - staticsBefore, exited.received1);
        assertEq(GAUGES.lpLeg(positionId, id).liquidity, 0);
        assertEq(GAUGES.posmBinding(tokenId), bytes32(0));
        _assertPositionBurned(manager, tokenId);
    }

    function _opening(
        address tokenA,
        address tokenB,
        address creator,
        uint24 fee,
        int24 spacing,
        uint160 price,
        uint256 nonce
    ) private view returns (IStaticsProtocolPools.CreatePoolParams memory) {
        return IStaticsProtocolPools.CreatePoolParams({
            tokenA: tokenA,
            tokenB: tokenB,
            lpFee: fee,
            tickSpacing: spacing,
            sqrtPriceBPerAX96: price,
            initialFeeRate: pools.defaultProtocolPoolFeeRate(),
            creator: creator,
            activateManagedPol: false,
            nonce: nonce,
            deadline: block.timestamp + 1 days
        });
    }

    function _signedOpening(address creator, uint256 key, uint24 fee, uint256 nonce)
        private
        view
        returns (SignedOpening memory opening)
    {
        opening.params = _opening(address(assetA), address(assetB), creator, fee, 10, SQRT_PRICE_1_1, nonce);
        opening.legacyQuote = pools.quotePool(opening.params);
        assertEq(address(opening.legacyQuote.key.hooks), address(swapFeeHook));
        opening.legacySignature = _sign(key, opening.legacyQuote.authorizationDigest);
        opening.key = key;
    }

    function _exercisePreCutAuthorizations(SignedOpening memory eoa, SignedOpening memory wallet, uint256 fee) private {
        // Validate both signatures through the live V1 entry point, then restore their unused nonces for the cut.
        uint256 snapshot = vm.snapshotState();
        vm.prank(bob);
        assertEq(
            PoolId.unwrap(pools.createPool{value: fee}(eoa.params, eoa.legacySignature)),
            PoolId.unwrap(eoa.legacyQuote.poolId)
        );
        vm.prank(bob);
        assertEq(
            PoolId.unwrap(pools.createPool{value: fee}(wallet.params, wallet.legacySignature)),
            PoolId.unwrap(wallet.legacyQuote.poolId)
        );
        assertTrue(vm.revertToState(snapshot));
        assertFalse(pools.isPoolCreationNonceUsed(eoa.params.creator, eoa.params.nonce));
        assertFalse(pools.isPoolCreationNonceUsed(wallet.params.creator, wallet.params.nonce));

        IStaticsProtocolPools.CreatePoolParams memory consumed =
            _opening(address(assetA), address(assetB), eoa.params.creator, 2_000, 10, SQRT_PRICE_1_1, 2);
        bytes memory signature = _sign(eoa.key, pools.quotePool(consumed).authorizationDigest);
        vm.prank(bob);
        pools.createPool{value: fee}(consumed, signature);
        assertTrue(pools.isPoolCreationNonceUsed(eoa.params.creator, 2));
        vm.prank(eoa.params.creator);
        pools.invalidatePoolCreationNonce(3);
        assertTrue(pools.isPoolCreationNonceUsed(eoa.params.creator, 3));
    }

    function _assertPostCutOwnerOnlyMode(address creator, uint256 key) private {
        assertEq(pools.poolCreationFee(), 0);
        IStaticsProtocolPools.CreatePoolParams memory params =
            _opening(address(assetA), address(assetB), creator, 3_000, 10, SQRT_PRICE_1_1, 1);
        bytes memory signature = _sign(key, pools.quotePool(params).authorizationDigest);
        vm.prank(creator);
        vm.expectPartialRevert(LibDiamond.NotContractOwner.selector);
        pools.createPool(params, "");
        vm.prank(bob);
        vm.expectPartialRevert(LibDiamond.NotContractOwner.selector);
        pools.createPool(params, signature);
        PoolId opened = _ownerOpening(params, 0);
        assertEq(address(pools.protocolPool(opened).key.hooks), address(generalHookV2));
        assertEq(pools.protocolPoolCreator(opened), creator);
        assertFalse(pools.isPoolCreationNonceUsed(creator, params.nonce));
    }

    function _retryWithFreshApproval(SignedOpening memory old, uint256 fee) private {
        IStaticsProtocolPools.GeneralPoolQuote memory current = pools.quotePool(old.params);
        assertEq(address(current.key.hooks), address(generalHookV2));
        assertNotEq(PoolId.unwrap(current.poolId), PoolId.unwrap(old.legacyQuote.poolId));
        assertNotEq(current.authorizationDigest, old.legacyQuote.authorizationDigest);
        assertEq(current.totalNativeFee, fee);
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(ProtocolPoolCreationFacet.InvalidCreatorAuthorization.selector, old.params.creator)
        );
        pools.createPool{value: fee}(old.params, old.legacySignature);
        assertFalse(pools.isPoolCreationNonceUsed(old.params.creator, old.params.nonce));
        assertFalse(pools.isProtocolPool(current.poolId));

        bytes memory fresh = _sign(old.key, current.authorizationDigest);
        vm.prank(bob);
        vm.expectRevert(abi.encodeWithSelector(ProtocolPoolCreationFacet.IncorrectCreationFee.selector, fee, fee - 1));
        pools.createPool{value: fee - 1}(old.params, fresh);
        assertFalse(pools.isPoolCreationNonceUsed(old.params.creator, old.params.nonce));
        assertFalse(pools.isProtocolPool(current.poolId));
        vm.prank(bob);
        PoolId id = pools.createPool{value: fee}(old.params, fresh);
        assertEq(PoolId.unwrap(id), PoolId.unwrap(current.poolId));
        assertEq(pools.protocolPoolCreator(id), old.params.creator);
        assertTrue(pools.isPoolCreationNonceUsed(old.params.creator, old.params.nonce));
        assertFalse(swapFeeHook.poolRegistration(id).registered);
        assertEq(generalHookV2.poolRegistration(id).creator, old.params.creator);
    }

    function _assertPreCutNoncesStillUsed(address creator, uint256 key, uint256 fee) private {
        IStaticsProtocolPools.CreatePoolParams memory params =
            _opening(address(assetA), address(assetB), creator, 4_000, 10, SQRT_PRICE_1_1, 1);
        for (uint256 nonce = 1; nonce <= 3; ++nonce) {
            params.nonce = nonce;
            assertTrue(pools.isPoolCreationNonceUsed(creator, nonce));
            bytes memory signature = _sign(key, pools.quotePool(params).authorizationDigest);
            vm.prank(bob);
            vm.expectRevert(
                abi.encodeWithSelector(ProtocolPoolCreationFacet.PoolCreationNonceAlreadyUsed.selector, creator, nonce)
            );
            pools.createPool{value: fee}(params, signature);
        }
    }

    function _assertDirectCreatorOpening(address creator, uint256 fee) private {
        IStaticsProtocolPools.CreatePoolParams memory params =
            _opening(address(assetA), address(assetB), creator, 5_000, 10, SQRT_PRICE_1_1, 4);
        vm.deal(creator, fee);
        vm.prank(creator);
        PoolId opened = pools.createPool{value: fee}(params, "");
        assertEq(pools.protocolPoolCreator(opened), creator);
        assertEq(address(pools.protocolPool(opened).key.hooks), address(generalHookV2));
        assertFalse(pools.isPoolCreationNonceUsed(creator, params.nonce));
    }

    function _ownerOpening(IStaticsProtocolPools.CreatePoolParams memory params, uint256 fee) private returns (PoolId) {
        vm.deal(owner, owner.balance + fee);
        vm.prank(owner);
        return pools.createPool{value: fee}(params, "");
    }

    function _sign(uint256 key, bytes32 digest) private pure returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, digest);
        return abi.encodePacked(r, s, v);
    }
}
