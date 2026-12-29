// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IHooks} from "@uniswap/v4-core/src/interfaces/IHooks.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {BasketMintFacet} from "../../src/facets/BasketMintFacet.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {ProtocolRevenueFacet} from "../../src/facets/ProtocolRevenueFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsProtocolRevenue} from "../../src/interfaces/IStaticsProtocolRevenue.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketMarkets} from "../../src/libraries/LibBasketMarkets.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {LibProtocolRevenue} from "../../src/libraries/LibProtocolRevenue.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";

contract CustodyFVAsset is ERC20 {
    constructor() ERC20("Exact Transfer Constituent", "EXACT") {}

    function mint(address recipient, uint256 amount) external {
        _mint(recipient, amount);
    }
}

/// @dev The holder facet is inherited. The other production facets delegate into the same
/// namespaced storage. Fixture helpers replace setup and expose custody observations.
contract CustodyFVHost is BasketHolderRewardsFacet {
    using PoolIdLibrary for PoolKey;

    address private immutable mintFacet = address(new BasketMintFacet());
    address private immutable redemptionFacet = address(new BasketRedemptionFacet());
    address private immutable revenueFacet = address(new ProtocolRevenueFacet());

    function mint(uint256, uint256, address, bytes calldata) external returns (uint256[] memory) {
        _dispatch(mintFacet);
    }

    function redeem(uint256, uint256, address, bytes calldata) external returns (uint256[] memory) {
        _dispatch(redemptionFacet);
    }

    function routeProtocolSwapFees(PoolId, address, IStaticsProtocolRevenue.ProtocolFeeDistribution calldata) external {
        _dispatch(revenueFacet);
    }

    function _dispatch(address facet) private {
        assembly ("memory-safe") {
            let pointer := mload(0x40)
            calldatacopy(pointer, 0, calldatasize())
            let success := delegatecall(gas(), facet, pointer, calldatasize(), 0, 0)
            returndatacopy(pointer, 0, returndatasize())
            switch success
            case 0 { revert(pointer, returndatasize()) }
            default { return(pointer, returndatasize()) }
        }
    }

    function configureBasket(uint256 basketId, address asset) external returns (StaticsBasketToken token) {
        address manager = address(0xBEEF);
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

    function configureRedeemFee(uint256 id, uint256 fee) external {
        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        baskets.mintRedemptionStakerShare[id] = 5001;
        baskets.baskets[id].redemptionFeeTiers.push(IStaticsBasket.FeeTier(1, fee));
    }

    function configureMintFee(uint256 basketId, uint256 feeShares) external {
        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        baskets.mintRedemptionStakerShare[basketId] = 5_001;
        baskets.baskets[basketId].mintFeeTiers.push(IStaticsBasket.FeeTier(1, feeShares));
    }

    function configureMarket(uint256 basketId, address asset, address hook, address creator) external returns (PoolId) {
        address token = LibBasket.basketStorage().baskets[basketId].token;
        (address first, address second) = token < asset ? (token, asset) : (asset, token);
        PoolKey memory key = PoolKey(Currency.wrap(first), Currency.wrap(second), 3000, 60, IHooks(hook));
        LibBasketMarkets.register(key, creator, basketId, token);
        return key.toId();
    }

    function backing(uint256 basketId, address asset) external view returns (uint256 vault, uint256 reserved) {
        vault = LibBasket.basketStorage().vaultBalances[basketId][asset];
        reserved = LibCustody.accountReserved(LibCustody.basketAccount(basketId), asset);
    }

    function custody(address asset) external view returns (uint256 total, uint256 fees, uint256 treasury) {
        total = LibCustody.globalReserved(asset);
        fees = LibCustody.accountReserved(LibCustody.feeAccount(), asset);
        treasury = LibGlobalRewards.rewardStorage().treasuryAccrued[asset];
    }

    function creatorCredit(PoolId poolId, address asset) external view returns (uint256) {
        return LibProtocolRevenue.creditOf(poolId, asset);
    }
}

contract CustodyFV is Test {
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant SUBMITTER = address(0xCA11);
    uint256 private constant SHARES = 256;
    uint256 private constant START = 100 hours;

    CustodyFVHost private host;
    CustodyFVAsset private asset;
    StaticsBasketToken private basket;
    StaticsBasketToken private otherBasket;
    PoolId private poolId;

    function setUp() public {
        vm.warp(START);
        host = new CustodyFVHost();
        asset = new CustodyFVAsset();
        basket = host.configureBasket(0, address(asset));
        otherBasket = host.configureBasket(1, address(asset));
        poolId = host.configureMarket(0, address(asset), address(this), BOB);
        asset.mint(address(this), 16 * SHARES);
        asset.approve(address(host), type(uint256).max);
        _mint(0, ALICE, 0);
        _mint(1, ALICE, 0);
    }

    function check_paysWalletAfterExitAndIsolatesSharedAsset(uint256 amount, uint256 otherAmount) public {
        vm.assume(amount > 0 && amount <= SHARES);
        vm.assume(otherAmount > 0 && otherAmount <= SHARES);
        (bool reached,) = address(this)
            .call(abi.encodeCall(this.path_paysWalletAfterExitAndIsolatesSharedAsset, (amount, otherAmount)));
        assert(reached);
    }

    function path_paysWalletAfterExitAndIsolatesSharedAsset(uint256 amount, uint256 otherAmount) external {
        _mature();
        _fund(0, amount);
        _fund(1, otherAmount);

        vm.prank(ALICE);
        host.redeem(0, SHARES, ALICE, _packedSingle(SHARES));
        assert(basket.balanceOf(ALICE) == 0);
        assert(host.basketHolderEarned(0, ALICE, address(asset)) == amount);

        vm.prank(SUBMITTER);
        uint256 paid = host.claimBasketHolderRewardFor(0, ALICE, address(asset));
        assert(paid == amount);
        assert(asset.balanceOf(ALICE) == SHARES + amount);
        assert(asset.balanceOf(SUBMITTER) == 0);
        vm.prank(SUBMITTER);
        assert(host.claimBasketHolderRewardFor(0, ALICE, address(asset)) == 0);

        assert(host.basketHolderRewardReserve(0, address(asset)) == 0);
        assert(host.basketHolderRewardReserve(1, address(asset)) == otherAmount);
        assert(host.basketHolderEarned(1, ALICE, address(asset)) == otherAmount);
        assert(otherBasket.balanceOf(ALICE) == SHARES);
        _assertBacking(0, 0);
        _assertBacking(1, SHARES);
        _assertCustody(SHARES + otherAmount, 0, 0);
    }

    function check_optOutRejectsSingleAndSkipsDuplicateBatch(uint256 amount) public {
        vm.assume(amount > 0 && amount <= SHARES);
        (bool reached,) =
            address(this).call(abi.encodeCall(this.path_optOutRejectsSingleAndSkipsDuplicateBatch, (amount)));
        assert(reached);
    }

    function path_optOutRejectsSingleAndSkipsDuplicateBatch(uint256 amount) external {
        _mature();
        _fund(0, amount);
        vm.prank(ALICE);
        host.setBasketHolderThirdPartyClaimsAllowed(false);

        vm.prank(SUBMITTER);
        (bool success, bytes memory result) =
            address(host).call(abi.encodeCall(host.claimBasketHolderRewardFor, (0, ALICE, address(asset))));
        assert(!success);
        assert(bytes4(result) == BasketHolderRewardsFacet.BasketHolderThirdPartyClaimsDisabled.selector);

        address[] memory wallets = new address[](2);
        wallets[0] = ALICE;
        wallets[1] = ALICE;
        vm.prank(SUBMITTER);
        assert(host.claimForMany(0, address(asset), wallets) == 0);
        assert(host.basketHolderEarned(0, ALICE, address(asset)) == amount);
        assert(host.basketHolderRewardReserve(0, address(asset)) == amount);
        assert(asset.balanceOf(ALICE) == 0);

        vm.prank(ALICE);
        assert(host.claimBasketHolderRewards(0, 2)[1] == amount);
        assert(asset.balanceOf(ALICE) == amount);
        assert(asset.balanceOf(SUBMITTER) == 0);
        assert(host.basketHolderRewardReserve(0, address(asset)) == 0);
        _assertBacking(0, SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(2 * SHARES, 0, 0);
    }

    function check_duplicateBatchPaysOnlyOnce(uint256 amount) public {
        vm.assume(amount > 0 && amount <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_duplicateBatchPaysOnlyOnce, (amount)));
        assert(reached);
    }

    function path_duplicateBatchPaysOnlyOnce(uint256 amount) external {
        _mature();
        _fund(0, amount);
        address[] memory wallets = new address[](2);
        wallets[0] = ALICE;
        wallets[1] = ALICE;
        vm.prank(SUBMITTER);
        assert(host.claimForMany(0, address(asset), wallets) == amount);
        assert(asset.balanceOf(ALICE) == amount);
        assert(asset.balanceOf(SUBMITTER) == 0);
        assert(host.basketHolderRewardReserve(0, address(asset)) == 0);
        _assertBacking(0, SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(2 * SHARES, 0, 0);
    }

    function check_basketTokenFundingAndPayout(uint256 amount) public {
        vm.assume(amount > 0 && amount <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_basketTokenFundingAndPayout, (amount)));
        assert(reached);
    }

    function path_basketTokenFundingAndPayout(uint256 amount) external {
        _mature();
        _mint(0, BOB, 0);

        vm.prank(BOB);
        basket.approve(address(host), amount);
        vm.prank(BOB);
        assert(host.fundBasketHolderRewards(0, address(basket), amount) == amount);
        assert(basket.balanceOf(BOB) == SHARES - amount);
        assert(basket.balanceOf(address(host)) == amount);
        assert(host.basketHolderRewardReserve(0, address(basket)) == amount);
        vm.prank(SUBMITTER);
        assert(host.claimBasketHolderRewardFor(0, ALICE, address(basket)) == amount);
        (uint256 eligible, uint256 pending,,) = basket.rewardLedger().walletEligibility(ALICE);
        assert(eligible == SHARES && pending == amount);
        assert(basket.balanceOf(ALICE) == SHARES + amount);
        assert(basket.balanceOf(SUBMITTER) == 0);
        assert(basket.balanceOf(address(host)) == 0);
        assert(host.basketHolderRewardReserve(0, address(basket)) == 0);
        _assertBacking(0, 2 * SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(3 * SHARES, 0, 0);
    }

    function check_primaryFeeWalletSplit(uint256 gross) public {
        vm.assume(gross >= 2 && gross <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_primaryFeeWalletSplit, (gross)));
        assert(reached);
    }

    function path_primaryFeeWalletSplit(uint256 gross) external {
        _mature();
        _primaryFee(gross, gross / 2);
    }

    function check_primaryFeeTreasuryFallback(uint256 gross) public {
        vm.assume(gross >= 2 && gross <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_primaryFeeTreasuryFallback, (gross)));
        assert(reached);
    }

    function path_primaryFeeTreasuryFallback(uint256 gross) external {
        _primaryFee(gross, 0);
    }

    function check_v4FeeReceiptWalletSplit(uint256 holderAmount) public {
        vm.assume(holderAmount > 0 && holderAmount <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_v4FeeReceiptWalletSplit, (holderAmount)));
        assert(reached);
    }

    function path_v4FeeReceiptWalletSplit(uint256 holderAmount) external {
        _mature();
        _swapFee(holderAmount, holderAmount);
    }

    function check_v4FeeReceiptTreasuryFallback(uint256 holderAmount) public {
        vm.assume(holderAmount > 0 && holderAmount <= SHARES);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_v4FeeReceiptTreasuryFallback, (holderAmount)));
        assert(reached);
    }

    function path_v4FeeReceiptTreasuryFallback(uint256 holderAmount) external {
        _swapFee(holderAmount, 0);
    }

    function test_reachabilityPaysWalletAfterExitAndIsolatesSharedAsset() public {
        check_paysWalletAfterExitAndIsolatesSharedAsset(5, 7);
    }

    function test_reachabilityOptOutRejectsSingleAndSkipsDuplicateBatch() public {
        check_optOutRejectsSingleAndSkipsDuplicateBatch(5);
    }

    function test_reachabilityDuplicateBatchPaysOnlyOnce() public {
        check_duplicateBatchPaysOnlyOnce(5);
    }

    function test_reachabilityBasketTokenFundingAndPayout() public {
        check_basketTokenFundingAndPayout(5);
    }

    function test_reachabilityPrimaryFeeWalletSplit() public {
        check_primaryFeeWalletSplit(5);
    }

    function test_reachabilityPrimaryFeeTreasuryFallback() public {
        check_primaryFeeTreasuryFallback(5);
    }

    function test_reachabilityV4FeeReceiptWalletSplit() public {
        check_v4FeeReceiptWalletSplit(5);
    }

    function test_reachabilityV4FeeReceiptTreasuryFallback() public {
        check_v4FeeReceiptTreasuryFallback(5);
    }

    function _primaryFee(uint256 gross, uint256 holderAmount) private {
        host.configureMintFee(0, gross);
        _mint(0, BOB, gross);
        assert(host.basketHolderRewardReserve(0, address(asset)) == holderAmount);
        assert(host.basketHolderEarned(0, ALICE, address(asset)) == holderAmount);
        assert(host.basketHolderEarned(0, BOB, address(asset)) == 0);
        assert(host.basketHolderRewardReserve(1, address(asset)) == 0);
        _assertBacking(0, 2 * SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(3 * SHARES + gross, gross - holderAmount, gross - holderAmount);
    }

    function _swapFee(uint256 input, uint256 holderAmount) private {
        // The fixture supplies the registered hook's distribution after collection.
        // This exercises authenticated physical receipt and production routing.
        host.routeProtocolSwapFees(
            poolId, address(asset), IStaticsProtocolRevenue.ProtocolFeeDistribution(input, 0, 3, 2)
        );
        assert(host.creatorCredit(poolId, address(asset)) == 3);
        assert(host.basketHolderRewardReserve(0, address(asset)) == holderAmount);
        assert(host.basketHolderEarned(0, ALICE, address(asset)) == holderAmount);
        assert(host.basketHolderRewardReserve(1, address(asset)) == 0);
        assert(host.basketHolderEarned(1, ALICE, address(asset)) == 0);
        uint256 treasury = 2 + input - holderAmount;
        _assertBacking(0, SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(2 * SHARES + input + 5, 3 + treasury, treasury);
    }

    function _mature() private {
        vm.warp(START + 24 hours);
        assert(basket.rewardLedger().effectiveEligibleShares() == SHARES);
        assert(otherBasket.rewardLedger().effectiveEligibleShares() == SHARES);
    }

    function _fund(uint256 basketId, uint256 amount) private {
        assert(host.fundBasketHolderRewards(basketId, address(asset), amount) == amount);
        assert(host.basketHolderRewardReserve(basketId, address(asset)) == amount);
    }

    function _mint(uint256 basketId, address owner, uint256 fee) private {
        uint256 required = SHARES + fee;
        uint256[] memory paid = host.mint(basketId, SHARES, owner, _packedSingle(required));
        assert(paid[0] == required);
    }

    // The fixtures fit within two bytes. Keep the payload length concrete on each symbolic path.
    function _packedSingle(uint256 value) private pure returns (bytes memory) {
        if (value <= type(uint8).max) return abi.encodePacked(bytes1(0x01), uint8(value));
        assert(value <= type(uint16).max);
        return abi.encodePacked(bytes1(0x02), uint16(value));
    }

    function _assertBacking(uint256 basketId, uint256 expected) private view {
        (uint256 vault, uint256 reserve) = host.backing(basketId, address(asset));
        assert(vault == expected && reserve == expected);
    }

    function _assertCustody(uint256 expectedTotal, uint256 expectedFees, uint256 expectedTreasury) private view {
        (uint256 total, uint256 fees, uint256 treasury) = host.custody(address(asset));
        assert(total == expectedTotal && fees == expectedFees && treasury == expectedTreasury);
        assert(asset.balanceOf(address(host)) == expectedTotal);
    }

    function edge_afterRedemption(bool last) public {
        (bool ok,) = address(this).call(abi.encodeCall(this.path_redeem, (last)));
        assert(ok);
    }

    function path_redeem(bool last) external {
        if (!last) _mint(0, BOB, 0);
        vm.warp(START + 24 hours);
        assert(basket.rewardLedger().effectiveEligibleShares() == (last ? SHARES : 2 * SHARES));
        _fund(0, last ? 4 : 8);
        host.configureRedeemFee(0, 5);
        vm.prank(ALICE);
        host.redeem(0, SHARES, ALICE, _packedSingle(SHARES - 5));
        assert(asset.balanceOf(ALICE) == SHARES - 5);
        assert(host.basketHolderEarned(0, ALICE, address(asset)) == 4);
        assert(host.basketHolderEarned(0, BOB, address(asset)) == (last ? 0 : 6));
        assert(host.basketHolderRewardReserve(0, address(asset)) == (last ? 4 : 10));
        assert(host.claimBasketHolderRewardFor(0, ALICE, address(asset)) == 4);
        _assertBacking(0, last ? 0 : SHARES);
        _assertBacking(1, SHARES);
        _assertCustody(last ? SHARES + 5 : 2 * SHARES + 6 + 3, last ? 5 : 3, last ? 5 : 3);
    }

    function test_redemption() public {
        edge_afterRedemption(false);
    }

    function test_finalRedemption() public {
        edge_afterRedemption(true);
    }

    function edge_paysWalletAfterExitAndIsolatesSharedAsset(bool b) public {
        check_paysWalletAfterExitAndIsolatesSharedAsset(b ? 256 : 1, b ? 3 : 255);
    }

    function test_sweep_paysWalletAfterExitAndIsolatesSharedAsset() public {
        uint256 id = vm.snapshotState();
        for (uint256 i = 1; i <= 256; i++) {
            check_paysWalletAfterExitAndIsolatesSharedAsset(i, 257 - i);
            assert(vm.revertToState(id));
        }
    }

    function edge_optOutRejectsSingleAndSkipsDuplicateBatch(bool b) public {
        check_optOutRejectsSingleAndSkipsDuplicateBatch(b ? 256 : 1);
    }

    function test_sweep_optOutRejectsSingleAndSkipsDuplicateBatch() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 1; i <= 256; i++) {
            check_optOutRejectsSingleAndSkipsDuplicateBatch(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_duplicateBatchPaysOnlyOnce(bool b) public {
        check_duplicateBatchPaysOnlyOnce(b ? 256 : 1);
    }

    function test_sweep_duplicateBatchPaysOnlyOnce() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 1; i <= 256; i++) {
            check_duplicateBatchPaysOnlyOnce(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_basketTokenFundingAndPayout(bool b) public {
        check_basketTokenFundingAndPayout(b ? 256 : 1);
    }

    function test_sweep_basketTokenFundingAndPayout() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 1; i <= 256; i++) {
            check_basketTokenFundingAndPayout(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_primaryFeeWalletSplit(bool b) public {
        check_primaryFeeWalletSplit(b ? 255 : 2);
    }

    function test_sweep_primaryFeeWalletSplit() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 2; i <= 256; i++) {
            check_primaryFeeWalletSplit(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max - 1);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_primaryFeeTreasuryFallback(bool b) public {
        check_primaryFeeTreasuryFallback(b ? 255 : 2);
    }

    function test_sweep_primaryFeeTreasuryFallback() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 2; i <= 256; i++) {
            check_primaryFeeTreasuryFallback(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max - 1);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_v4FeeReceiptWalletSplit(bool b) public {
        check_v4FeeReceiptWalletSplit(b ? 256 : 1);
    }

    function test_sweep_v4FeeReceiptWalletSplit() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 1; i <= 256; i++) {
            check_v4FeeReceiptWalletSplit(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }

    function edge_v4FeeReceiptTreasuryFallback(bool b) public {
        check_v4FeeReceiptTreasuryFallback(b ? 256 : 1);
    }

    function test_sweep_v4FeeReceiptTreasuryFallback() public {
        uint256 id = vm.snapshotState();
        uint256 covered;
        for (uint256 i = 1; i <= 256; i++) {
            check_v4FeeReceiptTreasuryFallback(i);
            assert(vm.revertToState(id));
            uint256 bit = uint256(1) << (i - 1);
            assert(bit != 0 && (covered & bit) == 0);
            covered |= bit;
        }
        assert(covered == type(uint256).max);
        emit log_named_bytes32("diagnostic sweep coverage", bytes32(covered));
    }
}
