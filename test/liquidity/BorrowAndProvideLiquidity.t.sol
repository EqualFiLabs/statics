// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {LibBasketLiquidityMath} from "../../src/libraries/LibBasketLiquidityMath.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBorrowLiquidity} from "../../src/interfaces/IStaticsBorrowLiquidity.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {BorrowLiquidityFacet} from "../../src/facets/BorrowLiquidityFacet.sol";
import {LibGovernance} from "../../src/libraries/LibGovernance.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {BorrowLiquidityTestBase} from "../helpers/BorrowLiquidityTestBase.sol";

contract RefundCallbackERC20 is MockERC20 {
    address private guardedSender;
    address private guardedReceiver;
    address private callbackTarget;
    bytes private callbackData;

    bool public callbackInvoked;
    bool public reentrySucceeded;
    bytes public reentryResult;

    constructor() MockERC20("Refund Callback", "REFUND", 18) {}

    function setCallback(address sender, address receiver, address target, bytes calldata data) external {
        guardedSender = sender;
        guardedReceiver = receiver;
        callbackTarget = target;
        callbackData = data;
    }

    function _update(address from, address to, uint256 value) internal override {
        super._update(from, to, value);
        if (from == guardedSender && to == guardedReceiver && callbackTarget != address(0)) {
            callbackInvoked = true;
            (reentrySucceeded, reentryResult) = callbackTarget.call(callbackData);
        }
    }
}

contract SelectiveLiquidityHarness is BorrowLiquidityFacet {
    function drawAndProvide(
        IStaticsLending.Draw calldata draw,
        IStaticsBorrowLiquidity.LiquidityParams[] calldata pools,
        address recipient
    ) external nonReentrant returns (uint256, uint256[] memory) {
        return _borrowSelectiveAndProvideLiquidity(draw, pools, recipient);
    }
}

