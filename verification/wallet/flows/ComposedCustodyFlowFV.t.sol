// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibLending} from "../../src/libraries/LibLending.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {LibLoanRecovery} from "../../src/libraries/LibLoanRecovery.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

/// @dev Real Diamond histories with three shared-asset baskets, four loans and exact-transfer
/// tokens. Launches have no liquidity seed. Impairment marks one leg without destroying tokens.
contract ComposedCustodyFlowFV is StaticsTestBase {
    uint256 private constant PRIMARY_FEE_SHARES = 1 ether;

    struct Basket {
        uint256 id;
        address owner;
        StaticsBasketToken token;
        IStaticsBasketRewardLedger ledger;
        uint256[2] bundle;
        uint256[2] funded;
        uint256[2] paid;
        uint256[2] routed;
        uint256[2] writtenOff;
        uint256[2] forgone;
        bool impaired;
    }

    struct Loan {
        uint256 id;
        uint256 basket;
        uint256 lock;
        bool live;
        IStaticsLending.LoanView opened;
    }

    struct Cash {
        uint256 wallet;
        uint256 physical;
        uint256 reserved;
    }

    Basket[3] private books;
    Loan[4] private loans;
    MockERC20[2] private currencies;
    uint256[2] private fees;
    uint256[2] private donated;
    address private keeper;
    uint256 private installed;

    function setUp() public override {
        super.setUp();
        vm.warp(100 hours);
        keeper = makeAddr("composed custody keeper");
        currencies = [assetA, assetB];
        _launch(0, alice, [uint256(2 ether), 3 ether]);
        _launch(1, bob, [uint256(3 ether), 5 ether]);
        _launch(2, makeAddr("third basket owner"), [uint256(5 ether), 7 ether]);
        for (uint256 i; i < 3; ++i) {
            _mint(i, (100 + 10 * i) * 1 ether);
        }
        vm.warp(125 hours);
        for (uint256 i; i < 3; ++i) {
            _fund(i, i + 1);
        }
        _borrow(0, 0, 4 ether);
        _borrow(1, 0, 6 ether);
        _borrow(2, 1, 5 ether);
        _borrow(3, 2, 7 ether);
        _assertAll();
    }

    function test_ThreeBasketCreditSettlementAndRestart() public {
        _configureAndExtend();
        _claim(0, 0);
        _withdrawFees();
        _repay(0);
        _recover(1);
        _exit(0);
        assertTrue(loans[2].live && loans[3].live);
        _recover(3);
        _repay(2);
        _exit(2);
        _exit(1);
        _assertTerminalCash();
        _restart(0);
    }

    function test_ImpairedBasketPreservesHealthySiblings() public {
        _configureAndExtend();
        bytes32 passive = _passive(0);
        uint256 retained = baskets.vaultBalance(books[0].id, address(assetB));
        IStaticsBasketImpairment(address(diamond)).markBasketAssetImpaired(books[0].id, address(assetB));
        books[0].impaired = true;
        _after(0, passive);
        _repay(0);
        _recover(1);
        assertEq(baskets.vaultBalance(books[0].id, address(assetB)), retained);
        _exit(0);
        assertEq(baskets.vaultBalance(books[0].id, address(assetB)), retained);
        assertTrue(loans[2].live && loans[3].live);
        _repay(2);
        _exit(1);
        _recover(3);
        _exit(2);
        _assertTerminalCash();
        _restart(1);
    }

    function _launch(uint256 i, address owner, uint256[2] memory bundle) private {
        IStaticsBasket.CreateBasketParams memory p = _defaultParams(PRIMARY_FEE_SHARES, 0);
        p.bundleAmounts[0] = bundle[0];
        p.bundleAmounts[1] = bundle[1];
        p.ltvBps = 5000;
        p.recoveryPenaltyBps = 2000;
        p.loanDuration = 2 days;
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        for (uint256 leg; leg < 2; ++leg) {
            pools[leg] = IStaticsBasket.PoolLaunchParams(3000, 10, DEFAULT_LAUNCH_SQRT_PRICE, 0, false);
        }
        (uint256 id, address token) =
            baskets.createBasket{value: basketAdmin.creationFee()}(p, pools, new uint256[](2), block.timestamp);
        Basket storage b = books[i];
        b.id = id;
        b.owner = owner;
        b.token = StaticsBasketToken(token);
        b.ledger = b.token.rewardLedger();
        b.bundle = bundle;
        installed = i + 1;
    }

    function _mint(uint256 i, uint256 quantity) private {
        Basket storage b = books[i];
        bytes32 passive = _passive(i);
        uint256 supply = b.token.totalSupply();
        uint256 eligible = b.ledger.effectiveEligibleShares();
        uint256 allocation = basketAdmin.basketMintRedemptionStakerShareBps(b.id);
        uint256[] memory maximums = baskets.quoteMint(b.id, quantity);
        Cash[2] memory opening;
        for (uint256 leg; leg < 2; ++leg) {
            uint256 backing = _backing(b, leg, supply + quantity) - _backing(b, leg, supply);
            uint256 grossFee = b.bundle[leg];
            assertEq(maximums[leg], backing + grossFee);
            uint256 holderPart = eligible == 0 ? 0 : grossFee * allocation / 10_000;
            b.funded[leg] += holderPart;
            fees[leg] += grossFee - holderPart;
            _approve(currencies[leg], b.owner, maximums[leg]);
            opening[leg] = _cash(leg, b.owner);
        }
        vm.prank(b.owner);
        assertEq(baskets.mint(b.id, quantity, b.owner, LibPackedAmounts.pack(maximums)), maximums);
        assertEq(b.token.totalSupply(), supply + quantity);
        for (uint256 leg; leg < 2; ++leg) {
            _cashMoved(leg, b.owner, opening[leg], maximums[leg], false);
        }
        _after(i, passive);
    }

    function _fund(uint256 i, uint256 rate) private {
        Basket storage b = books[i];
        for (uint256 leg; leg < 2; ++leg) {
            bytes32 passive = _passive(i);
            uint256 quantity = b.ledger.effectiveEligibleShares() * (rate + leg) + 1;
            _approve(currencies[leg], keeper, quantity);
            Cash memory opening = _cash(leg, keeper);
            vm.prank(keeper);
            assertEq(holderRewards.fundBasketHolderRewards(b.id, address(currencies[leg]), quantity), quantity);
            b.funded[leg] += quantity;
            _cashMoved(leg, keeper, opening, quantity, false);
            _after(i, passive);
        }
    }

    function _borrow(uint256 index, uint256 i, uint256 quantity) private {
        Basket storage b = books[i];
        bytes32 passive = _passive(i);
        uint256 supply = b.token.totalSupply();
        uint256[2] memory entitlement = _earned(i);
        Cash[2] memory opening = _cashPair(b.owner);
        uint256[] memory gross = new uint256[](2);
        gross[0] = _backing(b, 0, quantity / 2);
        gross[1] = _backing(b, 1, quantity / 2);
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            b.id, false, 0, LibPackedAmounts.pack(gross), supply, ""
        );
        vm.prank(b.owner);
        (uint256 loanId, uint256[] memory received) = lending.borrow(draw, b.owner);
        Loan storage l = loans[index];
        l.id = loanId;
        l.basket = i;
        l.lock = quantity;
        l.live = true;
        l.opened = lending.loan(loanId);
        assertEq(l.opened.borrower, b.owner);
        assertEq(l.opened.basketId, b.id);
        assertEq(l.opened.principals, gross);
        assertEq(b.token.totalSupply(), supply);
        for (uint256 leg; leg < 2; ++leg) {
            assertGt(l.opened.principals[leg], 0);
            uint256 fee = (gross[leg] + 99) / 100;
            assertEq(received[leg] + fee, gross[leg]);
            _creditRevenue(b, leg, fee);
            _cashMoved(leg, b.owner, opening[leg], received[leg], true);
        }
        _assertRetainedEarned(i, entitlement);
        _after(i, passive);
    }

    function _creditRevenue(Basket storage b, uint256 leg, uint256 gross) private {
        assertGt(b.ledger.effectiveEligibleShares(), 0);
        uint256 holder = gross * 4500 / 10_000;
        b.funded[leg] += holder;
        fees[leg] += gross - holder;
    }

    function _configureAndExtend() private {
        bytes32 opening = _wholeState();
        basketAdmin.setBasketMintRedemptionStakerShareBps(books[0].id, 3333);
        assertEq(basketAdmin.basketMintRedemptionStakerShareBps(books[0].id), 3333);
        assertEq(_wholeState(), opening);
        _mint(0, 3 ether);
        (uint256 mature, uint256 pending,,) = books[0].ledger.walletEligibility(books[0].owner);
        assertGt(mature, 0);
        assertEq(pending, 3 ether);
        _extendWithRollback();
        for (uint256 leg; leg < 2; ++leg) {
            uint256 amount = 19 + leg;
            currencies[leg].mint(keeper, amount);
            vm.prank(keeper);
            assertTrue(currencies[leg].transfer(address(diamond), amount));
            donated[leg] += amount;
        }
        _assertAll();
        vm.warp(block.timestamp + 25 hours);
        _assertAll();
        for (uint256 i; i < 3; ++i) {
            _fund(i, i + 4);
        }
    }

    function _extendWithRollback() private {
        Loan storage l = loans[0];
        Basket storage b = books[l.basket];
        (, uint256[] memory amounts) = lending.quoteExtension(l.id);
        assertGt(amounts[0], 0);
        assertGt(amounts[1], 0);
        for (uint256 leg; leg < 2; ++leg) {
            _approve(currencies[leg], b.owner, amounts[leg]);
        }
        bytes memory valid = LibPackedAmounts.pack(amounts);
        --amounts[1];
        bytes memory invalid = LibPackedAmounts.pack(amounts);
        bytes32 opening = _wholeState();
        vm.expectRevert(
            abi.encodeWithSelector(
                LibLoanSettlement.InexactLoanPayment.selector, address(assetB), amounts[1] + 1, amounts[1]
            )
        );
        vm.prank(b.owner);
        lending.extend(l.id, invalid);
        assertEq(_wholeState(), opening);
        ++amounts[1];
        bytes32 passive = _passive(l.basket);
        uint256[2] memory entitlement = _earned(l.basket);
        Cash[2] memory cash = _cashPair(b.owner);
        vm.prank(b.owner);
        assertEq(lending.extend(l.id, valid), amounts);
        l.opened.maturity += 2 days;
        l.opened.recoverableAt += 2 days;
        for (uint256 leg; leg < 2; ++leg) {
            _creditRevenue(b, leg, amounts[leg]);
            _cashMoved(leg, b.owner, cash[leg], amounts[leg], false);
        }
        _assertRetainedEarned(l.basket, entitlement);
        _after(l.basket, passive);
    }

    function _repay(uint256 index) private {
        Loan storage l = loans[index];
        Basket storage b = books[l.basket];
        for (uint256 leg; leg < 2; ++leg) {
            _approve(currencies[leg], keeper, l.opened.principals[leg]);
        }
        bytes32 passive = _passive(l.basket);
        uint256[2] memory entitlement = _earned(l.basket);
        Cash[2] memory opening = _cashPair(keeper);
        uint256 supply = b.token.totalSupply();
        uint256[] memory payment = new uint256[](2);
        payment[0] = l.opened.principals[0];
        payment[1] = b.impaired ? 0 : l.opened.principals[1];
        bytes memory packed = LibPackedAmounts.pack(payment);
        vm.prank(keeper);
        lending.repay(l.id, packed);
        assertEq(b.token.totalSupply(), supply);
        for (uint256 leg; leg < 2; ++leg) {
            bool impaired = b.impaired && leg == 1;
            uint256 principal = l.opened.principals[leg];
            if (impaired) b.writtenOff[leg] += principal;
            _cashMoved(leg, keeper, opening[leg], impaired ? 0 : principal, false);
        }
        l.live = false;
        _assertClosed(l.id);
        _assertEarned(l.basket, entitlement);
        _after(l.basket, passive);
    }

    function _recover(uint256 index) private {
        Loan storage l = loans[index];
        Basket storage b = books[l.basket];
        uint256 boundary = uint256(l.opened.maturity) + lending.recoveryGracePeriod();
        if (block.timestamp <= boundary) {
            vm.warp(boundary);
            bytes32 beforeFailure = _wholeState();
            vm.expectRevert(abi.encodeWithSelector(LibLoanRecovery.LoanNotRecoverable.selector, l.id, boundary));
            vm.prank(keeper);
            lending.recover(l.id);
            assertEq(_wholeState(), beforeFailure);
            vm.warp(boundary + 1);
        }
        bytes32 passive = _passive(l.basket);
        uint256[2] memory entitlement = _earned(l.basket);
        Cash[2] memory opening = _cashPair(keeper);
        uint256 supply = b.token.totalSupply();
        uint256 burned = l.lock * 3 / 5;
        vm.prank(keeper);
        lending.recover(l.id);
        assertEq(b.token.totalSupply() + burned, supply);
        for (uint256 leg; leg < 2; ++leg) {
            uint256 backingReduction = _backing(b, leg, supply) - _backing(b, leg, b.token.totalSupply());
            uint256 bounty;
            if (b.impaired && leg == 1) {
                b.writtenOff[leg] += l.opened.principals[leg];
                b.forgone[leg] += backingReduction;
            } else {
                uint256 penalty = backingReduction - l.opened.principals[leg];
                bounty = penalty / 5;
                assertGt(bounty, 0);
                _creditRevenue(b, leg, penalty - bounty);
            }
            _cashMoved(leg, keeper, opening[leg], bounty, true);
        }
        l.live = false;
        _assertClosed(l.id);
        if (b.impaired) assertEq(_earned(l.basket)[1], entitlement[1]);
        _assertRetainedEarned(l.basket, entitlement);
        _after(l.basket, passive);
    }

    function _exit(uint256 i) private {
        Basket storage b = books[i];
        uint256 supply = b.token.totalSupply();
        assertEq(b.token.balanceOf(b.owner), supply);
        assertEq(b.token.lockedBalanceOf(b.owner), 0);
        uint256[] memory minimums = new uint256[](2);
        for (uint256 leg; leg < 2; ++leg) {
            minimums[leg] = b.impaired && leg == 1 ? 0 : _backing(b, leg, supply);
        }
        ++minimums[1];
        bytes memory invalid = LibPackedAmounts.pack(minimums);
        bytes32 opening = _wholeState();
        vm.expectRevert(
            abi.encodeWithSelector(
                BasketRedemptionFacet.MinimumOutputNotMet.selector, address(assetB), minimums[1] - 1, minimums[1]
            )
        );
        vm.prank(b.owner);
        _redeem(b, supply, invalid);
        assertEq(_wholeState(), opening);
        --minimums[1];
        bytes32 passive = _passive(i);
        Cash[2] memory cash = _cashPair(b.owner);
        vm.prank(b.owner);
        assertEq(_redeem(b, supply, LibPackedAmounts.pack(minimums)), minimums);
        if (b.impaired) b.forgone[1] += _backing(b, 1, supply);
        assertEq(b.token.totalSupply(), 0);
        for (uint256 leg; leg < 2; ++leg) {
            _cashMoved(leg, b.owner, cash[leg], minimums[leg], true);
        }
        _after(i, passive);
        for (uint256 leg; leg < 2; ++leg) {
            passive = _passive(i);
            uint256 dust = b.ledger.treasuryDust(address(currencies[leg]));
            Cash memory beforeDust = _cash(leg, keeper);
            vm.prank(keeper);
            assertEq(holderRewards.syncBasketHolderRewardDust(b.id, address(currencies[leg])), dust);
            b.routed[leg] += dust;
            fees[leg] += dust;
            _cashMoved(leg, keeper, beforeDust, 0, true);
            _after(i, passive);
            _claim(i, leg);
            assertEq(holderRewards.basketHolderRewardReserve(b.id, address(currencies[leg])), 0);
        }
        _withdrawFees();
    }

    function _redeem(Basket storage b, uint256 supply, bytes memory minimums) private returns (uint256[] memory) {
        if (b.impaired) {
            return IStaticsBasketImpairment(address(diamond)).redeemImpaired(b.id, supply, b.owner, minimums);
        }
        return baskets.redeem(b.id, supply, b.owner, minimums);
    }

    function _claim(uint256 i, uint256 leg) private {
        Basket storage b = books[i];
        bytes32 passive = _passive(i);
        uint256 expected = b.ledger.earned(b.owner, address(currencies[leg]));
        Cash memory opening = _cash(leg, b.owner);
        uint256 keeperBalance = currencies[leg].balanceOf(keeper);
        vm.prank(keeper);
        assertEq(holderRewards.claimBasketHolderRewardFor(b.id, b.owner, address(currencies[leg])), expected);
        b.paid[leg] += expected;
        assertEq(currencies[leg].balanceOf(keeper), keeperBalance);
        _cashMoved(leg, b.owner, opening, expected, true);
        assertEq(b.ledger.earned(b.owner, address(currencies[leg])), 0);
        _after(i, passive);
    }

    function _withdrawFees() private {
        bytes32 beforeBooks = _allBooks();
        for (uint256 leg; leg < 2; ++leg) {
            Cash memory opening = _cash(leg, treasury);
            vm.prank(keeper);
            assertEq(globalRewards.distributeTreasuryFees(address(currencies[leg])), fees[leg]);
            _cashMoved(leg, treasury, opening, fees[leg], true);
            fees[leg] = 0;
        }
        assertEq(_allBooks(), beforeBooks);
        _assertAll();
    }

    function _restart(uint256 i) private {
        _mint(i, 9 ether);
        (uint256 mature, uint256 pending,,) = books[i].ledger.walletEligibility(books[i].owner);
        assertEq(mature, 0);
        assertEq(pending, 9 ether);
        vm.warp(block.timestamp + 25 hours);
        _fund(i, 9);
        _exit(i);
        _assertTerminalCash();
    }

    function _after(uint256 i, bytes32 passive) private view {
        assertEq(_passive(i), passive, "passive basket changed");
        _assertAll();
    }

    function _assertAll() private view {
        for (uint256 i; i < installed; ++i) {
            _assertBasket(i);
        }
        for (uint256 leg; leg < 2; ++leg) {
            address asset = address(currencies[leg]);
            assertEq(globalRewards.treasuryAccrued(asset), fees[leg]);
            assertEq(custody.reservedByAccount(custody.feeCustodyAccount(), asset), fees[leg]);
            uint256 reserved = fees[leg];
            for (uint256 i; i < installed; ++i) {
                reserved += custody.reservedByAccount(custody.basketCustodyAccount(books[i].id), asset);
                reserved += holderRewards.basketHolderRewardReserve(books[i].id, asset);
            }
            assertEq(custody.globalReservedByToken(asset), reserved);
            assertEq(currencies[leg].balanceOf(address(diamond)), reserved + donated[leg]);
        }
    }

    function _assertBasket(uint256 i) private view {
        Basket storage b = books[i];
        uint256 supply = b.token.totalSupply();
        uint256 locked;
        uint256[2] memory principal;
        for (uint256 j; j < 4; ++j) {
            Loan storage l = loans[j];
            if (!l.live || l.basket != i) continue;
            IStaticsLending.LoanView memory expected = l.opened;
            if (b.impaired) {
                expected.impairedPrincipals[1] = expected.principals[1];
                expected.principals[1] = 0;
            }
            assertEq(keccak256(abi.encode(lending.loan(l.id))), keccak256(abi.encode(expected)));
            locked += l.lock;
            for (uint256 leg; leg < 2; ++leg) {
                principal[leg] += l.opened.principals[leg];
            }
        }
        assertEq(b.token.balanceOf(b.owner), supply);
        assertEq(b.token.lockedBalanceOf(b.owner), locked);
        assertEq(b.token.spendableBalanceOf(b.owner) + locked, supply);
        (uint256 mature, uint256 pending,,) = b.ledger.walletEligibility(b.owner);
        assertEq(mature + pending, supply);
        assertEq(b.ledger.effectiveEligibleShares(), mature);
        for (uint256 leg; leg < 2; ++leg) {
            address asset = address(currencies[leg]);
            uint256 vault = baskets.vaultBalance(b.id, asset);
            assertEq(custody.reservedByAccount(custody.basketCustodyAccount(b.id), asset), vault);
            assertEq(lending.outstandingPrincipal(b.id, asset), b.impaired && leg == 1 ? 0 : principal[leg]);
            assertEq(vault + principal[leg] + b.writtenOff[leg], _backing(b, leg, supply) + b.forgone[leg]);
            uint256 reserve = holderRewards.basketHolderRewardReserve(b.id, asset);
            assertEq(reserve + b.paid[leg] + b.routed[leg], b.funded[leg]);
            uint256 owed = b.ledger.earned(b.owner, asset) + b.ledger.treasuryDust(asset);
            assertLe(owed, reserve);
            if (mature == 0) assertEq(owed, reserve);
        }
    }

    function _assertTerminalCash() private view {
        _assertAll();
        for (uint256 i; i < 3; ++i) {
            assertEq(books[i].token.totalSupply(), 0);
        }
        for (uint256 j; j < 4; ++j) {
            assertFalse(loans[j].live);
        }
        for (uint256 leg; leg < 2; ++leg) {
            uint256 retained = leg == 1 && books[0].impaired ? baskets.vaultBalance(books[0].id, address(assetB)) : 0;
            assertEq(custody.globalReservedByToken(address(currencies[leg])), retained);
            assertEq(currencies[leg].balanceOf(address(diamond)), retained + donated[leg]);
        }
    }

    function _basketState(uint256 i) private view returns (bytes32 state) {
        Basket storage b = books[i];
        (uint256 mature, uint256 pending, uint40 start, uint40 due) = b.ledger.walletEligibility(b.owner);
        state = keccak256(
            abi.encode(
                b.token.totalSupply(),
                b.token.balanceOf(b.owner),
                b.token.lockedBalanceOf(b.owner),
                b.token.spendableBalanceOf(b.owner),
                b.ledger.effectiveEligibleShares(),
                mature,
                pending,
                start,
                due
            )
        );
        for (uint256 leg; leg < 2; ++leg) {
            state = keccak256(abi.encode(state, _legState(i, leg)));
        }
        for (uint256 j; j < 4; ++j) {
            if (loans[j].live && loans[j].basket == i) state = keccak256(abi.encode(state, lending.loan(loans[j].id)));
        }
    }

    function _legState(uint256 i, uint256 leg) private view returns (bytes32) {
        Basket storage b = books[i];
        address asset = address(currencies[leg]);
        uint256[4] memory index;
        (index[0], index[1], index[2], index[3]) = StaticsBasketRewardLedger(address(b.ledger)).rewardIndexState(asset);
        return keccak256(
            abi.encode(
                baskets.vaultBalance(b.id, asset),
                custody.reservedByAccount(custody.basketCustodyAccount(b.id), asset),
                lending.outstandingPrincipal(b.id, asset),
                holderRewards.basketHolderRewardReserve(b.id, asset),
                b.ledger.earned(b.owner, asset),
                b.ledger.treasuryDust(asset),
                index,
                currencies[leg].balanceOf(b.owner)
            )
        );
    }

    function _passive(uint256 active) private view returns (bytes32 state) {
        for (uint256 i; i < installed; ++i) {
            if (i != active) state = keccak256(abi.encode(state, _basketState(i)));
        }
    }

    function _allBooks() private view returns (bytes32 state) {
        for (uint256 i; i < installed; ++i) {
            state = keccak256(abi.encode(state, _basketState(i)));
        }
    }

    function _wholeState() private view returns (bytes32 state) {
        state = _allBooks();
        for (uint256 leg; leg < 2; ++leg) {
            state = keccak256(
                abi.encode(
                    state,
                    _cash(leg, keeper),
                    _cash(leg, treasury),
                    globalRewards.treasuryAccrued(address(currencies[leg]))
                )
            );
        }
    }

    function _assertClosed(uint256 id) private {
        bytes memory errorData = abi.encodeWithSelector(LibLending.LoanNotFound.selector, id);
        vm.expectRevert(errorData);
        lending.repay(id, hex"010100");
        vm.expectRevert(errorData);
        lending.recover(id);
    }

    function _earned(uint256 i) private view returns (uint256[2] memory amounts) {
        for (uint256 leg; leg < 2; ++leg) {
            amounts[leg] = books[i].ledger.earned(books[i].owner, address(currencies[leg]));
        }
    }

    function _assertEarned(uint256 i, uint256[2] memory expected) private view {
        uint256[2] memory actual = _earned(i);
        assertEq(actual[0], expected[0]);
        assertEq(actual[1], expected[1]);
    }

    function _assertRetainedEarned(uint256 i, uint256[2] memory expected) private view {
        uint256[2] memory actual = _earned(i);
        assertGe(actual[0], expected[0]);
        assertGe(actual[1], expected[1]);
    }

    function _approve(MockERC20 asset, address owner, uint256 amount) private {
        asset.mint(owner, amount);
        vm.prank(owner);
        assertTrue(asset.approve(address(diamond), amount));
    }

    function _backing(Basket storage b, uint256 leg, uint256 supply) private view returns (uint256) {
        return Math.mulDiv(b.bundle[leg], supply, 1 ether, Math.Rounding.Ceil);
    }

    function _cash(uint256 leg, address owner) private view returns (Cash memory) {
        MockERC20 asset = currencies[leg];
        return
            Cash(
                asset.balanceOf(owner), asset.balanceOf(address(diamond)), custody.globalReservedByToken(address(asset))
            );
    }

    function _cashPair(address owner) private view returns (Cash[2] memory result) {
        for (uint256 leg; leg < 2; ++leg) {
            result[leg] = _cash(leg, owner);
        }
    }

    function _cashMoved(uint256 leg, address owner, Cash memory beforeMove, uint256 amount, bool sent) private view {
        Cash memory afterMove = _cash(leg, owner);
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
