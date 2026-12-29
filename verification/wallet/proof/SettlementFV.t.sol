// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {IUnlockCallback} from "@uniswap/v4-core/src/interfaces/callback/IUnlockCallback.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {BeforeSwapDelta, BeforeSwapDeltaLibrary} from "@uniswap/v4-core/src/types/BeforeSwapDelta.sol";
import {BaseHook} from "@uniswap/v4-periphery/src/utils/BaseHook.sol";
import {BasketSettlementFacet} from "../../src/facets/BasketSettlementFacet.sol";
import {ProtocolPoolMaintenanceFacet} from "../../src/facets/ProtocolPoolMaintenanceFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketDeployment} from "../../src/libraries/LibBasketDeployment.sol";
import {LibBasketMarkets} from "../../src/libraries/LibBasketMarkets.sol";
import {LibProtocolPools} from "../../src/libraries/LibProtocolPools.sol";
import {StaticsBasketHook} from "../../src/liquidity/StaticsBasketHook.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CustodyFVAsset, CustodyFVHost} from "./CustodyFV.t.sol";

/// @dev Supplies an already-priced swap leg and prefunded claim inventory. Pricing and
/// flash accounting are exercised separately by the real PoolManager flow fixture.
contract SettlementManagerFV {
    using BeforeSwapDeltaLibrary for BeforeSwapDelta;
    mapping(address => mapping(uint256 => uint256)) public balanceOf;
    bool private opened;

    function priceSpecifiedLeg(PoolKey calldata key, SwapParams calldata params) external returns (int128) {
        require(!opened);
        opened = true;
        (, BeforeSwapDelta delta,) = key.hooks.beforeSwap(msg.sender, key, params, "");
        opened = false;
        return delta.getSpecifiedDelta();
    }

    function mint(address to, uint256 id, uint256 value) external {
        require(opened && msg.sender == to);
        balanceOf[to][id] += value;
    }

    function burn(address from, uint256 id, uint256 value) external {
        require(opened && msg.sender == from);
        balanceOf[from][id] -= value;
    }

    function take(address token, address receiver, uint256 amount) external {
        require(opened);
        assert(StaticsBasketToken(token).transfer(receiver, amount));
    }

    function unlock(bytes calldata data) external returns (bytes memory) {
        require(!opened);
        opened = true;
        bytes memory result = IUnlockCallback(msg.sender).unlockCallback(data);
        opened = false;
        return result;
    }

    function exttload(bytes32) external view returns (bytes32) {
        return opened ? bytes32(uint256(1)) : bytes32(0);
    }
}

contract SettlementHookFV is StaticsBasketHook {
    constructor(IPoolManager manager, address host) StaticsBasketHook(manager, host, 50, 50, address(0x1111)) {}
    function validateHookAddress(BaseHook) internal pure override {}
}

contract SettlementHostFV is CustodyFVHost, BasketSettlementFacet {
    address private immutable maintenance = address(new ProtocolPoolMaintenanceFacet());

    function configureBoundBasket(address asset, IPoolManager manager) external returns (StaticsBasketToken token) {
        token = new StaticsBasketToken("Basket", "BASKET", address(this), 0, manager);
        address[] memory constituents = new address[](1);
        constituents[0] = asset;
        address[3] memory excluded;
        StaticsBasketRewardLedger ledger =
            new StaticsBasketRewardLedger(address(this), address(manager), address(token), constituents, excluded);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());

        LibBasket.Basket storage basket = LibBasket.basketStorage().baskets[0];
        basket.token = address(token);
        basket.status = IStaticsBasket.BasketStatus.Active;
        basket.assets.push(asset);
        basket.bundleAmounts.push(1 ether);
        LibBasket.registerToken(address(token), 0);
    }

    function activate(PoolId id, SettlementHookFV hook, address creator) external returns (PoolKey memory key) {
        LibBasketDeployment.deploymentStorage().basketHook = address(hook);
        LibProtocolPools.protocolPoolStorage().revenueTipBps = 1000;
        key = LibBasketMarkets.requireMarket(id).key;
        hook.registerPool(key, StaticsBasketHook.PoolKind.BasketCanonical, creator);
        hook.setPoolFeeRate(id, 1703, 4791);
        hook.setBasketFeeAllocation(StaticsBasketHook.BasketFeeAllocation(1300, 3001, 2400, 2799));
    }

    function settleProtocolPoolRevenue(PoolId, address) external returns (uint256, uint256) {
        address implementation = maintenance;
        assembly ("memory-safe") {
            let pointer := mload(0x40)
            calldatacopy(pointer, 0, calldatasize())
            let success := delegatecall(gas(), implementation, pointer, calldatasize(), 0, 0)
            returndatacopy(pointer, 0, returndatasize())
            if iszero(success) { revert(pointer, returndatasize()) }
            return(pointer, returndatasize())
        }
    }

    function protocolPoolSwapsBlocked(PoolId) external pure returns (bool) {
        return false;
    }

    function protocolPolFundingConfig(PoolId) external pure returns (bool, bool, uint16) {
        return (false, false, 0);
    }

    function canAccrueStakerRewards(address) external pure returns (bool) {
        return false;
    }
}

