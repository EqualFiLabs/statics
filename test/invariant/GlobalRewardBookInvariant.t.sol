// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsGlobalRewards} from "../../src/interfaces/IStaticsGlobalRewards.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {MockFlashBorrower} from "../mocks/MockFlashBorrower.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract GlobalRewardBookHandler is Test {
    uint256 private constant FLASH_PRINCIPAL = 1 ether;

    IStaticsGlobalRewards private immutable rewards;
    IStaticsCustody private immutable custody;
    MockFlashBorrower private immutable borrower;
    address private immutable treasury;
    MockERC20[2] private tokens;
    address[2] private owners;
    uint256[2] public positions;
    uint256[2] private stakeBalance;
    uint256[2] private receipts;
    uint256[2] private roundingBudget;
    uint256[2] private treasuryFromFees;

    constructor(address diamond, address treasury_, MockERC20 stakingToken, MockERC20[2] memory tokens_) {
        rewards = IStaticsGlobalRewards(diamond);
        custody = IStaticsCustody(diamond);
        borrower = new MockFlashBorrower(diamond);
        treasury = treasury_;
        tokens = tokens_;
        owners = [makeAddr("global-staker-a"), makeAddr("global-staker-b")];
        stakeBalance = [uint256(2 ether), uint256(9 ether)];
        for (uint256 i; i < 2; ++i) {
            // Fixed flash liquidity. Each repayment adds only the measured fee to this balance.
            tokens[i].mint(diamond, FLASH_PRINCIPAL);
            stakingToken.mint(owners[i], 10_000 ether);
            vm.startPrank(owners[i]);
            stakingToken.approve(diamond, type(uint256).max);
            positions[i] = rewards.createAndStake(stakeBalance[i], owners[i], _asset(i));
            vm.stopPrank();
        }
    }

    function earn(uint256 tokenSeed, uint256 principalSeed) external {
        uint256 index = tokenSeed % 2;
        MockERC20 token = tokens[index];
        uint256 principal = bound(principalSeed, 1, FLASH_PRINCIPAL);
        // The fixture sets a five-basis-point fee. Fund only the amount specified by that policy.
        uint256 expectedFee = (principal * 5 + 9_999) / 10_000;
        uint256 heldBefore = token.balanceOf(address(rewards));
        uint256 eligiblePositions;
        for (uint256 i; i < 2; ++i) {
            if (rewards.rewardSelection(positions[i], address(token)).eligibleStake != 0) ++eligiblePositions;
        }
        token.mint(address(borrower), expectedFee);
        borrower.executeAsset(address(token), principal, "");
        uint256 received = token.balanceOf(address(rewards)) - heldBefore;
        assertEq(received, expectedFee, "flash fee received");
        assertEq(token.balanceOf(address(borrower)), 0, "flash repayment left borrower funds");
        receipts[index] += received;
        uint256 stakerShare = eligiblePositions == 0 ? 0 : received * 9_000 / 10_000;
        treasuryFromFees[index] += received - stakerShare;
        if (stakerShare != 0) roundingBudget[index] += 2 * eligiblePositions;
    }

    function topUp(uint256 ownerSeed, uint256 amountSeed) external {
        uint256 i = ownerSeed % 2;
        uint256 amount = bound(amountSeed, 1, 3 ether);
        vm.prank(owners[i]);
        rewards.stake(positions[i], amount);
        stakeBalance[i] += amount;
    }

    function unstake(uint256 ownerSeed, uint256 amountSeed) external {
        uint256 i = ownerSeed % 2;
        if (stakeBalance[i] == 0) return;
        _unstake(i, bound(amountSeed, 1, stakeBalance[i]));
    }

    function toggleSelection(uint256 ownerSeed, uint256 tokenSeed) external {
        uint256 i = ownerSeed % 2;
        uint256 index = tokenSeed % 2;
        if (stakeBalance[i] == 0) return;
        bool selected = rewards.isRewardAssetOptedIn(positions[i], address(tokens[index]));
        address[] memory assets = _asset(index);
        vm.prank(owners[i]);
        if (selected) rewards.optOutRewardAssets(positions[i], assets);
        else rewards.optInRewardAssets(positions[i], assets);
    }

    function advanceTime(uint256 secondsSeed) external {
        vm.warp(block.timestamp + bound(secondsSeed, 1, 25 hours));
    }

    function claim(uint256 ownerSeed, uint256 tokenSeed) external {
        _claim(ownerSeed % 2, tokenSeed % 2);
    }

    function distribute(uint256 tokenSeed) external {
        _distribute(tokenSeed % 2);
    }

    function assertBooks() public view {
        for (uint256 index; index < 2; ++index) {
            MockERC20 token = tokens[index];
            address asset = address(token);
            uint256 reserved = custody.reservedByAccount(custody.feeCustodyAccount(), asset);
            uint256 treasuryPending = rewards.treasuryAccrued(asset);
            uint256 treasuryPaid = token.balanceOf(treasury);
            uint256 claimantPaid = token.balanceOf(owners[0]) + token.balanceOf(owners[1]);
            uint256 pending = rewards.pendingRewards(positions[0], _asset(index))[0]
                + rewards.pendingRewards(positions[1], _asset(index))[0];

            assertEq(receipts[index], reserved + treasuryPaid + claimantPaid, "receipts, payouts and reservation");
            assertEq(custody.globalReservedByToken(asset), reserved, "isolated fee reservation");
            assertEq(token.balanceOf(address(rewards)), FLASH_PRINCIPAL + reserved, "physical fee custody");
            assertEq(rewards.outstandingGlobalRewardLiability(asset), reserved, "outstanding obligation");
            assertEq(rewards.fundedGlobalRewards(asset), reserved, "fully funded flash fees");
            assertEq(rewards.unfundedSwapRewards(asset), 0, "flash fees have no deferred funding");
            uint256 treasuryTotal = treasuryPending + treasuryPaid;
            assertGe(treasuryTotal, treasuryFromFees[index], "treasury fee plus routed dust");

            // Each accrual can lose less than one unit per eligible tranche and less than one
            // more at the shared index (aggregate stake < RAY throughout these runs).
            // The integer shortfall is at most the number of tranches, two per eligible NFT.
            assertLe(treasuryPending + pending, reserved, "pending rewards overbook custody");
            uint256 routedDust = treasuryTotal - treasuryFromFees[index];
            uint256 unassigned = reserved - treasuryPending - pending;
            assertLe(routedDust + unassigned, roundingBudget[index], "unexplained reward gap");
        }
    }

    function exitAndDrain() external {
        for (uint256 i; i < 2; ++i) {
            if (stakeBalance[i] != 0) _unstake(i, stakeBalance[i]);
        }
        for (uint256 index; index < 2; ++index) {
            address asset = address(tokens[index]);
            // The last exit routes the residual indexed reserve to the treasury.
            assertEq(
                custody.reservedByAccount(custody.feeCustodyAccount(), asset),
                rewards.treasuryAccrued(asset) + rewards.pendingRewards(positions[0], _asset(index))[0]
                    + rewards.pendingRewards(positions[1], _asset(index))[0],
                "exited book residual"
            );
            _claim(0, index);
            _claim(1, index);
            _distribute(index);
            assertEq(custody.globalReservedByToken(asset), 0, "fully drained book");
        }
        assertBooks();
    }

    function _unstake(uint256 ownerIndex, uint256 amount) private {
        vm.prank(owners[ownerIndex]);
        rewards.unstake(positions[ownerIndex], amount, owners[ownerIndex]);
        stakeBalance[ownerIndex] -= amount;
    }

    function _claim(uint256 ownerIndex, uint256 index) private {
        address[] memory assets = _asset(index);
        uint256 positionId = positions[ownerIndex];
        uint256 pending = rewards.pendingRewards(positionId, assets)[0];
        if (pending == 0) return;

        address owner = owners[ownerIndex];
        uint256 beforeBalance = tokens[index].balanceOf(owner);
        vm.prank(owner);
        uint256 paid = rewards.claimRewards(positionId, assets, owner, new uint256[](1))[0];
        assertEq(tokens[index].balanceOf(owner) - beforeBalance, pending, "claimant receipt");
        assertEq(paid, pending, "claim preview");
        assertEq(rewards.pendingRewards(positionId, assets)[0], 0, "claim clears position balance");
    }

    function _distribute(uint256 index) private {
        MockERC20 token = tokens[index];
        uint256 beforeBalance = token.balanceOf(treasury);
        uint256 pending = rewards.treasuryAccrued(address(token));
        assertEq(rewards.distributeTreasuryFees(address(token)), pending, "treasury reported payout");
        assertEq(token.balanceOf(treasury) - beforeBalance, pending, "treasury receipt");
        assertEq(rewards.treasuryAccrued(address(token)), 0, "treasury claim clears balance");
    }

    function _asset(uint256 index) private view returns (address[] memory assets) {
        assets = new address[](1);
        assets[0] = address(tokens[index]);
    }
}

