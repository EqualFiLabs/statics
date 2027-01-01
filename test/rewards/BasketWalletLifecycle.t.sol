// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {SelectiveCreditTestFacet, SelectiveCreditTestTools} from "../helpers/SelectiveCreditTestFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketStaging} from "../../src/interfaces/IStaticsBasketStaging.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsPosition} from "../../src/interfaces/IStaticsPosition.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {CanonicalPoolTestBase} from "../helpers/CanonicalPoolTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract BasketWalletLifecycleTest is CanonicalPoolTestBase {
    uint256 private constant BASKET_ASSET_COUNT = 16;
    uint256 private constant FEE_SHARES = 0.01 ether;
    uint256 private constant SWAP_SHARES = 0.025 ether;

    struct BasketFixture {
        uint256 id;
        address token;
        address[] assets;
        uint256[] bundleAmounts;
        PoolId pool;
    }

    struct AssetState {
        uint256 physical;
        uint256 globalReserve;
        uint256 backing;
        uint256 rewardReserve;
        uint256 treasuryAccrued;
        uint256 walletBalance;
    }

    address private immutable sponsor = makeAddr("reward sponsor");
    IStaticsProtocolPools private pools;

    function setUp() public override {
        super.setUp();
        pools = IStaticsProtocolPools(address(diamond));
    }

    function testWalletCanMintTradeExitAndClaimAllSeventeenRewardAssets() public {
        BasketFixture memory f = _launch();
        IStaticsPosition positions = IStaticsPosition(address(diamond));
        uint256 nextPosition = positions.nextPositionId();
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();

        _mintAndCheckReceipts(f, bob, 8 ether, false);
        assertEq(ledger.effectiveEligibleShares(), 0);
        _roundTrip(f, bob);
        _settleMarket(f, false);
        _redeemDuringWarmUp(f, ledger);
        (uint256 mature, uint256 pending,, uint40 maturity) = ledger.walletEligibility(bob);
        assertEq(mature, 0);
        assertEq(pending, IERC20(f.token).balanceOf(bob));
        vm.warp(maturity - 1);
        assertEq(ledger.effectiveEligibleShares(), 0);
        vm.warp(maturity);
        assertEq(ledger.effectiveEligibleShares(), pending);

        // The existing holder alone participates in the next mint and in the canonical hook fees.
        _mintAndCheckReceipts(f, sponsor, 2 ether, true);
        _roundTrip(f, sponsor);
        _settleMarket(f, true);
        _fundOwnToken(f);

        _redeemAndCheckReceipts(f, IERC20(f.token).balanceOf(bob), true);
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(IERC20(f.token).balanceOf(bob), 0);
        uint256 ownShares = _claimAllAfterExit(f);
        (mature, pending,, maturity) = ledger.walletEligibility(bob);
        assertEq(mature, 0);
        assertEq(pending, ownShares);
        assertGe(maturity, block.timestamp + 24 hours);
        assertEq(positions.nextPositionId(), nextPosition);
    }

    function testLockedSharesMatureAndRecoveryBurnConsumesPendingBeforeEarnedWeight() public {
        BasketFixture memory f = _launch();
        SelectiveCreditTestFacet credit = SelectiveCreditTestTools.install(address(diamond));
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(f.token).rewardLedger();
        _mintAndCheckReceipts(f, bob, 8 ether, false);
        (,,, uint40 maturity) = ledger.walletEligibility(bob);

        uint256[] memory gross = new uint256[](f.assets.length);
        gross[0] = 3.8 ether;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(f.id, false, 0, LibPackedAmounts.pack(gross), 4 ether, "");
        vm.prank(bob);
        (uint256 loanId,) = credit.borrowSelective(draw, bob);
        _assertCreditWarmup(f.token, ledger, maturity);

        vm.warp(credit.quoteSelectiveRecovery(loanId).recoverableAt + 1);
        _mintAndCheckReceipts(f, bob, 2 ether, true);
        uint256 prior = holderRewards.basketHolderEarned(f.id, bob, f.assets[1]);
        assertGt(prior, 0);
        credit.recoverSelective(loanId);
        (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(bob);
        assertEq(pending, 0);
        assertEq(eligible, 6.01 ether);
        assertEq(IERC20(f.token).balanceOf(bob), eligible);
        assertEq(holderRewards.basketHolderEarned(f.id, bob, f.assets[1]), prior);
        assertEq(IStaticsBasketToken(f.token).lockedBalanceOf(bob), 0);
    }

    function _assertCreditWarmup(address token, IStaticsBasketRewardLedger ledger, uint40 maturity) private {
        assertEq(ledger.effectiveEligibleShares(), 0);
        assertEq(IStaticsBasketToken(token).lockedBalanceOf(bob), 4 ether);
        (,,, uint40 afterLock) = ledger.walletEligibility(bob);
        assertEq(afterLock, maturity);
        vm.warp(maturity);
        assertEq(ledger.effectiveEligibleShares(), 8 ether);
    }

    function _launch() private returns (BasketFixture memory f) {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(FEE_SHARES, FEE_SHARES);
        f.assets = new address[](BASKET_ASSET_COUNT);
        f.bundleAmounts = new uint256[](BASKET_ASSET_COUNT);
        for (uint256 i; i < f.assets.length; ++i) {
            f.assets[i] = address(new MockERC20("Constituent", "C", 18));
            f.bundleAmounts[i] = (i + 1) * 1 ether;
        }
        params.assets = f.assets;
        params.bundleAmounts = f.bundleAmounts;
        (IStaticsBasket.PoolLaunchParams[] memory launch, uint256[] memory maximums) =
            _fundDefaultLaunch(f.assets, alice);
        IStaticsBasketStaging stages = IStaticsBasketStaging(address(diamond));
        uint256 creationFee = basketAdmin.creationFee();
        vm.startPrank(alice);
        (f.id, f.token) =
            stages.createBasketStaged{value: creationFee}(params, launch, maximums, block.timestamp, bytes32(0), 4);
        stages.continueBasketLaunch(f.id, launch, maximums, block.timestamp, 6);
        stages.continueBasketLaunch(f.id, launch, maximums, block.timestamp, 6);
        vm.stopPrank();
        f.pool = basketLiquidity.canonicalPool(f.id, f.assets[0]).poolId;
        assertEq(uint256(baskets.basketStatus(f.id)), uint256(IStaticsBasket.BasketStatus.Active));
    }

    function _mintAndCheckReceipts(BasketFixture memory f, address account, uint256 shares, bool eligibility) private {
        uint256[] memory quote = baskets.quoteMint(f.id, shares);
        AssetState[] memory before = new AssetState[](f.assets.length);
        for (uint256 i; i < f.assets.length; ++i) {
            MockERC20(f.assets[i]).mint(account, quote[i]);
            vm.prank(account);
            IERC20(f.assets[i]).approve(address(diamond), quote[i]);
            before[i] = _assetState(f, f.assets[i], account);
        }

        vm.prank(account);
        uint256[] memory received = baskets.mint(f.id, shares, account, LibPackedAmounts.pack(quote));
        for (uint256 i; i < f.assets.length; ++i) {
            AssetState memory afterMint = _assetState(f, f.assets[i], account);
            uint256 principal = (i + 1) * shares;
            uint256 feeAmount = (i + 1) * FEE_SHARES;
            assertEq(received[i], principal + feeAmount);
            assertEq(before[i].walletBalance - afterMint.walletBalance, received[i]);
            assertEq(afterMint.physical - before[i].physical, received[i]);
            assertEq(afterMint.globalReserve - before[i].globalReserve, received[i]);
            assertEq(afterMint.backing - before[i].backing, principal);
            assertEq(afterMint.rewardReserve - before[i].rewardReserve, eligibility ? feeAmount : 0);
            assertEq(afterMint.treasuryAccrued - before[i].treasuryAccrued, eligibility ? 0 : feeAmount);
        }
    }

    function _roundTrip(BasketFixture memory f, address trader) private {
        MockERC20(f.assets[0]).mint(trader, 1 ether);
        PoolKey memory key = pools.protocolPool(f.pool).key;
        bool buyZeroForOne = Currency.unwrap(key.currency0) != f.token;
        uint256 before = IERC20(f.token).balanceOf(trader);
        vm.startPrank(trader);
        IERC20(f.assets[0]).approve(address(v4Router), 1 ether);
        IERC20(f.token).approve(address(v4Router), SWAP_SHARES / 2);
        v4Router.swap(
            key,
            SwapParams(
                buyZeroForOne,
                int256(SWAP_SHARES),
                buyZeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
        uint256 afterBuy = IERC20(f.token).balanceOf(trader);
        assertGt(afterBuy, before);
        v4Router.swap(
            key,
            SwapParams(
                !buyZeroForOne,
                -int256(SWAP_SHARES / 2),
                buyZeroForOne ? TickMath.MAX_SQRT_PRICE - 1 : TickMath.MIN_SQRT_PRICE + 1
            )
        );
        vm.stopPrank();
        assertLt(IERC20(f.token).balanceOf(trader), afterBuy);
    }

    function _settleMarket(BasketFixture memory f, bool eligible) private {
        address[2] memory assets = [f.assets[0], f.token];
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            uint256 allocated = _localBasketHook.pendingFeeDistribution(f.pool, Currency.wrap(asset)).basketStaker;
            assertEq(allocated != 0, eligible);
            uint256 previousReserve = holderRewards.basketHolderRewardReserve(f.id, asset);
            pools.settleProtocolPoolRevenue(f.pool, asset);
            assertEq(holderRewards.basketHolderRewardReserve(f.id, asset), previousReserve + allocated);
        }
    }

    function _fundOwnToken(BasketFixture memory f) private {
        AssetState memory before = _assetState(f, f.token, sponsor);
        vm.startPrank(sponsor);
        IERC20(f.token).approve(address(diamond), 1 ether);
        uint256 received = holderRewards.fundBasketHolderRewards(f.id, f.token, 1 ether);
        vm.stopPrank();
        AssetState memory afterFunding = _assetState(f, f.token, sponsor);
        assertEq(received, 1 ether);
        assertEq(afterFunding.physical - before.physical, received);
        assertEq(afterFunding.globalReserve - before.globalReserve, received);
        assertEq(afterFunding.rewardReserve - before.rewardReserve, received);
        assertEq(before.walletBalance - afterFunding.walletBalance, received);
    }

    function _redeemDuringWarmUp(BasketFixture memory f, IStaticsBasketRewardLedger ledger) private {
        (, uint256 pendingBefore, uint40 startBefore, uint40 maturityBefore) = ledger.walletEligibility(bob);
        _redeemAndCheckReceipts(f, 1 ether, false);
        (uint256 mature, uint256 pending, uint40 start, uint40 maturity) = ledger.walletEligibility(bob);
        assertEq(mature, 0);
        assertEq(pendingBefore - pending, 1 ether);
        assertEq(start, startBefore);
        assertEq(maturity, maturityBefore);
        assertEq(holderRewards.basketHolderEarned(f.id, bob, f.token), 0);
        assertEq(ledger.effectiveEligibleShares(), 0);
    }

    function _redeemAndCheckReceipts(BasketFixture memory f, uint256 shares, bool fundedRewards) private {
        uint256[] memory minimums = baskets.quoteRedeem(f.id, shares);
        AssetState[] memory before = new AssetState[](f.assets.length);
        uint256[] memory earned = new uint256[](f.assets.length);
        for (uint256 i; i < f.assets.length; ++i) {
            before[i] = _assetState(f, f.assets[i], bob);
            earned[i] = holderRewards.basketHolderEarned(f.id, bob, f.assets[i]);
            assertEq(earned[i] != 0, fundedRewards);
        }

        vm.prank(bob);
        uint256[] memory received = baskets.redeem(f.id, shares, bob, LibPackedAmounts.pack(minimums));
        for (uint256 i; i < f.assets.length; ++i) {
            _assertRedeemedAsset(f, i, shares, received[i], before[i], earned[i]);
        }
    }

    function _assertRedeemedAsset(
        BasketFixture memory f,
        uint256 index,
        uint256 shares,
        uint256 received,
        AssetState memory before,
        uint256 earned
    ) private view {
        address asset = f.assets[index];
        AssetState memory afterExit = _assetState(f, asset, bob);
        uint256 principal = (index + 1) * shares;
        uint256 feeAmount = (index + 1) * FEE_SHARES;
        assertEq(received, principal - feeAmount);
        assertEq(afterExit.walletBalance - before.walletBalance, received);
        assertEq(before.physical - afterExit.physical, received);
        assertEq(before.globalReserve - afterExit.globalReserve, received);
        assertEq(before.backing - afterExit.backing, principal);
        uint256 dustRouted = before.rewardReserve - afterExit.rewardReserve;
        assertEq(afterExit.treasuryAccrued - before.treasuryAccrued, feeAmount + dustRouted);
        assertEq(holderRewards.basketHolderEarned(f.id, bob, asset), earned);
    }

    function _claimAllAfterExit(BasketFixture memory f) private returns (uint256) {
        uint256 count = f.assets.length + 1;
        AssetState[] memory before = new AssetState[](count);
        uint256[] memory earned = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            address asset = i == 0 ? f.token : f.assets[i - 1];
            before[i] = _assetState(f, asset, bob);
            earned[i] = holderRewards.basketHolderEarned(f.id, bob, asset);
            assertGt(earned[i], 0);
        }
        vm.startPrank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.InvalidBasketHolderRewardAssetMask.selector, uint32(0))
        );
        holderRewards.claimBasketHolderRewards(f.id, 0);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketHolderRewardsFacet.InvalidBasketHolderRewardAssetMask.selector, uint32(0x20001)
            )
        );
        holderRewards.claimBasketHolderRewards(f.id, 0x20001);
        uint256[] memory paid = holderRewards.claimBasketHolderRewards(f.id, 0x1ffff);
        vm.stopPrank();
        assertEq(paid, earned);
        for (uint256 i; i < count; ++i) {
            _assertPaid(f, i == 0 ? f.token : f.assets[i - 1], before[i], paid[i]);
        }
        return paid[0];
    }

    function _assertPaid(BasketFixture memory f, address asset, AssetState memory before, uint256 paid) private view {
        AssetState memory afterClaim = _assetState(f, asset, bob);
        assertEq(afterClaim.walletBalance - before.walletBalance, paid);
        assertEq(before.physical - afterClaim.physical, paid);
        assertEq(before.globalReserve - afterClaim.globalReserve, paid);
        assertEq(afterClaim.backing, before.backing);
        assertEq(afterClaim.rewardReserve, 0);
        assertEq(afterClaim.treasuryAccrued - before.treasuryAccrued, before.rewardReserve - paid);
        assertEq(holderRewards.basketHolderEarned(f.id, bob, asset), 0);
    }

    function _assetState(BasketFixture memory f, address asset, address account)
        private
        view
        returns (AssetState memory state)
    {
        state.physical = IERC20(asset).balanceOf(address(diamond));
        state.globalReserve = custody.globalReservedByToken(asset);
        state.backing = baskets.vaultBalance(f.id, asset);
        state.rewardReserve = holderRewards.basketHolderRewardReserve(f.id, asset);
        state.treasuryAccrued = globalRewards.treasuryAccrued(asset);
        state.walletBalance = IERC20(asset).balanceOf(account);
        assertGe(state.physical, state.globalReserve);
    }
}
