// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {BaseHook} from "@uniswap/v4-periphery/src/utils/BaseHook.sol";
import {BeforeSwapDelta, BeforeSwapDeltaLibrary} from "@uniswap/v4-core/src/types/BeforeSwapDelta.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {BasketSettlementFacet} from "../../src/facets/BasketSettlementFacet.sol";
import {StaticsBasketConversionHook} from "../../src/liquidity/StaticsBasketConversionHook.sol";
import {IStaticsBasketConversion} from "../../src/interfaces/IStaticsBasketConversion.sol";
import {IStaticsBasketSettlement} from "../../src/interfaces/IStaticsBasketSettlement.sol";
import {LibDiamond} from "../../src/libraries/LibDiamond.sol";
import "./ZapFV.t.sol";

/// @dev Models an already-open manager and exact physical takes/settlements.
/// It supplies the v4-authenticated sender to the real public hook callback.
/// Delta netting, arbitrary unlock callers and AMM pricing remain integration premises.
contract RouterSettlementManagerFV is QuoteManagerFV {
    function begin() external {
        require(!open);
        open = true;
    }

    function end() external {
        require(open);
        open = false;
    }

    function settleFor(address) external view returns (uint256) {
        require(open);
        return ERC20(synced).balanceOf(address(this)) - beforeSync;
    }

    function invoke(address hook, address sender, PoolKey calldata key, SwapParams calldata params, bytes calldata data)
        external
        returns (bytes4, BeforeSwapDelta, uint24)
    {
        require(open);
        return IHooks(hook).beforeSwap(sender, key, params, data);
    }
}

/// @dev The callback executes the unchanged production implementation. Address-bit
/// validation is omitted for this bounded fixture. Real manager integration mines the hook.
contract RouterSettlementHookFV is StaticsBasketConversionHook {
    constructor(IPoolManager manager, IStaticsBasket core) StaticsBasketConversionHook(manager, core) {}
    function validateHookAddress(BaseHook) internal pure override {}
}

