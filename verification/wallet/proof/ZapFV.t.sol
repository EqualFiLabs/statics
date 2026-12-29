// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import "./CustodyFV.t.sol";
import {BasketConversionFacet} from "../../src/facets/BasketConversionFacet.sol";
import {StaticsBasketConversionZap as Zap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {LibBasketConversion} from "../../src/libraries/LibBasketConversion.sol";
import {LibBasketMint} from "../../src/libraries/LibBasketMint.sol";
import {BasketConversionRoute, BasketConversionRequest} from "../../src/interfaces/IStaticsBasketConversionRoutes.sol";

contract QuoteManagerFV {
    bool open;
    uint256 beforeSync;
    address synced;

    function unlock(bytes calldata data) external returns (bytes memory) {
        require(!open);
        open = true;
        bytes memory out = Zap(msg.sender).unlockCallback(data);
        open = false;
        return out;
    }

    function exttload(bytes32) external view returns (bytes32) {
        return bytes32(uint256(open ? 1 : 0));
    }

    function sync(address token) external {
        require(open);
        synced = token;
        beforeSync = ERC20(token).balanceOf(address(this));
    }

    function settle() external payable returns (uint256) {
        require(open);
        return ERC20(synced).balanceOf(address(this)) - beforeSync;
    }

    function take(address token, address to, uint256 amt) external {
        require(open);
        require(ERC20(token).transfer(to, amt));
    }
}

contract ZapHostFV is BasketHolderRewardsFacet {
    using PoolIdLibrary for PoolKey;
    address private conversion;
    address private redemption;

    function install(address quote, address manager, address zap, address hook)
        external
        returns (PoolId id, StaticsBasketToken t)
    {
        address router = address(0x42042);
        conversion = address(new BasketConversionFacet(hook, zap, router, IPoolManager(manager)));
        redemption = address(new BasketRedemptionFacet());
        t = new StaticsBasketToken("Basket", "B", address(this), 0, IPoolManager(manager));
        {
            address[] memory assets = new address[](1);
            assets[0] = quote;
            address[3] memory excluded = [hook, zap, router];
            StaticsBasketRewardLedger l =
                new StaticsBasketRewardLedger(address(this), manager, address(t), assets, excluded);
            t.bindRewardLedger(l, l.rewardTermsHash());
            LibBasket.BasketStorage storage bs = LibBasket.basketStorage();
            LibBasket.Basket storage b = bs.baskets[0];
            b.token = address(t);
            b.status = IStaticsBasket.BasketStatus.Active;
            b.assets.push(quote);
            b.bundleAmounts.push(1 ether);
            bs.basketDistributors[0][zap] = true;
            bs.mintRedemptionStakerShare[0] = 5001;
            b.mintFeeTiers.push(IStaticsBasket.FeeTier(1, 4));
            b.redemptionFeeTiers.push(IStaticsBasket.FeeTier(1, 4));
            LibBasket.registerToken(address(t), 0);
        }
        (address a, address c) = address(t) < quote ? (address(t), quote) : (quote, address(t));
        PoolKey memory key = PoolKey(Currency.wrap(a), Currency.wrap(c), 0, 1, IHooks(hook));
        id = key.toId();
        LibBasketMarkets.register(key, hook, 0, quote);
        LibBasketMarkets.marketStorage().markets[id].conversion = true;
    }

    function basket(uint256) external view returns (IStaticsBasket.BasketView memory v) {
        LibBasket.Basket storage b = LibBasket.basketStorage().baskets[0];
        v.status = b.status;
        v.assets = b.assets;
        v.token = b.token;
    }

    function isBasketToken(address a) external view returns (bool) {
        return LibBasket.isBasketToken(a);
    }

    function basketStatus(uint256) external view returns (IStaticsBasket.BasketStatus) {
        return LibBasket.basketStorage().baskets[0].status;
    }

    function isBasketDistributor(uint256 id, address a) external view returns (bool) {
        return LibBasket.basketStorage().basketDistributors[id][a];
    }

    function protocolPoolSwapsBlocked(PoolId) external pure returns (bool) {
        return false;
    }

    function quoteMint(uint256 id, uint256 shares) external view returns (uint256[] memory) {
        LibBasket.Basket storage b = LibBasket.basketStorage().baskets[id];
        return LibBasketMint.quote(b, shares, ERC20(b.token).totalSupply(), false).amountsIn;
    }

    function assertBacking(address a, uint256 n) external view {
        assert(LibBasket.basketStorage().vaultBalances[0][a] == n);
        assert(LibCustody.accountReserved(LibCustody.basketAccount(0), a) == n);
    }

    fallback() external {
        address impl = msg.sig == BasketRedemptionFacet.redeem.selector ? redemption : conversion;
        assembly {
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), impl, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            if iszero(ok) { revert(0, returndatasize()) }
            return(0, returndatasize())
        }
    }
}

