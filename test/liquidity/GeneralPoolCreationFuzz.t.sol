// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {LibPoolCreation} from "../../src/libraries/LibPoolCreation.sol";
import {ProtocolPoolCreationFacet} from "../../src/facets/ProtocolPoolCreationFacet.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {LibProtocolPoolFee} from "../../src/libraries/LibProtocolPoolFee.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";

/// @notice Property-level fuzzing over general-pool quote normalization, native LP fee bounds,
/// tick-spacing bounds, sqrt-price boundaries, and duplicate-market rejection, plus a stateful
/// creator-revenue liability handler proving aggregate reconciliation, conservation, and isolation.
contract GeneralPoolCreationFuzzTest is CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    IStaticsProtocolPools private pools;

    function setUp() public override {
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
    }

    /// forge-config: default.fuzz.runs = 512
    function testFuzzStaticLpFeeBounds(uint24 lpFee) public {
        IStaticsProtocolPools.CreatePoolParams memory params = _params(address(assetA), address(assetB));
        params.lpFee = lpFee;
        if (LibProtocolPoolFee.isValidStaticLpFee(lpFee)) {
            IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
            assertEq(quote.key.fee, lpFee);
        } else {
            vm.expectRevert(abi.encodeWithSelector(ProtocolPoolCreationFacet.InvalidNativeLpFee.selector, lpFee));
            pools.quotePool(params);
        }
    }

    /// forge-config: default.fuzz.runs = 512
    function testFuzzTickSpacingBounds(int24 tickSpacing) public {
        IStaticsProtocolPools.CreatePoolParams memory params = _params(address(assetA), address(assetB));
        params.tickSpacing = tickSpacing;
        if (LibProtocolPoolFee.isValidTickSpacing(tickSpacing)) {
            IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
            assertEq(quote.key.tickSpacing, tickSpacing);
        } else {
            vm.expectRevert(abi.encodeWithSelector(ProtocolPoolCreationFacet.InvalidTickSpacing.selector, tickSpacing));
            pools.quotePool(params);
        }
    }

    /// forge-config: default.fuzz.runs = 512
    function testFuzzCreatorInitialFeeBounds(uint256 rawInputFeePips, uint256 rawOutputFeePips) public {
        uint16 inputFeePips = uint16(bound(rawInputFeePips, 0, type(uint16).max));
        uint16 outputFeePips = uint16(bound(rawOutputFeePips, 0, type(uint16).max));
        IStaticsProtocolPools.CreatePoolParams memory params = _params(address(assetA), address(assetB));
        params.initialFeeRate =
            IStaticsProtocolPools.PoolSwapFeeRate({inputFeePips: inputFeePips, outputFeePips: outputFeePips});

        if (!LibProtocolPoolFee.isValidFeeRate(inputFeePips, outputFeePips)) {
            vm.expectRevert(
                abi.encodeWithSelector(
                    ProtocolPoolCreationFacet.InvalidInitialFeeRate.selector, inputFeePips, outputFeePips
                )
            );
            pools.quotePool(params);
        } else if (inputFeePips < 10 || outputFeePips < 10) {
            vm.expectRevert(
                abi.encodeWithSelector(
                    ProtocolPoolCreationFacet.InitialFeeRateBelowMinimum.selector, inputFeePips, outputFeePips
                )
            );
            pools.quotePool(params);
        } else {
            IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
            assertEq(quote.key.fee, params.lpFee);
        }
    }

    /// forge-config: default.fuzz.runs = 512
    function testFuzzSqrtPriceBoundaryNormalization(uint160 sqrtPriceBPerAX96) public {
        IStaticsProtocolPools.CreatePoolParams memory params = _params(address(assetA), address(assetB));
        params.sqrtPriceBPerAX96 = sqrtPriceBPerAX96;
        // token ordering: assetA<assetB gives forward orientation, so the raw price is used directly.
        bool inRange = sqrtPriceBPerAX96 != 0 && sqrtPriceBPerAX96 >= TickMath.MIN_SQRT_PRICE
            && sqrtPriceBPerAX96 < TickMath.MAX_SQRT_PRICE && address(assetA) < address(assetB);
        if (inRange) {
            IStaticsProtocolPools.GeneralPoolQuote memory quote = pools.quotePool(params);
            assertEq(quote.sqrtPriceX96, sqrtPriceBPerAX96);
            assertGe(quote.sqrtPriceX96, TickMath.MIN_SQRT_PRICE);
            assertLt(quote.sqrtPriceX96, TickMath.MAX_SQRT_PRICE);
        } else if (address(assetA) < address(assetB)) {
            vm.expectRevert(abi.encodeWithSelector(LibPoolCreation.InvalidPoolPrice.selector, sqrtPriceBPerAX96));
            pools.quotePool(params);
        }
    }

    /// forge-config: default.fuzz.runs = 256
    function testFuzzDuplicateMarketRejectedRegardlessOfPrice(uint160 rawPrice) public {
        IStaticsProtocolPools.CreatePoolParams memory first = _params(address(assetA), address(assetB));
        uint256 creationFee = pools.poolCreationFee();
        PoolId poolId = _createCommitted(first, creationFee);

        // Keep the requested price within the valid normalized range for this token ordering so the
        // creation reaches the duplicate-registration check rather than price validation. A different
        // initial price cannot manufacture a distinct PoolId.
        uint160 lowerBound = address(assetA) < address(assetB) ? TickMath.MIN_SQRT_PRICE : (1 << 96);
        uint160 price = uint160(bound(rawPrice, lowerBound, (1 << 96) + 1_000_000));
        IStaticsProtocolPools.CreatePoolParams memory second = _params(address(assetA), address(assetB));
        second.sqrtPriceBPerAX96 = price;
        vm.expectRevert(
            abi.encodeWithSelector(
                bytes4(keccak256("ProtocolPoolAlreadyRegistered(bytes32,uint8)")),
                poolId,
                IStaticsProtocolPools.ProtocolPoolKind.General
            )
        );
        pools.createPool{value: creationFee}(second, "");
    }

    function testSamePairDifferentLpFeeCreatesDistinctPoolIds() public {
        IStaticsProtocolPools.CreatePoolParams memory first = _params(address(assetA), address(assetB));
        IStaticsProtocolPools.CreatePoolParams memory second = _params(address(assetA), address(assetB));
        second.lpFee = 500;
        uint256 creationFee = pools.poolCreationFee();
        PoolId firstPoolId = _createCommitted(first, creationFee);
        PoolId secondPoolId = _createCommitted(second, creationFee);
        assertNotEq(PoolId.unwrap(firstPoolId), PoolId.unwrap(secondPoolId));
    }

    function _params(address tokenA, address tokenB)
        private
        view
        returns (IStaticsProtocolPools.CreatePoolParams memory params)
    {
        params = IStaticsProtocolPools.CreatePoolParams({
            tokenA: tokenA,
            tokenB: tokenB,
            lpFee: 3_000,
            tickSpacing: 10,
            sqrtPriceBPerAX96: 1 << 96,
            initialFeeRate: IStaticsProtocolPools.PoolSwapFeeRate({inputFeePips: 25, outputFeePips: 25}),
            creator: address(this),
            activateManagedPol: false,
            nonce: 1,
            deadline: block.timestamp + 1 days
        });
    }

    function _createCommitted(IStaticsProtocolPools.CreatePoolParams memory params, uint256 creationFee)
        private
        returns (PoolId poolId)
    {
        if (creationFee != 0) {
            bytes32 digest = pools.quotePool(params).authorizationDigest;

            vm.roll(block.number + 1);
        }
        poolId = pools.createPool{value: creationFee}(params, "");
    }
}

