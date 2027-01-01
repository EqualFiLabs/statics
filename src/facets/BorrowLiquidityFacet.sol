// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsBasketToken} from "../interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../interfaces/IStaticsLending.sol";
import {IStaticsBasketErrors} from "../interfaces/IStaticsBasketErrors.sol";
import {IStaticsBorrowLiquidity} from "../interfaces/IStaticsBorrowLiquidity.sol";
import {IStaticsLiquidityManager} from "../interfaces/IStaticsLiquidityManager.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketLiquidity} from "../libraries/LibBasketLiquidity.sol";
import {LibBasketLiquidityMath} from "../libraries/LibBasketLiquidityMath.sol";
import {LibBasketMint} from "../libraries/LibBasketMint.sol";
import {LibCustody} from "../libraries/LibCustody.sol";
import {LibGovernance} from "../libraries/LibGovernance.sol";
import {LibLoanOrigination} from "../libraries/LibLoanOrigination.sol";
import {LibBasketManagerSettlement} from "../libraries/LibBasketManagerSettlement.sol";

contract BorrowLiquidityFacet is IStaticsBorrowLiquidity, ReentrancyGuard {
    using PoolIdLibrary for PoolKey;
    using StateLibrary for IPoolManager;

    struct PreparedPool {
        PoolKey key;
        uint256 basketAmount;
        uint256 assetAmount;
    }

    struct PreparedBorrow {
        PreparedPool[] pools;
        uint256[] assetAmounts;
        uint256 basketShares;
    }

    struct ProvisionContext {
        address manager;
        address basketToken;
        uint256 basketId;
        uint256 loanId;
        address recipient;
        bytes32 custodyAccount;
    }

    error InvalidRecipient();
    error InvalidPoolCount(uint256 provided, uint256 required);
    error DuplicatePoolAsset(address asset);
    error LiquidityManagerNotInstalled();
    error InvalidLiquidityParameters(address asset);
    error AmountCapExceeded(address token, uint256 required, uint256 maximum);
    error InsufficientPrincipal(address asset, uint256 required, uint256 available);

    function borrowAndProvideLiquidity(
        IStaticsLending.Draw calldata draw,
        LiquidityParams[] calldata pools,
        address lpRecipient
    ) external nonReentrant returns (uint256 loanId, uint256[] memory v4TokenIds) {
        if (lpRecipient == address(0) || lpRecipient == address(this)) revert InvalidRecipient();
        (
            LibBasket.Basket storage configured,
            LibBasketLiquidity.LiquidityStorage storage ls,
            PreparedBorrow memory prepared
        ) = _prepareBorrow(draw.basketId, pools);
        uint256[] memory net;
        (loanId, net) =
            LibLoanOrigination.originate(draw, LibLoanOrigination.DrawRecipients(msg.sender, lpRecipient, address(0)));
        ProvisionContext memory ctx = ProvisionContext(
            ls.manager, configured.token, draw.basketId, loanId, lpRecipient, LibCustody.basketAccount(draw.basketId)
        );
        v4TokenIds = _settleBorrow(configured, prepared, ctx, net, pools);
        LibBasket.enforceActive(configured, draw.basketId);
    }

    function _prepareBorrow(uint256 basketId, LiquidityParams[] calldata pools)
        private
        view
        returns (
            LibBasket.Basket storage configured,
            LibBasketLiquidity.LiquidityStorage storage ls,
            PreparedBorrow memory prepared
        )
    {
        if (LibGovernance.governanceStorage().pausedActions & LibGovernance.PAUSE_LIQUIDITY != 0) {
            revert IStaticsBasketErrors.ActionPaused(LibGovernance.PAUSE_LIQUIDITY);
        }
        configured = LibBasket.requireBasket(basketId);
        uint256 assetCount = configured.assets.length;
        if (pools.length != assetCount) revert InvalidPoolCount(pools.length, assetCount);
        ls = LibBasketLiquidity.liquidityStorage();
        if (!ls.managerInstalled) revert LiquidityManagerNotInstalled();
        prepared = _preparePools(ls, configured, basketId, pools);
    }

    function _settleBorrow(
        LibBasket.Basket storage configured,
        PreparedBorrow memory prepared,
        ProvisionContext memory ctx,
        uint256[] memory proceeds,
        LiquidityParams[] calldata pools
    ) private returns (uint256[] memory v4TokenIds) {
        LibBasketMint.MintQuote memory mintQuote = LibBasketMint.quote(
            configured, prepared.basketShares, IERC20(ctx.basketToken).totalSupply(), true
        );
        _deductRequiredProceeds(configured, proceeds, mintQuote.amountsIn, prepared.assetAmounts);
        LibBasketMint.validateRetainedMint(ctx.basketId, prepared.basketShares, address(this));
        LibBasketMint.mintFromRetainedPrincipal(
            configured, ctx.basketId, prepared.basketShares, msg.sender, address(this), mintQuote
        );

        v4TokenIds = _provideLiquidity(ctx, prepared.pools, pools);
        _refundPrincipals(configured, ctx, proceeds);
        emit BorrowedLiquidityProvided(
            ctx.loanId,
            msg.sender,
            ctx.basketId,
            ctx.recipient,
            IStaticsBasketToken(ctx.basketToken).lockedBalanceOf(msg.sender),
            prepared.basketShares,
            v4TokenIds
        );
    }

    function _deductRequiredProceeds(
        LibBasket.Basket storage configured,
        uint256[] memory principals,
        uint256[] memory mintInputs,
        uint256[] memory poolAssetAmounts
    ) private view {
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            uint256 required = mintInputs[i] + poolAssetAmounts[i];
            uint256 available = principals[i];
            if (required > available) revert InsufficientPrincipal(configured.assets[i], required, available);
            principals[i] = available - required;
        }
    }

    function _preparePools(
        LibBasketLiquidity.LiquidityStorage storage ls,
        LibBasket.Basket storage configured,
        uint256 basketId,
        LiquidityParams[] calldata pools
    ) private view returns (PreparedBorrow memory result) {
        uint256 length = pools.length;
        result.pools = new PreparedPool[](length);
        result.assetAmounts = new uint256[](length);
        uint256 seen = 0;

        for (uint256 i; i < length; ++i) {
            LiquidityParams calldata supplied = pools[i];
            uint256 assetIndex = LibBasket.assetIndex(configured, basketId, supplied.asset);
            uint256 assetBit = uint256(1) << assetIndex;
            if (seen & assetBit != 0) revert DuplicatePoolAsset(supplied.asset);
            seen |= assetBit;
            result.pools[i] = _preparePool(ls, configured, basketId, supplied);
            result.assetAmounts[assetIndex] = result.pools[i].assetAmount;
            result.basketShares += result.pools[i].basketAmount;
        }
    }

    function _preparePool(
        LibBasketLiquidity.LiquidityStorage storage ls,
        LibBasket.Basket storage configured,
        uint256 basketId,
        LiquidityParams calldata supplied
    ) private view returns (PreparedPool memory pool) {
        LibBasketLiquidity.CanonicalPool storage stored = ls.canonicalPools[basketId][supplied.asset];
        _validateRange(supplied, stored.key.tickSpacing);
        pool.key = stored.key;
        {
            (uint160 sqrtPriceX96,,,) = IPoolManager(ls.poolManager).getSlot0(stored.key.toId());
            (uint256 amount0, uint256 amount1) = LibBasketLiquidityMath.rangeAmounts(
                sqrtPriceX96, supplied.tickLower, supplied.tickUpper, uint128(supplied.liquidity)
            );
            if (amount0 > supplied.amount0Max) {
                revert AmountCapExceeded(Currency.unwrap(stored.key.currency0), amount0, supplied.amount0Max);
            }
            if (amount1 > supplied.amount1Max) {
                revert AmountCapExceeded(Currency.unwrap(stored.key.currency1), amount1, supplied.amount1Max);
            }
            bool basketIsCurrency0 = Currency.unwrap(stored.key.currency0) == configured.token;
            pool.basketAmount = basketIsCurrency0 ? amount0 : amount1;
            pool.assetAmount = basketIsCurrency0 ? amount1 : amount0;
        }
        if (pool.basketAmount == 0 || pool.assetAmount == 0) revert InvalidLiquidityParameters(supplied.asset);
    }

    function _provideLiquidity(
        ProvisionContext memory ctx,
        PreparedPool[] memory prepared,
        LiquidityParams[] calldata pools
    ) private returns (uint256[] memory tokenIds) {
        IStaticsLiquidityManager manager = IStaticsLiquidityManager(ctx.manager);
        uint256 length = prepared.length;
        tokenIds = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            tokenIds[i] = _mintLiquidityPosition(manager, ctx, prepared[i], pools[i]);
        }
    }

    function _mintLiquidityPosition(
        IStaticsLiquidityManager manager,
        ProvisionContext memory ctx,
        PreparedPool memory plan,
        LiquidityParams calldata supplied
    ) private returns (uint256 tokenId) {
        LibBasketManagerSettlement.begin(plan.key, ctx.manager, ctx.recipient);
        IStaticsLiquidityManager.PositionMovement memory movement;
        uint256 refund0;
        uint256 refund1;
        {
            (, uint256 basketReceived) =
                LibCustody.pushUnreserved(ctx.basketToken, ctx.manager, plan.basketAmount, plan.basketAmount);
            (uint256 assetSpent, uint256 assetReceived) = LibCustody.pushReserved(
                ctx.custodyAccount, supplied.asset, ctx.manager, plan.assetAmount, plan.assetAmount
            );
            _requireExactProceeds(supplied.asset, plan.assetAmount, assetSpent, assetReceived);
            bool basketIsCurrency0 = Currency.unwrap(plan.key.currency0) == ctx.basketToken;
            IStaticsLiquidityManager.PositionRequest memory request = IStaticsLiquidityManager.PositionRequest({
                poolKey: plan.key,
                tickLower: supplied.tickLower,
                tickUpper: supplied.tickUpper,
                liquidity: supplied.liquidity,
                amount0Limit: basketIsCurrency0 ? basketReceived : assetReceived,
                amount1Limit: basketIsCurrency0 ? assetReceived : basketReceived,
                deadline: supplied.deadline
            });
            (movement, refund0, refund1) = manager.mintUserPosition(request, ctx.recipient, ctx.recipient);
        }
        LibBasketManagerSettlement.end();
        tokenId = movement.tokenId;
        emit BorrowedLiquidityPositionMinted(
            ctx.loanId,
            ctx.basketId,
            supplied.asset,
            movement.tokenId,
            ctx.recipient,
            supplied.liquidity,
            movement.spent0,
            movement.spent1,
            refund0,
            refund1
        );
    }

    function _refundPrincipals(
        LibBasket.Basket storage configured,
        ProvisionContext memory ctx,
        uint256[] memory refunds
    ) private {
        for (uint256 i; i < refunds.length; ++i) {
            uint256 refund = refunds[i];
            if (refund != 0) {
                address asset = configured.assets[i];
                (uint256 spent, uint256 received) =
                    LibCustody.pushReserved(ctx.custodyAccount, asset, ctx.recipient, refund, refund);
                _requireExactProceeds(asset, refund, spent, received);
            }
        }
    }

    function _requireExactProceeds(address asset, uint256 expected, uint256 spent, uint256 received) private pure {
        uint256 observed = spent == expected ? received : spent;
        if (observed != expected) revert IStaticsBasketErrors.InsufficientTransferReceived(asset, expected, observed);
    }

    function _validateRange(LiquidityParams calldata supplied, int24 tickSpacing) private view {
        int24 minimumTick = TickMath.minUsableTick(tickSpacing);
        int24 maximumTick = TickMath.maxUsableTick(tickSpacing);
        if (
            supplied.liquidity == 0 || supplied.liquidity > type(uint128).max || supplied.deadline < block.timestamp
                || supplied.tickLower >= supplied.tickUpper || supplied.tickLower < minimumTick
                || supplied.tickUpper > maximumTick || supplied.tickLower % tickSpacing != 0
                || supplied.tickUpper % tickSpacing != 0
        ) revert InvalidLiquidityParameters(supplied.asset);
    }
}
