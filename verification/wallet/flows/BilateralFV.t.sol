// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {ModifyLiquidityParams, SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketMarkets} from "../../src/interfaces/IStaticsBasketMarkets.sol";
import {IStaticsBasketPreparation} from "../../src/interfaces/IStaticsBasketPreparation.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {IStaticsSwapFeeHook} from "../../src/interfaces/IStaticsSwapFeeHook.sol";
import {ProtocolRevenueFacet} from "../../src/facets/ProtocolRevenueFacet.sol";
import {ProtocolPolFacet} from "../../src/facets/ProtocolPolFacet.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

/// @dev Full Diamond launches, real V4 swaps and funded claims; no synthetic reward balances.
contract BilateralFV is CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    address private creator = makeAddr("market creator");
    uint256 private constant ACTIVATION_FEE = 0.025 ether;
    IStaticsProtocolPools private pools;
    IStaticsProtocolRevenue private revenue;
    IStaticsSwapFeeHook private hook;
    address[2] private tokens;
    PoolKey private key;
    PoolId private poolId;
    uint256 private globalPosition;

    function setUp() public override {
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
        revenue = IStaticsProtocolRevenue(address(diamond));
        hook = IStaticsSwapFeeHook(address(_localBasketHook));
        vm.deal(bob, 100 ether);
        vm.deal(creator, 100 ether);
        pools.setPoolCreationFee(1 ether);
        pools.setProtocolPolActivationFee(ACTIVATION_FEE);
    }

    function _market(bool basketZeroLow, uint256 flags) private {
        _launch(alice, true, true);
        _launch(bob, false, basketZeroLow);
        assertEq(tokens[0] < tokens[1], basketZeroLow);
        _fundAndApprove(alice, 1000 ether, 1000 ether);
        for (uint256 i; i < 2; ++i) {
            if (flags & (1 << i) != 0) _mintTradeShares(i);
        }
        vm.warp(block.timestamp + 25 hours);
        for (uint256 i; i < 2; ++i) {
            if (flags & (1 << i) == 0) _mintTradeShares(i);
        }
        key = PoolKey(
            Currency.wrap(basketZeroLow ? tokens[0] : tokens[1]),
            Currency.wrap(basketZeroLow ? tokens[1] : tokens[0]),
            3000,
            10,
            _localBasketHook
        );
        poolId = key.toId();
        IStaticsBasketMarkets.MarketParams memory params = IStaticsBasketMarkets.MarketParams(
            tokens[0], tokens[1], 3000, 10, 1 << 96, 1 ether, type(uint256).max, flags & 4 != 0
        );
        vm.expectEmit(true, true, true, true, address(diamond));
        emit IStaticsBasketMarkets.BasketMarketCreated(poolId, creator, address(hook), basketZeroLow ? 0 : 1);
        vm.prank(creator);
        PoolId created = IStaticsBasketMarkets(address(diamond))
        .createBasketMarket{value: 1 ether + (flags & 4 != 0 ? ACTIVATION_FEE : 0)}(
            params
        );
        assertEq(PoolId.unwrap(created), PoolId.unwrap(poolId));
        assertEq(pools.protocolPoolCreator(poolId), creator);
        assertEq(_localBasketHook.poolRegistration(poolId).creator, creator);
        vm.prank(alice);
        v4Router.modifyLiquidity(
            key,
            ModifyLiquidityParams(TickMath.minUsableTick(10), TickMath.maxUsableTick(10), int256(10 ether), bytes32(0))
        );
        IStaticsBasketSettlement settlement = IStaticsBasketSettlement(address(diamond));
        for (uint256 i; i < 2; ++i) {
            assertEq(settlement.canAccrueBasketCurrencyRewards(poolId, tokens[i], 1), flags & (1 << i) != 0);
        }
        assertFalse(settlement.canAccrueBasketCurrencyRewards(poolId, address(assetA), 1));
        assertFalse(settlement.canAccrueBasketCurrencyRewards(PoolId.wrap(bytes32(uint256(123))), tokens[0], 1));
    }

    function _mintTradeShares(uint256 basketId) private {
        uint256[] memory quote = baskets.quoteMint(basketId, 100 ether);
        vm.startPrank(alice);
        baskets.mint(basketId, 100 ether, alice, LibPackedAmounts.pack(quote));
        IERC20(tokens[basketId]).approve(address(v4Router), type(uint256).max);
        vm.stopPrank();
    }

    function _launch(address owner, bool first, bool basketZeroLow) private {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        IStaticsBasket.PoolLaunchParams[] memory launch = _defaultPoolLaunchParams(2);
        for (uint256 i; i < 2; ++i) {
            launch[i].pairedAssetAmount = 0;
            launch[i].activateManagedPol = false;
        }
        uint256[] memory maximums = new uint256[](2);
        uint256 fee = basketAdmin.creationFee();
        if (first) {
            vm.prank(owner);
            (uint256 id, address token) = baskets.createBasket{value: fee}(params, launch, maximums, type(uint256).max);
            assertEq(id, 0);
            tokens[0] = token;
        } else {
            IStaticsBasketPreparation prep = IStaticsBasketPreparation(address(diamond));
            bytes32 hash = prep.basketCreationConfigurationHash(params, launch, maximums, type(uint256).max);
            uint256 nonce;
            for (; nonce < 256; ++nonce) {
                (address predicted,) =
                    _localBasketFactory.predict(_localBasketFactory.preparedSaltFor(owner, hash, nonce));
                if ((tokens[0] < predicted) == basketZeroLow) break;
            }
            assertLt(nonce, 256);
            vm.startPrank(owner);
            (bytes32 preparation, uint256 id, address token) =
                prep.prepareBasketToken(params, launch, maximums, type(uint256).max, nonce);
            baskets.createBasketPrepared{value: fee}(params, launch, maximums, type(uint256).max, preparation);
            vm.stopPrank();
            assertEq(id, 1);
            tokens[1] = token;
        }
    }

    function _globalStake() private {
        stakingAsset.mint(bob, 10 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 10 ether);
        globalPosition = globalRewards.createAndStake(10 ether, bob, _rewardAssets());
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);
    }

    function _rewardAssets() private view returns (address[] memory assets) {
        assets = new address[](2);
        assets[0] = tokens[0];
        assets[1] = tokens[1];
    }

    function test_matrix0() public {
        _matrix(0);
    }

    function test_matrix1() public {
        _matrix(8);
    }

    function test_matrix2() public {
        _matrix(16);
    }

    function test_matrix3() public {
        _matrix(24);
    }

    function test_matrix4() public {
        _matrix(32);
    }

    function test_matrix5() public {
        _matrix(40);
    }

    function test_matrix6() public {
        _matrix(48);
    }

    function test_matrix7() public {
        _matrix(56);
    }

    function test_matrix8() public {
        _matrix(64);
    }

    function test_matrix9() public {
        _matrix(72);
    }

    function test_matrix10() public {
        _matrix(80);
    }

    function test_matrix11() public {
        _matrix(88);
    }

    function test_matrix12() public {
        _matrix(96);
    }

    function test_matrix13() public {
        _matrix(104);
    }

    function test_matrix14() public {
        _matrix(112);
    }

    function test_matrix15() public {
        _matrix(120);
    }

    function _matrix(uint256 start) internal {
        uint256 id = vm.snapshotState();
        uint256 executed;
        for (uint256 i = start; i < start + 8; ++i) {
            uint256 seed = (i & 31) | ((i >> 5) << 8) | (((i < 64) ? 0 : 2000) << 16);
            testFuzz_bilateralSettlement(seed);
            assertTrue(vm.revertToState(id));
            uint256 bit = uint256(1) << i;
            assert(bit != 0 && (executed & bit) == 0);
            executed |= bit;
        }
        emit log_named_bytes32("matrix coverage", bytes32(executed));
    }

    function testFuzz_bilateralSettlement(uint256 seed) public {
        _market((seed & 1) != 0, 3 | (seed & 4));
        if ((seed & 2) != 0) _globalStake();
        uint256 tipBps = (seed >> 16) % 2001;
        pools.setProtocolPoolMaintenanceConfig(IStaticsProtocolPools.ProtocolPoolMaintenanceConfig(uint16(tipBps)));
        for (uint256 i; i < 4; i++) {
            uint256 amount = 1e14 + uint256(keccak256(abi.encode(seed, i))) % 1e17;
            bool direction = i % 2 == 0;
            vm.prank(alice);
            v4Router.swap(
                key,
                SwapParams(
                    direction,
                    i < 2 ? -int256(amount) : int256(amount),
                    direction ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
                )
            );
        }
        uint256 first = (seed >> 8) % 2;
        if ((seed & 8) != 0) _leave(first);
        _settleOne(first, (seed & 8) == 0, tipBps);
        if ((seed & 16) != 0) vm.warp(block.timestamp + 25 hours);
        _settleOne(1 - first, true, tipBps);
    }

    function _leave(uint256 i) private {
        uint256 q = IERC20(tokens[i]).balanceOf(alice);
        vm.prank(alice);
        baskets.redeem(i, q, alice, LibPackedAmounts.zeros(2));
    }

    function _collateral(uint256 i) private view returns (bytes32) {
        bytes32 account = custody.basketCustodyAccount(i);
        return keccak256(
            abi.encode(
                baskets.vaultBalance(i, address(assetA)),
                baskets.vaultBalance(i, address(assetB)),
                custody.reservedByAccount(account, address(assetA)),
                custody.reservedByAccount(account, address(assetB)),
                IERC20(address(assetA)).balanceOf(address(diamond)),
                IERC20(address(assetB)).balanceOf(address(diamond))
            )
        );
    }

    function _other(uint256 i) private view returns (bytes32) {
        address y = tokens[1 - i];
        return keccak256(
            abi.encode(
                _collateral(1 - i),
                holderRewards.basketHolderRewardReserve(1 - i, y),
                hook.claimLiability(Currency.wrap(y)),
                custody.globalReservedByToken(y),
                IERC20(y).balanceOf(address(diamond))
            )
        );
    }

    function _settleOne(uint256 i, bool live, uint256 tipBps) private {
        address x = tokens[i];
        Currency c = Currency.wrap(x);
        bytes32 beforeState = keccak256(abi.encode(_collateral(i), _other(i)));
        IStaticsSwapFeeHook.FeeDistribution memory p = hook.pendingFeeDistribution(poolId, c);
        assertGt(p.basketStaker, 0);
        uint256 beforeTreasury = globalRewards.treasuryAccrued(x);
        uint256 keep = live ? p.basketStaker : 0;
        uint256 tip = _collect(x, p, tipBps);
        assertEq(holderRewards.basketHolderRewardReserve(i, x), keep);
        assertEq(globalRewards.treasuryAccrued(x) - beforeTreasury, p.treasury + p.basketStaker - keep - tip);
        assertEq(revenue.creatorRevenue(poolId, x), p.creator);
        (uint256 again, uint256 againTip) = pools.settleProtocolPoolRevenue(poolId, x);
        assertEq(again + againTip, 0);
        _pay(i, x, keep);
        assertEq(keccak256(abi.encode(_collateral(i), _other(i))), beforeState);
    }

    function _pay(uint256 i, address x, uint256 keep) private {
        uint256 earned = holderRewards.basketHolderEarned(i, alice, x);
        assertApproxEqAbs(earned, keep, 1);
        uint256 prior = IERC20(x).balanceOf(alice);
        vm.prank(bob);
        uint256 paid = holderRewards.claimBasketHolderRewardFor(i, alice, x);
        assertEq(paid, earned);
        assertEq(IERC20(x).balanceOf(alice) - prior, paid);
        assertEq(holderRewards.claimBasketHolderRewardFor(i, alice, x), 0);
        assertEq(holderRewards.basketHolderRewardReserve(i, x), keep - paid);
        assertGe(IERC20(x).balanceOf(address(diamond)), custody.globalReservedByToken(x));
    }

    function _collect(address x, IStaticsSwapFeeHook.FeeDistribution memory p, uint256 tipBps)
        private
        returns (uint256 tip)
    {
        Currency c = Currency.wrap(x);
        uint256 expected = p.creator + p.treasury + p.basketStaker + p.staticsStaker;
        uint256 other = hook.pendingProtocolPol(poolId, c) + hook.pendingStakerRewards(c);
        assertEq(poolManager.balanceOf(address(hook), uint160(x)), expected + other);
        assertEq(hook.claimLiability(c), expected + other);
        uint256 prev = IERC20(x).balanceOf(address(diamond));
        uint256 old = IERC20(x).balanceOf(bob);
        uint256 reserved = custody.globalReservedByToken(x);
        uint256 gross;
        vm.prank(bob);
        (gross, tip) = pools.settleProtocolPoolRevenue(poolId, x);
        assertEq(gross, expected);
        assertEq(tip, p.treasury * tipBps / 10000);
        assertEq(IERC20(x).balanceOf(bob) - old, tip);
        assertEq(IERC20(x).balanceOf(address(diamond)) - prev, gross - tip);
        assertEq(custody.globalReservedByToken(x) - reserved, gross - tip);
        assertEq(poolManager.balanceOf(address(hook), uint160(x)), other);
        assertEq(hook.claimLiability(c), other);
    }
}