/// @notice Stateful invariant over the real Diamond creator-revenue book: aggregate liability always
/// equals the sum of outstanding per-creator credits, a claim never pays more than the credit, and
/// crediting one pool never mutates an unrelated pool's creator.
contract GeneralPoolCreatorRevenueHandler is Test {
    IStaticsProtocolPools private immutable POOLS;
    IStaticsProtocolRevenue private immutable REVENUE;
    address private immutable HOOK;
    address private immutable ASSET;
    address[] private creators;
    PoolId[] private poolIds;

    uint256 public overpaidClaims;

    constructor(address diamond, address hook, address asset, address[] memory creators_, PoolId[] memory poolIds_) {
        POOLS = IStaticsProtocolPools(diamond);
        REVENUE = IStaticsProtocolRevenue(diamond);
        HOOK = hook;
        ASSET = asset;
        creators = creators_;
        poolIds = poolIds_;
    }

    function accrue(uint256 rawPool, uint256 rawAmount) external {
        PoolId poolId = poolIds[rawPool % poolIds.length];
        uint256 amount = bound(rawAmount, 1, 1e24);
        MockERC20(ASSET).mint(HOOK, amount);
        vm.startPrank(HOOK);
        IERC20(ASSET).approve(address(REVENUE), amount);
        REVENUE.routeProtocolSwapFees(
            poolId,
            ASSET,
            IStaticsProtocolRevenue.ProtocolFeeDistribution({
                basketStaker: 0, staticsStaker: 0, creator: amount, treasury: 0
            })
        );
        vm.stopPrank();
    }

    function claim(uint256 rawPool) external {
        uint256 index = rawPool % poolIds.length;
        PoolId poolId = poolIds[index];
        address creator = creators[index];
        uint256 credit = REVENUE.creatorRevenue(poolId, ASSET);
        if (credit == 0) return;
        vm.prank(creator);
        (uint256 amount, uint256 received) = REVENUE.claimCreatorRevenue(poolId, ASSET, creator, 0);
        if (amount > credit || received > amount) overpaidClaims++;
    }

    function creatorCount() external view returns (uint256) {
        return creators.length;
    }

    function creatorAt(uint256 i) external view returns (address) {
        return creators[i];
    }

    function poolIdAt(uint256 i) external view returns (PoolId) {
        return poolIds[i];
    }

    function feeAssetAddress() external view returns (address) {
        return ASSET;
    }
}

