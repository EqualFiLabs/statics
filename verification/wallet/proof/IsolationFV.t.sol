// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {BasketHolderRewardsFacet} from "../../src/facets/BasketHolderRewardsFacet.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {GlobalRewardsFacet} from "../../src/facets/GlobalRewardsFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasketCreditRevenue} from "../../src/libraries/LibBasketCreditRevenue.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {LibLending} from "../../src/libraries/LibLending.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {CreditFVAsset} from "./CreditFV.t.sol";
import {PackedSettlementHost} from "./PackedSettlementFV.t.sol";

/// @dev Installs the second basket and treasury without launch markets. Mint, redeem, lending,
/// rewards and treasury distribution use production facets in the same custody context.
contract IsolationFVHost is PackedSettlementHost, BasketHolderRewardsFacet {
    address private immutable globalRewards = address(new GlobalRewardsFacet());
    StaticsBasketToken public immutable secondToken;

    struct BasketCustody {
        uint256 vault;
        uint256 backing;
        uint256 principal;
        uint256 rewards;
    }

    struct GlobalCustody {
        uint256 reserved;
        uint256 fees;
        uint256 treasury;
    }

    constructor(address shared, address firstPrivate, address secondPrivate, address treasury)
        PackedSettlementHost(shared, firstPrivate)
    {
        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        baskets.treasury = treasury;
        baskets.basketCount = 2;
        // Keep the manually funded one-unit dust fixture exact under an all-treasury allocation.
        LibBasketCreditRevenue.setAllocation(0, 0);

        LibBasket.Basket storage first = baskets.baskets[0];
        first.bundleAmounts[0] = 2 ether;
        delete first.mintFeeTiers;
        delete first.redemptionFeeTiers;

        address manager = address(0xB005);
        secondToken = new StaticsBasketToken("Other Shares", "OTHER", address(this), 1, IPoolManager(manager));
        address[] memory constituents = new address[](2);
        constituents[0] = shared;
        constituents[1] = secondPrivate;
        address[3] memory excluded;
        StaticsBasketRewardLedger ledger =
            new StaticsBasketRewardLedger(address(this), manager, address(secondToken), constituents, excluded);
        secondToken.bindRewardLedger(ledger, ledger.rewardTermsHash());
        LibBasket.registerToken(address(secondToken), 1);

        LibBasket.Basket storage second = baskets.baskets[1];
        second.token = address(secondToken);
        second.status = IStaticsBasket.BasketStatus.Active;
        second.assets = constituents;
        second.bundleAmounts.push(3 ether);
        second.bundleAmounts.push(7 ether);
        second.creditIncrement = 1;
        second.ltvBps = 5000;
        second.recoveryPenaltyBps = 2000;
        second.loanDuration = 1 hours;
    }

    function distributeTreasuryFees(address) external returns (uint256) {
        address facet = globalRewards;
        assembly ("memory-safe") {
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), facet, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            if iszero(ok) { revert(0, returndatasize()) }
            return(0, returndatasize())
        }
    }

    function basketCustody(uint256 id, address asset) external view returns (BasketCustody memory state) {
        state.vault = LibBasket.basketStorage().vaultBalances[id][asset];
        state.backing = LibCustody.accountReserved(LibCustody.basketAccount(id), asset);
        state.principal = LibLending.lendingStorage().outstandingPrincipal[id][asset];
        state.rewards = LibCustody.accountReserved(LibCustody.basketHolderRewardAccount(id), asset);
    }

    function globalCustody(address asset) external view returns (GlobalCustody memory state) {
        state.reserved = LibCustody.globalReserved(asset);
        state.fees = LibCustody.accountReserved(LibCustody.feeAccount(), asset);
        state.treasury = LibGlobalRewards.rewardStorage().treasuryAccrued[asset];
    }

    function loanDigest(uint256 id) external view returns (bytes32) {
        LibLending.LendingStorage storage lending = LibLending.lendingStorage();
        // The fixture opens the loans in basket ID order.
        address[] storage assets = LibBasket.basketStorage().baskets[id].assets;
        return
            keccak256(
                abi.encode(lending.loans[id], lending.principals[id][assets[0]], lending.principals[id][assets[1]])
            );
    }
}