contract BorrowAndProvideLiquidityTest is BorrowLiquidityTestBase {
    address private carol = makeAddr("carol");

    function testSelectiveLiquidityRejectsOneAtomShortfallAndRefundsTheNetSurplus() public {
        _createReadyBasket(1);
        SelectiveLiquidityHarness selective = _installSelectiveLiquidity();
        IStaticsBorrowLiquidity.LiquidityParams[] memory pools = _poolParams(5 ether);
        (uint256 basketLeg, uint256 assetLeg) = LibBasketLiquidityMath.rangeAmounts(
            uint160(1 << 96), pools[0].tickLower, pools[0].tickUpper, uint128(pools[0].liquidity)
        );
        uint256 requiredNet = baskets.quoteMint(basketId, basketLeg)[0] + assetLeg;
        uint256 threshold = Math.mulDiv(requiredNet, 10_000, 9_900, Math.Rounding.Ceil);
        uint256[] memory gross = new uint256[](1);
        gross[0] = threshold - 1;
        IStaticsLending.Draw memory draw =
            IStaticsLending.Draw(basketId, false, 0, LibPackedAmounts.pack(gross), 30 ether, "");
        {
            uint256 supply = IERC20(basketToken).totalSupply();
            uint256 vault = baskets.vaultBalance(basketId, basketAssets[0]);
            vm.prank(alice);
            vm.expectRevert(
                abi.encodeWithSelector(
                    BorrowLiquidityFacet.InsufficientPrincipal.selector, basketAssets[0], requiredNet, requiredNet - 1
                )
            );
            selective.drawAndProvide(draw, pools, bob);
            assertEq(IERC20(basketToken).totalSupply(), supply);
            assertEq(baskets.vaultBalance(basketId, basketAssets[0]), vault);
            assertEq(StaticsBasketToken(basketToken).lockedBalanceOf(alice), 0);
        }

        gross[0] = threshold + 1 ether;
        draw.gross = LibPackedAmounts.pack(gross);
        uint256 beforeRefund = IERC20(basketAssets[0]).balanceOf(bob);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory tokenIds) = selective.drawAndProvide(draw, pools, bob);
        assertEq(loanId, 0);
        assertEq(tokenIds.length, 1);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), bob);
        assertGe(
            IERC20(basketAssets[0]).balanceOf(bob) - beforeRefund, Math.mulDiv(gross[0], 9_900, 10_000) - requiredNet
        );
        assertEq(lending.outstandingPrincipal(basketId, basketAssets[0]), gross[0]);
        assertEq(IERC20(basketToken).balanceOf(alice), 100 ether);
        _assertManagerHasNoUserResidue();
    }

    function _installSelectiveLiquidity() private returns (SelectiveLiquidityHarness) {
        bytes4[] memory selectors = new bytes4[](1);
        selectors[0] = SelectiveLiquidityHarness.drawAndProvide.selector;
        IDiamondCut.FacetCut[] memory cut = new IDiamondCut.FacetCut[](1);
        cut[0] =
            IDiamondCut.FacetCut(address(new SelectiveLiquidityHarness()), IDiamondCut.FacetCutAction.Add, selectors);
        IDiamondCut(address(diamond)).diamondCut(cut, address(0), "");
        return SelectiveLiquidityHarness(address(diamond));
    }

    function testSingleAssetBorrowMintsUserOwnedV4PositionWithoutManagerResidue() public {
        _createReadyBasket(1);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 0);
        vm.warp(block.timestamp + 25 hours);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        IStaticsLending.BorrowQuote memory expected = lending.quoteBorrow(basketId, 20 ether);
        uint256 supplyBefore = IERC20(basketToken).totalSupply();

        vm.prank(alice);
        (uint256 loanId, uint256[] memory tokenIds) =
            borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);

        assertEq(tokenIds.length, 1);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), bob);
        assertEq(positionManagerContract.getPositionLiquidity(tokenIds[0]), params[0].liquidity);
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        assertEq(loan.borrower, alice);
        assertEq(loan.feeShares, expected.feeShares);
        assertEq(holderRewards.basketHolderRewardReserve(basketId, basketAssets[0]), 0.09 ether);
        assertEq(loan.collateralShares, expected.collateralShares);
        assertEq(loan.principals, expected.principals);
        assertGt(IERC20(basketToken).totalSupply(), supplyBefore - expected.feeShares);
        _assertManagerHasNoUserResidue();

        StaticsBasketToken token = StaticsBasketToken(basketToken);
        assertEq(token.balanceOf(alice), 100 ether - expected.feeShares);
        assertEq(token.lockedBalanceOf(alice), expected.collateralShares);

        vm.prank(bob);
        IERC721(address(positionManagerContract)).transferFrom(bob, carol, tokenIds[0]);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), carol);
        vm.prank(carol);
        vm.expectRevert(abi.encodeWithSelector(LibLoanSettlement.UnauthorizedBorrower.selector, loanId, carol));
        lending.extend(loanId, LibPackedAmounts.zeros(basketAssets.length));

        for (uint256 i; i < basketAssets.length; ++i) {
            MockERC20(basketAssets[i]).mint(alice, expected.principals[i]);
            vm.prank(alice);
            IERC20(basketAssets[i]).approve(address(diamond), expected.principals[i]);
        }
        vm.prank(alice);
        lending.repay(loanId);
        assertEq(token.lockedBalanceOf(alice), 0);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), carol);
    }

    function testThreeAssetBorrowCreatesIndependentPositionsAndRefundsRecipient() public {
        _createReadyBasket(3);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(4 ether);
        uint256[] memory balancesBefore = new uint256[](basketAssets.length);
        for (uint256 i; i < basketAssets.length; ++i) {
            balancesBefore[i] = IERC20(basketAssets[i]).balanceOf(bob);
        }

        vm.prank(alice);
        (, uint256[] memory tokenIds) = borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);

        assertEq(tokenIds.length, 3);
        for (uint256 i; i < tokenIds.length; ++i) {
            assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[i]), bob);
            assertEq(positionManagerContract.getPositionLiquidity(tokenIds[i]), params[i].liquidity);
            assertGt(IERC20(basketAssets[i]).balanceOf(bob), balancesBefore[i]);
        }
        _assertManagerHasNoUserResidue();
    }

    function testExtensionAndRecoveryLeaveUserV4PositionIndependentAndBackingExact() public {
        _createReadyBasket(1);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        vm.prank(alice);
        (uint256 loanId, uint256[] memory tokenIds) =
            borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);

        (, uint256[] memory extensionFees) = lending.quoteExtension(loanId);
        MockERC20(basketAssets[0]).mint(alice, extensionFees[0]);
        vm.startPrank(alice);
        IERC20(basketAssets[0]).approve(address(diamond), extensionFees[0]);
        lending.extend(loanId, LibPackedAmounts.pack(extensionFees));
        vm.stopPrank();
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), bob);

        vm.warp(uint256(lending.loan(loanId).maturity) + 1 hours + 1);
        vm.prank(carol);
        lending.recover(loanId);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), bob);
        assertEq(baskets.vaultBalance(basketId, basketAssets[0]), IERC20(basketToken).totalSupply());
    }

    function testInvalidPoolInputsRevertWalletLoanMintAndV4PositionAtomically() public {
        _createReadyBasket(3);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(4 ether);
        uint256 supplyBefore = IERC20(basketToken).totalSupply();
        uint256 balanceBefore = IERC20(basketToken).balanceOf(alice);
        uint256 nextTokenId = positionManagerContract.nextTokenId();

        params[1].asset = params[0].asset;
        _expectAtomicRevert(
            BorrowLiquidityFacet.DuplicatePoolAsset.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
        params = _poolParams(4 ether);
        params[0].tickUpper = params[0].tickLower;
        _expectAtomicRevert(
            BorrowLiquidityFacet.InvalidLiquidityParameters.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
        params = _poolParams(4 ether);
        params[0].deadline = block.timestamp - 1;
        _expectAtomicRevert(
            BorrowLiquidityFacet.InvalidLiquidityParameters.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
        params = _poolParams(4 ether);
        params[0].amount0Max = 0;
        _expectAtomicRevert(
            BorrowLiquidityFacet.AmountCapExceeded.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
        params = _poolParams(4 ether);
        params[0].liquidity = 0;
        _expectAtomicRevert(
            BorrowLiquidityFacet.InvalidLiquidityParameters.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
        params = _poolParams(20 ether);
        _expectAtomicRevert(
            BorrowLiquidityFacet.InsufficientPrincipal.selector, params, supplyBefore, balanceBefore, nextTokenId
        );
    }

    function testBorrowLiquidityRejectsNonConstituentWithExactError() public {
        _createReadyBasket(1);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        params[0].asset = address(0);

        vm.prank(alice);
        vm.expectRevert(
            abi.encodeWithSelector(IStaticsBasketImpairment.AssetNotInBasket.selector, basketId, address(0))
        );
        borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);
    }

    function testBorrowMintAndLiquidityPausesEachBlockTheCombinedPath() public {
        _createReadyBasket(1);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        uint256[3] memory actions =
            [LibGovernance.PAUSE_BORROW, LibGovernance.PAUSE_MINT, LibGovernance.PAUSE_LIQUIDITY];
        for (uint256 i; i < actions.length; ++i) {
            governance.pause(actions[i]);
            vm.prank(alice);
            vm.expectRevert();
            borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);
            governance.unpause(actions[i]);
        }
    }

    function testCombinedPathRejectsDiamondAsLpRecipient() public {
        _createReadyBasket(1);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        uint256 nextTokenId = positionManagerContract.nextTokenId();

        vm.prank(alice);
        vm.expectRevert(BorrowLiquidityFacet.InvalidRecipient.selector);
        borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, address(diamond));

        assertEq(positionManagerContract.nextTokenId(), nextTokenId);
    }

    function testPrincipalRefundTokenCallbackCannotReenterCombinedPath() public {
        RefundCallbackERC20 reentrant = new RefundCallbackERC20();
        address[] memory assets = new address[](1);
        assets[0] = address(reentrant);
        _createReadyBasket(assets);
        IStaticsBorrowLiquidity.LiquidityParams[] memory params = _poolParams(5 ether);
        reentrant.setCallback(
            address(diamond),
            bob,
            address(diamond),
            abi.encodeCall(IStaticsBorrowLiquidity.borrowAndProvideLiquidity, (basketId, 20 ether, params, bob))
        );

        vm.prank(alice);
        (, uint256[] memory tokenIds) = borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);

        assertTrue(reentrant.callbackInvoked());
        assertFalse(reentrant.reentrySucceeded());
        assertEq(bytes4(reentrant.reentryResult()), ReentrancyGuard.ReentrancyGuardReentrantCall.selector);
        assertEq(IERC721(address(positionManagerContract)).ownerOf(tokenIds[0]), bob);
        _assertManagerHasNoUserResidue();
    }

    function _expectAtomicRevert(
        bytes4 selector,
        IStaticsBorrowLiquidity.LiquidityParams[] memory params,
        uint256 supplyBefore,
        uint256 balanceBefore,
        uint256 nextTokenId
    ) private {
        vm.prank(alice);
        vm.expectPartialRevert(selector);
        borrowLiquidity.borrowAndProvideLiquidity(basketId, 20 ether, params, bob);
        assertEq(IERC20(basketToken).totalSupply(), supplyBefore);
        assertEq(IERC20(basketToken).balanceOf(alice), balanceBefore);
        assertEq(StaticsBasketToken(basketToken).lockedBalanceOf(alice), 0);
        assertEq(positionManagerContract.nextTokenId(), nextTokenId);
        for (uint256 i; i < basketAssets.length; ++i) {
            assertEq(lending.outstandingPrincipal(basketId, basketAssets[i]), 0);
        }
    }
}
