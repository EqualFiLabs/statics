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

contract ManagerCollectionModel {
    mapping(address => mapping(uint256 => uint256)) public balanceOf;
    bool private opened;

    function mint(address to, uint256 id, uint256 v) external {
        balanceOf[to][id] += v;
    }

    function burn(address from, uint256 id, uint256 v) external {
        require(opened);
        balanceOf[from][id] -= v;
    }

    function take(address token, address receiver, uint256 amount) external {
        require(opened);
        require(ERC20(token).transfer(receiver, amount));
    }

    function unlock(bytes calldata data) external returns (bytes memory) {
        require(!opened);
        opened = true;
        bytes memory out = IUnlockCallback(msg.sender).unlockCallback(data);
        opened = false;
        return out;
    }
}

contract CollectionHook is StaticsBasketHook {
    constructor(IPoolManager pm, address host) StaticsBasketHook(pm, host, 50, 50, address(0x1111)) {}
    function validateHookAddress(BaseHook) internal pure override {}

    function collect(PoolId id, Currency asset, uint256 amount) external {
        _accrueSwapLegFee(id, asset, amount * 200, amount, true);
    }
}

contract CollectionHost is CustodyFVHost {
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

    function activate(PoolId id, CollectionHook h, address creator) external {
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

contract CollectionFV is Test {
    CollectionHost h;
    CollectionHook hook;
    CustodyFVAsset a;
    ManagerCollectionModel pm;
    PoolId id;
    address constant A = address(0x8100);

    function setUp() public {
        vm.warp(100 hours);
        pm = new ManagerCollectionModel();
        h = new CollectionHost();
        a = new CustodyFVAsset();
        hook = new CollectionHook(IPoolManager(address(pm)), address(h));
        h.configureBasket(0, address(a));
        id = h.configureMarket(0, address(a), address(hook), address(0x8921));
        h.activate(id, hook, address(0x8921));
        a.mint(address(this), 256);
        a.approve(address(h), 256);
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = 256;
        h.mint(0, 256, A, amounts);
    }

    function check_collection(bool wasReady, bool change) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.path, (wasReady, change)));
        assert(ok);
    }

    function path(bool ready, bool change) external {
        if (ready) vm.warp(124 hours);
        address x = address(a);
        Currency c = Currency.wrap(x);
        a.mint(address(pm), 10037);
        hook.collect(id, c, 10037);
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