contract IsolationFV is Test {
    uint256 private constant START = 1 hours;
    uint256 private constant MATURE = START + 24 hours;
    uint256 private constant RECOVERY = MATURE + 2 hours + 1;
    uint256 private constant REPAY_BASKET = 0;
    uint256 private constant RECOVER_BASKET = 1;
    address private constant ALICE = address(0xA11CE);
    address private constant BOB = address(0xB0B);
    address private constant KEEPER = address(0xCA11);
    address private constant TREASURY = address(0xCA12);

    IsolationFVHost private host;
    IStaticsLending private credit;
    CreditFVAsset[3] private assets;
    StaticsBasketToken[2] private shares;
    StaticsBasketRewardLedger[2] private ledgers;

    function setUp() public {
        vm.warp(START);
        for (uint256 i; i < assets.length; ++i) {
            assets[i] = new CreditFVAsset(address(this));
        }
        host = new IsolationFVHost(address(assets[0]), address(assets[1]), address(assets[2]), TREASURY);
        credit = IStaticsLending(address(host));
        shares = [host.token(), host.secondToken()];
        for (uint256 i; i < assets.length; ++i) {
            assets[i].approve(address(host), 4_000);
            assets[i].transfer(KEEPER, 500);
            vm.prank(KEEPER);
            assets[i].approve(address(host), 500);
            assets[i].transfer(address(host), _donation(i));
        }
        for (uint256 id; id < 2; ++id) {
            ledgers[id] = StaticsBasketRewardLedger(address(shares[id].rewardLedger()));
            _mint(id, _mature(id));
        }
        vm.warp(MATURE);
        for (uint256 id; id < 2; ++id) {
            for (uint256 leg; leg < 2; ++leg) {
                uint256 funding = _funding(id, leg);
                assert(host.fundBasketHolderRewards(id, address(_asset(id, leg)), funding) == funding);
            }
            _mint(id, _pending(id));
            _borrow(id);
        }
    }

    function check_CloseAndExitOrder(bool recoverFirst) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_CloseAndExitOrder, (recoverFirst)));
        assert(reached);
    }

    function path_CloseAndExitOrder(bool recoverFirst) external {
        vm.warp(RECOVERY);
        _assertOpening(REPAY_BASKET);
        _assertOpening(RECOVER_BASKET);
        _assertCustody();

        if (recoverFirst) {
            _closeAndExit(RECOVER_BASKET);
            _assertOpening(REPAY_BASKET);
            _closeAndExit(REPAY_BASKET);
        } else {
            _closeAndExit(REPAY_BASKET);
            _assertOpening(RECOVER_BASKET);
            _closeAndExit(RECOVER_BASKET);
        }
        for (uint256 i; i < assets.length; ++i) {
            assert(host.globalCustody(address(assets[i])).reserved == 0);
        }
        _assertCustody();
    }

    function check_LateRedemptionRollback() public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_LateRedemptionRollback, ()));
        assert(reached);
    }

    function path_LateRedemptionRollback() external {
        uint256 id = REPAY_BASKET;
        _assertOpening(id);
        _assertOpening(RECOVER_BASKET);
        _assertCustody();
        // Debit pending shares and then mature shares. Both loans remain live.
        uint256 quantity = 20;
        bytes32 before = _snapshot();
        _rejectLateRedemption(id, quantity);
        assert(_snapshot() == before);

        bytes32 survivor = _basketDigest(RECOVER_BASKET);
        bytes32 loan = host.loanDigest(id);
        _redeem(id, quantity);
        uint256 remaining = _mature(id) + _pending(id) - quantity;
        _assertWallet(id, remaining, 0, _collateral(id));
        _assertBacking(id, remaining, _debt(id));
        _assertFunded(id);
        assert(host.loanDigest(id) == loan);
        assert(_basketDigest(RECOVER_BASKET) == survivor);
        _assertCustody();
    }

    function testReachabilityRepayExitThenRecoverExit() public {
        check_CloseAndExitOrder(false);
    }

    function testReachabilityRecoverExitThenRepayExit() public {
        check_CloseAndExitOrder(true);
    }

    function testReachabilityLateRedemptionRollbackAndRetry() public {
        check_LateRedemptionRollback();
    }

    function _closeAndExit(uint256 id) private {
        uint256 survivorId = 1 - id;
        bytes32 survivor = _basketDigest(survivorId);
        _close(id);
        assert(_basketDigest(survivorId) == survivor);
        _assertCustody();

        _redeem(id, shares[id].totalSupply());
        _assertWallet(id, 0, 0, 0);
        _assertBacking(id, 0, 0);
        _assertFunded(id);
        assert(_basketDigest(survivorId) == survivor);
        _assertCustody();

        for (uint256 leg; leg < 2; ++leg) {
            _routeDust(id, leg);
            assert(_basketDigest(survivorId) == survivor);
        }
        _claim(id);
        assert(_basketDigest(survivorId) == survivor);
        _assertCustody();

        for (uint256 leg; leg < 2; ++leg) {
            _withdraw(id, leg);
            assert(_basketDigest(survivorId) == survivor);
        }
        _assertCustody();
    }

    function _close(uint256 id) private {
        uint256[2] memory keeperBefore = _balances(id, KEEPER);
        uint256[2] memory ownerBefore = _balances(id, _owner(id));
        uint256 matured = _mature(id);
        uint256 pending = _pending(id);
        if (id == REPAY_BASKET) {
            vm.prank(KEEPER);
            credit.repay(id, _debtAmounts(id));
        } else {
            vm.prank(KEEPER);
            credit.recover(id);
            matured -= _debt(id) + _penalty(id) - pending;
            pending = 0;
        }
        LibLending.Loan memory empty;
        assert(host.loanDigest(id) == keccak256(abi.encode(empty, uint256(0), uint256(0))));
        _assertWallet(id, matured, pending, 0);
        _assertBacking(id, matured + pending, 0);
        _assertFunded(id);
        for (uint256 leg; leg < 2; ++leg) {
            CreditFVAsset asset = _asset(id, leg);
            uint256 actual = asset.balanceOf(KEEPER);
            assert(asset.balanceOf(_owner(id)) == ownerBefore[leg]);
            if (id == REPAY_BASKET) {
                assert(actual + _multiple(id, leg) * _debt(id) == keeperBefore[leg]);
            } else {
                assert(actual == keeperBefore[leg] + _bounty(leg));
            }
            uint256 fee = _recoveryFee(id, leg);
            IsolationFVHost.GlobalCustody memory global = host.globalCustody(address(asset));
            assert(global.fees == fee && global.treasury == fee);
        }
    }

    function _rejectLateRedemption(uint256 id, uint256 quantity) private {
        uint256 first = _multiple(id, 0) * quantity;
        uint256 second = _multiple(id, 1) * quantity;
        address owner = _owner(id);
        vm.prank(owner);
        (bool ok, bytes memory failure) =
            address(host).call(abi.encodeCall(host.redeem, (id, quantity, owner, _packed(first, second + 1))));
        assert(!ok);
        assert(
            keccak256(failure)
                == keccak256(
                    abi.encodeWithSelector(
                        BasketRedemptionFacet.MinimumOutputNotMet.selector, address(_asset(id, 1)), second, second + 1
                    )
                )
        );
    }

    function _redeem(uint256 id, uint256 quantity) private {
        address owner = _owner(id);
        uint256[2] memory before = _balances(id, owner);
        uint256 first = _multiple(id, 0) * quantity;
        uint256 second = _multiple(id, 1) * quantity;
        vm.prank(owner);
        uint256[] memory paid = host.redeem(id, quantity, owner, _packed(first, second));
        assert(paid.length == 2 && paid[0] == first && paid[1] == second);
        assert(_asset(id, 0).balanceOf(owner) == before[0] + first);
        assert(_asset(id, 1).balanceOf(owner) == before[1] + second);
    }

    function _routeDust(uint256 id, uint256 leg) private {
        CreditFVAsset asset = _asset(id, leg);
        address currency = address(asset);
        uint256 physical = asset.balanceOf(address(host));
        IsolationFVHost.GlobalCustody memory before = host.globalCustody(currency);
        assert(ledgers[id].treasuryDust(currency) == 1);
        assert(host.syncBasketHolderRewardDust(id, currency) == 1);
        assert(ledgers[id].treasuryDust(currency) == 0);
        assert(host.basketHolderRewardReserve(id, currency) == _funding(id, leg) - 1);
        assert(ledgers[id].earned(_owner(id), currency) == _funding(id, leg) - 1);
        assert(asset.balanceOf(address(host)) == physical);
        IsolationFVHost.GlobalCustody memory afterRoute = host.globalCustody(currency);
        assert(afterRoute.reserved == before.reserved);
        assert(afterRoute.fees == before.fees + 1 && afterRoute.treasury == before.treasury + 1);
    }

    function _claim(uint256 id) private {
        address owner = _owner(id);
        uint256[2] memory before = _balances(id, owner);
        vm.prank(owner);
        uint256[] memory paid = host.claimBasketHolderRewards(id, 6);
        assert(paid.length == 3 && paid[0] == 0);
        for (uint256 leg; leg < 2; ++leg) {
            CreditFVAsset asset = _asset(id, leg);
            uint256 amount = _funding(id, leg) - 1;
            assert(paid[leg + 1] == amount);
            assert(asset.balanceOf(owner) == before[leg] + amount);
            assert(host.basketHolderRewardReserve(id, address(asset)) == 0);
            assert(ledgers[id].earned(owner, address(asset)) == 0);
        }
    }

    function _withdraw(uint256 id, uint256 leg) private {
        CreditFVAsset asset = _asset(id, leg);
        address currency = address(asset);
        uint256 expected = 1 + _recoveryFee(id, leg);
        IsolationFVHost.GlobalCustody memory before = host.globalCustody(currency);
        uint256 treasuryBefore = asset.balanceOf(TREASURY);
        uint256 keeperBefore = asset.balanceOf(KEEPER);
        assert(before.fees == expected && before.treasury == expected);
        vm.prank(KEEPER);
        assert(host.distributeTreasuryFees(currency) == expected);
        assert(asset.balanceOf(TREASURY) == treasuryBefore + expected);
        assert(asset.balanceOf(KEEPER) == keeperBefore);
        IsolationFVHost.GlobalCustody memory afterWithdrawal = host.globalCustody(currency);
        assert(afterWithdrawal.fees == 0 && afterWithdrawal.treasury == 0);
        assert(afterWithdrawal.reserved + expected == before.reserved);
    }

    function _mint(uint256 id, uint256 amount) private {
        uint256 first = _multiple(id, 0) * amount;
        uint256 second = _multiple(id, 1) * amount;
        // A third party pays for each basket's independently owned wallet shares.
        host.mint(id, amount, _owner(id), _packed(first, second));
    }

    function _borrow(uint256 id) private {
        address owner = _owner(id);
        uint256[2] memory before = _balances(id, owner);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(id, false, 0, _debtAmounts(id), _collateral(id), "");
        vm.prank(owner);
        (uint256 loanId, uint256[] memory received) = credit.borrow(draw, owner);
        assert(loanId == id && received.length == 2);
        for (uint256 leg; leg < 2; ++leg) {
            assert(received[leg] == _multiple(id, leg) * _debt(id));
            assert(_asset(id, leg).balanceOf(owner) == before[leg] + received[leg]);
        }
    }

    function _debtAmounts(uint256 id) private pure returns (bytes memory) {
        return _packed(_multiple(id, 0) * _debt(id), _multiple(id, 1) * _debt(id));
    }

    function _assertOpening(uint256 id) private view {
        LibLending.Loan memory opened = LibLending.Loan({
            borrower: _owner(id),
            basketId: id,
            maturity: uint40(MATURE + 1 hours)
        });
        assert(
            host.loanDigest(id)
                == keccak256(abi.encode(opened, _multiple(id, 0) * _debt(id), _multiple(id, 1) * _debt(id)))
        );
        _assertWallet(id, _mature(id), _pending(id), _collateral(id));
        _assertBacking(id, _mature(id) + _pending(id), _debt(id));
        _assertFunded(id);
    }

    function _assertWallet(uint256 id, uint256 mature, uint256 pending, uint256 locked) private view {
        address owner = _owner(id);
        StaticsBasketToken token = shares[id];
        assert(token.balanceOf(owner) == mature + pending && token.totalSupply() == mature + pending);
        assert(token.lockedBalanceOf(owner) == locked && token.spendableBalanceOf(owner) + locked == mature + pending);
        (uint256 eligible, uint256 warming, uint40 start, uint40 at) = ledgers[id].walletEligibility(owner);
        assert(eligible == mature && warming == pending && ledgers[id].effectiveEligibleShares() == mature);
        if (pending == 0) assert(start == 0 && at == 0);
        else assert(start == MATURE && at == MATURE + 24 hours);
    }

    function _assertBacking(uint256 id, uint256 supply, uint256 debt) private view {
        for (uint256 leg; leg < 2; ++leg) {
            IsolationFVHost.BasketCustody memory state = host.basketCustody(id, address(_asset(id, leg)));
            assert(state.vault == state.backing && state.vault + state.principal == supply * _multiple(id, leg));
            assert(state.principal == debt * _multiple(id, leg));
        }
    }

    function _assertFunded(uint256 id) private view {
        address owner = _owner(id);
        for (uint256 leg; leg < 2; ++leg) {
            address currency = address(_asset(id, leg));
            assert(host.basketHolderRewardReserve(id, currency) == _funding(id, leg));
            assert(ledgers[id].earned(owner, currency) == _funding(id, leg) - 1);
        }
    }

    function _assertCustody() private view {
        for (uint256 i; i < assets.length; ++i) {
            CreditFVAsset asset = assets[i];
            address currency = address(asset);
            IsolationFVHost.GlobalCustody memory global = host.globalCustody(currency);
            IsolationFVHost.BasketCustody memory first = host.basketCustody(0, currency);
            IsolationFVHost.BasketCustody memory second = host.basketCustody(1, currency);
            assert(global.fees == global.treasury);
            assert(global.reserved == global.fees + first.backing + first.rewards + second.backing + second.rewards);
            uint256 physical = asset.balanceOf(address(host));
            assert(physical == global.reserved + _donation(i));
            assert(
                physical + asset.balanceOf(address(this)) + asset.balanceOf(ALICE) + asset.balanceOf(BOB)
                        + asset.balanceOf(KEEPER) + asset.balanceOf(TREASURY) == 10_000
            );
        }
    }

    function _snapshot() private view returns (bytes32 digest) {
        digest = keccak256(abi.encode(_basketDigest(0), _basketDigest(1)));
        for (uint256 i; i < assets.length; ++i) {
            CreditFVAsset asset = assets[i];
            digest = keccak256(
                abi.encode(
                    digest,
                    host.globalCustody(address(asset)),
                    asset.balanceOf(address(host)),
                    asset.balanceOf(ALICE),
                    asset.balanceOf(BOB),
                    asset.balanceOf(KEEPER),
                    asset.balanceOf(TREASURY)
                )
            );
        }
    }

    function _basketDigest(uint256 id) private view returns (bytes32 digest) {
        StaticsBasketRewardLedger ledger = ledgers[id];
        (uint256 eligible, uint256 pending, uint40 start, uint40 at) = ledger.walletEligibility(_owner(id));
        digest =
            keccak256(abi.encode(_walletDigest(id), ledger.effectiveEligibleShares(), eligible, pending, start, at));
        for (uint256 leg; leg < 2; ++leg) {
            address currency = address(_asset(id, leg));
            digest = keccak256(abi.encode(digest, host.basketCustody(id, currency), _bookDigest(id, currency)));
        }
    }

    function _walletDigest(uint256 id) private view returns (bytes32) {
        StaticsBasketToken token = shares[id];
        address owner = _owner(id);
        return keccak256(
            abi.encode(host.loanDigest(id), token.totalSupply(), token.balanceOf(owner), token.lockedBalanceOf(owner))
        );
    }

    function _bookDigest(uint256 id, address currency) private view returns (bytes32) {
        StaticsBasketRewardLedger ledger = ledgers[id];
        (uint256 index, uint256 carry, uint256 indexedAmount, uint256 assigned) = ledger.rewardIndexState(currency);
        return keccak256(
            abi.encode(
                index,
                carry,
                indexedAmount,
                assigned,
                ledger.earned(_owner(id), currency),
                ledger.treasuryDust(currency)
            )
        );
    }

    function _balances(uint256 id, address account) private view returns (uint256[2] memory) {
        return [_asset(id, 0).balanceOf(account), _asset(id, 1).balanceOf(account)];
    }

    function _asset(uint256 id, uint256 leg) private view returns (CreditFVAsset) {
        return assets[leg == 0 ? 0 : id + 1];
    }

    function _owner(uint256 id) private pure returns (address) {
        return id == REPAY_BASKET ? ALICE : BOB;
    }

    function _mature(uint256 id) private pure returns (uint256) {
        return id == REPAY_BASKET ? 96 : 144;
    }

    function _pending(uint256 id) private pure returns (uint256) {
        return id == REPAY_BASKET ? 13 : 17;
    }

    function _collateral(uint256 id) private pure returns (uint256) {
        return id == REPAY_BASKET ? 40 : 70;
    }

    function _debt(uint256 id) private pure returns (uint256) {
        return _collateral(id) / 2;
    }

    function _penalty(uint256 id) private pure returns (uint256) {
        return _debt(id) / 5;
    }

    function _multiple(uint256 id, uint256 leg) private pure returns (uint256) {
        return leg == 0 ? 2 + id : 5 + 2 * id;
    }

    function _bounty(uint256 leg) private pure returns (uint256) {
        return _penalty(RECOVER_BASKET) * _multiple(RECOVER_BASKET, leg) / 5;
    }

    function _recoveryFee(uint256 id, uint256 leg) private pure returns (uint256) {
        return id == REPAY_BASKET ? 0 : _penalty(id) * _multiple(id, leg) - _bounty(leg);
    }

    function _funding(uint256 id, uint256 leg) private pure returns (uint256) {
        // These operands leave one whole unit of unassigned reward at the end of each period.
        return (id == REPAY_BASKET ? 97 : 149) * (leg + 1);
    }

    function _donation(uint256 assetIndex) private pure returns (uint256) {
        return 7 + assetIndex;
    }

    function _packed(uint256 first, uint256 second) private pure returns (bytes memory) {
        if (first <= 255 && second <= 255) return abi.encodePacked(bytes1(0x01), uint8(first), uint8(second));
        return abi.encodePacked(bytes1(0x02), uint16(first), uint16(second));
    }
}
