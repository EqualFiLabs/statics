// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";

contract MaskFVAsset is ERC20 {
    error TransfersPaused();

    bool private paused;

    constructor() ERC20("Batch reward constituent", "LEG") {}

    function mint(address recipient, uint256 amount) external {
        _mint(recipient, amount);
    }

    function setPaused(bool value) external {
        paused = value;
    }

    function _update(address from, address to, uint256 amount) internal override {
        if (paused) revert TransfersPaused();
        super._update(from, to, amount);
    }
}

/// @dev Small custody fixture using the production facet, token and ledger.
/// The differential harness exercises normal Diamond configuration and funding.
contract MaskFVHost is BasketHolderRewardsFacet {
    uint256 internal constant ID = 1;

    function configure(address[] calldata constituents)
        external
        returns (StaticsBasketToken token, StaticsBasketRewardLedger ledger)
    {
        address manager = address(0xBEEF);
        token = new StaticsBasketToken("Basket", "BASKET", address(this), ID, IPoolManager(manager));
        address[3] memory excluded;
        ledger = new StaticsBasketRewardLedger(address(this), manager, address(token), constituents, excluded);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());
        LibBasket.Basket storage basket = LibBasket.basketStorage().baskets[ID];
        basket.token = address(token);
        basket.status = IStaticsBasket.BasketStatus.Active;
        basket.assets = constituents;
        LibBasket.registerToken(address(token), ID);
    }

    function mint(StaticsBasketToken token, address holder, uint256 shares) external {
        token.mint(holder, shares);
    }

    function burn(StaticsBasketToken token, address holder, uint256 shares) external {
        token.burn(holder, shares);
    }

    // Prepare custody-backed share credit without running a market or setting
    // up a separate sponsor. BasketToken payouts still use the normal ticket.
    function seedRewardShares(StaticsBasketToken token, StaticsBasketRewardLedger ledger, uint256 shares) external {
        token.mint(address(this), shares);
        LibCustody.reserve(LibCustody.basketHolderRewardAccount(ID), address(token), shares);
        ledger.accrueReserved(address(token), shares);
    }

    function seedBacking(address asset, uint256 amount) external {
        LibBasket.basketStorage().vaultBalances[ID][asset] = amount;
        LibCustody.reserve(LibCustody.basketAccount(ID), asset, amount);
    }

    function accounts(address asset) external view returns (uint256[5] memory balances) {
        balances[0] = LibBasket.basketStorage().vaultBalances[ID][asset];
        balances[1] = LibCustody.accountReserved(LibCustody.basketAccount(ID), asset);
        balances[2] = LibCustody.globalReserved(asset);
        balances[3] = LibCustody.accountReserved(LibCustody.feeAccount(), asset);
        balances[4] = LibGlobalRewards.rewardStorage().treasuryAccrued[asset];
    }
}