/// @dev Direct installation bounds the launch lifecycle. Conversion, redemption,
/// settlement authentication, token permissions, ledger updates and custody run production code.
contract RouterSettlementHostFV is BasketHolderRewardsFacet {
    using PoolIdLibrary for PoolKey;

    address private conversion;
    address private redemption;
    address private immutable settlement = address(new BasketSettlementFacet());

    constructor() {
        LibDiamond.initializeOwnership(msg.sender);
    }

    function install(address quote, address manager, address zap, address hook)
        external
        returns (PoolId id, StaticsBasketToken token, PoolKey memory key)
    {
        conversion = address(new BasketConversionFacet(hook, zap, address(0x42042), IPoolManager(manager)));
        redemption = address(new BasketRedemptionFacet());
        token = _installToken(quote, manager, zap, hook);
        (id, key) = _register(token, quote, hook);
    }

    function _installToken(address quote, address manager, address zap, address hook)
        private
        returns (StaticsBasketToken token)
    {
        token = new StaticsBasketToken("Router Shares", "ROUTE", address(this), 0, IPoolManager(manager));
        {
            address[] memory constituents = new address[](1);
            constituents[0] = quote;
            address[3] memory excluded = [hook, zap, address(0x42042)];
            StaticsBasketRewardLedger ledger =
                new StaticsBasketRewardLedger(address(this), manager, address(token), constituents, excluded);
            token.bindRewardLedger(ledger, ledger.rewardTermsHash());
        }
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[0];
        configured.token = address(token);
        configured.status = IStaticsBasket.BasketStatus.Active;
        configured.assets.push(quote);
        configured.bundleAmounts.push(1 ether);
        LibBasket.basketStorage().basketDistributors[0][zap] = true;
        LibBasket.registerToken(address(token), 0);
    }

    function _register(StaticsBasketToken token, address quote, address hook)
        private
        returns (PoolId id, PoolKey memory key)
    {
        (address first, address second) = address(token) < quote ? (address(token), quote) : (quote, address(token));
        key = PoolKey(Currency.wrap(first), Currency.wrap(second), 0, 1, IHooks(hook));
        id = key.toId();
        LibBasketMarkets.register(key, hook, 0, quote);
        LibBasketMarkets.marketStorage().markets[id].conversion = true;
    }

    function basket(uint256) external view returns (IStaticsBasket.BasketView memory view_) {
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[0];
        view_.status = configured.status;
        view_.assets = configured.assets;
        view_.token = configured.token;
    }

    function basketStatus(uint256) external view returns (IStaticsBasket.BasketStatus) {
        return LibBasket.basketStorage().baskets[0].status;
    }

    function isBasketDistributor(uint256 id, address account) external view returns (bool) {
        return LibBasket.basketStorage().basketDistributors[id][account];
    }

    function protocolPoolSwapsBlocked(PoolId) external pure returns (bool) {
        return false;
    }

    function quoteMint(uint256 id, uint256 shares) external view returns (uint256[] memory) {
        LibBasket.Basket storage configured = LibBasket.basketStorage().baskets[id];
        return LibBasketMint.quote(configured, shares, ERC20(configured.token).totalSupply(), false).amountsIn;
    }

    function grantOpening(uint256 inbound, uint256 outbound) external {
        StaticsBasketToken(LibBasket.basketStorage().baskets[0].token).authorizePoolSettlement(inbound, outbound);
    }

    function assertBacking(address asset, uint256 amount) external view {
        assert(LibBasket.basketStorage().vaultBalances[0][asset] == amount);
        assert(LibCustody.accountReserved(LibCustody.basketAccount(0), asset) == amount);
        assert(LibCustody.globalReserved(asset) == amount);
    }

    fallback() external {
        address target = conversion;
        if (msg.sig == BasketRedemptionFacet.redeem.selector) {
            target = redemption;
        } else if (
            msg.sig == IStaticsBasketSettlement.authorizeBasketPoolClaim.selector
                || msg.sig == IStaticsBasketSettlement.authorizeBasketPoolSettlement.selector
                || msg.sig == IStaticsBasketSettlement.validateBasketPool.selector
                || msg.sig == IStaticsBasketSettlement.isBasketToken.selector
        ) {
            target = settlement;
        }
        assembly ("memory-safe") {
            calldatacopy(0, 0, calldatasize())
            let success := delegatecall(gas(), target, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            if iszero(success) { revert(0, returndatasize()) }
            return(0, returndatasize())
        }
    }
}

contract RouterSettlementFV is Test {
    using BeforeSwapDeltaLibrary for BeforeSwapDelta;

    address private constant HOLDER = address(0xA11CE);
    address private constant ROUTER = address(0x42042);
    address private constant OTHER = address(0xCA11);
    uint256 private constant SUPPLY = 128;
    uint256 private constant INVENTORY = 1000;

    RouterSettlementManagerFV private manager;
    RouterSettlementHostFV private host;
    RouterSettlementHookFV private hook;
    CustodyFVAsset private quote;
    StaticsBasketToken private token;
    Zap private zap;
    PoolKey private key;
    PoolId private id;

    function setUp() public {
        vm.warp(100 hours);
        manager = new RouterSettlementManagerFV();
        host = new RouterSettlementHostFV();
        quote = new CustodyFVAsset();
        hook = new RouterSettlementHookFV(IPoolManager(address(manager)), IStaticsBasket(address(host)));
        zap = new Zap(IPoolManager(address(manager)), IStaticsBasket(address(host)), address(hook));
        (id, token, key) = host.install(address(quote), address(manager), address(zap), address(hook));
        quote.mint(address(manager), INVENTORY);
        quote.mint(address(this), INVENTORY);
        quote.approve(address(zap), INVENTORY);
        assert(zap.buy(id, SUPPLY, HOLDER, _request(SUPPLY)) == SUPPLY);
        vm.prank(HOLDER);
        token.approve(address(host), SUPPLY);
        vm.warp(124 hours);
    }

    function check_RouterSalePreservesOpening(uint256 amount, uint256 inbound, uint256 outbound) public {
        _bounds(amount, inbound, outbound);
        (bool success,) = address(this).call(abi.encodeCall(this.sale, (amount, inbound, outbound, true, false)));
        assert(success);
    }

    function check_ExternalSaleAddsInbound(uint256 amount, uint256 inbound, uint256 outbound) public {
        _bounds(amount, inbound, outbound);
        (bool success,) = address(this).call(abi.encodeCall(this.sale, (amount, inbound, outbound, false, false)));
        assert(success);
    }

    function check_BuyAddsOutbound(uint256 amount, uint256 inbound, uint256 outbound) public {
        _bounds(amount, inbound, outbound);
        (bool success,) = address(this).call(abi.encodeCall(this.buy, (amount, inbound, outbound)));
        assert(success);
    }

    function check_LateBoundRollbackAndRetry(uint256 amount, uint256 inbound, uint256 outbound) public {
        _bounds(amount, inbound, outbound);
        (bool success,) = address(this).call(abi.encodeCall(this.sale, (amount, inbound, outbound, true, true)));
        assert(success);
    }

    function _bounds(uint256 amount, uint256 inbound, uint256 outbound) private pure {
        vm.assume(amount > 0 && amount <= 64);
        vm.assume(inbound <= type(uint64).max && outbound <= type(uint64).max);
    }

    // Opening permissions, conversion and all transient observations stay in this one call frame.
    function sale(uint256 amount, uint256 inbound, uint256 outbound, bool configured, bool failFirst) external {
        assert(msg.sender == address(this));
        _assertBudgets(0, 0);
        manager.begin();
        vm.prank(ROUTER);
        IStaticsBasketConversion(address(host)).prefundBasketConversion(id, HOLDER, amount);
        host.grantOpening(inbound, outbound);
        if (failFirst) {
            bytes32 before = _snapshot();
            BasketConversionRequest memory rejected = _request(amount);
            rejected.limit = amount + 1;
            (bool success, bytes memory result) = address(manager)
                .call(
                    abi.encodeCall(
                        manager.invoke, (address(hook), ROUTER, key, _params(amount, false), abi.encode(rejected))
                    )
                );
            assert(!success && bytes4(result) == LibBasketConversion.ConversionBound.selector);
            assert(_snapshot() == before);
        }
        BeforeSwapDelta delta = _invoke(amount, false, configured ? ROUTER : OTHER);
        _assertDelta(delta, amount, false);
        _assertBudgets(configured ? inbound : inbound + amount, outbound);
        assert(token.totalSupply() == SUPPLY - amount && token.balanceOf(HOLDER) == SUPPLY - amount);
        assert(token.balanceOf(address(manager)) == 0 && token.balanceOf(address(hook)) == 0);
        assert(token.allowance(HOLDER, address(host)) == SUPPLY - amount);
        assert(quote.balanceOf(address(manager)) == INVENTORY + amount);
        assert(quote.balanceOf(address(host)) == SUPPLY - amount && quote.balanceOf(address(hook)) == 0);
        assert(token.rewardLedger().effectiveEligibleShares() == SUPPLY - amount);
        host.assertBacking(address(quote), SUPPLY - amount);
        manager.end();
    }

    function buy(uint256 amount, uint256 inbound, uint256 outbound) external {
        assert(msg.sender == address(this));
        _assertBudgets(0, 0);
        manager.begin();
        host.grantOpening(inbound, outbound);
        BeforeSwapDelta delta = _invoke(amount, true, ROUTER);
        _assertDelta(delta, amount, true);
        _assertBudgets(inbound, outbound + amount);
        assert(token.totalSupply() == SUPPLY + amount && token.balanceOf(HOLDER) == SUPPLY);
        assert(token.balanceOf(address(manager)) == amount && token.balanceOf(address(hook)) == 0);
        assert(quote.balanceOf(address(manager)) == INVENTORY - amount);
        assert(quote.balanceOf(address(host)) == SUPPLY + amount && quote.balanceOf(address(hook)) == 0);
        assert(token.rewardLedger().effectiveEligibleShares() == SUPPLY);
        host.assertBacking(address(quote), SUPPLY + amount);
        manager.end();
    }

    function _snapshot() private view returns (bytes32) {
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        return keccak256(
            abi.encode(
                inbound,
                outbound,
                token.totalSupply(),
                token.balanceOf(HOLDER),
                token.balanceOf(address(manager)),
                token.balanceOf(address(hook)),
                quote.balanceOf(address(host)),
                quote.balanceOf(address(manager)),
                quote.balanceOf(address(hook)),
                token.rewardLedger().effectiveEligibleShares()
            )
        );
    }

    function _assertBudgets(uint256 inbound, uint256 outbound) private view {
        (uint256 actualInbound, uint256 actualOutbound) = token.settlementBudgets();
        assert(actualInbound == inbound && actualOutbound == outbound);
    }

    function _invoke(uint256 amount, bool buying, address sender) private returns (BeforeSwapDelta delta) {
        bytes4 selector;
        uint24 fee;
        (selector, delta, fee) =
            manager.invoke(address(hook), sender, key, _params(amount, buying), abi.encode(_request(amount)));
        assert(selector == IHooks.beforeSwap.selector && fee == 0);
    }

    function _params(uint256 amount, bool buying) private view returns (SwapParams memory) {
        bool quoteFirst = Currency.unwrap(key.currency0) == address(quote);
        return SwapParams(buying == quoteFirst, buying ? int256(amount) : -int256(amount), 0);
    }

    function _assertDelta(BeforeSwapDelta delta, uint256 amount, bool buying) private pure {
        int128 signedAmount = int128(int256(amount));
        assert(delta.getSpecifiedDelta() == (buying ? -signedAmount : signedAmount));
        assert(delta.getUnspecifiedDelta() == (buying ? signedAmount : -signedAmount));
    }

    function _request(uint256 amount) private view returns (BasketConversionRequest memory request) {
        request.limit = amount;
        request.deadline = 1000 hours;
        request.routeLimits = abi.encodePacked(bytes1(0x01), uint8(amount));
        request.routes = new BasketConversionRoute[](1);
        request.routes[0].currencies = new address[](1);
        request.routes[0].currencies[0] = address(quote);
    }

    function test_WitnessRouterSalePreservesOpening() public {
        check_RouterSalePreservesOpening(19, 7, 11);
    }

    function test_WitnessExternalSaleAddsInbound() public {
        check_ExternalSaleAddsInbound(23, 13, 17);
    }

    function test_WitnessBuyAddsOutbound() public {
        check_BuyAddsOutbound(29, 19, 23);
    }

    function test_WitnessLateBoundRollbackAndRetry() public {
        check_LateBoundRollbackAndRetry(31, 29, 37);
    }

    function test_ClosedMarketRejectsWithoutChangingOpening() public {
        this.rejectClosedMarket();
    }

    function rejectClosedMarket() external {
        assert(msg.sender == address(this));
        manager.begin();
        host.grantOpening(7, 11);
        _assertBudgets(7, 11);
        IStaticsBasketConversion(address(host)).decommissionBasketConversionMarket(id);
        bytes32 before = _snapshot();
        (bool success, bytes memory result) = address(manager)
            .call(
                abi.encodeCall(
                    manager.invoke, (address(hook), ROUTER, key, _params(17, false), abi.encode(_request(17)))
                )
            );
        assert(!success && bytes4(result) == LibBasketConversion.ConversionUnavailable.selector);
        assert(_snapshot() == before);
        _assertBudgets(7, 11);
        manager.end();
    }

    function test_UnrelatedCallerCannotEnterHook() public {
        this.rejectUnrelatedCaller();
    }

    function rejectUnrelatedCaller() external {
        assert(msg.sender == address(this));
        manager.begin();
        host.grantOpening(7, 11);
        _assertBudgets(7, 11);
        bytes32 before = _snapshot();
        (bool success, bytes memory result) = address(hook)
            .call(abi.encodeCall(hook.beforeSwap, (ROUTER, key, _params(17, false), abi.encode(_request(17)))));
        assert(!success && bytes4(result) == bytes4(keccak256("NotPoolManager()")));
        assert(_snapshot() == before);
        _assertBudgets(7, 11);
        manager.end();
    }
}
