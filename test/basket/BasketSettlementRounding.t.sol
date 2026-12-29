// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

contract BasketSettlementRoundingTest is StaticsTestBase {
    uint256 private constant COUNT = 16;
    uint256 private constant INITIAL_SHARES = 1.1 ether + 1;
    uint256 private constant TRADE_SHARES = 0.95 ether + 1;
    uint256 private constant FEE_SHARES = 0.1 ether + 1;
    uint256 private constant IMPAIRED_INDEX = 7;

    MockERC20[] private assets;
    uint256 private basketId;
    address private token;

    function setUp() public override {
        super.setUp();
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(FEE_SHARES, FEE_SHARES);
        params.assets = new address[](COUNT);
        params.bundleAmounts = new uint256[](COUNT);
        IStaticsBasket.PoolLaunchParams[] memory pools = _defaultPoolLaunchParams(COUNT);
        for (uint256 i; i < COUNT; ++i) {
            assets.push(new MockERC20("Rounding Constituent", "RC", 18));
            params.assets[i] = address(assets[i]);
            params.bundleAmounts[i] = _bundle(i);
            pools[i].pairedAssetAmount = 0;
            pools[i].activateManagedPol = false;
        }
        (basketId, token) = baskets.createBasket{value: basketAdmin.creationFee()}(
            params, pools, new uint256[](COUNT), type(uint256).max
        );
        _mint(alice, INITIAL_SHARES);
        vm.warp(block.timestamp + 25 hours);
        basketAdmin.setBasketMintRedemptionStakerShareBps(basketId, 5_000);
    }

    function testSixteenConstituentRoundTripPreservesBackingAndFeeSplit() public {
        _mint(bob, TRADE_SHARES);
        uint256[] memory quote = baskets.quoteRedeem(basketId, TRADE_SHARES);
        vm.prank(bob);
        assertEq(baskets.redeem(basketId, TRADE_SHARES, bob, LibPackedAmounts.pack(quote)), quote);
        _assertExit(quote, false);
    }

    function testSixteenConstituentImpairedExitPreservesResidualAndHealthyFees() public {
        _mint(bob, TRADE_SHARES);
        IStaticsBasketImpairment impairment = IStaticsBasketImpairment(address(diamond));
        impairment.markBasketAssetImpaired(basketId, address(assets[IMPAIRED_INDEX]));
        uint256[] memory quote = impairment.quoteRedeemImpaired(basketId, TRADE_SHARES);
        vm.prank(bob);
        assertEq(impairment.redeemImpaired(basketId, TRADE_SHARES, bob, LibPackedAmounts.pack(quote)), quote);
        _assertExit(quote, true);
    }

    function _assertExit(uint256[] memory paid, bool impaired) private view {
        assertEq(IERC20(token).totalSupply(), INITIAL_SHARES);
        for (uint256 i; i < COUNT; ++i) {
            uint256 bundle = _bundle(i);
            uint256 baseBefore = _ceiling(bundle, INITIAL_SHARES + TRADE_SHARES);
            uint256 backing = impaired && i == IMPAIRED_INDEX ? baseBefore : _ceiling(bundle, INITIAL_SHARES);
            uint256 fee = _ceiling(bundle, FEE_SHARES);
            uint256 baseOut = baseBefore - backing;
            uint256 exitFee = fee < baseOut ? fee : baseOut;
            uint256 holderShare = fee / 2 + exitFee / 2;
            address asset = address(assets[i]);
            assertEq(paid[i], baseOut - exitFee);
            assertEq(assets[i].balanceOf(bob), paid[i]);
            assertEq(baskets.vaultBalance(basketId, asset), backing);
            assertEq(holderRewards.basketHolderRewardReserve(basketId, asset), holderShare);
            assertEq(globalRewards.treasuryAccrued(asset), 2 * fee + exitFee - holderShare);
        }
    }

    function _mint(address wallet, uint256 shares) private {
        uint256 supply = IERC20(token).totalSupply();
        uint256[] memory quote = baskets.quoteMint(basketId, shares);
        vm.startPrank(wallet);
        for (uint256 i; i < COUNT; ++i) {
            uint256 bundle = _bundle(i);
            uint256 expected =
                _ceiling(bundle, supply + shares) - _ceiling(bundle, supply) + _ceiling(bundle, FEE_SHARES);
            assertEq(quote[i], expected);
            assets[i].mint(wallet, expected);
            assets[i].approve(address(diamond), expected);
        }
        assertEq(baskets.mint(basketId, shares, wallet, LibPackedAmounts.pack(quote)), quote);
        vm.stopPrank();
    }

    function _bundle(uint256 index) private pure returns (uint256) {
        return 13 * (index + 1) + 3;
    }

    function _ceiling(uint256 bundle, uint256 shares) private pure returns (uint256) {
        return (bundle * shares + 1 ether - 1) / 1 ether;
    }
}
