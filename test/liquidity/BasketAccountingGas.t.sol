// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

abstract contract BasketAccountingGasTest is StaticsTestBase {
    uint256 private constant MINT_SHARES = 10 ether;
    uint256 private constant REDEEM_SHARES = 5 ether;
    uint256 private constant BORROW_SHARES = 10 ether;

    uint256 private basketId;
    address private basketToken;
    uint256 private existingLoanId;
    uint256 private existingMaturity;
    bytes private mintAmounts;
    bytes private redeemAmounts;
    bytes private extensionAmounts;

    function setUp() public override {
        super.setUp();
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0.2 ether, 0.1 ether);
        uint256 count = _constituentCount();
        params.assets = new address[](count);
        params.bundleAmounts = new uint256[](count);
        for (uint256 i; i < count; ++i) {
            params.assets[i] = address(new MockERC20("Constituent", "C", 18));
            params.bundleAmounts[i] = (i + 1) * 0.1 ether;
        }
        (basketId, basketToken) = _launchBasket(params, alice, basketAdmin.creationFee());
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 8_000);

        for (uint256 i; i < count; ++i) {
            MockERC20(params.assets[i]).mint(alice, 1_000 ether);
            vm.prank(alice);
            IERC20(params.assets[i]).approve(address(diamond), type(uint256).max);
        }
        bytes memory initialAmounts = LibPackedAmounts.pack(baskets.quoteMint(basketId, 50 ether));
        vm.prank(alice);
        baskets.mint(basketId, 50 ether, alice, initialAmounts);
        _stakeForConstituents(params.assets);
        vm.warp(block.timestamp + 25 hours);

        // Leave an existing tranche to measure extension in a fresh test call.
        (existingLoanId,) = _openCredit(basketId, BORROW_SHARES, alice, alice);
        existingMaturity = lending.loan(existingLoanId).maturity;
        (, uint256[] memory quotedExtension) = lending.quoteExtension(existingLoanId);
        mintAmounts = LibPackedAmounts.pack(baskets.quoteMint(basketId, MINT_SHARES));
        redeemAmounts = LibPackedAmounts.pack(baskets.quoteRedeem(basketId, REDEEM_SHARES));
        extensionAmounts = LibPackedAmounts.pack(quotedExtension);
    }

    function testGasWalletMint() public {
        IStaticsBasket target = baskets;
        uint256 id = basketId;
        bytes memory maximums = mintAmounts;
        address receiver = bob;
        vm.prank(alice);
        uint256 gasBefore = gasleft();
        uint256[] memory paid = target.mint(id, MINT_SHARES, receiver, maximums);
        uint256 used = gasBefore - gasleft();

        emit log_named_uint("wallet mint call gas", used);
        assertEq(paid, LibPackedAmounts.decodeMemory(maximums, _constituentCount()));
        assertEq(IERC20(basketToken).balanceOf(receiver), MINT_SHARES);
    }

    function testGasWalletRedeem() public {
        IStaticsBasket target = baskets;
        uint256 id = basketId;
        bytes memory minimums = redeemAmounts;
        address user = alice;
        vm.prank(user);
        uint256 gasBefore = gasleft();
        uint256[] memory received = target.redeem(id, REDEEM_SHARES, user, minimums);
        uint256 used = gasBefore - gasleft();

        emit log_named_uint("wallet redeem call gas", used);
        assertEq(received, LibPackedAmounts.decodeMemory(minimums, _constituentCount()));
    }

    function testGasWalletBorrow() public {
        IStaticsLending target = lending;
        IStaticsLending.Draw memory draw = _creditDraw(basketId, BORROW_SHARES);
        address receiver = bob;
        uint256[] memory net = target.quoteBorrow(alice, draw).net;
        vm.prank(alice);
        uint256 gasBefore = gasleft();
        (uint256 loanId, uint256[] memory principals) = target.borrow(draw, receiver);
        uint256 used = gasBefore - gasleft();

        emit log_named_uint("wallet borrow call gas", used);
        assertEq(principals, net);
        assertEq(target.loan(loanId).borrower, alice);
    }

    function testGasWalletExtend() public {
        IStaticsLending target = lending;
        uint256 loanId = existingLoanId;
        bytes memory gross = extensionAmounts;
        vm.prank(alice);
        uint256 gasBefore = gasleft();
        uint256[] memory received = target.extend(loanId, gross);
        uint256 used = gasBefore - gasleft();

        emit log_named_uint("wallet extend call gas", used);
        assertEq(received, LibPackedAmounts.decodeMemory(gross, _constituentCount()));
        assertGt(target.loan(loanId).maturity, existingMaturity);
    }

    function _stakeForConstituents(address[] memory assets) private {
        // Two positions also cover the full sixteen-asset case within the default selection cap.
        uint256 batchSize = 8;
        stakingAsset.mint(bob, 2 ether);
        vm.startPrank(bob);
        stakingAsset.approve(address(diamond), 2 ether);
        for (uint256 first; first < assets.length; first += batchSize) {
            uint256 remaining = assets.length - first;
            address[] memory selected = new address[](remaining < batchSize ? remaining : batchSize);
            for (uint256 i; i < selected.length; ++i) {
                selected[i] = assets[first + i];
            }
            globalRewards.createAndStake(1 ether, bob, selected);
        }
        vm.stopPrank();
    }

    function _constituentCount() internal pure virtual returns (uint256);
}

contract TwoConstituentBasketAccountingGasTest is BasketAccountingGasTest {
    function _constituentCount() internal pure override returns (uint256) {
        return 2;
    }
}

contract SixteenConstituentBasketAccountingGasTest is BasketAccountingGasTest {
    function _constituentCount() internal pure override returns (uint256) {
        return 16;
    }
}
