// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsPosition} from "../../src/interfaces/IStaticsPosition.sol";
import {BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {BasketConversionBounds, BasketConversionStep} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract FullExitFV is BasketConversionTestBase {
    uint256 private constant ASSET_COUNT = 16;
    uint256 private constant FEE_PER_CONSTITUENT = 1e12;
    uint256 private constant TRADE_SHARES = 2 ether;

    struct BasketCustodySnapshot {
        uint256[] physical;
        uint256[] reserved;
        uint256[] backing;
        uint256[] rewards;
    }

    function _maxAssetFixture() private returns (Fixture memory f) {
        address[] memory assets = new address[](ASSET_COUNT);
        assets[0] = quoteToken;
        assets[1] = address(assetA);
        assets[2] = address(assetB);
        for (uint256 i = 3; i < assets.length; ++i) {
            assets[i] = address(new MockERC20("Constituent", "C", 18));
            _seedUnderlying(assets[i], quoteToken);
        }
        return _fixtureAssets(assets, quoteToken);
    }

    function _approveSecondWallet(address token) private {
        deal(quoteToken, bob, 100 ether);
        vm.startPrank(bob);
        IERC20(quoteToken).approve(address(conversionZap), 100 ether);
        IERC20(quoteToken).approve(address(conversionRouter), 100 ether);
        IERC20(token).approve(address(conversionZap), type(uint256).max);
        IERC20(token).approve(address(diamond), type(uint256).max);
        vm.stopPrank();
    }

    function _convert(Fixture memory f, address account, bool buying, bool viaRouter, uint256 shares) private {
        BasketConversionRequest memory request = _request(f, buying, false);
        if (!viaRouter) {
            vm.prank(account);
            if (buying) conversionZap.buy(f.poolId, shares, account, request);
            else conversionZap.sell(f.poolId, shares, account, request);
            return;
        }
        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] =
            _step(f.key, buying ? quoteToken : f.token, buying ? int256(shares) : -int256(shares), abi.encode(request));
        vm.prank(account);
        conversionRouter.execute(
            f.poolId,
            steps,
            buying ? 0 : shares,
            BasketConversionBounds(100 ether, buying ? 0 : 1, buying ? shares : 0, block.timestamp)
        );
    }

    function _assertConversionReceipt(Fixture memory f, address[] memory assets, bool buying, bool viaRouter) private {
        BasketCustodySnapshot memory before = _receipt(f.basketId, assets);
        uint256 balanceBefore = IERC20(f.token).balanceOf(bob);
        uint256 quoteBefore = IERC20(quoteToken).balanceOf(bob);
        _convert(f, bob, buying, viaRouter, TRADE_SHARES);
        BasketCustodySnapshot memory updated = _receipt(f.basketId, assets);
        uint256 balanceAfter = IERC20(f.token).balanceOf(bob);
        uint256 quoteAfter = IERC20(quoteToken).balanceOf(bob);
        assertEq(buying ? balanceAfter - balanceBefore : balanceBefore - balanceAfter, TRADE_SHARES);
        assertGt(buying ? quoteBefore - quoteAfter : quoteAfter - quoteBefore, 0);
        uint256 principal = TRADE_SHARES / 1_000;
        for (uint256 i; i < assets.length; ++i) {
            assertEq(updated.rewards[i] - before.rewards[i], FEE_PER_CONSTITUENT);
            if (buying) {
                assertEq(updated.backing[i] - before.backing[i], principal);
                assertEq(updated.physical[i] - before.physical[i], principal + FEE_PER_CONSTITUENT);
                assertEq(updated.reserved[i] - before.reserved[i], principal + FEE_PER_CONSTITUENT);
            } else {
                assertEq(before.backing[i] - updated.backing[i], principal);
                assertEq(before.physical[i] - updated.physical[i], principal - FEE_PER_CONSTITUENT);
                assertEq(before.reserved[i] - updated.reserved[i], principal - FEE_PER_CONSTITUENT);
            }
        }
    }

    function _receipt(uint256 basketId, address[] memory assets)
        private
        view
        returns (BasketCustodySnapshot memory state)
    {
        state.physical = new uint256[](assets.length);
        state.reserved = new uint256[](assets.length);
        state.backing = new uint256[](assets.length);
        state.rewards = new uint256[](assets.length);
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            state.physical[i] = IERC20(asset).balanceOf(address(diamond));
            state.reserved[i] = custody.globalReservedByToken(asset);
            state.backing[i] = baskets.vaultBalance(basketId, asset);
            state.rewards[i] = holderRewards.basketHolderRewardReserve(basketId, asset);
            assertGe(state.physical[i], state.reserved[i]);
        }
    }

    function test_claimEveryLegAfterRouterExit() public {
        _roundTrip(true);
    }

    function test_claimEveryLegAfterZapExit() public {
        _roundTrip(false);
    }

    function _roundTrip(bool router) private {
        Fixture memory f = _maxAssetFixture();
        address[] memory assets = baskets.basket(f.basketId).assets;
        assertEq(assets.length, 16);
        _trade(f, true, 10 ether, false, false);
        IStaticsBasketRewardLedger l = IStaticsBasketToken(f.token).rewardLedger();
        (,,, uint40 at) = l.walletEligibility(alice);
        vm.warp(at);
        _approveSecondWallet(f.token);
        _assertConversionReceipt(f, assets, true, !router);
        _assertConversionReceipt(f, assets, true, router);
        _assertConversionReceipt(f, assets, false, router);
        _assertConversionReceipt(f, assets, false, !router);
        assertEq(l.effectiveEligibleShares(), 10 ether);
        _convert(f, alice, false, router, 10 ether);
        assertEq(IERC20(f.token).totalSupply(), 0);
        assertEq(l.effectiveEligibleShares(), 0);
        for (uint256 i; i < 16; ++i) {
            _checkExit(f.basketId, assets[i]);
        }
    }

    function _checkExit(uint256 id, address a) private {
        uint256 prior = IERC20(a).balanceOf(alice);
        uint256 before = IERC20(a).balanceOf(address(diamond));
        uint256 reserved = custody.globalReservedByToken(a);
        uint256 q = 4 * FEE_PER_CONSTITUENT;
        assertEq(baskets.vaultBalance(id, a), 0);
        assertEq(custody.reservedByAccount(custody.basketCustodyAccount(id), a), 0);
        assertEq(holderRewards.basketHolderRewardReserve(id, a), q);
        assertEq(holderRewards.basketHolderEarned(id, alice, a), q);
        address[] memory accounts = new address[](3);
        accounts[0] = bob;
        accounts[1] = alice;
        accounts[2] = alice;
        assertEq(holderRewards.claimForMany(id, a, accounts), q);
        assertEq(holderRewards.claimBasketHolderRewardFor(id, alice, a), 0);
        assertEq(IERC20(a).balanceOf(alice), prior + q);
        assertEq(holderRewards.basketHolderRewardReserve(id, a), 0);
        assertEq(custody.globalReservedByToken(a) + q, reserved);
        assertEq(IERC20(a).balanceOf(address(diamond)) + q, before);
    }
}
