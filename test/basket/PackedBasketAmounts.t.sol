// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {BasketImpairmentTestBase} from "../helpers/BasketImpairmentTestBase.sol";

contract PackedBasketAmountsTest is BasketImpairmentTestBase {
    uint256 private constant SHARES = 128;
    bytes private constant HEALTHY_AMOUNTS = hex"0201000280"; // [256, 640]

    function testPackedMintAndRedemptionRejectMalformedAmountsAndSettleCanonicalAmounts() public {
        _fundAndApprove(alice, 256, 640);
        bytes32 before = _basketState();
        uint256 supply = IERC20(token).totalSupply();

        vm.startPrank(alice);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        baskets.mint(id, SHARES, alice, hex"03000100000280"); // Same amounts padded to an extra byte.
        assertEq(_basketState(), before);

        uint256[] memory amounts = baskets.mint(id, SHARES, alice, HEALTHY_AMOUNTS);
        assertEq(amounts, baskets.quoteMint(id, SHARES));
        assertEq(IERC20(token).totalSupply(), supply + SHARES);

        bytes32 minted = _basketState();
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        baskets.redeem(id, SHARES, alice, hex"02010002"); // Truncated final amount.
        assertEq(_basketState(), minted);

        assertEq(baskets.redeem(id, SHARES, alice, HEALTHY_AMOUNTS), amounts);
        assertEq(_basketState(), before);
        vm.stopPrank();
    }

    function testPackedImpairedRedemptionRejectsMalformedAmountsAndPaysHealthyAsset() public {
        impairment.markBasketAssetImpaired(id, address(bad));
        bytes32 before = _basketState();
        uint256 balance = assetA.balanceOf(alice);
        uint256 impairedVault = baskets.vaultBalance(id, address(bad));
        uint256 supply = IERC20(token).totalSupply();

        vm.startPrank(alice);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        impairment.redeemImpaired(id, SHARES, alice, hex"020100000000"); // Extra byte after the second amount.
        assertEq(_basketState(), before);

        uint256[] memory amounts = impairment.redeemImpaired(id, SHARES, alice, hex"0201000000");
        vm.stopPrank();
        assertEq(amounts.length, 2);
        assertEq(amounts[0], 256);
        assertEq(amounts[1], 0);
        assertEq(assetA.balanceOf(alice), balance + 256);
        assertEq(baskets.vaultBalance(id, address(bad)), impairedVault);
        assertEq(IERC20(token).totalSupply(), supply - SHARES);
    }

    function testPackedExtensionRejectsMalformedAmountsAndChargesQuotedFees() public {
        (uint256 loanId,) = _openCredit(id, 5 ether, alice, alice);
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        _fundAndApprove(alice, fees[0], fees[1]);
        bytes32 before = _basketState();
        uint256 locked = lending.requiredCreditLock(id, alice);
        uint256 balance = assetA.balanceOf(alice);

        vm.startPrank(alice);
        vm.expectRevert(LibPackedAmounts.InvalidPackedAmounts.selector);
        lending.extend(loanId, hex"000000");
        assertEq(keccak256(abi.encode(lending.loan(loanId))), keccak256(abi.encode(loan)));
        assertEq(_basketState(), before);

        assertEq(lending.extend(loanId, LibPackedAmounts.pack(fees)), fees);
        vm.stopPrank();
        IStaticsLending.LoanView memory extended = lending.loan(loanId);
        assertEq(extended.maturity, loan.maturity + 30 days);
        assertEq(extended.principals, loan.principals);
        assertEq(lending.requiredCreditLock(id, alice), locked);
        assertEq(assetA.balanceOf(alice), balance - fees[0]);
    }

    function _basketState() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                IERC20(token).balanceOf(alice), IERC20(token).totalSupply(), _assetState(assetA), _assetState(bad)
            )
        );
    }

    function _assetState(IERC20 asset) private view returns (bytes32) {
        return keccak256(
            abi.encode(
                asset.balanceOf(alice),
                asset.balanceOf(address(diamond)),
                asset.allowance(alice, address(diamond)),
                baskets.vaultBalance(id, address(asset)),
                custody.globalReservedByToken(address(asset)),
                globalRewards.treasuryAccrued(address(asset))
            )
        );
    }
}
