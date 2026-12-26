// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract BatchHistoryFV is StaticsTestBase {
    uint256 private basketId;
    address[3] private rewardAssets;
    IStaticsBasketRewardLedger private ledger;

    function test_batchHistoryAcrossWarmUpAndExit() public {
        _exercise(2);
    }

    function testFuzz_batchHistoryAcrossWarmUpAndExit(uint256 seed) public {
        _exercise(seed);
    }

    function _exercise(uint256 seed) private {
        _openBasket();
        _mintFor(alice, 4 ether);
        (uint256 mature, uint256 pending,, uint40 due) = ledger.walletEligibility(alice);
        assertEq(mature, 0);
        assertEq(pending, 4 ether);
        vm.warp(due);
        assertEq(ledger.effectiveEligibleShares(), 4 ether);

        _mintFor(bob, 8 ether);
        _fund(bob, 0, 2 ether);
        _fundConstituents(7 ether + (seed & 0xff), 11 ether + ((seed >> 8) & 0xff));

        vm.prank(alice);
        holderRewards.setBasketHolderThirdPartyClaimsAllowed(false);
        uint32 firstMask = uint32(3 + 2 * (seed % 3));
        uint256[3] memory first = _compare(alice, firstMask);
        assertEq(first[0], 2 ether);
        (mature, pending,, due) = ledger.walletEligibility(alice);
        assertEq(mature, 4 ether);
        assertEq(pending, first[0]);
        assertEq(ledger.effectiveEligibleShares(), 4 ether);
        assertFalse(holderRewards.basketHolderThirdPartyClaimsAllowed(alice));

        vm.warp(due - 1);
        assertEq(ledger.effectiveEligibleShares(), 4 ether);
        _fundConstituents(3 ether + ((seed >> 16) & 0xff), 5 ether + ((seed >> 24) & 0xff));
        uint256[3] memory warm = _compare(alice, 7);
        assertEq(warm[0], 0);
        assertGt(warm[1], 0);
        assertGt(warm[2], 0);
        _assertNoReplay(alice, 7);

        vm.warp(due);
        assertEq(ledger.effectiveEligibleShares(), 12 ether);
        _fundConstituents(13 ether + ((seed >> 32) & 0xff), 17 ether + ((seed >> 40) & 0xff));
        _compare(alice, uint32(1 + ((seed >> 48) % 7)));
        uint256[3] memory afterMaturity = _compare(bob, 7);
        assertGt(afterMaturity[1], 0);
        assertGt(afterMaturity[2], 0);

        // One more funding round creates credit carried through the full exits.
        _fundConstituents(19 ether + ((seed >> 56) & 0xff), 23 ether + ((seed >> 64) & 0xff));
        _exit(alice);
        _exit(bob);
        assertEq(ledger.effectiveEligibleShares(), 0);
        _compare(alice, 7);
        _compare(bob, 7);
        for (uint256 i; i < rewardAssets.length; ++i) {
            assertEq(holderRewards.basketHolderRewardReserve(basketId, rewardAssets[i]), 0);
        }
        assertFalse(holderRewards.basketHolderThirdPartyClaimsAllowed(alice));
    }

    function _openBasket() private {
        vm.warp(100 hours);
        address token;
        (basketId, token) = _createDefaultBasket(0, 0);
        rewardAssets = [token, address(assetA), address(assetB)];
        ledger = IStaticsBasketToken(token).rewardLedger();
        assetA.approve(address(diamond), type(uint256).max);
        assetB.approve(address(diamond), type(uint256).max);
    }

    function _mintFor(address holder, uint256 shares) private {
        uint256[] memory quote = baskets.quoteMint(basketId, shares);
        _fundAndApprove(holder, quote[0], quote[1]);
        vm.prank(holder);
        baskets.mint(basketId, shares, holder, LibPackedAmounts.pack(quote));
    }

    function _exit(address holder) private {
        uint256 shares = IERC20(rewardAssets[0]).balanceOf(holder);
        uint256[] memory quote = baskets.quoteRedeem(basketId, shares);
        vm.prank(holder);
        baskets.redeem(basketId, shares, holder, LibPackedAmounts.pack(quote));
        assertEq(IERC20(rewardAssets[0]).balanceOf(holder), 0);
    }

    function _fundConstituents(uint256 amountA, uint256 amountB) private {
        assetA.mint(address(this), amountA);
        assetB.mint(address(this), amountB);
        _fund(address(this), 1, amountA);
        _fund(address(this), 2, amountB);
    }

    function _fund(address funder, uint256 index, uint256 amount) private {
        address asset = rewardAssets[index];
        vm.startPrank(funder);
        IERC20(asset).approve(address(diamond), amount);
        assertEq(holderRewards.fundBasketHolderRewards(basketId, asset, amount), amount);
        vm.stopPrank();
    }

    function _compare(address account, uint32 mask) private returns (uint256[3] memory result) {
        uint256 checkpoint = vm.snapshotState();
        uint256[3] memory sequential = _claimOneAtATime(account, mask);
        bytes32 sequentialState = _state();
        assertTrue(vm.revertToStateAndDelete(checkpoint));

        uint256[3] memory earned;
        uint256[3] memory backing;
        for (uint256 i; i < rewardAssets.length; ++i) {
            earned[i] = ledger.earned(account, rewardAssets[i]);
            backing[i] = baskets.vaultBalance(basketId, rewardAssets[i]);
        }
        vm.prank(account);
        uint256[] memory batch = holderRewards.claimBasketHolderRewards(basketId, mask);
        assertEq(batch.length, rewardAssets.length);
        for (uint256 i; i < rewardAssets.length; ++i) {
            bool selected = (uint256(mask) & (1 << i)) != 0;
            assertEq(batch[i], sequential[i], "one-at-a-time payout");
            assertEq(batch[i], selected ? earned[i] : 0, "earned payout");
            assertEq(ledger.earned(account, rewardAssets[i]), selected ? 0 : earned[i], "remaining credit");
            assertEq(baskets.vaultBalance(basketId, rewardAssets[i]), backing[i], "backing changed");
            result[i] = batch[i];
        }
        assertEq(_state(), sequentialState, "one-at-a-time state");
    }

    function _claimOneAtATime(address account, uint32 mask) private returns (uint256[3] memory paid) {
        bool thirdParty = holderRewards.basketHolderThirdPartyClaimsAllowed(account);
        for (uint256 i; i < rewardAssets.length; ++i) {
            uint32 bit = uint32(1 << i);
            if (mask & bit == 0) continue;
            if (thirdParty) {
                paid[i] = holderRewards.claimBasketHolderRewardFor(basketId, account, rewardAssets[i]);
            } else {
                vm.prank(account);
                paid[i] = holderRewards.claimBasketHolderRewards(basketId, bit)[i];
            }
        }
    }

    function _assertNoReplay(address account, uint32 mask) private {
        vm.prank(account);
        uint256[] memory repeated = holderRewards.claimBasketHolderRewards(basketId, mask);
        for (uint256 i; i < repeated.length; ++i) {
            assertEq(repeated[i], 0, "repeated claim");
        }
    }

    function _state() private view returns (bytes32 state) {
        state = keccak256(abi.encode(ledger.effectiveEligibleShares(), _wallet(alice), _wallet(bob)));
        for (uint256 i; i < rewardAssets.length; ++i) {
            address asset = rewardAssets[i];
            uint256[4] memory index;
            (index[0], index[1], index[2], index[3]) =
                StaticsBasketRewardLedger(address(ledger)).rewardIndexState(asset);
            state = keccak256(abi.encode(state, index, _assetState(asset)));
        }
    }

    function _wallet(address account) private view returns (bytes32) {
        (uint256 mature, uint256 pending, uint40 start, uint40 due) = ledger.walletEligibility(account);
        return
            keccak256(
                abi.encode(mature, pending, start, due, holderRewards.basketHolderThirdPartyClaimsAllowed(account))
            );
    }

    function _assetState(address asset) private view returns (uint256[12] memory state) {
        state[0] = ledger.earned(alice, asset);
        state[1] = ledger.earned(bob, asset);
        state[2] = ledger.treasuryDust(asset);
        state[3] = IERC20(asset).balanceOf(alice);
        state[4] = IERC20(asset).balanceOf(bob);
        state[5] = IERC20(asset).balanceOf(address(diamond));
        state[6] = holderRewards.basketHolderRewardReserve(basketId, asset);
        state[7] = custody.globalReservedByToken(asset);
        state[8] = custody.reservedByAccount(custody.basketCustodyAccount(basketId), asset);
        state[9] = custody.reservedByAccount(custody.feeCustodyAccount(), asset);
        state[10] = baskets.vaultBalance(basketId, asset);
        state[11] = globalRewards.treasuryAccrued(asset);
    }
}