contract MaskFV is Test {
    uint256 private constant ID = 1;
    uint256 private constant START = 100 hours;
    uint256 private constant BACKING = 41;
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);

    MaskFVHost private host;
    StaticsBasketToken private basket;
    StaticsBasketRewardLedger private ledger;
    address[] private assets;

    function setUp() public {
        _configure(2);
        _fundExact();
    }

    function check_selected(uint32 mask) public {
        vm.assume(mask > 0 && mask < 8);
        (bool reached,) = address(this).call(abi.encodeCall(this.path_selected, (mask)));
        assert(reached);
    }

    function path_selected(uint32 mask) external {
        vm.prank(ALICE);
        host.setBasketHolderThirdPartyClaimsAllowed(false);
        _assertMask(mask, 0);
        _assertMask(mask, mask);
        assert(!host.basketHolderThirdPartyClaimsAllowed(ALICE));
        _assertEligibility(mask & 1 == 0 ? 0 : 3);
    }

    function check_invalid(uint32 mask) public {
        if (mask != 0) vm.assume(mask >= 8);
        bytes32 beforeClaim = _digest();
        vm.prank(ALICE);
        (bool ok, bytes memory reason) = address(host).call(abi.encodeCall(host.claimBasketHolderRewards, (ID, mask)));
        assert(!ok);
        assert(
            keccak256(reason)
                == keccak256(
                    abi.encodeWithSelector(BasketHolderRewardsFacet.InvalidBasketHolderRewardAssetMask.selector, mask)
                )
        );
        assert(_digest() == beforeClaim);
    }

    function test_smallMasks() public {
        for (uint32 mask = 1; mask < 8; ++mask) {
            uint256 checkpoint = vm.snapshotState();
            check_selected(mask);
            assertTrue(vm.revertToStateAndDelete(checkpoint));
        }
        check_invalid(0);
        check_invalid(8);
        check_invalid(type(uint32).max);
    }

    function test_maximumBasketMaskBoundaries() public {
        delete assets;
        _configure(16);
        _fundExact();
        uint32 sparse = (1 << 16) | (1 << 7) | 1;
        _assertMask(sparse, 0);
        _assertMask((1 << 17) - 1, sparse);
        _assertMask((1 << 17) - 1, (1 << 17) - 1);
        _assertEligibility(3);

        bytes32 beforeClaim = _digest();
        vm.expectRevert(
            abi.encodeWithSelector(BasketHolderRewardsFacet.InvalidBasketHolderRewardAssetMask.selector, 1 << 17)
        );
        vm.prank(ALICE);
        host.claimBasketHolderRewards(ID, 1 << 17);
        assertEq(_digest(), beforeClaim);
    }

    function test_lateTransferFailureRestoresPaidShareAndDust() public {
        // Closing a period with a 1:2 eligible split assigns one unit of
        // treasury dust per asset while preserving earned whole-token credit.
        delete assets;
        _configure(2);
        host.mint(basket, ALICE, 1);
        host.mint(basket, BOB, 2);
        vm.warp(START + 24 hours);
        host.seedRewardShares(basket, ledger, 5);
        _fundConstituent(1, 8);
        _fundConstituent(2, 11);
        host.burn(basket, ALICE, 1);
        host.burn(basket, BOB, 2);
        assertEq(ledger.effectiveEligibleShares(), 0);
        for (uint256 i; i < assets.length; ++i) {
            assertEq(ledger.treasuryDust(assets[i]), 1);
            assertEq(ledger.earned(ALICE, assets[i]), i + 1);
        }

        MaskFVAsset(assets[2]).setPaused(true);
        bytes32 beforeClaim = _digest();
        // Each earlier transfer is attempted in both the reverted batch and the successful retry.
        vm.expectCall(assets[0], abi.encodeCall(IERC20.transfer, (ALICE, 1)), 2);
        vm.expectCall(assets[1], abi.encodeCall(IERC20.transfer, (ALICE, 2)), 2);
        vm.expectRevert(MaskFVAsset.TransfersPaused.selector);
        vm.prank(ALICE);
        host.claimBasketHolderRewards(ID, 7);
        assertEq(_digest(), beforeClaim);

        MaskFVAsset(assets[2]).setPaused(false);
        vm.prank(ALICE);
        uint256[] memory paid = host.claimBasketHolderRewards(ID, 7);
        assertEq(paid.length, 3);
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            assertEq(paid[i], i + 1);
            assertEq(IERC20(asset).balanceOf(ALICE), i + 1);
            assertEq(ledger.treasuryDust(asset), 0);
            assertEq(ledger.earned(BOB, asset), 2 * i + 3);
            _assertAccounts(i, 2 * i + 3, 1);
        }
        assertEq(ledger.effectiveEligibleShares(), 0);
        (uint256 mature, uint256 pending, uint256 started, uint256 due) = ledger.walletEligibility(ALICE);
        assertEq(mature, 0);
        assertEq(pending, 1);
        assertEq(started, START + 24 hours);
        assertEq(due, START + 48 hours);
    }

    function _configure(uint256 count) private {
        vm.warp(START);
        host = new MaskFVHost();
        address[] memory constituents = new address[](count);
        for (uint256 i; i < count; ++i) {
            constituents[i] = address(new MaskFVAsset());
        }
        (basket, ledger) = host.configure(constituents);
        assets.push(address(basket));
        for (uint256 i; i < count; ++i) {
            MaskFVAsset token = MaskFVAsset(constituents[i]);
            assets.push(address(token));
            token.mint(address(host), BACKING);
            host.seedBacking(address(token), BACKING);
            token.approve(address(host), type(uint256).max);
        }
    }

    function _fundExact() private {
        host.mint(basket, ALICE, 2);
        host.mint(basket, BOB, 2);
        vm.warp(START + 24 hours);
        host.seedRewardShares(basket, ledger, 6);
        for (uint256 i = 1; i < assets.length; ++i) {
            _fundConstituent(i, 2 * (2 * i + 3));
        }
    }

    function _fundConstituent(uint256 i, uint256 amount) private {
        MaskFVAsset(assets[i]).mint(address(this), amount);
        assert(host.fundBasketHolderRewards(ID, assets[i], amount) == amount);
    }

    function _assertMask(uint32 mask, uint32 previouslyPaid) private {
        vm.prank(ALICE);
        uint256[] memory paid = host.claimBasketHolderRewards(ID, mask);
        assert(paid.length == assets.length);
        for (uint256 i; i < assets.length; ++i) {
            uint256 bit = 2 ** i;
            uint256 entitlement = 2 * i + 3;
            bool seen = (previouslyPaid | mask) & bit != 0;
            assert(paid[i] == ((mask & bit != 0 && previouslyPaid & bit == 0) ? entitlement : 0));
            assert(ledger.earned(ALICE, assets[i]) == (seen ? 0 : entitlement));
            assert(ledger.earned(BOB, assets[i]) == entitlement);
            assert(IERC20(assets[i]).balanceOf(ALICE) == (i == 0 ? 2 : 0) + (seen ? entitlement : 0));
            _assertAccounts(i, seen ? entitlement : entitlement * 2, 0);
        }
    }

    function _assertAccounts(uint256 i, uint256 reserve, uint256 fees) private view {
        address asset = assets[i];
        uint256 backing = i == 0 ? 0 : BACKING;
        uint256[5] memory balances = host.accounts(asset);
        uint256 total = backing + reserve + fees;
        assert(host.basketHolderRewardReserve(ID, asset) == reserve);
        assert(balances[0] == backing && balances[1] == backing);
        assert(balances[2] == total && balances[3] == fees && balances[4] == fees);
        assert(IERC20(asset).balanceOf(address(host)) == total);
    }

    function _assertEligibility(uint256 expectedPending) private view {
        (uint256 mature, uint256 pending, uint256 started, uint256 due) = ledger.walletEligibility(ALICE);
        assert(mature == 2 && pending == expectedPending);
        assert(started == (expectedPending == 0 ? 0 : START + 24 hours));
        assert(due == (expectedPending == 0 ? 0 : START + 48 hours));
        assert(ledger.effectiveEligibleShares() == 4);
    }

    function _digest() private view returns (bytes32 value) {
        (uint256 mature, uint256 pending, uint256 started, uint256 due) = ledger.walletEligibility(ALICE);
        value = keccak256(abi.encode(mature, pending, started, due, ledger.effectiveEligibleShares()));
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            value = keccak256(
                abi.encode(
                    value,
                    ledger.earned(ALICE, asset),
                    ledger.earned(BOB, asset),
                    ledger.treasuryDust(asset),
                    host.basketHolderRewardReserve(ID, asset),
                    IERC20(asset).balanceOf(ALICE),
                    IERC20(asset).balanceOf(address(host)),
                    host.accounts(asset)
                )
            );
        }
    }
}
