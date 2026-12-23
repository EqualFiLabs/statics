// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {BasketAdminFacet} from "../../src/facets/BasketAdminFacet.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {IStaticsBasketAdmin} from "../../src/interfaces/IStaticsBasketAdmin.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract BasketMintRedemptionFeesTest is StaticsTestBase {
    uint256 private constant FEE_SHARES = 0.1 ether + 1;
    uint256 private constant ASSET_A_FEE = 2 * FEE_SHARES;
    uint256 private constant ASSET_B_FEE = 5 * FEE_SHARES;
    uint256 private constant TRADE_SHARES = 1 ether;
    address private immutable trader = makeAddr("trader");
    address private immutable carol = makeAddr("carol");

    function testOnlyGovernanceCanConfigureTheExistingBasket() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        (uint256 otherId,) = _createDefaultBasket(0, 0);
        assertEq(basketAdmin.basketMintRedemptionStakerShareBps(basketId), 10_000);
        vm.prank(alice);
        vm.expectRevert();
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 8_000);
        vm.expectRevert(
            abi.encodeWithSelector(BasketAdminFacet.InvalidBasketMintRedemptionStakerShareBps.selector, 10_001)
        );
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 10_001);
        vm.expectRevert(abi.encodeWithSelector(LibBasket.BasketNotFound.selector, otherId + 1));
        basketAdmin.setBasketMintRedemptionStakerShareBps(otherId + 1, 1);
        vm.expectEmit(true, false, false, true, address(diamond));
        emit IStaticsBasketAdmin.BasketMintRedemptionStakerShareSet(basketId, 10_000, 0);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 0);
        assertEq(basketAdmin.basketMintRedemptionStakerShareBps(basketId), 0);
        assertEq(basketAdmin.basketMintRedemptionStakerShareBps(otherId), 10_000);
    }

    function testFuzzMintAndRedemptionShareTheSplitAndConserveEachAsset(uint16 input) public {
        uint16 share = uint16(bound(input, 0, 10_000));
        (uint256 basketId, address token) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, share);
        uint256 beforeA = globalRewards.treasuryAccrued(address(assetA));
        uint256 beforeB = globalRewards.treasuryAccrued(address(assetB));
        uint256 backingA = baskets.vaultBalance(basketId, address(assetA));
        uint256 backingB = baskets.vaultBalance(basketId, address(assetB));
        uint256 supply = IERC20(token).totalSupply();

        _mint(basketId);
        uint256 stakerA = ASSET_A_FEE * share / 10_000;
        uint256 stakerB = ASSET_B_FEE * share / 10_000;
        _assertRewards(alice, basketId, stakerA, stakerB);
        _redeem(basketId);
        _assertRewards(alice, basketId, 2 * stakerA, 2 * stakerB);

        assertEq(globalRewards.treasuryAccrued(address(assetA)) - beforeA, 2 * (ASSET_A_FEE - stakerA));
        assertEq(globalRewards.treasuryAccrued(address(assetB)) - beforeB, 2 * (ASSET_B_FEE - stakerB));
        assertEq(baskets.vaultBalance(basketId, address(assetA)), backingA);
        assertEq(baskets.vaultBalance(basketId, address(assetB)), backingB);
        assertEq(IERC20(token).totalSupply(), supply);

        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetA)), 2 * stakerA);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetB)), 2 * stakerB);
        vm.startPrank(alice);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetA)), 2 * stakerA);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetB)), 2 * stakerB);
        vm.stopPrank();
        assertEq(assetA.balanceOf(alice), 2 * stakerA);
        assertEq(assetB.balanceOf(alice), 2 * stakerB);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetA)), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetB)), 0);
    }

    function testPendingAndForeignHoldersCannotEarnAndSplitChangesAreProspective() public {
        (uint256 otherId,) = _createDefaultBasket(0, 0);
        _mintWallet(otherId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(address(assetA));
        _mint(basketId);
        _redeem(basketId);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, 2 * ASSET_A_FEE);
        _assertRewards(alice, basketId, 0, 0);
        _assertRewards(alice, otherId, 0, 0);

        vm.warp(block.timestamp + 25 hours);
        _mint(basketId);
        _assertRewards(alice, basketId, ASSET_A_FEE, ASSET_B_FEE);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 0);
        _redeem(basketId);
        _assertRewards(alice, basketId, ASSET_A_FEE, ASSET_B_FEE);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, 3 * ASSET_A_FEE);
        _assertRewards(alice, otherId, 0, 0);
    }

    function testFeesStartAtRoundedMaturityAfterWeightedTopUp() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        uint256 firstReceipt = 100 hours + 1;
        vm.warp(firstReceipt);
        _mintWallet(basketId, alice, 10 ether);

        vm.warp(firstReceipt + 2 hours);
        _mintWallet(basketId, alice, 10 ether);

        // The equal top-up shifts the effective start one hour, and the extra second rounds up.
        uint256 maturity = 126 hours;
        vm.warp(maturity - 1);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(address(assetA));
        _mint(basketId);
        _assertRewards(alice, basketId, 0, 0);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, ASSET_A_FEE);

        vm.warp(maturity);
        _mint(basketId);
        _assertRewards(alice, basketId, ASSET_A_FEE, ASSET_B_FEE);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, ASSET_A_FEE);
    }

    function testLastMatureHolderKeepsPriorRewardsAndPaysExitFeeToTreasury() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        _mint(basketId);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(address(assetA));

        _redeemWallet(basketId, alice, 10 ether);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - treasuryBefore, ASSET_A_FEE);
        _assertRewards(alice, basketId, ASSET_A_FEE, ASSET_B_FEE);
        vm.startPrank(alice);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetA)), ASSET_A_FEE);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetB)), ASSET_B_FEE);
        vm.stopPrank();
    }

    function testSeparateCohortsMaturingTogetherEarnTheSameNewFees() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        _mintWallet(basketId, bob, 10 ether);
        vm.warp(block.timestamp + 1 hours);
        _mintWallet(basketId, carol, 10 ether);
        _assertRewards(bob, basketId, 0, 0);
        _assertRewards(carol, basketId, 0, 0);
        uint256 originalBefore = holderRewards.basketHolderEarned(basketId, alice, address(assetA));

        vm.warp(block.timestamp + 25 hours);
        _mint(basketId);
        uint256 bobReward = holderRewards.basketHolderEarned(basketId, bob, address(assetA));
        uint256 carolReward = holderRewards.basketHolderEarned(basketId, carol, address(assetA));
        assertEq(bobReward, carolReward);
        assertApproxEqAbs(bobReward, ASSET_A_FEE / 3, 1);
        uint256 aliceIncrease = holderRewards.basketHolderEarned(basketId, alice, address(assetA)) - originalBefore;
        assertApproxEqAbs(aliceIncrease, bobReward, 1);
        vm.prank(carol);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetA)), carolReward);
    }

    function testRewardRestrictedConstituentFeeGoesToTreasury() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        IStaticsRewardPolicy(address(diamond)).addRewardRestriction(address(assetA));
        uint256 beforeA = globalRewards.treasuryAccrued(address(assetA));
        uint256 beforeB = globalRewards.treasuryAccrued(address(assetB));
        _mint(basketId);
        _redeem(basketId);
        assertEq(globalRewards.treasuryAccrued(address(assetA)) - beforeA, 2 * ASSET_A_FEE);
        assertEq(globalRewards.treasuryAccrued(address(assetB)), beforeB);
        _assertRewards(alice, basketId, 0, 2 * ASSET_B_FEE);
    }

    function testGlobalStakeDoesNotEarnPrimaryBasketFees() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        address[] memory assets = new address[](1);
        assets[0] = address(assetA);
        stakingAsset.mint(alice, 10 ether);
        vm.startPrank(alice);
        stakingAsset.approve(address(diamond), 10 ether);
        uint256 globalStake = globalRewards.createAndStake(10 ether, alice, assets);
        vm.stopPrank();
        vm.warp(block.timestamp + 25 hours);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 8_000);
        _mint(basketId);
        _redeem(basketId);
        assertEq(globalRewards.pendingRewards(globalStake, assets)[0], 0);
        _assertRewards(alice, basketId, 2 * (ASSET_A_FEE * 8 / 10), 2 * (ASSET_B_FEE * 8 / 10));
    }

    function testImpairedRedemptionPaysTheSplitOnlyForHealthyConstituents() public {
        (uint256 basketId,) = _createDefaultBasket(FEE_SHARES, FEE_SHARES);
        _mintWallet(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 5_000);
        _mint(basketId);

        IStaticsBasketImpairment impairment = IStaticsBasketImpairment(address(diamond));
        impairment.markBasketAssetImpaired(basketId, address(assetA));
        uint256 beforeA = globalRewards.treasuryAccrued(address(assetA));
        uint256 beforeB = globalRewards.treasuryAccrued(address(assetB));
        uint256[] memory outputs = impairment.quoteRedeemImpaired(basketId, TRADE_SHARES);
        vm.prank(trader);
        impairment.redeemImpaired(basketId, TRADE_SHARES, trader, LibPackedAmounts.pack(outputs));
        assertEq(globalRewards.treasuryAccrued(address(assetA)), beforeA);
        assertEq(globalRewards.treasuryAccrued(address(assetB)) - beforeB, ASSET_B_FEE - ASSET_B_FEE / 2);
        _assertRewards(alice, basketId, ASSET_A_FEE / 2, 2 * (ASSET_B_FEE / 2));
        vm.startPrank(alice);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetA)), ASSET_A_FEE / 2);
        assertEq(holderRewards.claimBasketHolderReward(basketId, address(assetB)), 2 * (ASSET_B_FEE / 2));
        vm.stopPrank();
    }

    function _mint(uint256 basketId) private {
        _mintWallet(basketId, trader, TRADE_SHARES);
    }

    function _redeem(uint256 basketId) private {
        _redeemWallet(basketId, trader, TRADE_SHARES);
    }

    function _mintWallet(uint256 basketId, address wallet, uint256 shares) private {
        uint256[] memory inputs = baskets.quoteMint(basketId, shares);
        _fundAndApprove(wallet, inputs[0], inputs[1]);
        vm.prank(wallet);
        baskets.mint(basketId, shares, wallet, LibPackedAmounts.pack(inputs));
    }

    function _redeemWallet(uint256 basketId, address wallet, uint256 shares) private {
        uint256[] memory outputs = baskets.quoteRedeem(basketId, shares);
        vm.prank(wallet);
        baskets.redeem(basketId, shares, wallet, LibPackedAmounts.pack(outputs));
    }

    function _assertRewards(address account, uint256 basketId, uint256 amountA, uint256 amountB) private view {
        assertEq(holderRewards.basketHolderEarned(basketId, account, address(assetA)), amountA);
        assertEq(holderRewards.basketHolderEarned(basketId, account, address(assetB)), amountB);
    }
}
