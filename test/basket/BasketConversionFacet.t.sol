// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {
    IStaticsBasketConversion,
    IStaticsBasketExecutionState
} from "../../src/interfaces/IStaticsBasketConversion.sol";
import {BasketConversionFacet} from "../../src/facets/BasketConversionFacet.sol";
import {StaticsSelectors} from "../../src/libraries/StaticsSelectors.sol";
import {LibBasketMarkets} from "../../src/libraries/LibBasketMarkets.sol";
import {MockERC20} from "../mocks/MockERC20.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";

/// @dev Registry/authority checks only. Shared-hook execution uses the real callback integration suite.
contract ConversionRegistrationHook {
    function beforeInitialize(address, PoolKey calldata, uint160) external pure returns (bytes4) {
        return IHooks.beforeInitialize.selector;
    }
}

contract BasketConversionFacetTest is StaticsTestBase {
    IStaticsBasketConversion private conversion;
    MockERC20 private quote;
    uint256 private basketId;
    address private basketToken;
    uint256 private preConversionBasket;

    function setUp() public override {
        super.setUp();
        (preConversionBasket,) = _createDefaultBasket(0, 0);
        // A minimal initialization callback isolates facet registration from conversion execution.
        vm.etch(address(0x12000), type(ConversionRegistrationHook).runtimeCode);
        vm.etch(address(0x123), hex"00");
        vm.etch(address(0x456), hex"00");
        _installFacet(address(0x123), IDiamondCut.FacetCutAction.Add);
        conversion = IStaticsBasketConversion(address(diamond));
        quote = new MockERC20("Quote", "Q", 18);
        (basketId, basketToken) = _createDefaultBasket(0, 0);
        IStaticsProtocolPools(address(diamond)).setPoolCreationFee(0);
    }

    function _installFacet(address zap, IDiamondCut.FacetCutAction action) private {
        (IPoolManager pm,) = _localLiquidity();
        BasketConversionFacet implementation = new BasketConversionFacet(address(0x12000), zap, address(0x456), pm);
        IDiamondCut.FacetCut[] memory cut = new IDiamondCut.FacetCut[](1);
        cut[0] = IDiamondCut.FacetCut(address(implementation), action, StaticsSelectors.basketConversion());
        IDiamondCut(address(diamond)).diamondCut(cut, address(0), "");
    }

    function testBasketLaunchedBeforeConversionRemainsDirectOnly() public {
        vm.expectRevert(
            abi.encodeWithSelector(BasketConversionFacet.ConversionRewardCustodyMismatch.selector, preConversionBasket)
        );
        conversion.createBasketConversionMarket(preConversionBasket, address(quote), 0, block.timestamp);
        assertEq(baskets.quoteMint(preConversionBasket, 1 ether).length, 2);
    }

    function testExecutionStateReadsExistingBasketAndTracksLifecycle() public {
        IStaticsBasketExecutionState viewFacet = IStaticsBasketExecutionState(address(diamond));
        (IStaticsBasket.BasketStatus status, address[] memory assets) =
            viewFacet.basketExecutionState(preConversionBasket);
        assertEq(uint256(status), uint256(IStaticsBasket.BasketStatus.Active));
        assertEq(assets.length, 2);
        assertEq(assets[0], address(assetA));
        assertEq(assets[1], address(assetB));

        vm.prank(guardian);
        governance.quarantineBasket(preConversionBasket);
        address[] memory currentAssets;
        (status, currentAssets) = viewFacet.basketExecutionState(preConversionBasket);
        assertEq(uint256(status), uint256(IStaticsBasket.BasketStatus.Quarantined));
        assertEq(currentAssets, assets);
        governance.decommissionBasket(preConversionBasket);
        (status, currentAssets) = viewFacet.basketExecutionState(preConversionBasket);
        assertEq(uint256(status), uint256(IStaticsBasket.BasketStatus.ExitOnly));
        assertEq(currentAssets, assets);

        uint256 invalid = baskets.basketCount();
        vm.expectRevert(abi.encodeWithSignature("BasketNotFound(uint256)", invalid));
        viewFacet.basketExecutionState(invalid);
    }

    function testNewZapMustMatchTheBasketsFixedRewardExclusions() public {
        PoolId id = conversion.createBasketConversionMarket(basketId, address(quote), 0, block.timestamp);
        vm.etch(address(0x789), hex"00");
        _installFacet(address(0x789), IDiamondCut.FacetCutAction.Replace);
        assertFalse(conversion.basketConversionMarket(id).active);
        assertEq(conversion.basketConversionMarket(id).basketToken, basketToken);
        vm.prank(address(0x789));
        vm.expectRevert(
            abi.encodeWithSelector(BasketConversionFacet.ConversionRewardCustodyMismatch.selector, basketId)
        );
        conversion.mintBasketConversion(id, 1 ether, alice, new uint256[](2));

        MockERC20 anotherQuote = new MockERC20("Other", "OTHER", 18);
        vm.expectRevert(
            abi.encodeWithSelector(BasketConversionFacet.ConversionRewardCustodyMismatch.selector, basketId)
        );
        conversion.createBasketConversionMarket(basketId, address(anotherQuote), 0, block.timestamp);
        conversion.decommissionBasketConversionMarket(id);
    }

    function testZeroFeeCreationIsOwnerOnlyAndDuplicateRejected() public {
        vm.prank(alice);
        vm.expectRevert(BasketConversionFacet.PermissionlessConversionCreationDisabled.selector);
        conversion.createBasketConversionMarket(basketId, address(quote), 0, block.timestamp);
        PoolId id = conversion.createBasketConversionMarket(basketId, address(quote), 0, block.timestamp);
        assertEq(conversion.basketConversionMarket(id).basketToken, basketToken);
        vm.expectRevert(abi.encodeWithSelector(LibBasketMarkets.BasketMarketAlreadyRegistered.selector, id));
        conversion.createBasketConversionMarket(basketId, address(quote), 0, block.timestamp);
    }

    function testPaidCreationUsesExistingFeeAndTreasury() public {
        IStaticsProtocolPools(address(diamond)).setPoolCreationFee(0.1 ether);
        uint256 beforeBalance = treasury.balance;
        vm.prank(alice);
        conversion.createBasketConversionMarket{value: 0.1 ether}(basketId, address(quote), 0.1 ether, block.timestamp);
        assertEq(treasury.balance - beforeBalance, 0.1 ether);
    }

    function testRejectBasketQuoteExpiredAndWrongFee() public {
        vm.expectRevert(BasketConversionFacet.InvalidConversionMarket.selector);
        conversion.createBasketConversionMarket(basketId, basketToken, 0, block.timestamp);
        vm.warp(10);
        vm.expectRevert(BasketConversionFacet.InvalidConversionMarket.selector);
        conversion.createBasketConversionMarket(basketId, address(quote), 0, 9);
        vm.deal(address(this), 1 ether);
        vm.expectRevert(BasketConversionFacet.IncorrectConversionCreationFee.selector);
        conversion.createBasketConversionMarket{value: 1}(basketId, address(quote), 0, block.timestamp);
    }

    function testDecommissionPreservesIdentityAndBlocksPublicCapabilities() public {
        PoolId id = conversion.createBasketConversionMarket(basketId, address(quote), 0, block.timestamp);
        vm.prank(alice);
        vm.expectRevert();
        conversion.decommissionBasketConversionMarket(id);
        conversion.decommissionBasketConversionMarket(id);
        assertFalse(conversion.basketConversionMarket(id).active);
        assertEq(conversion.basketConversionMarket(id).basketToken, basketToken);
        vm.prank(address(0x123)); // The configured zap must reject the retired market.
        vm.expectRevert(abi.encodeWithSelector(LibBasketMarkets.BasketMarketNotActive.selector, id));
        conversion.mintBasketConversion(id, 1 ether, alice, new uint256[](2));
    }
}