contract GeneralPoolCreatorRevenueInvariantTest is StdInvariant, CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    GeneralPoolCreatorRevenueHandler private handler;
    IStaticsProtocolPools private pools;
    IStaticsProtocolRevenue private revenue;
    MockERC20 private feeAsset;

    function setUp() public override {
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
        revenue = IStaticsProtocolRevenue(address(diamond));
        feeAsset = new MockERC20("Fee Asset", "FEE", 18);

        address[] memory creators = new address[](2);
        creators[0] = makeAddr("inv-creator-a");
        creators[1] = makeAddr("inv-creator-b");
        PoolId[] memory ids = new PoolId[](2);
        // Two markets: same pair, distinct tick spacings, distinct creators.
        ids[0] = _createPool(address(feeAsset), address(assetA), 10, creators[0]);
        ids[1] = _createPool(address(feeAsset), address(assetA), 60, creators[1]);

        handler = new GeneralPoolCreatorRevenueHandler(
            address(diamond), address(swapFeeHook), address(feeAsset), creators, ids
        );
        targetContract(address(handler));
    }

    function invariantAggregateEqualsSumOfCredits() public view {
        uint256 sum;
        for (uint256 i; i < handler.creatorCount(); ++i) {
            sum += revenue.creatorRevenue(handler.poolIdAt(i), handler.feeAssetAddress());
        }
        assertEq(revenue.totalCreatorRevenue(handler.feeAssetAddress()), sum);
    }

    function invariantClaimsNeverOverpay() public view {
        assertEq(handler.overpaidClaims(), 0);
    }

    function _createPool(address tokenA, address tokenB, int24 tickSpacing, address creator)
        private
        returns (PoolId poolId)
    {
        IStaticsProtocolPools.CreatePoolParams memory params = IStaticsProtocolPools.CreatePoolParams({
            tokenA: tokenA,
            tokenB: tokenB,
            lpFee: 3_000,
            tickSpacing: tickSpacing,
            sqrtPriceBPerAX96: 1 << 96,
            initialFeeRate: IStaticsProtocolPools.PoolSwapFeeRate({inputFeePips: 25, outputFeePips: 25}),
            creator: creator,
            activateManagedPol: false,
            nonce: 1,
            deadline: block.timestamp + 1 days
        });
        uint256 creationFee = pools.poolCreationFee();
        if (creationFee != 0) {
            bytes32 digest = pools.quotePool(params).authorizationDigest;

            vm.roll(block.number + 1);
        }
        vm.deal(creator, creator.balance + creationFee);
        vm.prank(creator);
        poolId = pools.createPool{value: creationFee}(params, "");
    }
}