contract SettlementFV is Test {
    uint256 private constant OPEN = 100 hours;
    uint256 private constant WALLET = 256;
    uint256 private constant INVENTORY = 512;
    uint256 private constant PRICED = 64027;
    address private constant HOLDER = address(0xA101);
    address private constant CREATOR = address(0xA102);
    SettlementManagerFV private manager;
    SettlementHostFV private host;
    SettlementHookFV private hook;
    StaticsBasketToken private token;
    CustodyFVAsset private asset;
    PoolKey private key;
    PoolId private id;

    function setUp() public {
        vm.warp(OPEN);
        manager = new SettlementManagerFV();
        host = new SettlementHostFV();
        asset = new CustodyFVAsset();
        token = host.configureBoundBasket(address(asset), IPoolManager(address(manager)));
        hook = new SettlementHookFV(IPoolManager(address(manager)), address(host));
        id = host.configureMarket(0, address(asset), address(hook), CREATOR);
        key = host.activate(id, hook, CREATOR);
        asset.mint(address(this), INVENTORY + WALLET);
        asset.approve(address(host), INVENTORY + WALLET);
        host.mint(0, WALLET, HOLDER, hex"020100");
        host.mint(0, INVENTORY, address(manager), hex"020200");
        vm.warp(OPEN + 24 hours);
    }

    function check_ExactInputBasketTokenSettlement(bool loseEligibility) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Settlement, (true, loseEligibility)));
        assert(reached);
    }

    function check_ExactOutputBasketTokenSettlement(bool loseEligibility) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Settlement, (false, loseEligibility)));
        assert(reached);
    }

    function check_RedemptionFeeCap() public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_RedemptionFeeCap, ()));
        assert(reached);
    }

    function path_Settlement(bool exactInput, bool loseEligibility) external {
        assert(token.rewardLedger().effectiveEligibleShares() == WALLET);
        uint256 amount = _materialize(exactInput);
        uint256 holderShare = amount * 3001 / 10_000;
        uint256 creator = amount / 20;
        uint256 treasury = amount - holderShare - creator;
        uint256 tip = treasury / 10;
        assert(holderShare != 0 && creator != 0 && tip != 0);
        assert(hook.pendingFeeDistribution(id, Currency.wrap(address(token))).basketStaker == holderShare);

        if (loseEligibility) {
            vm.warp(OPEN + 25 hours);
            vm.prank(HOLDER);
            host.redeem(0, WALLET, HOLDER, hex"020100");
            assert(token.rewardLedger().effectiveEligibleShares() == 0);
        }

        _collect(amount, tip);
        uint256 paid = loseEligibility ? 0 : holderShare;
        assert(host.basketHolderRewardReserve(0, address(token)) == paid);
        assert(host.basketHolderEarned(0, HOLDER, address(token)) == paid);
        assert(host.claimBasketHolderRewardFor(0, HOLDER, address(token)) == paid);
        assert(host.basketHolderRewardReserve(0, address(token)) == 0);
        assert(token.balanceOf(HOLDER) == (loseEligibility ? 0 : WALLET + paid));
        assert(token.rewardLedger().effectiveEligibleShares() == (loseEligibility ? 0 : WALLET));
        _verifyCustody(amount, paid, tip, creator, treasury + holderShare - paid);
    }

    function path_RedemptionFeeCap() external {
        host.configureRedeemFee(0, 257);
        vm.prank(HOLDER);
        uint256[] memory paid = host.redeem(0, WALLET, HOLDER, hex"0100");
        assert(paid[0] == 0 && asset.balanceOf(HOLDER) == 0 && token.balanceOf(HOLDER) == 0);
        assert(token.rewardLedger().effectiveEligibleShares() == 0);
        (uint256 vault, uint256 reserved) = host.backing(0, address(asset));
        (uint256 total, uint256 fees, uint256 treasury) = host.custody(address(asset));
        assert(vault == INVENTORY && reserved == INVENTORY);
        assert(fees == WALLET && treasury == WALLET && total == INVENTORY + WALLET);
        assert(total == asset.balanceOf(address(host)) && host.basketHolderRewardReserve(0, address(asset)) == 0);
    }

    function testReachabilityExactInputHolderPayout() public {
        check_ExactInputBasketTokenSettlement(false);
    }

    function testReachabilityExactInputDelayedFallback() public {
        check_ExactInputBasketTokenSettlement(true);
    }

    function testReachabilityExactOutputHolderPayout() public {
        check_ExactOutputBasketTokenSettlement(false);
    }

    function testReachabilityExactOutputDelayedFallback() public {
        check_ExactOutputBasketTokenSettlement(true);
    }

    function testReachabilityRedemptionFeeCap() public {
        check_RedemptionFeeCap();
    }

    function _materialize(bool exactInput) private returns (uint256 amount) {
        bool tokenIsFirst = Currency.unwrap(key.currency0) == address(token);
        SwapParams memory params =
            SwapParams(tokenIsFirst == exactInput, exactInput ? -int256(PRICED) : int256(PRICED), 0);
        uint256 pips = exactInput ? 1703 : 4791;
        uint256 denominator = exactInput ? 1_000_000 : 1_000_000 - pips;
        uint256 numerator = PRICED * pips;
        amount = (numerator + denominator - 1) / denominator;
        assert((amount - 1) * denominator < numerator && numerator < amount * denominator);
        assert(manager.priceSpecifiedLeg(key, params) == int128(int256(amount)));
        assert(hook.claimLiability(Currency.wrap(address(token))) == amount);
        assert(manager.balanceOf(address(hook), uint160(address(token))) == amount);
        assert(token.balanceOf(address(manager)) == INVENTORY);
        assert(token.balanceOf(address(host)) == 0);
    }

    function _collect(uint256 amount, uint256 tip) private {
        (uint256 settled, uint256 actualTip) = host.settleProtocolPoolRevenue(id, address(token));
        assert(settled == amount && actualTip == tip && token.balanceOf(address(this)) == tip);
        assert(hook.claimLiability(Currency.wrap(address(token))) == 0);
        assert(manager.balanceOf(address(hook), uint160(address(token))) == 0);
        assert(token.balanceOf(address(manager)) == INVENTORY - amount);
        (uint256 inbound, uint256 outbound) = token.settlementBudgets();
        assert(inbound == 0 && outbound == 0);
        (settled, actualTip) = host.settleProtocolPoolRevenue(id, address(token));
        assert(settled == 0 && actualTip == 0);
    }

    function _verifyCustody(uint256 received, uint256 paid, uint256 tip, uint256 creator, uint256 treasury)
        private
        view
    {
        assert(host.creatorCredit(id, address(token)) == creator);
        (uint256 total, uint256 fees, uint256 heldTreasury) = host.custody(address(token));
        assert(total == token.balanceOf(address(host)) && total == fees);
        assert(fees + paid + tip == received && fees == heldTreasury + creator);
        assert(heldTreasury == treasury - tip);
    }
}
