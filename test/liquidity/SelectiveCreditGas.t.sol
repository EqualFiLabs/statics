// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

/// @dev Direct Diamond calls with exact-transfer ERC-20s. Each gas delta
/// includes the call and return-data copy in its scripted warm storage state.
/// Write counts are Foundry's recorded entries for the tracked accounts.
contract SelectiveCreditGasTest is StaticsTestBase {
    struct Measurement {
        uint256 gasUsed;
        uint256 diamondWrites;
        uint256 tokenWrites;
        uint256 ledgerWrites;
        uint256 assetWrites;
    }

    uint256 private basketId;
    StaticsBasketToken private basketToken;
    address private rewardLedger;
    address[] private assets;
    uint256[] private bundle;
    uint256 private unrelatedLoans;

    function testGas4Assets() public {
        _matrix(4);
    }

    function testGas8Assets() public {
        _matrix(8);
    }

    function testGas12Assets() public {
        _matrix(12);
    }

    function testGas16Assets() public {
        _matrix(16);
    }

    function _matrix(uint256 count) private {
        _launch(count);
        uint256 noLoans = 0;
        for (uint256 stage; stage < 3; ++stage) {
            uint256 target = stage == 0 ? 0 : (stage == 1 ? 4 : 16);
            while (unrelatedLoans < target) {
                _open(_draw(_amounts(0.01 ether, false), false, 0));
                ++unrelatedLoans;
            }
            uint256 checkpoint = vm.snapshotState();
            if (stage == 0) noLoans = checkpoint;
            _benchmarkCommon();
            _benchmarkSelective();
            assertTrue(vm.revertToState(checkpoint));
        }
        assertTrue(vm.revertToState(noLoans));
        uint256 recoveryId = _open(_draw(_amounts(2 ether, false), false, 0));
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, assets[0]);
        _measureRecovery(recoveryId, "recover-after-impairment");
    }

    function _launch(uint256 count) private {
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.assets = new address[](count);
        params.bundleAmounts = new uint256[](count);
        params.ltvBps = 5000;
        params.recoveryPenaltyBps = 2000;
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](count);
        for (uint256 i; i < count; ++i) {
            MockERC20 asset = new MockERC20("Constituent", "C", 18);
            params.assets[i] = address(asset);
            params.bundleAmounts[i] = (i + 1) * 0.1 ether;
            pools[i] = IStaticsBasket.PoolLaunchParams(3000, 10, DEFAULT_LAUNCH_SQRT_PRICE, 0, false);
            asset.mint(alice, 1_000 ether);
            asset.mint(bob, 1_000 ether);
            vm.prank(alice);
            asset.approve(address(diamond), type(uint256).max);
            vm.prank(bob);
            asset.approve(address(diamond), type(uint256).max);
        }
        address token;
        (basketId, token) = baskets.createBasket{value: basketAdmin.creationFee()}(
            params, pools, new uint256[](count), block.timestamp
        );
        basketToken = StaticsBasketToken(token);
        rewardLedger = address(basketToken.rewardLedger());
        assets = params.assets;
        bundle = params.bundleAmounts;
        basketAdmin.setBasketDistributor(basketId, alice, true);
        bytes memory maximums = LibPackedAmounts.pack(baskets.quoteMint(basketId, 200 ether));
        vm.prank(alice);
        baskets.mint(basketId, 200 ether, alice, maximums);
        _stakeForConstituents();
        vm.warp(block.timestamp + 2 days);
        assertEq(basketToken.rewardLedger().effectiveEligibleShares(), 200 ether);
        assertTrue(globalRewards.canAccrueStakerRewards(assets[0]));
    }

    function _stakeForConstituents() private {
        stakingAsset.mint(bob, 2 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 2 ether);
        for (uint256 first; first < assets.length; first += 8) {
            uint256 remaining = assets.length - first;
            address[] memory selected = new address[](remaining < 8 ? remaining : 8);
            for (uint256 i; i < selected.length; ++i) {
                selected[i] = assets[first + i];
            }
            globalRewards.createAndStake(1 ether, bob, selected);
        }
        vm.stopPrank();
    }

    function _benchmarkCommon() private {
        uint256 loanId = _measureOrigin();
        _increase(loanId);
        _repay(loanId);
        uint256 recoveryId = _open(_draw(_amounts(2 ether, false), false, 0));
        _measureRecovery(recoveryId, "recover-all");

        uint256 receiver = basketToken.balanceOf(bob);
        _measure(alice, address(basketToken), abi.encodeCall(IERC20.transfer, (bob, 1 ether)), "transfer");
        assertEq(basketToken.balanceOf(bob), receiver + 1 ether);
    }

    function _measureOrigin() private returns (uint256 loanId) {
        uint256[] memory gross = _amounts(2 ether, false);
        IStaticsLending.Draw memory draw = _draw(gross, false, 0);
        uint256 priorFees = holderRewards.basketHolderRewardReserve(basketId, assets[0]);
        bytes memory result =
            _measure(alice, address(lending), abi.encodeCall(lending.borrow, (draw, alice)), "originate-all");
        uint256[] memory net;
        (loanId, net) = abi.decode(result, (uint256, uint256[]));
        assertEq(lending.loan(loanId).principals, gross);
        for (uint256 i; i < gross.length; ++i) {
            assertEq(net[i], gross[i] - gross[i] / 100);
        }
        assertGt(holderRewards.basketHolderRewardReserve(basketId, assets[0]), priorFees);
    }

    function _increase(uint256 loanId) private {
        IStaticsLending.Draw memory draw = _draw(_amounts(0.5 ether, false), true, loanId);
        uint40 maturity = lending.loan(loanId).maturity;
        bytes memory result =
            _measure(alice, address(lending), abi.encodeCall(lending.borrow, (draw, alice)), "increase-all");
        (uint256 updated,) = abi.decode(result, (uint256, uint256[]));
        assertEq(updated, loanId);
        assertEq(lending.loan(updated).maturity, maturity);
        assertEq(lending.loan(updated).principals, _amounts(2.5 ether, false));
    }

    function _extend(uint256 loanId) private {
        uint40 maturity = lending.loan(loanId).maturity;
        (, uint256[] memory amounts) = lending.quoteExtension(loanId);
        bytes memory result = _measure(
            alice,
            address(lending),
            abi.encodeCall(lending.extend, (loanId, LibPackedAmounts.pack(amounts))),
            "extend-all"
        );
        assertEq(abi.decode(result, (uint256[])), amounts);
        assertGt(lending.loan(loanId).maturity, maturity);
    }

    function _repay(uint256 loanId) private {
        bytes memory partialPayment = LibPackedAmounts.pack(_amounts(0.5 ether, false));
        _measure(bob, address(lending), abi.encodeCall(lending.repay, (loanId, partialPayment)), "repay-partial-all");
        uint256[] memory remaining = lending.loan(loanId).principals;
        assertEq(remaining, _amounts(2 ether, false));
        _extend(loanId);
        bytes memory payment = LibPackedAmounts.pack(remaining);
        _measure(bob, address(lending), abi.encodeCall(lending.repay, (loanId, payment)), "repay-full-all");
        _assertClosed(loanId);
    }

    function _measureRecovery(uint256 loanId, string memory label) private {
        IStaticsLending.RecoveryQuote memory quote = lending.quoteRecovery(loanId);
        uint256 supply = basketToken.totalSupply();
        assertGt(quote.burnShares, 0);
        vm.warp(quote.recoverableAt + 1);
        _measure(bob, address(lending), abi.encodeCall(lending.recover, (loanId)), label);
        assertEq(basketToken.totalSupply(), supply - quote.burnShares);
        _assertClosed(loanId);
    }

    function _assertClosed(uint256 loanId) private view {
        (bool exists,) = address(lending).staticcall(abi.encodeCall(lending.loan, (loanId)));
        assertFalse(exists);
    }

    function _benchmarkSelective() private {
        IStaticsLending.Draw memory draw = _draw(_amounts(2 ether, true), false, 0);
        bytes memory result =
            _measure(alice, address(lending), abi.encodeCall(lending.borrow, (draw, alice)), "originate-one");
        (uint256 first,) = abi.decode(result, (uint256, uint256[]));
        _measureRecovery(first, "recover-one");

        uint256[] memory gross = new uint256[](assets.length);
        gross[1] = bundle[1] * 3;
        draw = _draw(gross, false, 0);
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(alice, draw);
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(quote.releasedBackingUsed);
        uint256 second = _open(draw);
        _offsetAndClaim(second);
        _markAndSync();
    }

    function _offsetAndClaim(uint256 loanId) private {
        uint256[] memory amounts = new uint256[](assets.length);
        amounts[1] = bundle[1] / 4;
        bytes memory payment = LibPackedAmounts.pack(amounts);
        uint256 capturedBalance = IERC20(assets[1]).balanceOf(address(diamond));
        _measure(alice, address(lending), abi.encodeCall(lending.offset, (loanId, payment)), "offset-one");
        assertEq(lending.loan(loanId).principals[1], bundle[1] * 3 - amounts[1]);
        assertEq(IERC20(assets[1]).balanceOf(address(diamond)), capturedBalance);

        address claimed = assets[2];
        uint256 claim = bundle[2] / 4;
        uint256 available = IERC20(claimed).balanceOf(alice);
        bytes32 recovery = LibCustody.basketRecoveryAccount(basketId);
        uint256 reserved = custody.reservedByAccount(recovery, claimed);
        _measure(
            alice, address(lending), abi.encodeCall(lending.claimReleased, (basketId, claimed, claim)), "claim-one"
        );
        assertEq(IERC20(claimed).balanceOf(alice), available + claim);
        assertEq(custody.reservedByAccount(recovery, claimed), reserved - claim);
    }

    function _markAndSync() private {
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(basketId, assets[1]);
        uint256 recorded = basketToken.lockedBalanceOf(alice);
        uint256 required = lending.requiredCreditLock(basketId, alice);
        assertLt(required, recorded);
        _measure(bob, address(lending), abi.encodeCall(lending.syncCreditLock, (basketId, alice)), "sync-stale");
        assertEq(basketToken.lockedBalanceOf(alice), required);
    }

    function _open(IStaticsLending.Draw memory draw) private returns (uint256 loanId) {
        vm.prank(alice);
        (loanId,) = lending.borrow(draw, alice);
    }

    function _draw(uint256[] memory amounts, bool increase, uint256 loanId)
        private
        view
        returns (IStaticsLending.Draw memory)
    {
        return IStaticsLending.Draw(
            basketId, increase, loanId, LibPackedAmounts.pack(amounts), basketToken.balanceOf(alice), ""
        );
    }

    function _amounts(uint256 scaledShares, bool oneLeg) private view returns (uint256[] memory amounts) {
        amounts = new uint256[](assets.length);
        uint256 selected = oneLeg ? 1 : amounts.length;
        for (uint256 i; i < selected; ++i) {
            amounts[i] = bundle[i] * scaledShares / 1 ether;
        }
    }

    function _measure(address actor, address target, bytes memory callData, string memory label)
        private
        returns (bytes memory result)
    {
        vm.record();
        vm.prank(actor);
        uint256 openingGas = gasleft();
        bool success;
        (success, result) = target.call(callData);
        uint256 used = openingGas - gasleft();
        if (!success) {
            assembly ("memory-safe") {
                revert(add(result, 32), mload(result))
            }
        }
        Measurement memory value =
            Measurement(used, _writes(address(diamond)), _writes(address(basketToken)), _writes(rewardLedger), 0);
        for (uint256 i; i < assets.length; ++i) {
            value.assetWrites += _writes(assets[i]);
        }
        _report(label, value);
    }

    function _writes(address account) private returns (uint256) {
        (, bytes32[] memory writes) = vm.accesses(account);
        return writes.length;
    }

    function _report(string memory label, Measurement memory value) private {
        string memory row = string.concat(
            "credit-gas selective assets=",
            vm.toString(assets.length),
            " unrelated=",
            vm.toString(unrelatedLoans),
            " op=",
            label,
            " gas=",
            vm.toString(value.gasUsed)
        );
        emit log(string.concat(
                row,
                " diamond-writes=",
                vm.toString(value.diamondWrites),
                " share-writes=",
                vm.toString(value.tokenWrites),
                " reward-ledger-writes=",
                vm.toString(value.ledgerWrites),
                " constituent-writes=",
                vm.toString(value.assetWrites)
            ));
    }
}
