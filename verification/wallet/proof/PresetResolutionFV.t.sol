// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {BasketConversionRequest, BasketConversionRoute} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";

/// @dev The symbolic fixture supplies preset lookup and token classification. It resolves
/// requests in production code. The real hook's preset storage is exercised by the flow suite.
contract PresetResolutionHost {
    address private constant QUOTE = address(0xC000);
    address private constant ASSET = address(0xC001);

    function preset(PoolId id, bool buying) public pure returns (BasketConversionRoute[] memory routes) {
        if (PoolId.unwrap(id) != bytes32(uint256(1))) return new BasketConversionRoute[](0);
        routes = new BasketConversionRoute[](2);
        routes[0].pools = new PoolKey[](1);
        routes[0].pools[0] = PoolKey(Currency.wrap(QUOTE), Currency.wrap(ASSET), 3000, 60, IHooks(address(0)));
        routes[0].currencies = new address[](2);
        routes[0].currencies[0] = QUOTE;
        routes[0].currencies[1] = ASSET;
        routes[0].hookData = new bytes[](1);
        routes[0].hookData[0] = buying ? bytes(hex"01") : bytes(hex"02");
        routes[1].pools = new PoolKey[](0);
        routes[1].currencies = new address[](1);
        routes[1].currencies[0] = QUOTE;
        routes[1].hookData = new bytes[](0);
    }

    function isBasketToken(address) external pure returns (bool) {
        return false;
    }

    function resolve(PoolId id, bool buying, bytes32 hash, bytes memory limits)
        external
        view
        returns (BasketConversionRoute[] memory, uint256[] memory)
    {
        LibBasketConversion.Context memory c;
        c.poolId = id;
        c.core = IStaticsBasket(address(this));
        c.hook = address(this);
        c.market.quote = QUOTE;
        c.assets = new address[](2);
        c.assets[0] = ASSET;
        c.assets[1] = QUOTE;
        BasketConversionRequest memory request;
        request.deadline = type(uint256).max;
        request.expectedPresetHash = hash;
        request.routeLimits = limits;
        request.routes = new BasketConversionRoute[](0);
        return LibBasketConversion.resolve(c, request, buying);
    }
}

contract PresetResolutionFV {
    PresetResolutionHost private host;

    function setUp() public {
        host = new PresetResolutionHost();
    }

    function check_DirectionalPresetPreservesIndependentLimits(bool buying, uint8 second) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Preset, (buying, second)));
        assert(reached);
    }

    function path_Preset(bool buying, uint8 second) external view {
        PoolId id = PoolId.wrap(bytes32(uint256(1)));
        bytes32 hash = keccak256(abi.encode(host.preset(id, buying)));
        bytes memory packed = abi.encodePacked(bytes1(0x01), uint8(17), second);
        _reject(id, !buying, hash, packed);
        _reject(PoolId.wrap(bytes32(uint256(2))), buying, hash, packed);
        (BasketConversionRoute[] memory routes, uint256[] memory limits) = host.resolve(id, buying, hash, packed);
        assert(keccak256(abi.encode(routes)) == hash && routes.length == 2);
        assert(routes[0].currencies.length == 2 && routes[1].currencies.length == 1);
        assert(routes[0].hookData[0][0] == (buying ? bytes1(0x01) : bytes1(0x02)));
        assert(limits.length == 2 && limits[0] == 17 && limits[1] == second);
    }

    function test_BuyPresetWithZeroSecondLimit() public {
        check_DirectionalPresetPreservesIndependentLimits(true, 0);
    }

    function test_SellPresetWithMaximumSecondByte() public {
        check_DirectionalPresetPreservesIndependentLimits(false, 255);
    }

    function _reject(PoolId id, bool buying, bytes32 hash, bytes memory limits) private view {
        (bool ok, bytes memory result) =
            address(host).staticcall(abi.encodeCall(host.resolve, (id, buying, hash, limits)));
        assert(!ok && bytes4(result) == LibBasketConversion.InvalidConversionPreset.selector);
    }
}
