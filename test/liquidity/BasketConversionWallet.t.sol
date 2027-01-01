// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsPosition} from "../../src/interfaces/IStaticsPosition.sol";
import {BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {SelectiveCreditTestFacet, SelectiveCreditTestTools} from "../helpers/SelectiveCreditTestFacet.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {BasketConversionBounds, BasketConversionStep} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract BasketConversionWalletTest is BasketConversionTestBase {
    uint256 private constant ASSET_COUNT = 16;
    uint256 private constant FEE_PER_CONSTITUENT = 1e12;
    uint256 private constant TRADE_SHARES = 2 ether;

    struct BasketCustodySnapshot {
        uint256[] physical;
        uint256[] reserved;
        uint256[] backing;
        uint256[] rewards;
    }

    function testSixteenConstituentZapAndRouterBothChargeOneFeeAndSettleWalletBalances() public {
        Fixture memory f = _maxAssetFixture();
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        IStaticsPosition positions = IStaticsPosition(address(diamond));
        uint256 nextPosition = positions.nextPositionId();
        address[] memory assets = baskets.basket(f.basketId).assets;
        assertEq(assets.length, ASSET_COUNT);
        assertEq(f.routes[0].pools.length, 0);
        assertEq(f.routes[ASSET_COUNT - 1].pools.length, 1);

        _trade(f, true, 10 ether, false, false);
        (,,, uint40 maturity) = ledger.walletEligibility(alice);
        vm.warp(maturity);
        assertEq(ledger.effectiveEligibleShares(), 10 ether);

        _approveSecondWallet(f.token);
        _assertConversionReceipt(f, assets, true, false);
        _assertConversionReceipt(f, assets, true, true);
        (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(bob);
        assertEq(eligible, 0);
        assertEq(pending, 2 * TRADE_SHARES);

        _assertConversionReceipt(f, assets, false, true);
        _assertConversionReceipt(f, assets, false, false);
        assertEq(IERC20(f.token).balanceOf(bob), 0);
        assertEq(ledger.effectiveEligibleShares(), 10 ether);
        assertEq(positions.nextPositionId(), nextPosition);
        for (uint256 i; i < assets.length; ++i) {
            assertEq(holderRewards.basketHolderEarned(f.basketId, alice, assets[i]), 4 * FEE_PER_CONSTITUENT);
            assertEq(holderRewards.basketHolderEarned(f.basketId, bob, assets[i]), 0);
        }
        _assertBacking(f);
    }

    function testWalletCreditBlocksBothSellsAndFullExitPreservesPriorEarnings() public {
        Fixture memory f = _fixture(false);
        IStaticsBasketToken token = IStaticsBasketToken(f.token);
        IStaticsBasketRewardLedger ledger = token.rewardLedger();
        uint256 nextPosition = IStaticsPosition(address(diamond)).nextPositionId();
        _trade(f, true, 10 ether, false, false);
        (,,, uint40 maturity) = ledger.walletEligibility(alice);
        vm.warp(maturity);

        // Add real reserved credit through a later wallet's conversion, before credit locks any shares.
        _approveSecondWallet(f.token);
        _convert(f, bob, true, false, TRADE_SHARES);
        address asset = address(assetA);
        uint256 priorEarned = holderRewards.basketHolderEarned(f.basketId, alice, asset);
        assertEq(priorEarned, FEE_PER_CONSTITUENT);
        uint256 priorReserve = holderRewards.basketHolderRewardReserve(f.basketId, asset);
        assertEq(priorReserve, priorEarned);

        SelectiveCreditTestFacet credit = SelectiveCreditTestTools.install(address(diamond));
        uint256 loanId = _borrowSingleConstituent(credit, f.basketId);
        assertEq(ledger.effectiveEligibleShares(), 10 ether);

        // The 1% fee on 2e15 gross funds the same 9e12 units at the 45% holder share.
        uint256 creditReward = 9e12;
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, asset) - priorReserve, creditReward);
        uint256 earned = priorEarned + creditReward;
        assertEq(holderRewards.basketHolderEarned(f.basketId, alice, asset), earned);
        assertEq(holderRewards.basketHolderEarned(f.basketId, bob, asset), 0);

        _assertLockedSellsPreserveState(f, token);
        _repay(credit, loanId);
        _assertFullExitAndClaim(f, token, asset, earned);
        assertEq(IStaticsPosition(address(diamond)).nextPositionId(), nextPosition);
    }

    function _assertLockedSellsPreserveState(Fixture memory f, IStaticsBasketToken token) private {
        assertGt(token.lockedBalanceOf(alice), 0);
        uint256 spendable = token.spendableBalanceOf(alice);
        uint256 excessive = spendable + 1;
        bytes memory err = abi.encodeWithSelector(
            StaticsBasketToken.InsufficientSpendableBalance.selector, alice, excessive, spendable
        );
        bytes32 before = _walletAndCustody(f);
        vm.expectRevert(err);
        _convert(f, alice, false, false, excessive);
        assertEq(_walletAndCustody(f), before);
        vm.expectRevert(err);
        _convert(f, alice, false, true, excessive);
        assertEq(_walletAndCustody(f), before);
    }

    function _assertFullExitAndClaim(Fixture memory f, IStaticsBasketToken token, address asset, uint256 earned)
        private
    {
        assertEq(token.lockedBalanceOf(alice), 0);
        uint256 spendable = token.spendableBalanceOf(alice);
        assertEq(spendable, IERC20(f.token).balanceOf(alice));
        assertEq(holderRewards.basketHolderEarned(f.basketId, alice, asset), earned);
        _convert(f, alice, false, true, spendable);
        assertEq(IERC20(f.token).balanceOf(alice), 0);
        assertEq(token.rewardLedger().effectiveEligibleShares(), 0);
        assertEq(holderRewards.basketHolderEarned(f.basketId, alice, asset), earned);
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, asset), earned);
        assertEq(token.rewardLedger().treasuryDust(asset), 0);

        uint256 walletBefore = IERC20(asset).balanceOf(alice);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(asset);
        vm.prank(alice);
        assertEq(holderRewards.claimBasketHolderRewards(f.basketId, 2)[1], earned);
        assertEq(IERC20(asset).balanceOf(alice) - walletBefore, earned);
        assertEq(holderRewards.basketHolderEarned(f.basketId, alice, asset), 0);
        assertEq(globalRewards.treasuryAccrued(asset) - treasuryBefore, 0);
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, asset), 0);
        assertEq(token.rewardLedger().treasuryDust(asset), 0);
        _assertBacking(f);
    }

    function testLateBoundsRollBackActualWalletAndRewardReservationChanges() public {
        Fixture memory f = _fixture(true);
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        _trade(f, true, 10 ether, false, false);
        (,,, uint40 maturity) = ledger.walletEligibility(alice);
        vm.warp(maturity);

        _approveSecondWallet(f.token);
        _convert(f, bob, true, false, TRADE_SHARES);
        bytes32 before = _walletAndCustody(f);
        BasketConversionRequest memory buy = _request(f, true, false);
        buy.limit = 0;
        vm.prank(bob);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionZap.buy(f.poolId, TRADE_SHARES, bob, buy);
        assertEq(_walletAndCustody(f), before);

        BasketConversionStep[] memory steps = new BasketConversionStep[](1);
        steps[0] = _step(f.key, f.token, -int256(TRADE_SHARES), abi.encode(_request(f, false, false)));
        vm.prank(bob);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        conversionRouter.execute(
            f.poolId, steps, TRADE_SHARES, BasketConversionBounds(0, type(uint256).max, 0, block.timestamp)
        );
        assertEq(_walletAndCustody(f), before);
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

    function _borrowSingleConstituent(SelectiveCreditTestFacet credit, uint256 basketId) private returns (uint256 id) {
        uint256[] memory gross = new uint256[](2);
        gross[0] = 2e15;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), 3 ether, "");
        vm.prank(alice);
        (id,) = credit.borrowSelective(draw, alice);
        IStaticsLending.SelectiveLoanView memory loan = credit.selectiveLoan(id);
        assertEq(loan.borrower, alice);
        assertEq(loan.principals, gross);
    }

    function _repay(SelectiveCreditTestFacet credit, uint256 loanId) private {
        IStaticsLending.SelectiveLoanView memory loan = credit.selectiveLoan(loanId);
        assetA.mint(alice, 2e13);
        vm.startPrank(alice);
        assetA.approve(address(diamond), loan.principals[0]);
        credit.repaySelective(loanId, LibPackedAmounts.pack(loan.principals));
        vm.stopPrank();
    }

    function _walletAndCustody(Fixture memory f) private view returns (bytes32 state) {
        IStaticsBasketToken token = IStaticsBasketToken(f.token);
        IStaticsBasketRewardLedger ledger = token.rewardLedger();
        state = keccak256(abi.encode(_conversionBooks(f), ledger.effectiveEligibleShares()));
        state = keccak256(abi.encode(state, _walletState(f, token, ledger, alice), _walletState(f, token, ledger, bob)));
        address[] memory assets = baskets.basket(f.basketId).assets;
        state = keccak256(abi.encode(state, _receipt(f.basketId, assets)));
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            state = keccak256(
                abi.encode(
                    state,
                    lending.outstandingPrincipal(f.basketId, asset),
                    holderRewards.basketHolderEarned(f.basketId, alice, asset),
                    holderRewards.basketHolderEarned(f.basketId, bob, asset)
                )
            );
        }
    }

    function _walletState(
        Fixture memory f,
        IStaticsBasketToken token,
        IStaticsBasketRewardLedger ledger,
        address account
    ) private view returns (bytes32) {
        (uint256 mature, uint256 pending, uint40 pendingStart, uint40 maturity) = ledger.walletEligibility(account);
        return keccak256(
            abi.encode(
                IERC20(f.token).balanceOf(account),
                IERC20(quoteToken).balanceOf(account),
                token.lockedBalanceOf(account),
                mature,
                pending,
                pendingStart,
                maturity
            )
        );
    }
}
