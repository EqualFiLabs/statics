// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsRewardPolicy} from "../../src/interfaces/IStaticsRewardPolicy.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20, MockOutboundFeeERC20, MockReentrantERC20} from "../mocks/MockERC20.sol";

contract BasketHolderRewardsTest is StaticsTestBase {
    address private immutable submitter = makeAddr("third-party payout submitter");

    function testFundingCreditsMeasuredReceiptAndInexactPayoutPreservesCredit() public {
        MockOutboundFeeERC20 taxed = new MockOutboundFeeERC20();
        taxed.setTaxedSender(address(1));
        uint256 basketId = _basketWithConstituent(taxed);
        vm.warp(block.timestamp + 25 hours);
        taxed.setTaxedSender(bob);

        uint256 backing = baskets.vaultBalance(basketId, address(taxed));
        uint256 balance = taxed.balanceOf(address(diamond));
        assertEq(_fund(basketId, taxed, 100 ether), 99 ether);
        assertEq(taxed.balanceOf(address(diamond)) - balance, 99 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(taxed)), 99 ether);
        assertEq(holderRewards.basketHolderEarned(basketId, alice, address(taxed)), 99 ether);
        assertEq(_fund(basketId, assetA, 1 ether), 1 ether);

        taxed.setTaxedSender(address(diamond));
        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketHolderRewardsFacet.IncompatibleBasketHolderRewardPayout.selector,
                address(taxed),
                99 ether,
                98.01 ether
            )
        );
        holderRewards.claimBasketHolderRewards(basketId, 6);
        assertEq(holderRewards.basketHolderEarned(basketId, alice, address(taxed)), 99 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(taxed)), 99 ether);

        assertEq(holderRewards.basketHolderEarned(basketId, alice, address(assetA)), 1 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetA)), 1 ether);
        assertEq(assetA.balanceOf(alice), 0);

        vm.prank(alice);
        uint256[] memory paid = holderRewards.claimBasketHolderRewards(basketId, 2);
        assertEq(paid.length, 3);
        assertEq(paid[0], 0);
        assertEq(paid[1], 1 ether);
        assertEq(paid[2], 0);
        assertEq(holderRewards.basketHolderEarned(basketId, alice, address(taxed)), 99 ether);

        assertEq(_fund(basketId, assetA, 1 ether), 1 ether);
        taxed.setTaxedSender(address(1));
        vm.prank(alice);
        paid = holderRewards.claimBasketHolderRewards(basketId, 6);
        assertEq(paid[0], 0);
        assertEq(paid[1], 1 ether);
        assertEq(paid[2], 99 ether);
        assertEq(taxed.balanceOf(alice), 99 ether);
        assertEq(taxed.balanceOf(submitter), 0);
        assertEq(baskets.vaultBalance(basketId, address(taxed)), backing);
        assertEq(taxed.balanceOf(address(diamond)), balance);
    }

    function testFundingChecksAssetMembershipOnce() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintTo(basketId, alice, 1 ether);
        vm.warp(block.timestamp + 25 hours);

        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(token).rewardLedger();
        vm.expectCall(address(ledger), abi.encodeCall(IStaticsBasketRewardLedger.isRewardAsset, (address(assetA))), 1);
        assertEq(_fund(basketId, assetA, 1 ether), 1 ether);
        assertEq(ledger.earned(alice, address(assetA)), 1 ether);
    }

    function testRewardTokenCallbacksCannotReenterCustodyOrPayTwice() public {
        MockReentrantERC20 token = new MockReentrantERC20();
        uint256 basketId = _basketWithConstituent(token);
        vm.warp(block.timestamp + 25 hours);
        address asset = address(token);
        uint256 backing = baskets.vaultBalance(basketId, asset);

        bytes memory callback =
            abi.encodeCall(IStaticsBasketHolderRewards.claimBasketHolderRewardFor, (basketId, alice, asset));
        token.setCallback(bob, address(diamond), callback);
        assertEq(_fund(basketId, token, 3 ether), 3 ether);
        assertFalse(token.reentrySucceeded());
        assertEq(token.reentryResult(), abi.encodeWithSelector(ReentrancyGuard.ReentrancyGuardReentrantCall.selector));
        _fund(basketId, assetA, 2 ether);

        token.setCallback(address(diamond), address(diamond), callback);
        vm.prank(submitter);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, alice, asset), 3 ether);
        assertFalse(token.reentrySucceeded());
        assertEq(token.reentryResult(), abi.encodeWithSelector(ReentrancyGuard.ReentrancyGuardReentrantCall.selector));
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, alice, asset), 0);
        assertEq(token.balanceOf(alice), 3 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetA)), 2 ether);
        assertEq(holderRewards.basketHolderEarned(basketId, alice, address(assetA)), 2 ether);
        assertEq(baskets.vaultBalance(basketId, asset), backing);
    }

    function testRewardClaimPreservesCreditDuringCustodyShortfall() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintTo(basketId, alice, 1 ether);
        vm.warp(block.timestamp + 25 hours);
        _fund(basketId, assetA, 1 ether);

        address asset = address(assetA);
        uint256 reserved = custody.globalReservedByToken(asset);
        uint256 balance = assetA.balanceOf(address(diamond));
        // A negative token balance change outside transfer settlement can underback every local book.
        deal(asset, address(diamond), reserved - 1);
        vm.prank(alice);
        vm.expectPartialRevert(LibCustody.GlobalReservationShortfall.selector);
        holderRewards.claimBasketHolderRewards(basketId, 2);
        assertEq(holderRewards.basketHolderEarned(basketId, alice, asset), 1 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 1 ether);
        assertEq(custody.globalReservedByToken(asset), reserved);

        deal(asset, address(diamond), balance);
        vm.prank(alice);
        assertEq(holderRewards.claimBasketHolderRewards(basketId, 2)[1], 1 ether);
    }

    function testUnsupportedRestrictedAndPendingOnlyFundingAreAtomic() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintTo(basketId, alice, 1 ether);
        assetA.mint(bob, 1 ether);
        vm.prank(bob);
        assetA.approve(address(diamond), 1 ether);

        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketHolderRewardsFacet.BasketHolderRewardFundingUnavailable.selector, basketId, address(assetA)
            )
        );
        holderRewards.fundBasketHolderRewards(basketId, address(assetA), 1 ether);
        assertEq(assetA.balanceOf(bob), 1 ether);
        vm.warp(block.timestamp + 25 hours);

        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketHolderRewardsFacet.UnsupportedBasketHolderRewardAsset.selector, basketId, address(stakingAsset)
            )
        );
        holderRewards.fundBasketHolderRewards(basketId, address(stakingAsset), 1 ether);

        IStaticsRewardPolicy(address(diamond)).addRewardRestriction(address(assetA));
        vm.prank(bob);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketHolderRewardsFacet.BasketHolderRewardFundingUnavailable.selector, basketId, address(assetA)
            )
        );
        holderRewards.fundBasketHolderRewards(basketId, address(assetA), 1 ether);
        assertEq(assetA.balanceOf(bob), 1 ether);
        assertEq(assetA.allowance(bob, address(diamond)), 1 ether);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, address(assetA)), 0);
    }

    function testBatchesHonorLimitsDuplicatesAndWalletWidePreferences() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        address[] memory wallets = new address[](20);
        for (uint256 i; i < wallets.length; ++i) {
            wallets[i] = address(uint160(0x200 + i));
            _mintTo(basketId, wallets[i], 1 ether);
        }
        vm.warp(block.timestamp + 25 hours);
        _fund(basketId, assetA, 20 ether);
        address asset = address(assetA);

        vm.prank(submitter);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, wallets[0], asset), 1 ether);
        vm.prank(wallets[1]);
        holderRewards.setBasketHolderThirdPartyClaimsAllowed(false);
        vm.prank(submitter);
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.BasketHolderThirdPartyClaimsDisabled.selector, wallets[1])
        );
        holderRewards.claimBasketHolderRewardFor(basketId, wallets[1], asset);

        address[] memory oversized = new address[](21);
        oversized[0] = wallets[2];
        vm.prank(submitter);
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.BasketHolderClaimBatchTooLarge.selector, 21, 20)
        );
        holderRewards.claimForMany(basketId, asset, oversized);
        assertEq(assetA.balanceOf(wallets[2]), 0);
        assertEq(holderRewards.basketHolderEarned(basketId, wallets[2], asset), 1 ether);

        address[] memory single = new address[](1);
        single[0] = wallets[3];
        vm.prank(submitter);
        assertEq(holderRewards.claimForMany(basketId, asset, single), 1 ether);
        address lastWallet = wallets[19];
        wallets[19] = wallets[2];
        vm.prank(submitter);
        assertEq(holderRewards.claimForMany(basketId, asset, wallets), 16 ether);
        assertEq(assetA.balanceOf(wallets[2]), 1 ether);
        assertEq(assetA.balanceOf(wallets[1]), 0);
        assertEq(assetA.balanceOf(submitter), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 2 ether);
        assertEq(holderRewards.basketHolderEarned(basketId, lastWallet, asset), 1 ether);

        single[0] = wallets[1];
        vm.prank(submitter);
        assertEq(holderRewards.claimForMany(basketId, asset, single), 0);
        vm.prank(wallets[1]);
        assertEq(holderRewards.claimBasketHolderRewards(basketId, 2)[1], 1 ether);
        _fund(basketId, assetA, 20 ether);
        vm.prank(wallets[1]);
        holderRewards.setBasketHolderThirdPartyClaimsAllowed(true);
        vm.prank(submitter);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, wallets[1], asset), 1 ether);
        assertEq(assetA.balanceOf(wallets[1]), 2 ether);
    }

    function testBasketTokenPayoutUsesExactAuthorityAndIsPendingOnReceipt() public {
        (uint256 basketId, address token) = _createDefaultBasket(0, 0);
        _mintTo(basketId, alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);
        _mintTo(basketId, bob, 2 ether);

        vm.startPrank(bob);
        IERC20(token).approve(address(diamond), 2 ether);
        holderRewards.fundBasketHolderRewards(basketId, token, 2 ether);
        vm.stopPrank();
        assertEq(IERC20(token).balanceOf(bob), 0);
        vm.prank(submitter);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, alice, token), 2 ether);

        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(token).rewardLedger();
        (uint256 eligible, uint256 pending,, uint40 eligibleAt) = ledger.walletEligibility(alice);
        assertEq(eligible, 10 ether);
        assertEq(pending, 2 ether);
        assertGe(eligibleAt, block.timestamp + 24 hours);
        assertEq(IERC20(token).balanceOf(alice), 12 ether);
        assertEq(IERC20(token).balanceOf(submitter), 0);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, token), 0);
    }

    function testRepeatedDustSyncKeepsClaimsPayableAfterAllHoldersExit() public {
        (uint256 basketId,) = _createDefaultBasket(0, 0);
        _mintTo(basketId, alice, 1 ether);
        _mintTo(basketId, bob, 1 ether);
        vm.warp(block.timestamp + 25 hours);
        _fund(basketId, assetA, 3);
        _exit(basketId, alice, 1 ether);
        _exit(basketId, bob, 1 ether);

        address asset = address(assetA);
        uint256 beforeTreasury = globalRewards.treasuryAccrued(asset);
        assertEq(holderRewards.syncBasketHolderRewardDust(basketId, asset), 1);
        assertEq(holderRewards.syncBasketHolderRewardDust(basketId, asset), 0);
        assertEq(globalRewards.treasuryAccrued(asset) - beforeTreasury, 1);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 2);
        vm.prank(alice);
        assertEq(holderRewards.claimBasketHolderRewards(basketId, 2)[1], 1);
        vm.prank(submitter);
        assertEq(holderRewards.claimBasketHolderRewardFor(basketId, bob, asset), 1);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), 0);
    }

    function _fund(uint256 basketId, MockERC20 asset, uint256 amount) private returns (uint256 received) {
        asset.mint(bob, amount);
        vm.startPrank(bob);
        asset.approve(address(diamond), amount);
        received = holderRewards.fundBasketHolderRewards(basketId, address(asset), amount);
        vm.stopPrank();
    }

    function _mintTo(uint256 basketId, address receiver, uint256 shares) private {
        uint256[] memory inputs = baskets.quoteMint(basketId, shares);
        _fundAndApprove(alice, inputs[0], inputs[1]);
        vm.prank(alice);
        baskets.mint(basketId, shares, receiver, LibPackedAmounts.pack(inputs));
    }

    function _exit(uint256 basketId, address owner, uint256 shares) private {
        uint256[] memory outputs = baskets.quoteRedeem(basketId, shares);
        vm.prank(owner);
        baskets.redeem(basketId, shares, owner, LibPackedAmounts.pack(outputs));
    }

    function _basketWithConstituent(MockERC20 asset) private returns (uint256 basketId) {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets[1] = address(asset);
        uint256 fee = basketAdmin.creationFee();
        IStaticsBasket.PoolLaunchParams[] memory pools = _defaultPoolLaunchParams(2);
        for (uint256 i; i < pools.length; ++i) {
            pools[i].pairedAssetAmount = 0;
            pools[i].activateManagedPol = false;
        }
        vm.prank(alice);
        (basketId,) = baskets.createBasket{value: fee}(params, pools, new uint256[](2), block.timestamp);
        uint256[] memory inputs = baskets.quoteMint(basketId, 1 ether);
        assetA.mint(alice, inputs[0]);
        asset.mint(alice, inputs[1]);
        vm.startPrank(alice);
        assetA.approve(address(diamond), inputs[0]);
        asset.approve(address(diamond), inputs[1]);
        baskets.mint(basketId, 1 ether, alice, LibPackedAmounts.pack(inputs));
        vm.stopPrank();
    }
}