contract ZapFV is Test {
    CustodyFVAsset q;
    ZapHostFV host;
    Zap z;
    QuoteManagerFV pm;
    PoolId id;
    StaticsBasketToken t;
    address constant A = address(0xa011);
    address constant B = address(0xb011);

    function setUp() public {
        vm.warp(100 hours);
        pm = new QuoteManagerFV();
        host = new ZapHostFV();
        q = new CustodyFVAsset();
        z = new Zap(IPoolManager(address(pm)), IStaticsBasket(address(host)), address(this));
        (id, t) = host.install(address(q), address(pm), address(z), address(this));
        q.mint(address(pm), 1000);
        q.mint(address(this), 1000);
        q.approve(address(z), 1000);
        assert(z.buy(id, 128, A, request(132)) == 132);
        vm.warp(124 hours);
    }

    function request(uint256 limit) internal view returns (BasketConversionRequest memory r) {
        r.limit = limit;
        r.deadline = 1000 hours;
        assert(limit <= type(uint8).max);
        r.routeLimits = abi.encodePacked(bytes1(0x01), uint8(limit));
        r.routes = new BasketConversionRoute[](1);
        r.routes[0].currencies = new address[](1);
        r.routes[0].currencies[0] = address(q);
    }

    function check_zap(bool wait) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.path, (wait)));
        assert(ok);
    }

    function path(bool wait) external {
        assert(z.buy(id, 64, B, request(68)) == 68);
        assert(host.basketHolderEarned(0, A, address(q)) == 2);
        host.assertBacking(address(q), 192);
        if (wait) vm.warp(148 hours);
        assert(t.rewardLedger().effectiveEligibleShares() == (wait ? 192 : 128));
        vm.prank(B);
        t.approve(address(z), 64);
        BasketConversionRequest memory r = request(60);
        vm.prank(B);
        assert(z.sell(id, 64, B, r) == 60);
        assert(t.balanceOf(B) == 0 && q.balanceOf(B) == 60 && t.balanceOf(address(z)) == 0);
        assert(t.rewardLedger().effectiveEligibleShares() == 128);
        host.assertBacking(address(q), 128);
        assert(host.basketHolderRewardReserve(0, address(q)) == 4 && host.basketHolderEarned(0, B, address(q)) == 0);
        assert(host.claimBasketHolderRewardFor(0, A, address(q)) == 4);
        assert(q.balanceOf(A) == 4 && q.balanceOf(address(pm)) == 1000 && q.balanceOf(address(host)) == 136);
        host.assertBacking(address(q), 128);
    }

    function check_limitRollback(bool sell) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.rollback, (sell)));
        assert(ok);
    }

    function rollback(bool sell) external {
        bool ok;
        bytes memory ret;
        if (sell) {
            vm.prank(A);
            t.approve(address(z), 64);
            BasketConversionRequest memory r = request(60);
            r.limit = 61;
            vm.prank(A);
            (ok, ret) = address(z).call(abi.encodeCall(z.sell, (id, 64, A, r)));
        } else {
            BasketConversionRequest memory r = request(68);
            r.limit = 67;
            (ok, ret) = address(z).call(abi.encodeCall(z.buy, (id, 64, B, r)));
        }
        assert(!ok && bytes4(ret) == LibBasketConversion.ConversionBound.selector);
        assert(t.totalSupply() == 128 && t.balanceOf(A) == 128 && t.balanceOf(B) == 0);
        assert(t.rewardLedger().effectiveEligibleShares() == 128 && host.basketHolderRewardReserve(0, address(q)) == 0);
        assert(q.balanceOf(address(pm)) == 1000 && q.balanceOf(address(host)) == 132);
        host.assertBacking(address(q), 128);
    }

    function test_pending() public {
        check_zap(false);
    }

    function test_mature() public {
        check_zap(true);
    }

    function test_sellBound() public {
        check_limitRollback(true);
    }

    function test_buyBound() public {
        check_limitRollback(false);
    }
}
