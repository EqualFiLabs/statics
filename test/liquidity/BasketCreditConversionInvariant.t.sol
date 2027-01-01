// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {TransientStateLibrary} from "@uniswap/v4-core/src/libraries/TransientStateLibrary.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {IStaticsBasketCreditConversion} from "../../src/interfaces/IStaticsBasketCreditConversion.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {BasketConversionTestBase} from "../helpers/BasketConversionTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

/// @notice Stateful interleaving on shared assets with real Diamond and PoolManager settlement.
contract BasketCreditConversionInvariantTest is BasketConversionTestBase {
    using TransientStateLibrary for IPoolManager;

    struct Tranche {
        uint256 loanId;
        bool active;
    }

    IStaticsBasketCreditConversion private credit;
    bytes[2] private markets;
    Tranche[4][2] private loans;
    uint256 private donated;

    function setUp() public override {
        super.setUp();
        credit = IStaticsBasketCreditConversion(address(diamond));
        markets[0] = abi.encode(_funded(false));
        markets[1] = abi.encode(_funded(true));

        bytes4[] memory selectors = new bytes4[](4);
        selectors[0] = this.borrow.selector;
        selectors[1] = this.extend.selector;
        selectors[2] = this.repay.selector;
        selectors[3] = this.donate.selector;
        targetSelector(FuzzSelector(address(this), selectors));
        targetContract(address(this));
    }

    function borrow(uint256 pick, uint256 rank, uint256 amount, bool withQuote) external {
        pick %= markets.length;
        Tranche storage tranche = loans[pick][rank % loans[pick].length];
        if (tranche.active) return;
        Fixture memory f = abi.decode(markets[pick], (Fixture));
        uint256 available = StaticsBasketToken(f.token).spendableBalanceOf(alice);
        if (available < 1e15) return;
        amount = bound(amount, 1e15, available < 5 ether ? available : 5 ether);
        IStaticsLending.Draw memory draw = _conversionDraw(f, amount);
        if (withQuote) {
            vm.prank(alice);
            (tranche.loanId,) = credit.borrowToQuote(f.poolId, draw, _request(f, false, false));
        } else {
            vm.prank(alice);
            (tranche.loanId,) = lending.borrow(draw, alice);
        }
        tranche.active = true;
    }

    function extend(uint256 pick, uint256 rank) external {
        pick %= markets.length;
        Tranche memory tranche = loans[pick][rank % loans[pick].length];
        if (!tranche.active) return;
        Fixture memory f = abi.decode(markets[pick], (Fixture));
        vm.prank(alice);
        credit.extendWithQuote(f.poolId, tranche.loanId, _request(f, true, false));
    }

    function repay(uint256 pick, uint256 rank, bool withQuote) external {
        pick %= markets.length;
        Tranche storage tranche = loans[pick][rank % loans[pick].length];
        if (!tranche.active) return;
        Fixture memory f = abi.decode(markets[pick], (Fixture));
        IStaticsLending.LoanView memory current = lending.loan(tranche.loanId);
        bytes memory packed = LibPackedAmounts.pack(current.principals);
        if (withQuote) {
            vm.prank(alice);
            credit.repayWithQuote(f.poolId, tranche.loanId, packed, _request(f, true, false));
        } else {
            for (uint256 i; i < current.assets.length; ++i) {
                MockERC20(current.assets[i]).mint(alice, current.principals[i]);
                vm.prank(alice);
                IERC20(current.assets[i]).approve(address(diamond), current.principals[i]);
            }
            vm.prank(alice);
            lending.repay(tranche.loanId, packed);
        }
        delete loans[pick][rank % loans[pick].length];
    }

    function donate(uint256 amount) external {
        amount = bound(amount, 0, 1 ether);
        assetA.mint(address(conversionZap), amount);
        MockERC20(quoteToken).mint(address(conversionZap), amount);
        donated += amount;
    }

    function invariantActiveLoansMatchWalletLocksAndBacking() public view {
        _assertMarket(0);
        _assertMarket(1);
        assertEq(assetA.balanceOf(address(conversionZap)), donated);
        assertEq(assetB.balanceOf(address(conversionZap)), 0);
        assertEq(IERC20(quoteToken).balanceOf(address(conversionZap)), donated);
    }

    function _assertMarket(uint256 pick) private view {
        Fixture memory f = abi.decode(markets[pick], (Fixture));
        address[] memory assets = baskets.basket(f.basketId).assets;
        uint256[] memory principals = new uint256[](assets.length);
        uint256[] memory requirements = new uint256[](assets.length);
        for (uint256 i; i < loans[pick].length; ++i) {
            Tranche memory tranche = loans[pick][i];
            if (!tranche.active) continue;
            IStaticsLending.LoanView memory current = lending.loan(tranche.loanId);
            assertEq(current.basketId, f.basketId);
            assertEq(current.borrower, alice);
            for (uint256 j; j < assets.length; ++j) {
                uint256 principal = current.principals[j];
                principals[j] += principal;
                requirements[
                    j
                ] += Math.max(
                    Math.mulDiv(principal, 10_000, 9_500, Math.Rounding.Ceil),
                    principal + Math.mulDiv(principal, 500, 10_000, Math.Rounding.Ceil)
                );
            }
        }
        uint256 supply = IERC20(f.token).totalSupply();
        uint256[] memory bundles = baskets.basket(f.basketId).bundleAmounts;
        IStaticsCustody custody = IStaticsCustody(address(diamond));
        uint256 locked;
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            // Each fixture constituent contributes one atom per 1,000 BT atoms.
            locked = Math.max(locked, requirements[i] * 1_000);
            assertEq(lending.outstandingPrincipal(f.basketId, asset), principals[i]);
            assertEq(
                baskets.vaultBalance(f.basketId, asset) + principals[i], (supply * bundles[i] + 1 ether - 1) / 1 ether
            );
            assertGe(IERC20(asset).balanceOf(address(diamond)), custody.globalReservedByToken(asset));
            assertEq(pm.currencyDelta(address(conversionZap), Currency.wrap(asset)), 0);
        }
        assertEq(StaticsBasketToken(f.token).lockedBalanceOf(alice), locked);
        assertEq(IERC20(f.token).balanceOf(address(conversionZap)), 0);
    }

    function _funded(bool includeQuote) private returns (Fixture memory f) {
        f = _fixture(includeQuote);
        vm.prank(alice);
        conversionZap.buy(f.poolId, 100 ether, alice, _request(f, true, false));
    }
}
