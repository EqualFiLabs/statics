// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLending} from "../../src/libraries/LibLending.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

/// @dev Two fixed Diamond histories with exact-transfer ERC-20s, no POL seeds, and no other funded books.
contract IsolationFlowFV is StaticsTestBase {
    struct Basket {
        uint256 id;
        StaticsBasketToken token;
        IStaticsBasketRewardLedger ledger;
        address holder;
        MockERC20[2] assets;
        uint256[2] bundle;
        uint256 loanId;
        uint256 loanLock;
        bool live;
        IStaticsLending.LoanView opened;
        uint256[2] funded;
        uint256[2] paid;
        uint256[2] routed;
        uint256[2] earned;
    }

    struct Cash {
        uint256 wallet;
        uint256 physical;
        uint256 reserved;
    }

    Basket[2] private pair;
    MockERC20[3] private assets;
    address private keeper;
    mapping(address => uint256) private fees;
    uint256 private donated;

    function setUp() public override {
        super.setUp();
        // This history isolates its manually funded rewards and exact one-unit dust.
        lending.setBasketCreditFeeAllocation(0, 0);
        vm.warp(100 hours);
        keeper = makeAddr("basket isolation keeper");
        assets = [assetA, assetB, new MockERC20("Asset C", "C", 18)];
        _launch(0, alice, [assets[0], assets[1]], [uint256(2 ether), 5 ether]);
        _launch(1, bob, [assets[2], assets[0]], [uint256(3 ether), 7 ether]);

        _mint(0, 11 ether);
        _mint(1, 13 ether);
        vm.warp(_due(pair[0]));
        _assertEligibility(pair[0], 11 ether, 0);
        _assertEligibility(pair[1], 13 ether, 0);
        _fund(0, 1, true);
        _fund(1, 2, true);
    }

    function test_RepayThenRecoverAcrossBaskets() public {
        _prepareLiveHistory(0);
        _repay(0);
        _exitAndSettle(0);
        assertTrue(pair[1].live);
        assertGt(pair[1].ledger.earned(bob, address(assets[0])), 0);
        _recover(1);
        _exitAndSettle(1);
        _assertFinalBalances();
    }

    function test_RecoverThenRepayAcrossBaskets() public {
        _prepareLiveHistory(1);
        _recover(1);
        _exitAndSettle(1);
        assertTrue(pair[0].live);
        assertGt(pair[0].ledger.earned(alice, address(assets[0])), 0);
        _repay(0);
        _exitAndSettle(0);
        _assertFinalBalances();
    }

    function _launch(uint256 i, address holder, MockERC20[2] memory constituents, uint256[2] memory bundle) private {
        Basket storage b = pair[i];
        IStaticsBasket.CreateBasketParams memory config = _defaultParams(0, 0);
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        for (uint256 leg; leg < 2; ++leg) {
            config.assets[leg] = address(constituents[leg]);
            config.bundleAmounts[leg] = bundle[leg];
            pools[leg] = IStaticsBasket.PoolLaunchParams(3_000, 10, DEFAULT_LAUNCH_SQRT_PRICE, 0, false);
        }
        (uint256 id, address token) =
            baskets.createBasket{value: basketAdmin.creationFee()}(config, pools, new uint256[](2), block.timestamp);
        b.id = id;
        b.holder = holder;
        b.token = StaticsBasketToken(token);
        b.ledger = b.token.rewardLedger();
        b.assets = constituents;
        b.bundle = bundle;
    }

    function _prepareLiveHistory(uint256 first) private {
        uint256 second = 1 - first;
        _borrow(first, 2 ether);
        _borrow(second, 3 ether);
        assertNotEq(pair[first].loanId, pair[second].loanId);

        uint256 firstMature = pair[first].token.balanceOf(pair[first].holder);
        uint256 secondMature = pair[second].token.balanceOf(pair[second].holder);
        _mint(first, 2 ether);
        uint256 firstDue = _due(pair[first]);
        vm.warp(block.timestamp + 1 hours);
        _mint(second, 4 ether);
        uint256 secondDue = _due(pair[second]);
        assertLt(firstDue, secondDue);

        vm.warp(firstDue - 1);
        _assertEligibility(pair[first], firstMature, 2 ether);
        _assertEligibility(pair[second], secondMature, 4 ether);
        bytes32 later = _basketState(second);
        vm.warp(firstDue);
        _assertEligibility(pair[first], firstMature + 2 ether, 0);
        _after(first, later);
        _fund(first, 3, false);

        vm.warp(secondDue - 1);
        _assertEligibility(pair[second], secondMature, 4 ether);
        bytes32 earlier = _basketState(first);
        vm.warp(secondDue);
        _assertEligibility(pair[second], secondMature + 4 ether, 0);
        _after(second, earlier);
        _fund(second, 4, false);

        _donateSharedCurrency();
        _batchClaimUnique(first);
        _batchClaimUnique(second);
    }

    function _mint(uint256 i, uint256 amount) private {
        Basket storage b = pair[i];
        bytes32 passive = _basketState(1 - i);
        uint256[] memory maximums = baskets.quoteMint(b.id, amount);
        Cash[2] memory beforeMint;
        for (uint256 leg; leg < 2; ++leg) {
            _approve(b.assets[leg], b.holder, maximums[leg]);
            beforeMint[leg] = _cash(b.assets[leg], b.holder);
        }
        uint256 priorShares = b.token.balanceOf(b.holder);
        vm.prank(b.holder);
        assertEq(baskets.mint(b.id, amount, b.holder, LibPackedAmounts.pack(maximums)), maximums);
        assertEq(b.token.balanceOf(b.holder), priorShares + amount);
        for (uint256 leg; leg < 2; ++leg) {
            _assertCashMove(b.assets[leg], b.holder, beforeMint[leg], maximums[leg], false);
        }
        _after(i, passive);
    }

    function _fund(uint256 i, uint256 rate, bool addDust) private {
        Basket storage b = pair[i];
        for (uint256 leg; leg < 2; ++leg) {
            bytes32 passive = _basketState(1 - i);
            MockERC20 asset = b.assets[leg];
            uint256 wholeReward = b.ledger.effectiveEligibleShares() * (rate + leg);
            assertGt(wholeReward, 0);
            // The initial 11e18 and 13e18 denominators leave this extra raw unit unpaid.
            uint256 amount = wholeReward + (addDust ? 1 : 0);
            _approve(asset, keeper, amount);
            Cash memory beforeFunding = _cash(asset, keeper);
            vm.prank(keeper);
            assertEq(holderRewards.fundBasketHolderRewards(b.id, address(asset), amount), amount);
            b.funded[leg] += amount;
            b.earned[leg] += wholeReward;
            _assertCashMove(asset, keeper, beforeFunding, amount, false);
            _after(i, passive);
        }
    }

    function _borrow(uint256 i, uint256 amount) private {
        Basket storage b = pair[i];
        bytes32 passive = _basketState(1 - i);
        uint256 beforeSupply = b.token.totalSupply();
        Cash[2] memory beforeBorrow = _constituentCash(b, b.holder);
        uint256[] memory gross = new uint256[](2);
        gross[0] = _backing(b, 0, amount * 9500 / 10_000);
        gross[1] = _backing(b, 1, amount * 9500 / 10_000);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            b.id, false, 0, LibPackedAmounts.pack(gross), amount, ""
        );
        vm.prank(b.holder);
        (uint256 loanId, uint256[] memory received) = lending.borrow(draw, b.holder);
        b.loanId = loanId;
        b.loanLock = amount;
        b.live = true;
        b.opened = lending.loan(loanId);
        assertEq(b.opened.borrower, b.holder);
        assertEq(b.opened.basketId, b.id);
        assertEq(b.opened.principals, gross);
        assertEq(b.token.totalSupply(), beforeSupply);
        assertGt(b.token.spendableBalanceOf(b.holder), 0);
        for (uint256 leg; leg < 2; ++leg) {
            MockERC20 asset = b.assets[leg];
            assertEq(b.opened.assets[leg], address(asset));
            uint256 fee = (gross[leg] + 99) / 100;
            assertEq(received[leg] + fee, gross[leg]);
            assertGt(received[leg], 0);
            _assertCashMove(asset, b.holder, beforeBorrow[leg], received[leg], true);
            fees[address(asset)] += fee;
        }
        _after(i, passive);
    }

    function _donateSharedCurrency() private {
        bytes32 first = _basketState(0);
        bytes32 second = _basketState(1);
        MockERC20 shared = assets[0];
        uint256 amount = 23;
        shared.mint(keeper, amount);
        Cash memory beforeDonation = _cash(shared, keeper);
        vm.prank(keeper);
        assertTrue(shared.transfer(address(diamond), amount));
        Cash memory afterDonation = _cash(shared, keeper);
        assertEq(afterDonation.reserved, beforeDonation.reserved);
        assertEq(afterDonation.physical, beforeDonation.physical + amount);
        assertEq(afterDonation.wallet + amount, beforeDonation.wallet);
        donated = amount;
        assertEq(_basketState(0), first);
        assertEq(_basketState(1), second);
        _assertCustody();
    }

    function _batchClaimUnique(uint256 i) private {
        Basket storage b = pair[i];
        uint256 leg = 1 - i;
        MockERC20 asset = b.assets[leg];
        uint256 expected = b.earned[leg];
        assertGt(expected, 0);

        address[] memory recipients = new address[](3);
        recipients[0] = pair[1 - i].holder;
        recipients[1] = b.holder;
        recipients[2] = b.holder;
        bytes32 passive = _basketState(1 - i);
        uint256 keeperBalance = asset.balanceOf(keeper);
        uint256 otherBalance = asset.balanceOf(recipients[0]);
        Cash memory beforeClaim = _cash(asset, b.holder);
        vm.prank(keeper);
        assertEq(holderRewards.claimForMany(b.id, address(asset), recipients), expected);
        b.paid[leg] += expected;
        b.earned[leg] = 0;
        assertEq(asset.balanceOf(keeper), keeperBalance);
        assertEq(asset.balanceOf(recipients[0]), otherBalance);
        _assertCashMove(asset, b.holder, beforeClaim, expected, true);
        _after(i, passive);
    }

    function _repay(uint256 i) private {
        Basket storage b = pair[i];
        for (uint256 leg; leg < 2; ++leg) {
            _approve(b.assets[leg], keeper, b.opened.principals[leg]);
        }
        bytes32 passive = _basketState(1 - i);
        Cash[2] memory beforeRepay = _constituentCash(b, keeper);
        uint256 beforeSupply = b.token.totalSupply();
        bytes memory payment = LibPackedAmounts.pack(b.opened.principals);
        vm.prank(keeper);
        lending.repay(b.loanId, payment);
        assertEq(b.token.totalSupply(), beforeSupply);
        for (uint256 leg; leg < 2; ++leg) {
            _assertCashMove(b.assets[leg], keeper, beforeRepay[leg], b.opened.principals[leg], false);
        }
        _expectClosed(b);
        _after(i, passive);
    }

    function _recover(uint256 i) private {
        Basket storage b = pair[i];
        uint256 boundary = uint256(b.opened.maturity) + lending.recoveryGracePeriod();
        vm.warp(boundary);
        bytes32 beforeFailure = _wholeState();
        vm.expectRevert(abi.encodeWithSelector(LibLoanRecovery.LoanNotRecoverable.selector, b.loanId, boundary));
        vm.prank(keeper);
        lending.recover(b.loanId);
        assertEq(_wholeState(), beforeFailure);
        vm.warp(boundary + 1);

        bytes32 passive = _basketState(1 - i);
        Cash[2] memory beforeRecovery = _constituentCash(b, keeper);
        uint256 beforeSupply = b.token.totalSupply();
        uint256 burned = b.loanLock * 9975 / 10_000;
        assertGt(b.loanLock, burned);
        vm.prank(keeper);
        lending.recover(b.loanId);
        assertEq(b.token.totalSupply() + burned, beforeSupply);
        for (uint256 leg; leg < 2; ++leg) {
            uint256 penalty =
                _backing(b, leg, beforeSupply) - _backing(b, leg, b.token.totalSupply()) - b.opened.principals[leg];
            uint256 bounty = penalty / 5;
            assertGt(bounty, 0);
            _assertCashMove(b.assets[leg], keeper, beforeRecovery[leg], bounty, true);
            fees[address(b.assets[leg])] += penalty - bounty;
        }
        _expectClosed(b);
        _after(i, passive);
    }

    function _expectClosed(Basket storage b) private {
        b.live = false;
        vm.expectRevert(abi.encodeWithSelector(LibLending.LoanNotFound.selector, b.loanId));
        lending.loan(b.loanId);
    }

    function _exitAndSettle(uint256 i) private {
        _redeemWholePosition(i);
        _routeDust(i, 0);
        _routeDust(i, 1);
        _claimSharedAfterExit(i);
        _withdrawTreasury(i, 0);
        _withdrawTreasury(i, 1);
    }

    function _redeemWholePosition(uint256 i) private {
        Basket storage b = pair[i];
        uint256 balance = b.token.balanceOf(b.holder);
        uint256[] memory minimums = baskets.quoteRedeem(b.id, balance);
        assertGt(minimums[0], 0);
        assertGt(minimums[1], 0);
        bytes32 opening = _wholeState();
        ++minimums[1];
        bytes memory tooHigh = LibPackedAmounts.pack(minimums);
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketRedemptionFacet.MinimumOutputNotMet.selector, address(b.assets[1]), minimums[1] - 1, minimums[1]
            )
        );
        vm.prank(b.holder);
        baskets.redeem(b.id, balance, b.holder, tooHigh);
        assertEq(_wholeState(), opening);
        --minimums[1];

        bytes32 passive = _basketState(1 - i);
        Cash[2] memory beforeRedeem = _constituentCash(b, b.holder);
        vm.prank(b.holder);
        assertEq(baskets.redeem(b.id, balance, b.holder, LibPackedAmounts.pack(minimums)), minimums);
        assertEq(b.token.totalSupply(), 0);
        for (uint256 leg; leg < 2; ++leg) {
            _assertCashMove(b.assets[leg], b.holder, beforeRedeem[leg], minimums[leg], true);
        }
        _after(i, passive);
    }

    function _routeDust(uint256 i, uint256 leg) private {
        Basket storage b = pair[i];
        MockERC20 asset = b.assets[leg];
        bytes32 passive = _basketState(1 - i);
        Cash memory opening = _cash(asset, b.holder);
        assertEq(b.ledger.treasuryDust(address(asset)), 1);
        vm.prank(keeper);
        assertEq(holderRewards.syncBasketHolderRewardDust(b.id, address(asset)), 1);
        b.routed[leg] += 1;
        fees[address(asset)] += 1;
        _assertCashMove(asset, b.holder, opening, 0, true);
        _after(i, passive);
    }

    function _claimSharedAfterExit(uint256 i) private {
        Basket storage b = pair[i];
        MockERC20 asset = b.assets[i];
        uint256 expected = b.earned[i];
        assertGt(expected, 0);
        bytes32 passive = _basketState(1 - i);
        Cash memory opening = _cash(asset, b.holder);
        vm.prank(b.holder);
        uint256[] memory paid = holderRewards.claimBasketHolderRewards(b.id, uint32(1 << (i + 1)));
        assertEq(paid.length, 3);
        assertEq(paid[0], 0);
        assertEq(paid[i + 1], expected);
        assertEq(paid[2 - i], 0);
        b.paid[i] += expected;
        b.earned[i] = 0;
        _assertCashMove(asset, b.holder, opening, expected, true);
        _after(i, passive);
    }

    function _withdrawTreasury(uint256 i, uint256 leg) private {
        MockERC20 asset = pair[i].assets[leg];
        bytes32 passive = _basketState(1 - i);
        uint256 expected = fees[address(asset)];
        assertGt(expected, 0);
        Cash memory opening = _cash(asset, treasury);
        uint256 keeperBalance = asset.balanceOf(keeper);
        vm.prank(keeper);
        assertEq(globalRewards.distributeTreasuryFees(address(asset)), expected);
        fees[address(asset)] = 0;
        assertEq(asset.balanceOf(keeper), keeperBalance);
        _assertCashMove(asset, treasury, opening, expected, true);
        _after(i, passive);
    }

    function _after(uint256 i, bytes32 passive) private view {
        assertEq(_basketState(1 - i), passive, "other basket changed");
        _assertBasket(pair[0]);
        _assertBasket(pair[1]);
        _assertCustody();
    }

    function _assertBasket(Basket storage b) private view {
        uint256 supply = b.token.totalSupply();
        uint256 locked = b.live ? b.loanLock : 0;
        assertEq(b.token.balanceOf(b.holder), supply);
        assertEq(b.token.lockedBalanceOf(b.holder), locked);
        assertEq(b.token.spendableBalanceOf(b.holder) + locked, supply);
        (uint256 eligible, uint256 pending,,) = b.ledger.walletEligibility(b.holder);
        assertEq(eligible + pending, supply);
        assertEq(b.ledger.effectiveEligibleShares(), eligible);
        if (b.live) assertEq(keccak256(abi.encode(lending.loan(b.loanId))), keccak256(abi.encode(b.opened)));

        for (uint256 leg; leg < 2; ++leg) {
            address asset = address(b.assets[leg]);
            uint256 principal = b.live ? b.opened.principals[leg] : 0;
            uint256 vault = baskets.vaultBalance(b.id, asset);
            assertEq(lending.outstandingPrincipal(b.id, asset), principal);
            assertEq(vault + principal, _backing(b, leg, supply));
            assertEq(custody.reservedByAccount(custody.basketCustodyAccount(b.id), asset), vault);
            uint256 reserve = holderRewards.basketHolderRewardReserve(b.id, asset);
            assertEq(reserve + b.paid[leg] + b.routed[leg], b.funded[leg]);
            assertEq(b.ledger.earned(b.holder, asset), b.earned[leg]);
            uint256 unpaid = b.earned[leg] + b.ledger.treasuryDust(asset);
            assertLe(unpaid, reserve);
            if (eligible == 0) assertEq(unpaid, reserve);
        }
    }

    function _assertCustody() private view {
        for (uint256 currency; currency < 3; ++currency) {
            MockERC20 asset = assets[currency];
            address token = address(asset);
            uint256 fee = fees[token];
            assertEq(globalRewards.treasuryAccrued(token), fee);
            assertEq(custody.reservedByAccount(custody.feeCustodyAccount(), token), fee);
            uint256 reserved = fee;
            for (uint256 i; i < 2; ++i) {
                Basket storage b = pair[i];
                reserved += custody.reservedByAccount(custody.basketCustodyAccount(b.id), token);
                if (b.ledger.isRewardAsset(token)) reserved += holderRewards.basketHolderRewardReserve(b.id, token);
            }
            assertEq(custody.globalReservedByToken(token), reserved);
            assertEq(asset.balanceOf(address(diamond)), reserved + (currency == 0 ? donated : 0));
        }
    }

    function _basketState(uint256 i) private view returns (bytes32 state) {
        Basket storage b = pair[i];
        (uint256 eligible, uint256 pending, uint40 start, uint40 due) = b.ledger.walletEligibility(b.holder);
        state = keccak256(
            abi.encode(
                b.token.totalSupply(),
                b.token.balanceOf(b.holder),
                b.token.lockedBalanceOf(b.holder),
                b.token.spendableBalanceOf(b.holder),
                b.ledger.effectiveEligibleShares(),
                eligible,
                pending,
                start,
                due
            )
        );
        if (b.live) state = keccak256(abi.encode(state, lending.loan(b.loanId)));
        for (uint256 leg; leg < 2; ++leg) {
            state = keccak256(abi.encode(state, _legState(b, b.assets[leg])));
        }
    }

    function _legState(Basket storage b, MockERC20 asset) private view returns (bytes32) {
        address token = address(asset);
        uint256[4] memory book;
        (book[0], book[1], book[2], book[3]) = StaticsBasketRewardLedger(address(b.ledger)).rewardIndexState(token);
        return keccak256(
            abi.encode(
                baskets.vaultBalance(b.id, token),
                custody.reservedByAccount(custody.basketCustodyAccount(b.id), token),
                lending.outstandingPrincipal(b.id, token),
                holderRewards.basketHolderRewardReserve(b.id, token),
                b.ledger.earned(b.holder, token),
                b.ledger.treasuryDust(token),
                book,
                asset.balanceOf(b.holder)
            )
        );
    }

    function _wholeState() private view returns (bytes32 state) {
        state = keccak256(abi.encode(_basketState(0), _basketState(1)));
        for (uint256 currency; currency < 3; ++currency) {
            MockERC20 asset = assets[currency];
            state = keccak256(
                abi.encode(
                    state,
                    _cash(asset, keeper),
                    asset.balanceOf(treasury),
                    globalRewards.treasuryAccrued(address(asset))
                )
            );
        }
    }

    function _assertFinalBalances() private view {
        assertGt(donated, 0);
        for (uint256 currency; currency < 3; ++currency) {
            assertEq(custody.globalReservedByToken(address(assets[currency])), 0);
            assertEq(assets[currency].balanceOf(address(diamond)), currency == 0 ? donated : 0);
        }
    }

    function _assertEligibility(Basket storage b, uint256 eligible, uint256 pending) private view {
        (uint256 actualEligible, uint256 actualPending,,) = b.ledger.walletEligibility(b.holder);
        assertEq(actualEligible, eligible);
        assertEq(actualPending, pending);
        assertEq(b.ledger.effectiveEligibleShares(), eligible);
    }

    function _due(Basket storage b) private view returns (uint40 due) {
        (,,, due) = b.ledger.walletEligibility(b.holder);
        assertGt(due, block.timestamp);
    }

    function _approve(MockERC20 asset, address owner, uint256 amount) private {
        asset.mint(owner, amount);
        vm.prank(owner);
        assertTrue(asset.approve(address(diamond), amount));
    }

    function _backing(Basket storage b, uint256 leg, uint256 supply) private view returns (uint256) {
        return Math.mulDiv(b.bundle[leg], supply, 1 ether, Math.Rounding.Ceil);
    }

    function _constituentCash(Basket storage b, address owner) private view returns (Cash[2] memory balances) {
        balances[0] = _cash(b.assets[0], owner);
        balances[1] = _cash(b.assets[1], owner);
    }

    function _cash(IERC20 asset, address owner) private view returns (Cash memory) {
        return
            Cash(
                asset.balanceOf(owner), asset.balanceOf(address(diamond)), custody.globalReservedByToken(address(asset))
            );
    }

    function _assertCashMove(IERC20 asset, address owner, Cash memory beforeMove, uint256 amount, bool sent)
        private
        view
    {
        Cash memory afterMove = _cash(asset, owner);
        if (sent) {
            assertEq(afterMove.wallet, beforeMove.wallet + amount);
            assertEq(afterMove.physical + amount, beforeMove.physical);
            assertEq(afterMove.reserved + amount, beforeMove.reserved);
        } else {
            assertEq(afterMove.wallet + amount, beforeMove.wallet);
            assertEq(afterMove.physical, beforeMove.physical + amount);
            assertEq(afterMove.reserved, beforeMove.reserved + amount);
        }
    }
}
