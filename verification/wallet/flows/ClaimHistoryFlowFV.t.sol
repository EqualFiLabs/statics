// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract ClaimHistoryFlowFV is StaticsTestBase {
    error TargetPayoutUnavailable();

    struct Fixture {
        uint256 id;
        address token;
        address[] constituents;
        IStaticsBasketRewardLedger ledger;
    }

    struct Custody {
        uint256 backing;
        uint256 reserve;
        uint256 physical;
        uint256 globallyReserved;
    }

    function test_MaskedClaimCarriesFractionsAtConfiguredPositions() public {
        vm.warp(100 hours);
        _maskedClaim(_openBasket(1));
        _maskedClaim(_openBasket(16));
    }

    function test_BeneficiaryBatchLimitLateFailureAndRetry() public {
        vm.warp(100 hours);
        Fixture memory f = _openBasket(2);
        address other = makeAddr("second batch beneficiary");
        address optedOut = makeAddr("opted-out beneficiary");
        address submitter = makeAddr("batch submitter");
        address[4] memory holders = [alice, other, optedOut, bob];
        for (uint256 i; i < holders.length; ++i) {
            _mint(f, holders[i], 2);
        }
        _reachMaturity(f);
        address asset = f.constituents[0];
        _fund(f.id, asset, 19);
        _mint(f, alice, 3);
        _reachMaturity(f);

        vm.prank(optedOut);
        holderRewards.setBasketHolderThirdPartyClaimsAllowed(false);
        address[] memory recipients = _recipientList(holders, submitter);
        _verifyBatchRollback(f, asset, recipients, holders, submitter);
        _verifyBatchRetry(f, asset, recipients, holders, submitter);
        _closeAndRouteDust(f, asset, holders);
    }

    function _maskedClaim(Fixture memory f) private {
        address third = makeAddr("other mask holder");
        _mint(f, alice, 2);
        _mint(f, bob, 3);
        _mint(f, third, 3);
        _reachMaturity(f);
        // Mint the sponsor's shares after the first cohort is due. Funding
        // immediately debits only the sponsor's immature shares.
        _mint(f, address(this), 20);
        IERC20(f.token).approve(address(diamond), 20);
        assertEq(holderRewards.fundBasketHolderRewards(f.id, f.token, 20), 20);
        uint256 count = f.constituents.length;
        for (uint256 i; i < count; ++i) {
            _fund(f.id, f.constituents[i], 7 + 4 * i);
        }
        _mint(f, alice, 2);
        _mint(f, bob, 2);
        _reachMaturity(f);

        uint32 mask = count == 1 ? 1 : uint32(1 | (1 << (count / 2 + 1)) | (1 << count));
        Custody[] memory opening = new Custody[](count);
        for (uint256 i; i < count; ++i) {
            opening[i] = _custody(f.id, f.constituents[i]);
        }
        vm.prank(alice);
        uint256[] memory payouts = holderRewards.claimBasketHolderRewards(f.id, mask);
        assertEq(payouts.length, count + 1);
        assertEq(payouts[0], 5);
        assertEq(IERC20(f.token).balanceOf(alice), 9);
        for (uint256 i; i < count; ++i) {
            _verifyPosition(f, i, mask, payouts[i + 1], opening[i]);
        }
        vm.prank(alice);
        payouts = holderRewards.claimBasketHolderRewards(f.id, mask);
        for (uint256 i; i < payouts.length; ++i) {
            assertEq(payouts[i], 0);
        }

        // This adds 4/12 to Alice's three-quarter unit on position one.
        // The five newly paid shares remain ineligible.
        assertEq(f.ledger.effectiveEligibleShares(), 12);
        _fund(f.id, f.constituents[0], 1);
        vm.prank(alice);
        payouts = holderRewards.claimBasketHolderRewards(f.id, 2);
        assertEq(payouts[1], 2);
        assertEq(IERC20(f.constituents[0]).balanceOf(alice), 2);
    }

    function _verifyPosition(Fixture memory f, uint256 i, uint32 mask, uint256 paid, Custody memory opening)
        private
        view
    {
        address asset = f.constituents[i];
        uint256 due = i + 1;
        uint256 expected = uint256(mask) & (1 << (i + 1)) == 0 ? 0 : due;
        assertEq(paid, expected);
        assertEq(f.ledger.earned(alice, asset), due - expected);
        assertEq(f.ledger.earned(bob, asset), (7 + 4 * i) * 3 / 8);
        assertEq(IERC20(asset).balanceOf(alice), expected);
        Custody memory afterClaim = _custody(f.id, asset);
        assertEq(afterClaim.backing, opening.backing);
        assertEq(afterClaim.physical + expected, opening.physical);
        assertEq(afterClaim.reserve + expected, opening.reserve);
        assertEq(afterClaim.globallyReserved + expected, opening.globallyReserved);
    }

    function _recipientList(address[4] memory holders, address submitter) private pure returns (address[] memory list) {
        list = new address[](20);
        list[0] = holders[0];
        list[1] = holders[1];
        for (uint256 i = 2; i < 19; ++i) {
            uint256 kind = i % 3;
            list[i] = kind == 0 ? holders[0] : kind == 1 ? holders[2] : submitter;
        }
        list[19] = holders[3];
    }

    function _verifyBatchRollback(
        Fixture memory f,
        address asset,
        address[] memory recipients,
        address[4] memory holders,
        address submitter
    ) private {
        bytes32 before = _batchState(f, asset, holders);
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.BasketHolderClaimBatchTooLarge.selector, 21, 20)
        );
        holderRewards.claimForMany(f.id, asset, new address[](21));
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.BasketHolderThirdPartyClaimsDisabled.selector, holders[2])
        );
        vm.prank(submitter);
        holderRewards.claimBasketHolderRewardFor(f.id, holders[2], asset);
        assertEq(_batchState(f, asset, holders), before);

        bytes memory failure = abi.encodeWithSelector(TargetPayoutUnavailable.selector);
        vm.mockCallRevert(asset, abi.encodeCall(IERC20.transfer, (holders[3], 4)), failure);
        // Both earlier payouts must be attempted before the late revert and
        // again on retry. Closing redemptions transfer different amounts.
        vm.expectCall(asset, abi.encodeCall(IERC20.transfer, (holders[0], 4)), 2);
        vm.expectCall(asset, abi.encodeCall(IERC20.transfer, (holders[1], 4)), 2);
        vm.expectRevert(failure);
        vm.prank(submitter);
        holderRewards.claimForMany(f.id, asset, recipients);
        assertEq(_batchState(f, asset, holders), before);
        vm.clearMockedCalls();
    }

    function _verifyBatchRetry(
        Fixture memory f,
        address asset,
        address[] memory recipients,
        address[4] memory holders,
        address submitter
    ) private {
        Custody memory opening = _custody(f.id, asset);
        vm.prank(submitter);
        assertEq(holderRewards.claimForMany(f.id, asset, recipients), 12);
        Custody memory afterClaim = _custody(f.id, asset);
        assertEq(afterClaim.backing, opening.backing);
        assertEq(afterClaim.reserve + 12, opening.reserve);
        assertEq(afterClaim.physical + 12, opening.physical);
        assertEq(afterClaim.globallyReserved + 12, opening.globallyReserved);
        for (uint256 i; i < holders.length; ++i) {
            assertEq(f.ledger.earned(holders[i], asset), i == 2 ? 4 : 0);
            assertEq(IERC20(asset).balanceOf(holders[i]), i == 2 ? 0 : 4);
        }
        assertEq(IERC20(asset).balanceOf(submitter), 0);
        assertFalse(holderRewards.basketHolderThirdPartyClaimsAllowed(holders[2]));
        vm.prank(submitter);
        assertEq(holderRewards.claimForMany(f.id, asset, recipients), 0);
    }

    function _closeAndRouteDust(Fixture memory f, address asset, address[4] memory holders) private {
        vm.prank(holders[2]);
        assertEq(holderRewards.claimBasketHolderRewards(f.id, 2)[1], 4);
        for (uint256 i; i < holders.length; ++i) {
            uint256 balance = IERC20(f.token).balanceOf(holders[i]);
            uint256[] memory minimum = baskets.quoteRedeem(f.id, balance);
            vm.prank(holders[i]);
            baskets.redeem(f.id, balance, holders[i], LibPackedAmounts.pack(minimum));
        }
        assertEq(f.ledger.effectiveEligibleShares(), 0);
        assertEq(f.ledger.treasuryDust(asset), 3);
        Custody memory before = _custody(f.id, asset);
        uint256 treasuryBefore = globalRewards.treasuryAccrued(asset);
        assertEq(holderRewards.claimForMany(f.id, asset, new address[](0)), 0);
        Custody memory afterClaim = _custody(f.id, asset);
        assertEq(afterClaim.reserve, 0);
        assertEq(afterClaim.physical, before.physical);
        assertEq(afterClaim.globallyReserved, before.globallyReserved);
        assertEq(globalRewards.treasuryAccrued(asset), treasuryBefore + 3);
    }

    function _batchState(Fixture memory f, address asset, address[4] memory holders)
        private
        view
        returns (bytes32 state)
    {
        uint256[4] memory index;
        (index[0], index[1], index[2], index[3]) = StaticsBasketRewardLedger(address(f.ledger)).rewardIndexState(asset);
        state = keccak256(
            abi.encode(index, _custody(f.id, asset), f.ledger.treasuryDust(asset), globalRewards.treasuryAccrued(asset))
        );
        for (uint256 i; i < holders.length; ++i) {
            state =
                keccak256(abi.encode(state, f.ledger.earned(holders[i], asset), IERC20(asset).balanceOf(holders[i])));
        }
    }

    function _openBasket(uint256 width) private returns (Fixture memory f) {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets = new address[](width);
        params.bundleAmounts = new uint256[](width);
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](width);
        for (uint256 i; i < width; ++i) {
            // The configured order is opposite the deployment order.
            params.assets[width - i - 1] = address(new MockERC20("Claim flow constituent", "CFC", 18));
            params.bundleAmounts[i] = 1 ether;
            pools[i] = IStaticsBasket.PoolLaunchParams(3000, 10, uint160(1 << 96), 0, false);
        }
        (f.id, f.token) = baskets.createBasket{value: basketAdmin.creationFee()}(
            params, pools, new uint256[](width), block.timestamp
        );
        f.constituents = params.assets;
        f.ledger = IStaticsBasketToken(f.token).rewardLedger();
    }

    function _mint(Fixture memory f, address holder, uint256 shares) private {
        uint256[] memory amounts = baskets.quoteMint(f.id, shares);
        for (uint256 i; i < f.constituents.length; ++i) {
            MockERC20 asset = MockERC20(f.constituents[i]);
            asset.mint(holder, amounts[i]);
            vm.prank(holder);
            asset.approve(address(diamond), amounts[i]);
        }
        vm.prank(holder);
        baskets.mint(f.id, shares, holder, LibPackedAmounts.pack(amounts));
    }

    function _fund(uint256 id, address asset, uint256 amount) private {
        MockERC20(asset).mint(address(this), amount);
        IERC20(asset).approve(address(diamond), amount);
        assertEq(holderRewards.fundBasketHolderRewards(id, asset, amount), amount);
    }

    function _reachMaturity(Fixture memory f) private {
        (,,, uint40 due) = f.ledger.walletEligibility(alice);
        assertGt(due, block.timestamp);
        vm.warp(due);
    }

    function _custody(uint256 id, address asset) private view returns (Custody memory state) {
        state.backing = baskets.vaultBalance(id, asset);
        state.reserve = holderRewards.basketHolderRewardReserve(id, asset);
        state.physical = IERC20(asset).balanceOf(address(diamond));
        state.globallyReserved = custody.globalReservedByToken(asset);
    }
}
