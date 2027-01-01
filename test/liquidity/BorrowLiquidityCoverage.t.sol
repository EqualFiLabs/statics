// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {IStaticsBasketLiquidity} from "../../src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsBorrowLiquidity} from "../../src/interfaces/IStaticsBorrowLiquidity.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {BorrowLiquidityFacet} from "../../src/facets/BorrowLiquidityFacet.sol";
import {LibBasketLiquidityMath} from "../../src/libraries/LibBasketLiquidityMath.sol";
import {LibGovernance} from "../../src/libraries/LibGovernance.sol";
import {BorrowLiquidityTestBase} from "../helpers/BorrowLiquidityTestBase.sol";

contract BorrowLiquidityCoverageTest is BorrowLiquidityTestBase {
    using StateLibrary for IPoolManager;

    function setUp() public override {
        super.setUp();
        _createReadyBasket(3);
    }

    function testPrincipalCoverageUsesSameAmountsForMintAndRefunds() public {
        IStaticsBorrowLiquidity.LiquidityParams[] memory pools = _poolParams(4 ether);
        pools[2].liquidity = 3 ether;
        (uint256 mintShares, uint256[] memory assetAmounts) = _poolAmounts(pools);
        IStaticsBorrowLiquidity.LiquidityParams memory first = pools[0];
        pools[0] = pools[2];
        pools[2] = first;

        IStaticsLending.BorrowQuote memory loan = lending.quoteBorrow(alice, _borrowLiquidityDraw(20 ether));
        uint256 supplyBefore = IERC20(basketToken).totalSupply();
        vm.prank(alice);
        (uint256 loanId,) = borrowLiquidity.borrowAndProvideLiquidity(_borrowLiquidityDraw(20 ether), pools, bob);
        uint256 finalSupply = supplyBefore + mintShares;
        assertEq(IERC20(basketToken).totalSupply(), finalSupply);
        assertEq(lending.loan(loanId).principals, loan.principals);
        for (uint256 i; i < basketAssets.length; ++i) {
            address asset = basketAssets[i];
            // The fixture uses a one-to-one bundle and a flat mint fee of 0.2 shares.
            uint256 refund = loan.net[i] - mintShares - 0.2 ether - assetAmounts[i];
            assertEq(IERC20(asset).balanceOf(bob), refund);
            assertEq(baskets.vaultBalance(basketId, asset) + loan.principals[i], finalSupply);
        }
        _assertManagerHasNoUserResidue();
    }

    function testInsufficientPrincipalPrecedesMintChecksAndRollsBackOrigination() public {
        IStaticsBorrowLiquidity.LiquidityParams[] memory pools = _poolParams(4 ether);
        (uint256 mintShares, uint256[] memory assetAmounts) = _poolAmounts(pools);
        IStaticsLending.BorrowQuote memory loan = lending.quoteBorrow(alice, _borrowLiquidityDraw(8 ether));
        uint256 required = mintShares + 0.2 ether + assetAmounts[0];
        assertGt(required, loan.net[0]);
        uint256 supplyBefore = IERC20(basketToken).totalSupply();
        uint256 nextTokenId = positionManagerContract.nextTokenId();

        governance.pause(LibGovernance.PAUSE_MINT);
        vm.expectRevert(
            abi.encodeWithSelector(
                BorrowLiquidityFacet.InsufficientPrincipal.selector, basketAssets[0], required, loan.net[0]
            )
        );
        vm.prank(alice);
        borrowLiquidity.borrowAndProvideLiquidity(_borrowLiquidityDraw(8 ether), pools, bob);

        assertEq(IERC20(basketToken).totalSupply(), supplyBefore);
        assertEq(positionManagerContract.nextTokenId(), nextTokenId);
        for (uint256 i; i < basketAssets.length; ++i) {
            assertEq(lending.outstandingPrincipal(basketId, basketAssets[i]), 0);
        }
    }

    function _poolAmounts(IStaticsBorrowLiquidity.LiquidityParams[] memory pools)
        private
        view
        returns (uint256 shares, uint256[] memory assetAmounts)
    {
        assetAmounts = new uint256[](pools.length);
        for (uint256 i; i < pools.length; ++i) {
            IStaticsBasketLiquidity.CanonicalPoolView memory pool =
                basketLiquidity.canonicalPool(basketId, pools[i].asset);
            (uint160 price,,,) = poolManager.getSlot0(pool.poolId);
            (uint256 amount0, uint256 amount1) = LibBasketLiquidityMath.rangeAmounts(
                price, pools[i].tickLower, pools[i].tickUpper, uint128(pools[i].liquidity)
            );
            bool basketIsCurrency0 = pool.currency0 == basketToken;
            shares += basketIsCurrency0 ? amount0 : amount1;
            assetAmounts[i] = basketIsCurrency0 ? amount1 : amount0;
        }
    }
}
