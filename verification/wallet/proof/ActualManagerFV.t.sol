// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import "./CustodyFV.t.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";
import {BaseHook} from "@uniswap/v4-periphery/src/utils/BaseHook.sol";
import {IUnlockCallback} from "@uniswap/v4-core/src/interfaces/callback/IUnlockCallback.sol";
import {ProtocolPoolMaintenanceFacet} from "../../src/facets/ProtocolPoolMaintenanceFacet.sol";
import {LibBasketDeployment} from "../../src/libraries/LibBasketDeployment.sol";
import {LibBasketHolderRewards} from "../../src/libraries/LibBasketHolderRewards.sol";
import {LibProtocolPools} from "../../src/libraries/LibProtocolPools.sol";

contract ManagerHook is StaticsBasketHook {
    constructor(IPoolManager pm, address host) StaticsBasketHook(pm, host, 50, 50, address(0x1111)) {}
    function validateHookAddress(BaseHook) internal pure override {}

    function collect(PoolId id, Currency asset, uint256 amount) external {
        _accrueSwapLegFee(id, asset, amount * 200, amount, true);
    }
}

contract ManagerHost is CustodyFVHost {
    address immutable maintenance = address(new ProtocolPoolMaintenanceFacet());

    function settleProtocolPoolRevenue(PoolId, address) external returns (uint256, uint256) {
        address impl = maintenance;
        assembly {
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), impl, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            if iszero(ok) { revert(0, returndatasize()) }
            return(0, returndatasize())
        }
    }

    function configureBoundBasket(uint256 basketId, address asset, address manager)
        external
        returns (StaticsBasketToken token)
    {
        token = new StaticsBasketToken("Basket", "BASKET", address(this), basketId, IPoolManager(manager));
        address[] memory constituents = new address[](1);
        constituents[0] = asset;
        address[3] memory excluded;
        StaticsBasketRewardLedger ledger =
            new StaticsBasketRewardLedger(address(this), manager, address(token), constituents, excluded);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());

        LibBasket.Basket storage basket = LibBasket.basketStorage().baskets[basketId];
        basket.token = address(token);
        basket.status = IStaticsBasket.BasketStatus.Active;
        basket.assets.push(asset);
        basket.bundleAmounts.push(1 ether);
        LibBasket.registerToken(address(token), basketId);
    }

    function activate(PoolId id, ManagerHook h, address creator) external {
        LibBasketDeployment.deploymentStorage().basketHook = address(h);
        LibProtocolPools.protocolPoolStorage().revenueTipBps = 1000;
        PoolKey memory k = LibBasketMarkets.requireMarket(id).key;
        h.registerPool(k, StaticsBasketHook.PoolKind.BasketCanonical, creator);
    }

    function canAccrueBasketCurrencyRewards(PoolId id, address a, uint256 v) external view returns (bool) {
        (bool ok, uint256 b) = LibBasketMarkets.rewardBasket(id, a);
        return ok && LibBasketHolderRewards.canAllocate(b, a, v);
    }

    function protocolPolFundingConfig(PoolId) external pure returns (bool, bool, uint16) {
        return (false, false, 0);
    }

    function canAccrueStakerRewards(address) external pure returns (bool) {
        return false;
    }
    function authorizeBasketPoolClaim(PoolId, Currency, address, uint256) external pure {}
}

contract ActualManagerFV is Test {
    ManagerHost h;
    ManagerHook hook;
    CustodyFVAsset a;
    IPoolManager pm;
    PoolId id;
    address constant A = address(0x8100);

    function setUp() public {
        vm.warp(100 hours);
        pm = deploy();
        h = new ManagerHost();
        a = new CustodyFVAsset();
        hook = new ManagerHook(IPoolManager(address(pm)), address(h));
        h.configureBoundBasket(0, address(a), address(pm));
        id = h.configureMarket(0, address(a), address(hook), address(0x8921));
        h.activate(id, hook, address(0x8921));
        a.mint(address(this), 256);
        a.approve(address(h), 256);
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = 256;
        h.mint(0, 256, A, amounts);
    }

    function deploy() private returns (IPoolManager) {
        bytes memory init = abi.encodePacked(hex"00", abi.encode(address(this)));
        address m;
        assembly { m := create(0, add(init, 32), mload(init)) }
        require(m.code.length != 0);
        return IPoolManager(m);
    }

    function unlockCallback(bytes calldata data) external returns (bytes memory) {
        require(msg.sender == address(pm));
        uint256 amount = abi.decode(data, (uint256));
        Currency currency = Currency.wrap(address(a));
        pm.sync(currency);
        assert(a.transfer(address(pm), amount));
        assert(pm.settleFor(address(hook)) == amount);
        hook.collect(id, currency, amount);
        return "";
    }

    function check_collection(bool wasReady, bool change) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.path, (wasReady, change)));
        assert(ok);
    }

    function path(bool ready, bool change) external {
        if (ready) vm.warp(124 hours);
        address x = address(a);
        Currency c = Currency.wrap(x);
        a.mint(address(this), 10037);
        pm.unlock(abi.encode(uint256(10037)));
        assert(hook.claimLiability(c) == 10037 && pm.balanceOf(address(hook), uint160(x)) == 10037);
        assert(hook.pendingFeeDistribution(id, c).basketStaker == (ready ? 3011 : 0));
        if (change && ready) {
            uint256[] memory amounts = new uint256[](1);
            amounts[0] = 256;
            vm.prank(A);
            h.redeem(0, 256, A, amounts);
        }
        if (change && !ready) vm.warp(124 hours);
        uint256 keep = ready && !change ? 3011 : 0;
        (uint256 gross, uint256 tip) = h.settleProtocolPoolRevenue(id, x);
        assert(gross == 10037 && tip == 652 && a.balanceOf(address(this)) == tip);
        assert(hook.claimLiability(c) == 0 && pm.balanceOf(address(hook), uint160(x)) == 0);
        assert(a.balanceOf(address(pm)) == 0 && h.creatorCredit(id, x) == 501);
        assert(h.basketHolderRewardReserve(0, x) == keep && h.basketHolderEarned(0, A, x) == keep);
        (gross, tip) = h.settleProtocolPoolRevenue(id, x);
        assert(gross == 0 && tip == 0);
        uint256 beforeClaim = a.balanceOf(A);
        assert(h.claimBasketHolderRewardFor(0, A, x) == keep);
        assert(a.balanceOf(A) == beforeClaim + keep && h.basketHolderRewardReserve(0, x) == 0);
        verifyCustody(x, ready && change ? 0 : 256, keep);
    }

    function verifyCustody(address x, uint256 backing, uint256 holder) internal view {
        (uint256 vault, uint256 reserved) = h.backing(0, x);
        assert(vault == backing && reserved == backing);
        (uint256 total, uint256 fees, uint256 treasury) = h.custody(x);
        assert(total == a.balanceOf(address(h)) && total == backing + fees);
        assert(fees + holder + 652 == 10037 && treasury + 501 == fees);
    }

    function test_receipt() public {
        check_collection(true, false);
    }

    function test_expired() public {
        check_collection(true, true);
    }

    function test_tooEarly() public {
        check_collection(false, false);
    }

    function test_warmDuring() public {
        check_collection(false, true);
    }
}
