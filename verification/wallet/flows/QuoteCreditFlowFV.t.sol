// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {StateLibrary} from "@uniswap/v4-core/src/libraries/StateLibrary.sol";
import {TransientStateLibrary} from "@uniswap/v4-core/src/libraries/TransientStateLibrary.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {IStaticsBasketCreditConversion} from "../../src/interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {BasketConversionRequest, BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

/// @dev Real Diamond and PoolManager with exact-transfer ERC-20s. Direct and
/// quote-funded settlements branch from the same state to compare credit and
/// custody books independently of swap pricing.
contract QuoteCreditFlowFV is BasketConversionTestBase {
    using PoolIdLibrary for PoolKey;
    using StateLibrary for IPoolManager;
    using TransientStateLibrary for IPoolManager;

    uint256 private constant COLLATERAL = 3 ether;
    uint256 private constant DONATION = 0.001 ether;
    uint256 private constant REWARDS = 0.01 ether;
    address private intermediate;
    IStaticsBasketCreditConversion private credit;

    function test_BorrowToQuoteMatchesDirectAndRollsBackLateLimit() public {
        Fixture memory f = _prepare(true);
        uint256 sibling = _directBorrow(f);
        uint256 checkpoint = vm.snapshotState();
        uint256 next = _directBorrow(f);
        bytes32 direct = _creditBooks(f, next, sibling);
        assertTrue(vm.revertToState(checkpoint));

        BasketConversionRequest memory request = _request(f, false, true);
        checkpoint = vm.snapshotState();
        vm.prank(alice);
        (, uint256 amount) = credit.borrowToQuote(f.poolId, COLLATERAL, request);
        assertTrue(vm.revertToState(checkpoint));
        assertGt(amount, lending.quoteBorrow(f.basketId, COLLATERAL).principals[2]);

        bytes32 opening = _fullState(f, next, sibling);
        request.limit = amount + 1;
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        vm.prank(alice);
        credit.borrowToQuote(f.poolId, COLLATERAL, request);
        assertEq(_fullState(f, next, sibling), opening);
        _assertTerminal(f);

        request.limit = amount;
        uint256 openingQuote = IERC20(quoteToken).balanceOf(alice);
        vm.prank(alice);
        (uint256 loanId, uint256 received) = credit.borrowToQuote(f.poolId, COLLATERAL, request);
        assertEq(received, amount);
        assertEq(IERC20(quoteToken).balanceOf(alice) - openingQuote, amount);
        assertEq(loanId, next);
        assertEq(_creditBooks(f, loanId, sibling), direct);
        _assertHealthyBacking(f);
        _assertTerminal(f);

        vm.prank(bob);
        lending.repay(loanId);
        _assertSiblingLock(f, sibling);
        _assertHealthyBacking(f);
    }

    function test_ThirdPartyQuoteRepayMatchesDirectAndChargesExactCost() public {
        Fixture memory f = _prepare(true);
        uint256 loanId = _directBorrow(f);
        uint256 sibling = _directBorrow(f);
        bytes32 direct = _measureDirectSettlement(f, loanId, sibling, false);
        BasketConversionRequest memory request = _request(f, true, true);
        uint256 cost = _measureQuoteCost(f, request, loanId, false);
        uint256 zeroHop = lending.loan(loanId).principals[2];
        assertGt(cost, zeroHop);
        _approveZap(bob, cost);
        _rejectRepayBounds(f, request, loanId, sibling, cost, zeroHop);
        request.limit = cost;
        _assertExactBuy(f, request, loanId, cost, false);
        _assertSiblingLock(f, sibling);
        assertEq(_creditBooks(f, loanId, sibling), direct);
        _assertHealthyBacking(f);
        _assertTerminal(f);
    }

    function test_QuoteExtensionMatchesDirectAtMaturityAndKeepsCollateral() public {
        Fixture memory f = _prepare(false);
        uint256 loanId = _directBorrow(f);
        uint256 sibling = _directBorrow(f);
        IStaticsLending.LoanView memory selected = lending.loan(loanId);

        uint256 checkpoint = vm.snapshotState();
        vm.warp(uint256(selected.maturity) + 1);
        vm.expectRevert(abi.encodeWithSelector(LendingFacet.LoanExpired.selector, loanId, selected.maturity));
        _purchase(f, _request(f, true, false), loanId, true);
        assertTrue(vm.revertToState(checkpoint));

        vm.warp(selected.maturity);
        BasketConversionRequest memory request = _request(f, true, false);
        bytes32 opening = _fullState(f, loanId, sibling);
        vm.expectRevert(abi.encodeWithSelector(LendingFacet.UnauthorizedBorrower.selector, loanId, bob));
        vm.prank(bob);
        credit.extendWithQuote(f.poolId, loanId, request);
        assertEq(_fullState(f, loanId, sibling), opening);

        bytes32 direct = _measureDirectSettlement(f, loanId, sibling, true);
        uint256 cost = _measureQuoteCost(f, request, loanId, true);
        (, uint256[] memory fees) = lending.quoteExtension(loanId);
        assertGt(fees[2], 0);
        assertGt(cost, fees[2]);
        _approveZap(alice, cost);
        request.limit = cost;
        _assertExactBuy(f, request, loanId, cost, true);
        assertEq(_creditBooks(f, loanId, sibling), direct);
        selected.maturity += baskets.basket(f.basketId).loanDuration;
        assertEq(keccak256(abi.encode(lending.loan(loanId))), keccak256(abi.encode(selected)));
        _assertHealthyBacking(f);
        _assertTerminal(f);
    }

    function test_ImpairedQuoteRepayAndRetiredMarketDirectRepay() public {
        Fixture memory f = _prepare(false);
        uint256 loanId = _directBorrow(f);
        uint256 sibling = _directBorrow(f);
        address impaired = lending.loan(loanId).assets[1];
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(f.basketId, impaired);
        BasketConversionRequest memory request = _request(f, true, false);
        uint256[] memory limits = new uint256[](3);
        limits[0] = request.limit;
        limits[2] = request.limit;
        request.routeLimits = LibPackedAmounts.pack(limits);
        bytes32 direct = _measureDirectSettlement(f, loanId, sibling, false);
        bytes32 impairedCurrency = _tradeCurrency(impaired);
        assertGt(_purchase(f, request, loanId, false), 0);
        assertEq(_tradeCurrency(impaired), impairedCurrency);
        assertEq(_creditBooks(f, loanId, sibling), direct);
        _assertTerminal(f);

        conversion.decommissionBasketConversionMarket(f.poolId);
        bytes32 opening = _fullState(f, loanId, sibling);
        vm.expectRevert(LibBasketConversion.ConversionUnavailable.selector);
        _purchase(f, request, sibling, false);
        assertEq(_fullState(f, loanId, sibling), opening);

        vm.prank(bob);
        lending.repay(sibling);
        assertEq(IStaticsBasketToken(f.token).lockedBalanceOf(alice), 0);
        address[] memory assets = baskets.basket(f.basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            assertEq(lending.outstandingPrincipal(f.basketId, assets[i]), 0);
        }
        _assertTerminal(f);
    }

    function _rejectRepayBounds(
        Fixture memory f,
        BasketConversionRequest memory request,
        uint256 loanId,
        uint256 sibling,
        uint256 cost,
        uint256 zeroHop
    ) private {
        bytes32 opening = _fullState(f, loanId, sibling);
        request.limit = cost - 1;
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        _purchase(f, request, loanId, false);
        assertEq(_fullState(f, loanId, sibling), opening);
        _assertTerminal(f);

        // A valid aggregate cap cannot compensate for a tighter route bound.
        request = _request(f, true, true);
        uint256[] memory limits = new uint256[](3);
        limits[0] = cost;
        limits[1] = cost;
        limits[2] = zeroHop - 1;
        request.limit = cost;
        request.routeLimits = LibPackedAmounts.pack(limits);
        vm.expectRevert(LibBasketConversion.ConversionBound.selector);
        _purchase(f, request, loanId, false);
        assertEq(_fullState(f, loanId, sibling), opening);
    }

    function _prepare(bool multihop) private returns (Fixture memory f) {
        f = _fixture(true);
        BasketConversionRequest memory request = _request(f, true, false);
        vm.prank(alice);
        conversionZap.buy(f.poolId, 25 ether, alice, request);
        basketAdmin.setBasketDistributor(f.basketId, address(conversionZap), false);
        vm.prank(alice);
        IERC20(f.token).approve(address(conversionZap), 0);
        _approveZap(bob, type(uint256).max);

        address[] memory assets = baskets.basket(f.basketId).assets;
        assertEq(assets[2], quoteToken);
        for (uint256 i; i < assets.length; ++i) {
            IERC20 asset = IERC20(assets[i]);
            deal(address(asset), address(this), 1 ether);
            assertTrue(asset.transfer(address(conversionZap), DONATION));
            assertTrue(asset.transfer(address(diamond), DONATION));
            deal(address(asset), alice, 1 ether);
            deal(address(asset), bob, 1 ether);
            vm.prank(alice);
            asset.approve(address(diamond), type(uint256).max);
            vm.prank(bob);
            asset.approve(address(diamond), type(uint256).max);
        }
        (,,, uint40 availableAt) = IStaticsBasketToken(f.token).rewardLedger().walletEligibility(alice);
        vm.warp(availableAt);
        assertGt(IStaticsBasketToken(f.token).rewardLedger().effectiveEligibleShares(), 0);
        assetA.approve(address(diamond), REWARDS);
        assertEq(holderRewards.fundBasketHolderRewards(f.basketId, address(assetA), REWARDS), REWARDS);

        if (multihop) {
            intermediate = address(new MockERC20("Intermediate", "MID", 18));
            _seedUnderlying(intermediate, quoteToken);
            _seedUnderlying(address(assetA), intermediate);
            _seedUnderlying(address(assetB), intermediate);
            assertTrue(IERC20(intermediate).transfer(address(conversionZap), DONATION));
            _twoHop(f, 0, assets[0]);
            _twoHop(f, 1, assets[1]);
            conversionHook.setPreset(f.poolId, false, f.routes);
            conversionHook.setPreset(f.poolId, true, f.routes);
        }
        credit = IStaticsBasketCreditConversion(address(diamond));
        _assertHealthyBacking(f);
        _assertTerminal(f);
    }

    function _twoHop(Fixture memory f, uint256 index, address asset) private view {
        BasketConversionRoute memory route;
        route.currencies = new address[](3);
        route.currencies[0] = quoteToken;
        route.currencies[1] = intermediate;
        route.currencies[2] = asset;
        route.pools = new PoolKey[](2);
        route.pools[0] = _key(quoteToken, intermediate, address(0), 3000, 60);
        route.pools[1] = _key(intermediate, asset, address(0), 3000, 60);
        route.hookData = new bytes[](2);
        f.routes[index] = route;
    }

    function _approveZap(address actor, uint256 amount) private {
        vm.prank(actor);
        IERC20(quoteToken).approve(address(conversionZap), amount);
    }

    function _directBorrow(Fixture memory f) private returns (uint256 loanId) {
        vm.prank(alice);
        (loanId,) = lending.borrow(f.basketId, COLLATERAL, alice);
    }

    function _purchase(Fixture memory f, BasketConversionRequest memory request, uint256 loanId, bool extension)
        private
        returns (uint256)
    {
        vm.prank(extension ? alice : bob);
        return extension
            ? credit.extendWithQuote(f.poolId, loanId, request)
            : credit.repayWithQuote(f.poolId, loanId, request);
    }

    function _measureQuoteCost(Fixture memory f, BasketConversionRequest memory request, uint256 loanId, bool extension)
        private
        returns (uint256 cost)
    {
        uint256 checkpoint = vm.snapshotState();
        cost = _purchase(f, request, loanId, extension);
        assertTrue(vm.revertToState(checkpoint));
    }

    function _measureDirectSettlement(Fixture memory f, uint256 loanId, uint256 sibling, bool extension)
        private
        returns (bytes32 books)
    {
        uint256 checkpoint = vm.snapshotState();
        if (extension) {
            (, uint256[] memory fees) = lending.quoteExtension(loanId);
            bytes memory packed = LibPackedAmounts.pack(fees);
            vm.prank(alice);
            lending.extend(loanId, packed);
        } else {
            vm.prank(bob);
            lending.repay(loanId);
        }
        books = _creditBooks(f, loanId, sibling);
        assertTrue(vm.revertToState(checkpoint));
    }

    function _assertExactBuy(
        Fixture memory f,
        BasketConversionRequest memory request,
        uint256 loanId,
        uint256 cost,
        bool extension
    ) private {
        address payer = extension ? alice : bob;
        address other = extension ? bob : alice;
        IERC20 quote = IERC20(quoteToken);
        uint256 opening = quote.balanceOf(payer);
        uint256 otherOpening = quote.balanceOf(other);
        if (!extension) {
            vm.expectEmit(true, true, true, false, address(diamond));
            emit IStaticsLending.LoanRepaid(loanId, alice, bob);
        }
        assertEq(_purchase(f, request, loanId, extension), cost);
        assertEq(quote.balanceOf(payer), opening - cost);
        assertEq(quote.balanceOf(other), otherOpening);
        assertEq(quote.allowance(payer, address(conversionZap)), 0);
    }

    function _assertSiblingLock(Fixture memory f, uint256 sibling) private view {
        assertEq(IStaticsBasketToken(f.token).lockedBalanceOf(alice), lending.loan(sibling).collateralShares);
    }

    function _assertHealthyBacking(Fixture memory f) private view {
        address[] memory assets = baskets.basket(f.basketId).assets;
        uint256[] memory bundles = baskets.basket(f.basketId).bundleAmounts;
        uint256 supply = IERC20(f.token).totalSupply();
        for (uint256 i; i < assets.length; ++i) {
            uint256 backed = baskets.vaultBalance(f.basketId, assets[i]);
            uint256 required = (supply * bundles[i] + 1 ether - 1) / 1 ether;
            assertEq(backed + lending.outstandingPrincipal(f.basketId, assets[i]), required);
            assertEq(custody.reservedByAccount(custody.basketCustodyAccount(f.basketId), assets[i]), backed);
            assertEq(IERC20(assets[i]).balanceOf(address(diamond)) - custody.globalReservedByToken(assets[i]), DONATION);
        }
        assertEq(holderRewards.basketHolderRewardReserve(f.basketId, address(assetA)), REWARDS);
    }

    function _assertTerminal(Fixture memory f) private view {
        assertFalse(pm.isUnlocked());
        assertEq(pm.getNonzeroDeltaCount(), 0);
        assertEq(IERC20(f.token).balanceOf(address(conversionZap)), 0);
        assertEq(IERC20(f.token).allowance(alice, address(conversionZap)), 0);
        (uint256 inbound, uint256 outbound) = IStaticsBasketToken(f.token).settlementBudgets();
        assertEq(inbound, 0);
        assertEq(outbound, 0);
        address[] memory assets = baskets.basket(f.basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            _assertInventory(assets[i]);
        }
        if (intermediate != address(0)) _assertInventory(intermediate);
    }

    function _assertInventory(address asset) private view {
        assertEq(IERC20(asset).balanceOf(address(conversionZap)), DONATION);
        assertEq(IERC20(asset).allowance(address(conversionZap), address(diamond)), 0);
        assertEq(IERC20(asset).allowance(address(conversionZap), address(pm)), 0);
        assertEq(pm.currencyDelta(address(conversionZap), Currency.wrap(asset)), 0);
    }

    function _creditBooks(Fixture memory f, uint256 loanId, uint256 sibling) private view returns (bytes32 state) {
        state = keccak256(abi.encode(_loanState(loanId), _loanState(sibling), _shareBooks(f.token)));
        address[] memory assets = baskets.basket(f.basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            state = keccak256(abi.encode(state, _currencyBooks(f, assets[i])));
        }
    }

    function _shareBooks(address basketToken) private view returns (bytes32) {
        IERC20 shares = IERC20(basketToken);
        IStaticsBasketToken wallet = IStaticsBasketToken(basketToken);
        return keccak256(
            abi.encode(
                shares.totalSupply(),
                shares.balanceOf(alice),
                wallet.lockedBalanceOf(alice),
                shares.balanceOf(bob),
                wallet.lockedBalanceOf(bob),
                wallet.rewardLedger().effectiveEligibleShares()
            )
        );
    }

    function _currencyBooks(Fixture memory f, address asset) private view returns (bytes32) {
        bytes32 backing = keccak256(
            abi.encode(
                IERC20(asset).balanceOf(address(diamond)),
                baskets.vaultBalance(f.basketId, asset),
                lending.outstandingPrincipal(f.basketId, asset),
                custody.globalReservedByToken(asset),
                custody.reservedByAccount(custody.basketCustodyAccount(f.basketId), asset)
            )
        );
        return keccak256(
            abi.encode(
                backing,
                custody.reservedByAccount(custody.feeCustodyAccount(), asset),
                globalRewards.treasuryAccrued(asset),
                holderRewards.basketHolderRewardReserve(f.basketId, asset),
                IStaticsBasketToken(f.token).rewardLedger().earned(alice, asset)
            )
        );
    }

    function _loanState(uint256 loanId) private view returns (bytes32) {
        (bool ok, bytes memory result) = address(lending).staticcall(abi.encodeCall(IStaticsLending.loan, (loanId)));
        if (!ok) assertEq(bytes4(result), LendingFacet.LoanNotFound.selector);
        return keccak256(abi.encode(ok, result));
    }

    function _fullState(Fixture memory f, uint256 loanId, uint256 sibling) private view returns (bytes32 state) {
        state = _creditBooks(f, loanId, sibling);
        address[] memory assets = baskets.basket(f.basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            state = keccak256(abi.encode(state, _tradeCurrency(assets[i])));
            for (uint256 j; j < f.routes[i].pools.length; ++j) {
                PoolId id = f.routes[i].pools[j].toId();
                (uint160 price, int24 tick,,) = pm.getSlot0(id);
                state = keccak256(abi.encode(state, price, tick));
            }
        }
        if (intermediate != address(0)) state = keccak256(abi.encode(state, _tradeCurrency(intermediate)));
    }

    function _tradeCurrency(address asset) private view returns (bytes32) {
        IERC20 token = IERC20(asset);
        return keccak256(
            abi.encode(
                token.balanceOf(alice),
                token.balanceOf(bob),
                token.balanceOf(address(conversionZap)),
                token.balanceOf(address(pm)),
                token.allowance(alice, address(conversionZap)),
                token.allowance(bob, address(conversionZap))
            )
        );
    }
}