contract GlobalRewardBookInvariantTest is StdInvariant, StaticsTestBase {
    GlobalRewardBookHandler private handler;

    function setUp() public override {
        super.setUp();
        flashLoans.setSingleAssetFlashFeeBps(5);
        handler = new GlobalRewardBookHandler(address(diamond), treasury, stakingAsset, [assetA, assetB]);

        bytes4[] memory actions = new bytes4[](7);
        actions[0] = handler.earn.selector;
        actions[1] = handler.topUp.selector;
        actions[2] = handler.unstake.selector;
        actions[3] = handler.toggleSelection.selector;
        actions[4] = handler.advanceTime.selector;
        actions[5] = handler.claim.selector;
        actions[6] = handler.distribute.selector;
        targetSelector(FuzzSelector(address(handler), actions));
        targetContract(address(handler));
    }

    /// forge-config: default.invariant.runs = 64
    /// forge-config: default.invariant.depth = 24
    /// forge-config: default.invariant.fail-on-revert = true
    function invariantReceiptsCoverPayoutsAndExactFeeCustody() external view {
        handler.assertBooks();
    }

    function afterInvariant() external {
        handler.exitAndDrain();
    }

    function testMatureTopUpAndOptOutRouteOnlyRoundingToTreasury() external {
        uint256 positionId = handler.positions(0);
        address[] memory assets = new address[](1);
        assets[0] = address(assetA);

        handler.topUp(0, 1 ether);
        handler.earn(0, 22_001);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 0);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 12);
        handler.assertBooks();

        handler.advanceTime(25 hours);
        handler.topUp(0, 2 ether);
        handler.earn(0, 22_001);
        handler.earn(1, 40_000);
        assertEq(globalRewards.rewardSelection(positionId, address(assetA)).eligibleStake, 3 ether);
        assertEq(globalRewards.rewardSelection(positionId, address(assetA)).pendingStake, 2 ether);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 9);
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 14);

        handler.toggleSelection(0, 0);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 9, "exit keeps earned fees");
        assertEq(globalRewards.treasuryAccrued(address(assetA)), 15, "last exit routes one unit of dust");
        handler.assertBooks();
        handler.toggleSelection(0, 0);
        handler.toggleSelection(1, 0);
        handler.advanceTime(25 hours);
        handler.earn(0, 280_000);
        assertEq(globalRewards.pendingRewards(positionId, assets)[0], 9 + 45);
        assertEq(globalRewards.pendingRewards(handler.positions(1), assets)[0], 81);
        handler.assertBooks();
        handler.exitAndDrain();
        assertEq(assetA.balanceOf(treasury), 29);
        assertEq(assetB.balanceOf(treasury), 2);
    }

    function _installLocalLiquidityIntegration() internal pure override returns (bool) {
        return false;
    }
}
