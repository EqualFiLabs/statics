// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ERC721Holder} from "@openzeppelin/contracts/token/ERC721/utils/ERC721Holder.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IWETH9} from "@uniswap/v4-periphery/src/interfaces/external/IWETH9.sol";
import {BalanceDelta} from "@uniswap/v4-core/src/types/BalanceDelta.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {Vm} from "forge-std/Vm.sol";
import {GlobalRewardsFacet} from "../../src/facets/GlobalRewardsFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsPositionFees} from "../../src/interfaces/IStaticsPosition.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {CombinedPhaseTwoForkBase} from "../helpers/CombinedPhaseTwoForkBase.sol";

contract RewardSourcesForkTest is CombinedPhaseTwoForkBase, ERC721Holder {
    using PoolIdLibrary for PoolKey;

    uint256 private constant SWAP_INPUT = 0.01 ether;
    uint256 private constant RAY = 1e27;
    uint256 private constant FIRST_BATCH = 32;
    uint256 private constant SOURCE_COUNT = 34;
    bytes32 private constant FUNDED_EVENT = keccak256("SwapRewardFunded(address,uint256,uint256)");
    Currency private constant NATIVE = Currency.wrap(address(0));

    IWETH9 private weth;

    struct Accounts {
        uint256 alicePosition;
        uint256 secondPosition;
        uint256 startIndex;
        uint256 eligibleWeight;
        uint256 initialOutstanding;
    }

    struct Source {
        PoolKey key;
        Currency currency;
        uint256 accrued;
    }

    struct HookClaim {
        uint256 pending;
        uint256 claim;
    }

    struct RewardBook {
        uint256 unfunded;
        uint256 funded;
        uint256 outstanding;
        uint256 reserved;
        uint256 feesReserved;
        uint256 diamondWeth;
        uint256 diamondNative;
        uint256 wethSupply;
        uint256 managerWeth;
        uint256 managerNative;
    }

    struct MixedSources {
        Source legacyWeth;
        Source legacyNative;
        Source nextNative;
        Source basketWeth;
        uint256 historicalNative;
        uint256 historicalWeth;
        uint256 preCutAccrued;
    }

    function testCombinedRewardSourcesNormalizeAndSettleExactly() public {
        Accounts memory accounts = _openStakes();
        MixedSources memory sources = _openMixedSources();
        uint256 totalAccrued = sources.legacyWeth.accrued + sources.legacyNative.accrued + sources.nextNative.accrued
            + sources.basketWeth.accrued;
        sources.nextNative.accrued = _partiallySettleAndRetry(sources, accounts.secondPosition);
        uint256 added = _swapForReward(sources.nextNative, SWAP_INPUT);
        sources.nextNative.accrued += added;
        _finishMixedSettlement(sources);
        _assertPaidBeneficiaries(accounts, totalAccrued + added + sources.preCutAccrued);
        _assertSettlementReplay();
    }

    function testCombinedRewardSourceQueueLimitDrainsAndRequeues() public {
        _openStakes();
        Source[SOURCE_COUNT] memory sources;
        address legacyHook = address(swapFeeHook);
        sources[0] = _openGeneralSource(NATIVE, 3_000, legacyHook);
        sources[FIRST_BATCH + 1] = _openGeneralSource(Currency.wrap(address(weth)), 3_000, legacyHook);
        uint256 historicalNative = _hookClaim(legacyHook, NATIVE).pending;
        uint256 historicalWeth = _hookClaim(legacyHook, Currency.wrap(address(weth))).pending;
        assertGt(historicalNative + historicalWeth, 0);
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), historicalNative + historicalWeth);
        _upgradeCombined();

        Currency wrapped = Currency.wrap(address(weth));
        sources[FIRST_BATCH] = _openBasketSource();
        for (uint256 i = 1; i < FIRST_BATCH; ++i) {
            sources[i] = _openGeneralSource(wrapped, uint24(3_000 + i), address(generalHookV2));
        }
        for (uint256 i; i < SOURCE_COUNT; ++i) {
            sources[i].accrued = _swapForReward(sources[i], SWAP_INPUT + i * 0.00001 ether);
        }
        _drainBoundedBatches(sources, historicalNative, historicalWeth);

        uint256 requeued = _swapForReward(sources[0], SWAP_INPUT);
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), requeued);
        uint256[] memory expected = new uint256[](1);
        expected[0] = requeued;
        HookClaim memory before = _hookClaim(legacyHook, NATIVE);
        _settle(type(uint256).max, expected, requeued);
        _assertClaimDebit(legacyHook, NATIVE, before, requeued);
        _assertSettlementReplay();
    }

    function _openMixedSources() private returns (MixedSources memory sources) {
        address legacyHook = address(swapFeeHook);
        Currency wrapped = Currency.wrap(address(weth));
        sources.legacyNative = _openGeneralSource(NATIVE, 3_000, legacyHook);
        sources.legacyWeth = _openGeneralSource(wrapped, 3_000, legacyHook);

        // Add fresh, unqueued claims to the historical V1 balance on both input currencies.
        sources.preCutAccrued = _swapForReward(sources.legacyNative, SWAP_INPUT);
        sources.preCutAccrued += _swapForReward(sources.legacyWeth, SWAP_INPUT);
        sources.historicalNative = _hookClaim(legacyHook, NATIVE).pending;
        sources.historicalWeth = _hookClaim(legacyHook, wrapped).pending;
        assertGt(sources.historicalNative, 0);
        assertGt(sources.historicalWeth, 0);
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), sources.historicalNative + sources.historicalWeth);
        _upgradeCombined();

        sources.nextNative = _openGeneralSource(NATIVE, 3_000, address(generalHookV2));
        assertNotEq(PoolId.unwrap(sources.legacyNative.key.toId()), PoolId.unwrap(sources.nextNative.key.toId()));
        sources.basketWeth = _openBasketSource();
        sources.legacyWeth.accrued = _swapForReward(sources.legacyWeth, SWAP_INPUT);
        sources.nextNative.accrued = _swapForReward(sources.nextNative, SWAP_INPUT);
        sources.basketWeth.accrued = _swapForReward(sources.basketWeth, SWAP_INPUT);
        sources.legacyNative.accrued = _swapForReward(sources.legacyNative, SWAP_INPUT);
    }

    function _partiallySettleAndRetry(MixedSources memory s, uint256 position) private returns (uint256 remainingV2) {
        uint256 historical = s.historicalWeth + s.historicalNative;
        uint256 partialV2 = s.nextNative.accrued / 2;
        assertGt(partialV2, 0);
        uint256 requested = historical + s.legacyWeth.accrued + partialV2;
        uint256 entitlement = _pending(position);
        assertGt(entitlement, 0);

        bytes32 state = _mixedStateDigest(s, position);
        vm.expectRevert(
            abi.encodeWithSelector(
                GlobalRewardsFacet.MinimumOutputNotMet.selector, address(weth), entitlement, entitlement + 1
            )
        );
        this.settleThenClaim(requested, position, entitlement + 1);
        assertEq(_mixedStateDigest(s, position), state, "rejected payout rolls back settlement and transfer");

        uint256[] memory expected = new uint256[](3);
        expected[0] = historical;
        expected[1] = s.legacyWeth.accrued;
        expected[2] = partialV2;
        HookClaim[4] memory before = _mixedClaims(s);
        _settle(requested, expected, s.historicalNative + partialV2);
        _assertClaimDebit(address(swapFeeHook), NATIVE, before[0], s.historicalNative);
        _assertClaimDebit(
            address(swapFeeHook), s.legacyWeth.currency, before[1], s.historicalWeth + s.legacyWeth.accrued
        );
        _assertClaimDebit(address(generalHookV2), NATIVE, before[2], partialV2);
        _assertClaimDebit(address(_localBasketHook), s.basketWeth.currency, before[3], 0);
        assertEq(_pending(position), entitlement, "funding preserves the beneficiary entitlement");
        return s.nextNative.accrued - partialV2;
    }

    function settleThenClaim(uint256 requested, uint256 position, uint256 minimum) external {
        assertEq(globalRewards.settlePublicSwapRewards(address(weth), requested), requested);
        _claim(position, bob, minimum);
    }

    function _finishMixedSettlement(MixedSources memory s) private {
        uint256 remainingV2 = s.nextNative.accrued;
        assertEq(_hookClaim(address(generalHookV2), NATIVE).pending, remainingV2);
        assertEq(_hookClaim(address(swapFeeHook), NATIVE).pending, s.legacyNative.accrued);
        assertEq(_hookClaim(address(swapFeeHook), s.legacyWeth.currency).pending, 0);
        HookClaim[4] memory before = _mixedClaims(s);
        uint256[] memory expected = new uint256[](3);
        expected[0] = remainingV2;
        expected[1] = s.basketWeth.accrued;
        expected[2] = s.legacyNative.accrued;
        _settle(type(uint256).max, expected, remainingV2 + s.legacyNative.accrued);
        _assertClaimDebit(address(swapFeeHook), NATIVE, before[0], s.legacyNative.accrued);
        _assertClaimDebit(address(swapFeeHook), s.legacyWeth.currency, before[1], 0);
        _assertClaimDebit(address(generalHookV2), NATIVE, before[2], remainingV2);
        _assertClaimDebit(address(_localBasketHook), s.basketWeth.currency, before[3], s.basketWeth.accrued);
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), 0);
    }

    function _drainBoundedBatches(Source[SOURCE_COUNT] memory sources, uint256 historicalNative, uint256 historicalWeth)
        private
    {
        uint256[] memory expected = new uint256[](FIRST_BATCH + 1);
        expected[0] = historicalNative + historicalWeth;
        uint256 v2Total;
        for (uint256 i; i < FIRST_BATCH; ++i) {
            expected[i + 1] = sources[i].accrued;
            if (i != 0) v2Total += sources[i].accrued;
        }
        Currency wrapped = Currency.wrap(address(weth));
        HookClaim memory v1NativeBefore = _hookClaim(address(swapFeeHook), NATIVE);
        HookClaim memory v1WethBefore = _hookClaim(address(swapFeeHook), wrapped);
        HookClaim memory v2Before = _hookClaim(address(generalHookV2), wrapped);
        HookClaim memory basketBefore = _hookClaim(address(_localBasketHook), wrapped);
        _settle(type(uint256).max, expected, historicalNative + sources[0].accrued);
        _assertClaimDebit(address(swapFeeHook), NATIVE, v1NativeBefore, historicalNative + sources[0].accrued);
        _assertClaimDebit(address(swapFeeHook), wrapped, v1WethBefore, historicalWeth);
        _assertClaimDebit(address(generalHookV2), wrapped, v2Before, v2Total);
        _assertClaimDebit(address(_localBasketHook), wrapped, basketBefore, 0);
        assertEq(
            globalRewards.unfundedSwapRewards(address(weth)),
            sources[FIRST_BATCH].accrued + sources[FIRST_BATCH + 1].accrued
        );

        expected = new uint256[](2);
        expected[0] = sources[FIRST_BATCH].accrued;
        expected[1] = sources[FIRST_BATCH + 1].accrued;
        v1WethBefore = _hookClaim(address(swapFeeHook), wrapped);
        _settle(type(uint256).max, expected, 0);
        _assertClaimDebit(address(swapFeeHook), wrapped, v1WethBefore, sources[FIRST_BATCH + 1].accrued);
        _assertClaimDebit(address(_localBasketHook), wrapped, basketBefore, sources[FIRST_BATCH].accrued);
        _assertSettlementReplay();
    }

    function _openStakes() private returns (Accounts memory accounts) {
        weth = IWETH9(swapFeeHook.weth());
        assetA.mint(alice, 50 ether);
        vm.startPrank(alice);
        weth.deposit{value: 15 ether}();
        weth.approve(address(v4Router), type(uint256).max);
        assetA.approve(address(v4Router), type(uint256).max);
        vm.stopPrank();
        accounts.alicePosition = _stake(alice, 10 ether);
        accounts.secondPosition = _stake(address(this), 20 ether);
        vm.warp(block.timestamp + 25 hours);
        globalRewards.checkpointRewardAssets(_rewardAssets());
        IStaticsGlobalRewards.RewardAssetView memory book = globalRewards.rewardAsset(address(weth));
        accounts.startIndex = book.indexRay;
        accounts.eligibleWeight = book.eligibleWeight;
        accounts.initialOutstanding = globalRewards.outstandingGlobalRewardLiability(address(weth));
        assertEq(_pending(accounts.alicePosition), 0);
        assertEq(_pending(accounts.secondPosition), 0);
    }

    function _stake(address account, uint256 amount) private returns (uint256 position) {
        IERC20 stakeToken = IERC20(globalRewards.stakingToken());
        deal(address(stakeToken), account, amount);
        vm.startPrank(account);
        stakeToken.approve(DIAMOND, amount);
        position = globalRewards.createAndStake{value: IStaticsPositionFees(DIAMOND).positionCreationFee()}(
            amount, account, _rewardAssets()
        );
        vm.stopPrank();
    }

    function _openGeneralSource(Currency currency, uint24 lpFee, address expectedHook)
        private
        returns (Source memory source)
    {
        (uint16 inputFee, uint16 outputFee) = IStaticsSwapFeeHook(expectedHook).defaultFeeRate();
        IStaticsProtocolPools.CreatePoolParams memory params = IStaticsProtocolPools.CreatePoolParams({
            tokenA: Currency.unwrap(currency),
            tokenB: address(assetA),
            lpFee: lpFee,
            tickSpacing: 10,
            sqrtPriceBPerAX96: SQRT_PRICE_1_1,
            initialFeeRate: IStaticsProtocolPools.PoolSwapFeeRate(inputFee, outputFee),
            creator: owner,
            activateManagedPol: false,
            nonce: 0,
            deadline: block.timestamp
        });
        IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
        assertEq(address(quote.key.hooks), expectedHook);
        vm.deal(owner, owner.balance + quote.totalNativeFee);
        vm.prank(owner);
        PoolId id = pools.createPool{value: quote.totalNativeFee}(params, "");
        assertEq(PoolId.unwrap(id), PoolId.unwrap(quote.poolId));
        source.key = pools.protocolPool(id).key;
        source.currency = currency;
        vm.prank(alice);
        v4Router.modifyLiquidity{value: currency.isAddressZero() ? 0.2 ether : 0}(
            source.key, ModifyLiquidityParams(-887270, 887270, int256(0.2 ether), bytes32(0))
        );
    }

    function _openBasketSource() private returns (Source memory source) {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets[0] = address(weth);
        IStaticsBasket.PoolLaunchParams[] memory launch = _defaultPoolLaunchParams(params.assets.length);
        uint256[] memory maximums = _defaultLaunchMaximums(params.assets.length);
        uint256 fee = basketAdmin.creationFee() + pools.protocolPolActivationFee() * launch.length;
        // Fund both the backing for launch shares and the paired seed for each pool.
        vm.deal(owner, owner.balance + 20 ether + fee);
        assetB.mint(owner, 20 ether);
        vm.startPrank(owner);
        weth.deposit{value: 20 ether}();
        weth.approve(DIAMOND, 20 ether);
        assetB.approve(DIAMOND, 20 ether);
        (uint256 basketId,) = baskets.createBasket{value: fee}(params, launch, maximums, block.timestamp);
        vm.stopPrank();
        PoolId id = basketLiquidity.canonicalPool(basketId, address(weth)).poolId;
        source.key = pools.protocolPool(id).key;
        source.currency = Currency.wrap(address(weth));
        assertEq(address(source.key.hooks), address(_localBasketHook));
    }

    function _swapForReward(Source memory source, uint256 swapInput) private returns (uint256 accrued) {
        address hook = address(source.key.hooks);
        Currency currency = source.currency;
        HookClaim memory before = _hookClaim(hook, currency);
        uint256 unfundedBefore = globalRewards.unfundedSwapRewards(address(weth));
        uint256 reserveBefore = custody.globalReservedByToken(address(weth));
        uint256 diamondBefore = weth.balanceOf(DIAMOND);
        bool zeroForOne = source.key.currency0 == currency;
        vm.prank(alice);
        BalanceDelta delta = v4Router.swap{value: currency.isAddressZero() ? swapInput : 0}(
            source.key,
            SwapParams(
                zeroForOne, -int256(swapInput), zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
        assertEq(zeroForOne ? delta.amount0() : delta.amount1(), -int256(swapInput));
        assertGt(zeroForOne ? delta.amount1() : delta.amount0(), 0);
        HookClaim memory afterSwap = _hookClaim(hook, currency);
        accrued = afterSwap.pending - before.pending;
        uint256 shareBps = hook == address(_localBasketHook)
            ? IStaticsSwapFeeHook(hook).basketFeeAllocation().staticsStakerShareBps
            : IStaticsSwapFeeHook(hook).generalFeeAllocation().staticsStakerShareBps;
        assertGt(accrued, 0);
        assertEq(accrued, Math.mulDiv(afterSwap.claim - before.claim, shareBps, 10_000));
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), unfundedBefore + accrued);
        assertEq(globalRewards.unfundedSwapRewards(address(0)), 0);
        assertEq(custody.globalReservedByToken(address(weth)), reserveBefore);
        assertEq(weth.balanceOf(DIAMOND), diamondBefore);
    }

    function _settle(uint256 maximum, uint256[] memory amounts, uint256 nativeFunded) private {
        RewardBook memory before = _rewardBook();
        uint256 total;
        for (uint256 i; i < amounts.length; ++i) {
            total += amounts[i];
        }
        vm.recordLogs();
        assertEq(globalRewards.settlePublicSwapRewards(address(weth), maximum), total);
        _assertFundedEvents(vm.getRecordedLogs(), amounts, before.unfunded);
        RewardBook memory afterSettlement = _rewardBook();
        assertEq(afterSettlement.unfunded, before.unfunded - total);
        assertEq(afterSettlement.funded, before.funded + total);
        assertEq(afterSettlement.outstanding, before.outstanding);
        assertEq(afterSettlement.reserved, before.reserved + total);
        assertEq(afterSettlement.feesReserved, before.feesReserved + total);
        assertEq(afterSettlement.diamondWeth, before.diamondWeth + total);
        assertEq(afterSettlement.diamondNative, before.diamondNative);
        assertEq(afterSettlement.wethSupply, before.wethSupply + nativeFunded);
        assertEq(afterSettlement.managerWeth, before.managerWeth - (total - nativeFunded));
        assertEq(afterSettlement.managerNative, before.managerNative - nativeFunded);
        assertGe(afterSettlement.diamondWeth, afterSettlement.reserved);
    }

    function _assertFundedEvents(Vm.Log[] memory logs, uint256[] memory amounts, uint256 remaining) private view {
        uint256 next;
        for (uint256 i; i < logs.length; ++i) {
            if (logs[i].emitter != DIAMOND || logs[i].topics.length == 0 || logs[i].topics[0] != FUNDED_EVENT) {
                continue;
            }
            assertLt(next, amounts.length, "unexpected additional source settlement");
            assertEq(logs[i].topics[1], bytes32(uint256(uint160(address(weth)))));
            (uint256 funded, uint256 unfunded) = abi.decode(logs[i].data, (uint256, uint256));
            remaining -= amounts[next];
            assertEq(funded, amounts[next], "source amount or FIFO order");
            assertEq(unfunded, remaining);
            ++next;
        }
        assertEq(next, amounts.length, "amount of sources settled");
    }

    function _assertPaidBeneficiaries(Accounts memory accounts, uint256 total) private {
        IStaticsGlobalRewards.RewardAssetView memory book = globalRewards.rewardAsset(address(weth));
        assertEq(book.eligibleWeight, accounts.eligibleWeight);
        uint256 indexIncrease = book.indexRay - accounts.startIndex;
        uint256 firstWeight = globalRewards.rewardSelection(accounts.alicePosition, address(weth)).eligibleWeight;
        uint256 secondWeight = globalRewards.rewardSelection(accounts.secondPosition, address(weth)).eligibleWeight;
        uint256 first = Math.mulDiv(firstWeight, indexIncrease, RAY);
        uint256 second = Math.mulDiv(secondWeight, indexIncrease, RAY);
        assertGt(first, 0);
        assertGt(second, first);
        // The indexed split excludes the pre-existing fork stakers' share. Each test position rounds once.
        assertApproxEqAbs(first + second, Math.mulDiv(total, firstWeight + secondWeight, book.eligibleWeight), 2);
        uint256 aliceBefore = weth.balanceOf(alice);
        uint256 bobBefore = weth.balanceOf(bob);
        RewardBook memory before = _rewardBook();
        assertEq(before.outstanding, accounts.initialOutstanding + total);
        assertEq(_pending(accounts.alicePosition), first);
        assertEq(_pending(accounts.secondPosition), second);
        vm.prank(alice);
        assertEq(_claim(accounts.alicePosition, alice, first), first);
        assertEq(_claim(accounts.secondPosition, bob, second), second);
        assertEq(weth.balanceOf(alice), aliceBefore + first);
        assertEq(weth.balanceOf(bob), bobBefore + second);
        assertEq(_pending(accounts.alicePosition), 0);
        assertEq(_pending(accounts.secondPosition), 0);
        RewardBook memory afterClaims = _rewardBook();
        assertEq(afterClaims.reserved, before.reserved - first - second);
        assertEq(afterClaims.feesReserved, before.feesReserved - first - second);
        assertEq(afterClaims.funded, before.funded - first - second);
        assertEq(afterClaims.outstanding, before.outstanding - first - second);
        assertEq(afterClaims.diamondWeth, before.diamondWeth - first - second);
        assertEq(afterClaims.unfunded, 0);
        vm.expectRevert(abi.encodeWithSelector(GlobalRewardsFacet.NoRewards.selector, accounts.secondPosition));
        globalRewards.claimRewards(accounts.secondPosition, _rewardAssets(), bob, new uint256[](1));
    }

    function _assertSettlementReplay() private {
        assertEq(globalRewards.unfundedSwapRewards(address(weth)), 0);
        _settle(type(uint256).max, new uint256[](0), 0);
    }

    function _mixedClaims(MixedSources memory s) private view returns (HookClaim[4] memory claims) {
        claims[0] = _hookClaim(address(swapFeeHook), NATIVE);
        claims[1] = _hookClaim(address(swapFeeHook), s.legacyWeth.currency);
        claims[2] = _hookClaim(address(generalHookV2), NATIVE);
        claims[3] = _hookClaim(address(_localBasketHook), s.basketWeth.currency);
    }

    function _mixedStateDigest(MixedSources memory s, uint256 position) private view returns (bytes32) {
        return keccak256(abi.encode(_rewardBook(), _mixedClaims(s), _pending(position), weth.balanceOf(bob)));
    }

    function _rewardBook() private view returns (RewardBook memory book) {
        address asset = address(weth);
        book.unfunded = globalRewards.unfundedSwapRewards(asset);
        book.funded = globalRewards.fundedGlobalRewards(asset);
        book.outstanding = globalRewards.outstandingGlobalRewardLiability(asset);
        book.reserved = custody.globalReservedByToken(asset);
        book.feesReserved = custody.reservedByAccount(custody.feeCustodyAccount(), asset);
        book.diamondWeth = weth.balanceOf(DIAMOND);
        book.diamondNative = DIAMOND.balance;
        book.wethSupply = weth.totalSupply();
        book.managerWeth = weth.balanceOf(address(poolManager));
        book.managerNative = address(poolManager).balance;
    }

    function _hookClaim(address hook, Currency currency) private view returns (HookClaim memory state) {
        state.pending = IStaticsSwapFeeHook(hook).pendingStakerRewards(currency);
        state.claim = poolManager.balanceOf(hook, currency.toId());
        assertEq(IStaticsSwapFeeHook(hook).claimLiability(currency), state.claim);
    }

    function _assertClaimDebit(address hook, Currency currency, HookClaim memory before, uint256 amount) private view {
        HookClaim memory afterSettlement = _hookClaim(hook, currency);
        assertEq(afterSettlement.pending, before.pending - amount);
        assertEq(afterSettlement.claim, before.claim - amount);
    }

    function _pending(uint256 position) private view returns (uint256) {
        return globalRewards.pendingRewards(position, _rewardAssets())[0];
    }

    function _claim(uint256 position, address recipient, uint256 minimum) private returns (uint256) {
        uint256[] memory minimums = new uint256[](1);
        minimums[0] = minimum;
        return globalRewards.claimRewards(position, _rewardAssets(), recipient, minimums)[0];
    }

    function _rewardAssets() private view returns (address[] memory assets) {
        assets = new address[](1);
        assets[0] = address(weth);
    }
}
