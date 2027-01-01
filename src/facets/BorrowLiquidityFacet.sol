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
        address asset;
        PoolKey key;
        int24 tickLower;
        int24 tickUpper;
        uint256 liquidity;
        uint256 basketAmount;
        uint256 assetAmount;
        uint256 deadline;
    }

    struct BorrowLiquidityRequest {
        uint256 basketId;
        uint256 sharesIn;
        address nftRecipient;
        address refundRecipient;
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
        address nftRecipient;
        address refundRecipient;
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
        uint256 basketId,
        uint256 sharesIn,
        LiquidityParams[] calldata pools,
        address lpRecipient
    ) external nonReentrant returns (uint256 loanId, uint256[] memory v4TokenIds) {
        if (lpRecipient == address(0) || lpRecipient == address(this)) revert InvalidRecipient();
        BorrowLiquidityRequest memory request = BorrowLiquidityRequest({
            basketId: basketId, sharesIn: sharesIn, nftRecipient: lpRecipient, refundRecipient: lpRecipient
        });
        return _borrowAndProvide(request, pools);
    }

    function _borrowAndProvide(BorrowLiquidityRequest memory request, LiquidityParams[] calldata pools)
        private
        returns (uint256 loanId, uint256[] memory v4TokenIds)
    {
        (
            LibBasket.Basket storage configured,
            LibBasketLiquidity.LiquidityStorage storage ls,
            PreparedBorrow memory prepared
        ) = _prepareBorrow(request.basketId, pools);
        uint256[] memory principals;
        (loanId, principals) = LibLoanOrigination.originate(
            LibLoanOrigination.OriginationRequest(
                request.basketId, request.sharesIn, msg.sender, request.refundRecipient, address(0)
            )
        );
        v4TokenIds = _settleBorrow(configured, ls, prepared, request, loanId, principals);
    }

    function _borrowSelectiveAndProvideLiquidity(
        IStaticsLending.Draw calldata draw,
        LiquidityParams[] calldata pools,
        address lpRecipient
    ) internal returns (uint256 loanId, uint256[] memory v4TokenIds) {
        if (lpRecipient == address(0) || lpRecipient == address(this)) revert InvalidRecipient();
        (
            LibBasket.Basket storage configured,
            LibBasketLiquidity.LiquidityStorage storage ls,
            PreparedBorrow memory prepared
        ) = _prepareBorrow(draw.basketId, pools);
        uint256[] memory net;
        (loanId, net) = LibLoanOrigination.originateSelective(
            draw, LibLoanOrigination.DrawRecipients(msg.sender, lpRecipient, address(0))
        );
        uint256 locked = IStaticsBasketToken(configured.token).lockedBalanceOf(msg.sender);
        BorrowLiquidityRequest memory request = BorrowLiquidityRequest(draw.basketId, locked, lpRecipient, lpRecipient);
        v4TokenIds = _settleBorrow(configured, ls, prepared, request, loanId, net);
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
        LibBasketLiquidity.LiquidityStorage storage ls,
        PreparedBorrow memory prepared,
        BorrowLiquidityRequest memory request,
        uint256 loanId,
        uint256[] memory proceeds
    ) private returns (uint256[] memory v4TokenIds) {
        LibBasketMint.MintQuote memory mintQuote = LibBasketMint.quote(
            configured, prepared.basketShares, IERC20(configured.token).totalSupply(), true
        );
        _verifyPrincipalCoverage(configured, proceeds, mintQuote.amountsIn, prepared.assetAmounts);
        configured = LibBasketMint.validateRetainedMint(request.basketId, prepared.basketShares, address(this));
        LibBasketMint.mintFromRetainedPrincipal(
            configured, request.basketId, prepared.basketShares, msg.sender, address(this), mintQuote
        );

        v4TokenIds = _provideLiquidity(_provisionContext(ls, configured, loanId, request), prepared.pools);
        _refundPrincipals(
            configured, request.basketId, proceeds, mintQuote.amountsIn, prepared.assetAmounts, request.refundRecipient
        );
        emit BorrowedLiquidityProvided(
            loanId,
            msg.sender,
            request.basketId,
            request.refundRecipient,
            request.sharesIn,
            prepared.basketShares,
            v4TokenIds
        );
    }

    function _verifyPrincipalCoverage(
        LibBasket.Basket storage configured,
        uint256[] memory principals,
        uint256[] memory mintInputs,
        uint256[] memory poolAssetAmounts
    ) private view {
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            uint256 required = mintInputs[i] + poolAssetAmounts[i];
            if (required > principals[i]) {
                revert InsufficientPrincipal(configured.assets[i], required, principals[i]);
            }
        }
    }

    function _provisionContext(
        LibBasketLiquidity.LiquidityStorage storage ls,
        LibBasket.Basket storage configured,
        uint256 loanId,
        BorrowLiquidityRequest memory request
    ) private view returns (ProvisionContext memory ctx) {
        ctx = ProvisionContext({
            manager: ls.manager,
            basketToken: configured.token,
            basketId: request.basketId,
            loanId: loanId,
            nftRecipient: request.nftRecipient,
            refundRecipient: request.refundRecipient,
            custodyAccount: LibCustody.basketAccount(request.basketId)
        });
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
        pool.asset = supplied.asset;
        pool.key = stored.key;
        pool.tickLower = supplied.tickLower;
        pool.tickUpper = supplied.tickUpper;
        pool.liquidity = supplied.liquidity;
        pool.deadline = supplied.deadline;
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

    function _provideLiquidity(ProvisionContext memory ctx, PreparedPool[] memory prepared)
        private
        returns (uint256[] memory tokenIds)
    {
        IStaticsLiquidityManager manager = IStaticsLiquidityManager(ctx.manager);
        uint256 length = prepared.length;
        tokenIds = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            tokenIds[i] = _mintLiquidityPosition(manager, ctx, prepared[i]);
        }
    }

    function _mintLiquidityPosition(
        IStaticsLiquidityManager manager,
        ProvisionContext memory ctx,
        PreparedPool memory plan
    ) private returns (uint256 tokenId) {
        LibBasketManagerSettlement.begin(plan.key, ctx.manager, ctx.refundRecipient);
        (, uint256 basketReceived) =
            LibCustody.pushUnreserved(ctx.basketToken, ctx.manager, plan.basketAmount, plan.basketAmount);
        (uint256 assetSpent, uint256 assetReceived) =
            LibCustody.pushReserved(ctx.custodyAccount, plan.asset, ctx.manager, plan.assetAmount, plan.assetAmount);
        _requireExactProceeds(plan.asset, plan.assetAmount, assetSpent, assetReceived);
        bool basketIsCurrency0 = Currency.unwrap(plan.key.currency0) == ctx.basketToken;
        IStaticsLiquidityManager.PositionRequest memory request = IStaticsLiquidityManager.PositionRequest({
            poolKey: plan.key,
            tickLower: plan.tickLower,
            tickUpper: plan.tickUpper,
            liquidity: plan.liquidity,
            amount0Limit: basketIsCurrency0 ? basketReceived : assetReceived,
            amount1Limit: basketIsCurrency0 ? assetReceived : basketReceived,
            deadline: plan.deadline
        });
        (IStaticsLiquidityManager.PositionMovement memory movement, uint256 refund0, uint256 refund1) =
            manager.mintUserPosition(request, ctx.nftRecipient, ctx.refundRecipient);
        LibBasketManagerSettlement.end();
        tokenId = movement.tokenId;
        emit BorrowedLiquidityPositionMinted(
            ctx.loanId,
            ctx.basketId,
            plan.asset,
            movement.tokenId,
            ctx.nftRecipient,
            plan.liquidity,
            movement.spent0,
            movement.spent1,
            refund0,
            refund1
        );
    }

    function _refundPrincipals(
        LibBasket.Basket storage configured,
        uint256 basketId,
        uint256[] memory principals,
        uint256[] memory mintInputs,
        uint256[] memory poolAssetAmounts,
        address receiver
    ) private {
        bytes32 custodyAccount = LibCustody.basketAccount(basketId);
        uint256 length = configured.assets.length;
        for (uint256 i; i < length; ++i) {
            uint256 refund = principals[i] - mintInputs[i] - poolAssetAmounts[i];
            if (refund != 0) {
                address asset = configured.assets[i];
                (uint256 spent, uint256 received) =
                    LibCustody.pushReserved(custodyAccount, asset, receiver, refund, refund);
                _requireExactProceeds(asset, refund, spent, received);
            }
        }
    }

    function _requireExactProceeds(address asset, uint256 expected, uint256 spent, uint256 received) private pure {
        if (spent != expected) revert IStaticsBasketErrors.InsufficientTransferReceived(asset, expected, spent);
        if (received != expected) revert IStaticsBasketErrors.InsufficientTransferReceived(asset, expected, received);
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
