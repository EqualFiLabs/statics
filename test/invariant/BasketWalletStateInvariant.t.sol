// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {PoolKey} from "@uniswap/v4-core/src/types/PoolKey.sol";
import {PoolId, PoolIdLibrary} from "@uniswap/v4-core/src/types/PoolId.sol";
import {Currency} from "@uniswap/v4-core/src/types/Currency.sol";
import {SwapParams} from "@uniswap/v4-core/src/types/PoolOperation.sol";
import {TickMath} from "@uniswap/v4-core/src/libraries/TickMath.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsCustody} from "../../src/interfaces/IStaticsCustody.sol";
import {IStaticsBasketImpairment} from "../../src/interfaces/IStaticsBasketImpairment.sol";
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {BasketCreditTestSupport} from "../helpers/BasketCreditTestSupport.sol";
import {SelectiveCreditInvariantOracle} from "../helpers/SelectiveCreditInvariantOracle.sol";
import {CanonicalPoolTestBase, CanonicalV4Router} from "../helpers/CanonicalPoolTestBase.sol";

contract BasketWalletHandler is Test {
    using PoolIdLibrary for PoolKey;

    bytes32 private constant INDEXED_REWARD = keccak256("RewardIndexed(address,uint256,uint256)");
    bytes32 private constant ROUTED_DUST = keccak256("BasketHolderRewardDustRouted(uint256,address,uint256)");
    uint256 private constant MAX_OPEN_LOANS = 12;

    address private immutable diamond;
    address private immutable governor;
    uint256 private immutable basketId;
    IStaticsBasket private immutable baskets;
    IStaticsBasketToken private immutable token;
    IStaticsBasketRewardLedger private immutable ledger;
    IStaticsLending private immutable lending;
    IStaticsBasketHolderRewards private immutable rewards;
    IStaticsProtocolPools private immutable pools;
    CanonicalV4Router private immutable router;
    address[3] private actors;
    address[3] private assets;
    PoolKey[2] private markets;
    uint256[] private openLoans;

    struct RecoveryHistory {
        uint256 burnedShares;
        mapping(address => uint256) defaultCost;
        mapping(address => uint256) withdrawn;
        mapping(address => uint256) markBurnedShares;
        mapping(address => uint256) markPrincipal;
    }

    mapping(address => RecoveryHistory) private history;
    uint256 private totalCreditBurned;
    bool public marked;
    uint256 public markedLeg;

    mapping(address asset => uint256 amount) public acceptedRewards;
    mapping(address asset => uint256 amount) public paidRewards;
    mapping(address asset => uint256 amount) public routedDust;

    constructor(
        address diamond_,
        uint256 basketId_,
        CanonicalV4Router router_,
        address[3] memory actors_,
        address[3] memory assets_,
        PoolKey[2] memory markets_
    ) {
        diamond = diamond_;
        governor = msg.sender;
        basketId = basketId_;
        router = router_;
        baskets = IStaticsBasket(diamond_);
        token = IStaticsBasketToken(assets_[2]);
        ledger = token.rewardLedger();
        lending = IStaticsLending(diamond_);
        rewards = IStaticsBasketHolderRewards(diamond_);
        pools = IStaticsProtocolPools(diamond_);
        actors = actors_;
        assets = assets_;
        for (uint256 i; i < markets_.length; ++i) {
            markets[i] = markets_[i];
        }
    }

    function mint(uint256 actorSeed, uint256 rawShares) external {
        if (marked) return;
        address actor = _actor(actorSeed);
        uint256 shares = bound(rawShares, 1e12, 1 ether);
        uint256[] memory maximums = baskets.quoteMint(basketId, shares);
        vm.recordLogs();
        vm.prank(actor);
        baskets.mint(basketId, shares, actor, LibPackedAmounts.pack(maximums));
        _recordRewards();
    }

    function redeem(uint256 actorSeed, uint256 rawShares) external {
        address actor = _actor(actorSeed);
        uint256 spendable = token.spendableBalanceOf(actor);
        if (spendable == 0) return;
        uint256 shares = bound(rawShares, 1, spendable);
        _redeemWallet(actor, shares);
    }

    function redeemAll(uint256 actorSeed) external {
        address actor = _actor(actorSeed);
        uint256 spendable = token.spendableBalanceOf(actor);
        if (spendable != 0) _redeemWallet(actor, spendable);
    }

    function _redeemWallet(address actor, uint256 shares) private {
        IStaticsBasketImpairment impairment = IStaticsBasketImpairment(diamond);
        uint256[] memory minimums =
            marked ? impairment.quoteRedeemImpaired(basketId, shares) : baskets.quoteRedeem(basketId, shares);
        bytes memory packed = LibPackedAmounts.pack(minimums);
        vm.recordLogs();
        vm.prank(actor);
        if (marked) impairment.redeemImpaired(basketId, shares, actor, packed);
        else baskets.redeem(basketId, shares, actor, packed);
        _recordRewards();
    }

    function transferShares(uint256 actorSeed, uint256 receiverSeed, uint256 rawShares) external {
        address from = _actor(actorSeed);
        // Alice is the sole approved distributor and must be one endpoint of this transfer.
        address to = from == actors[0] ? actors[1 + receiverSeed % 2] : actors[0];
        uint256 spendable = token.spendableBalanceOf(from);
        if (spendable == 0) return;
        uint256 shares = bound(rawShares, 1, spendable);
        vm.prank(from);
        IERC20(address(token)).transfer(to, shares);
    }

    function trade(uint256 actorSeed, uint256 marketSeed, uint256 rawAmount, bool sellShares) external {
        if (marked) return;
        address actor = _actor(actorSeed);
        uint256 marketIndex = marketSeed % 2;
        PoolKey memory key = markets[marketIndex];
        address input = sellShares ? address(token) : assets[marketIndex];
        uint256 amount = bound(rawAmount, 1e10, 1e14);
        if (sellShares && amount > token.spendableBalanceOf(actor)) return;
        bool zeroForOne = Currency.unwrap(key.currency0) == input;
        vm.prank(actor);
        router.swap(
            key,
            SwapParams(
                zeroForOne, -int256(amount), zeroForOne ? TickMath.MIN_SQRT_PRICE + 1 : TickMath.MAX_SQRT_PRICE - 1
            )
        );
    }

    function settle(uint256 marketSeed, bool shareCurrency) external {
        if (marked) return;
        uint256 marketIndex = marketSeed % 2;
        vm.recordLogs();
        pools.settleProtocolPoolRevenue(
            markets[marketIndex].toId(), shareCurrency ? address(token) : assets[marketIndex]
        );
        _recordRewards();
    }

    function fund(uint256 actorSeed, uint256 assetSeed, uint256 rawAmount) external {
        if (ledger.effectiveEligibleShares() == 0) return;
        address actor = _actor(actorSeed);
        address asset = assets[assetSeed % 3];
        if (marked && asset == assets[markedLeg]) return;
        uint256 cap = 0.1 ether;
        if (asset == address(token)) cap = Math.min(cap, token.spendableBalanceOf(actor));
        if (cap == 0) return;
        uint256 amount = bound(rawAmount, 1, cap);
        vm.recordLogs();
        vm.prank(actor);
        assertEq(rewards.fundBasketHolderRewards(basketId, asset, amount), amount);
        _recordRewards();
    }

    function claim(uint256 ownerSeed, uint256 actorSeed, uint256 assetSeed) external {
        address owner = _actor(ownerSeed);
        address payer = _actor(actorSeed);
        uint256 assetIndex = assetSeed % 3;
        address asset = assets[assetIndex];
        if (marked && assetIndex == markedLeg) return;
        uint256 claimIndex = (assetIndex + 1) % 3;
        uint32 assetMask = uint32(1) << uint32(claimIndex);
        uint256 beforeBalance = IERC20(asset).balanceOf(owner);
        vm.recordLogs();
        vm.prank(payer);
        uint256 paid = payer == owner
            ? rewards.claimBasketHolderRewards(basketId, assetMask)[claimIndex]
            : rewards.claimBasketHolderRewardFor(basketId, owner, asset);
        assertEq(IERC20(asset).balanceOf(owner) - beforeBalance, paid);
        paidRewards[asset] += paid;
        _recordRewards();
    }

    function reconcileDust(uint256 assetSeed) external {
        if (marked && assetSeed % 3 == markedLeg) return;
        vm.recordLogs();
        rewards.syncBasketHolderRewardDust(basketId, assets[assetSeed % 3]);
        _recordRewards();
    }

    function borrow(uint256 actorSeed, uint256 rawShares) external {
        if (marked || openLoans.length == MAX_OPEN_LOANS) return;
        address actor = _actor(actorSeed);
        uint256 cap = Math.min(token.spendableBalanceOf(actor), 1 ether);
        if (cap < 1e12) return;
        uint256 shares = bound(rawShares, 1e12, cap);
        IStaticsLending.Draw memory draw = BasketCreditTestSupport.drawForBacking(baskets, basketId, shares);
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(actor, draw);
        draw.maxLockedShares = quote.resultingLockedShares;
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(quote.releasedBackingUsed);
        vm.recordLogs();
        vm.prank(actor);
        (uint256 loanId,) = lending.borrow(draw, actor);
        _recordRewards();
        openLoans.push(loanId);
    }

    function repay(uint256 loanSeed, uint256 payerSeed) external {
        if (openLoans.length == 0) return;
        uint256 index = loanSeed % openLoans.length;
        IStaticsLending.LoanView memory loan = lending.loan(openLoans[index]);
        bytes memory payment = LibPackedAmounts.pack(loan.principals);
        vm.prank(_actor(payerSeed));
        if (loan.principals[0] == 0 && loan.principals[1] == 0) lending.closeImpaired(loan.loanId);
        else lending.repay(loan.loanId, payment);
        _forgetLoan(index);
    }

    function recover(uint256 loanSeed, uint256 callerSeed) external {
        if (openLoans.length == 0) return;
        uint256 index = loanSeed % openLoans.length;
        uint256 id = openLoans[index];
        IStaticsLending.LoanView memory loan = lending.loan(id);
        if (loan.principals[0] == 0 && loan.principals[1] == 0) return;
        if (block.timestamp <= lending.quoteRecovery(id).recoverableAt) return;
        uint256 beforeSupply = IERC20(address(token)).totalSupply();
        vm.recordLogs();
        vm.prank(_actor(callerSeed));
        lending.recover(id);
        _recordRewards();
        uint256 burned = beforeSupply - IERC20(address(token)).totalSupply();
        history[loan.borrower].burnedShares += burned;
        totalCreditBurned += burned;
        uint256 penaltyBps = baskets.basket(basketId).recoveryPenaltyBps;
        for (uint256 i; i < 2; ++i) {
            history[loan.borrower].defaultCost[
                assets[i]
            ] += SelectiveCreditInvariantOracle.recoveryCost(loan.principals[i], penaltyBps);
        }
        _forgetLoan(index);
    }

    function drawSelected(uint256 actorSeed, uint256 legSeed, uint256 loanSeed, bool increase) external {
        if (marked || (!increase && openLoans.length == MAX_OPEN_LOANS)) return;
        address actor = _actor(actorSeed);
        uint256 loanId;
        if (increase) {
            if (openLoans.length == 0) return;
            loanId = openLoans[loanSeed % openLoans.length];
            IStaticsLending.LoanView memory selected = lending.loan(loanId);
            if (selected.borrower != actor || block.timestamp >= selected.maturity) return;
        }
        uint256 unlocked = token.spendableBalanceOf(actor);
        if (unlocked < 1e12) return;
        uint256 leg = legSeed % 2;
        uint256[] memory gross = new uint256[](2);
        uint256 quantity = Math.min(unlocked / 2, 0.1 ether);
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        gross[leg] = configured.bundleAmounts[leg] * quantity / 1 ether * configured.ltvBps / 10_000;
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            basketId, increase, loanId, LibPackedAmounts.pack(gross), IERC20(address(token)).balanceOf(actor), ""
        );
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(actor, draw);
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(quote.releasedBackingUsed);
        vm.recordLogs();
        vm.prank(actor);
        (uint256 opened,) = lending.borrow(draw, actor);
        _recordRewards();
        if (increase) assertEq(opened, loanId);
        else openLoans.push(opened);
    }

    function settleSelected(uint256 loanSeed, uint256 payerSeed, uint256 legSeed, uint256 raw, bool offset) external {
        if (openLoans.length == 0) return;
        uint256 index = loanSeed % openLoans.length;
        IStaticsLending.LoanView memory loan = lending.loan(openLoans[index]);
        uint256 leg = legSeed % 2;
        uint256 limit = loan.principals[leg];
        if (offset) limit = Math.min(limit, lending.walletCredit(basketId, loan.borrower).entitlement[leg]);
        if (limit == 0) return;
        uint256 paid = bound(raw, 1, limit);
        uint256[] memory amounts = new uint256[](2);
        amounts[leg] = paid;
        bytes memory packed = LibPackedAmounts.pack(amounts);
        address asset = assets[leg];
        uint256 beforeBalance = IERC20(asset).balanceOf(diamond);
        if (offset) {
            vm.prank(loan.borrower);
            lending.offset(loan.loanId, packed);
            history[loan.borrower].withdrawn[asset] += paid;
            assertEq(IERC20(asset).balanceOf(diamond), beforeBalance);
        } else {
            vm.prank(_actor(payerSeed));
            lending.repay(loan.loanId, packed);
            assertEq(IERC20(asset).balanceOf(diamond), beforeBalance + paid);
        }
        if (loan.principals[1 - leg] == 0 && paid == loan.principals[leg]) _forgetLoan(index);
    }

    function claimBacking(uint256 actorSeed, uint256 legSeed, uint256 raw) external {
        address actor = _actor(actorSeed);
        uint256 leg = legSeed % 2;
        uint256 free = lending.walletCredit(basketId, actor).freeBacking[leg];
        if (free == 0) return;
        uint256 amount = bound(raw, 1, free);
        address asset = assets[leg];
        uint256 prior = IERC20(asset).balanceOf(actor);
        vm.prank(actor);
        lending.claimReleased(basketId, asset, amount);
        assertEq(IERC20(asset).balanceOf(actor), prior + amount);
        history[actor].withdrawn[asset] += amount;
    }

    function markAfterRecovery(uint256 legSeed) external {
        if (marked || totalCreditBurned == 0) return;
        uint256 leg = legSeed % 2;
        address asset = assets[leg];
        if (lending.outstandingPrincipal(basketId, asset) == 0) return;
        for (uint256 i; i < openLoans.length; ++i) {
            IStaticsLending.LoanView memory loan = lending.loan(openLoans[i]);
            history[loan.borrower].markPrincipal[asset] += loan.principals[leg];
        }
        for (uint256 i; i < actors.length; ++i) {
            RecoveryHistory storage book = history[actors[i]];
            book.markBurnedShares[asset] = book.burnedShares;
        }
        vm.prank(governor);
        IStaticsBasketImpairment(diamond).markBasketAssetImpaired(basketId, asset);
        marked = true;
        markedLeg = leg;
    }

    function synchronizeCredit(uint256 actorSeed) external {
        lending.syncCreditLock(basketId, _actor(actorSeed));
    }

    function creditHistory(address owner, address asset)
        external
        view
        returns (uint256 burned, uint256 costs, uint256 spent, uint256 atMark, uint256 markedPrincipal)
    {
        RecoveryHistory storage book = history[owner];
        return (
            book.burnedShares,
            book.defaultCost[asset],
            book.withdrawn[asset],
            book.markBurnedShares[asset],
            book.markPrincipal[asset]
        );
    }

    function rejectUnapprovedOffset(uint256 loanSeed) external {
        if (openLoans.length == 0) return;
        uint256 loanId = openLoans[loanSeed % openLoans.length];
        IStaticsLending.LoanView memory loan = lending.loan(loanId);
        if (loan.principals[0] == 0 && loan.principals[1] == 0) return;
        bytes32 opening = _state(loanId, loan.borrower);
        (bool ok,) = diamond.call(abi.encodeCall(lending.offset, (loanId, LibPackedAmounts.pack(loan.principals))));
        assertFalse(ok);
        assertEq(_state(loanId, loan.borrower), opening);
    }

    function _state(uint256 loanId, address owner) private view returns (bytes32 digest) {
        digest = keccak256(
            abi.encode(
                lending.loan(loanId), lending.walletCredit(basketId, owner), IERC20(address(token)).totalSupply()
            )
        );
        IStaticsCustody custody = IStaticsCustody(diamond);
        for (uint256 i; i < 2; ++i) {
            address asset = assets[i];
            digest = keccak256(
                abi.encode(
                    digest,
                    ledger.earned(owner, asset),
                    baskets.vaultBalance(basketId, asset),
                    custody.globalReservedByToken(asset),
                    IERC20(asset).balanceOf(diamond),
                    IERC20(asset).balanceOf(owner)
                )
            );
        }
    }

    function advance(uint256 rawElapsed) external {
        vm.warp(block.timestamp + bound(rawElapsed, 1, 35 days));
    }

    function loanCount() external view returns (uint256) {
        return openLoans.length;
    }

    function loanAt(uint256 index) external view returns (uint256) {
        return openLoans[index];
    }

    function _forgetLoan(uint256 index) private {
        openLoans[index] = openLoans[openLoans.length - 1];
        openLoans.pop();
    }

    function _actor(uint256 seed) private view returns (address) {
        return actors[seed % 3];
    }

    function _recordRewards() private {
        Vm.Log[] memory entries = vm.getRecordedLogs();
        for (uint256 i; i < entries.length; ++i) {
            Vm.Log memory entry = entries[i];
            if (entry.topics.length == 0) continue;
            if (entry.emitter == address(ledger) && entry.topics[0] == INDEXED_REWARD) {
                address asset = address(uint160(uint256(entry.topics[1])));
                (uint256 amount,) = abi.decode(entry.data, (uint256, uint256));
                acceptedRewards[asset] += amount;
            } else if (entry.emitter == diamond && entry.topics[0] == ROUTED_DUST) {
                address asset = address(uint160(uint256(entry.topics[2])));
                routedDust[asset] += abi.decode(entry.data, (uint256));
            }
        }
    }
}

contract BasketWalletStateInvariantTest is CanonicalPoolTestBase {
    using PoolIdLibrary for PoolKey;

    uint256 private basketId;
    IStaticsBasketToken private token;
    IStaticsBasketRewardLedger private ledger;
    BasketWalletHandler private handler;
    address[3] private actors;
    address[3] private assets;
    PoolId[2] private poolIds;

    function setUp() public override {
        super.setUp();
        address basketToken;
        (basketId, basketToken) = _createDefaultBasket(0.001 ether, 0.001 ether);
        token = IStaticsBasketToken(basketToken);
        ledger = token.rewardLedger();
        actors = [alice, bob, makeAddr("wallet invariant third holder")];
        assets = [address(assetA), address(assetB), basketToken];
        basketAdmin.setBasketDistributor(basketId, alice, true);

        PoolKey[2] memory markets;
        for (uint256 i; i < poolIds.length; ++i) {
            poolIds[i] = basketLiquidity.canonicalPool(basketId, assets[i]).poolId;
            markets[i] = IStaticsProtocolPools(address(diamond)).protocolPool(poolIds[i]).key;
        }
        for (uint256 i; i < actors.length; ++i) {
            address actor = actors[i];
            _fundAndApprove(actor, 100_000 ether, 100_000 ether);
            uint256[] memory maximums = baskets.quoteMint(basketId, 10 ether);
            vm.startPrank(actor);
            baskets.mint(basketId, 10 ether, actor, LibPackedAmounts.pack(maximums));
            IERC20(basketToken).approve(address(diamond), type(uint256).max);
            vm.stopPrank();
            for (uint256 j; j < assets.length; ++j) {
                _approveV4Router(actor, assets[j]);
            }
        }

        handler = new BasketWalletHandler(address(diamond), basketId, v4Router, actors, assets, markets);
        bytes4[] memory actions = new bytes4[](19);
        actions[0] = handler.mint.selector;
        actions[1] = handler.redeem.selector;
        actions[2] = handler.transferShares.selector;
        actions[3] = handler.trade.selector;
        actions[4] = handler.settle.selector;
        actions[5] = handler.fund.selector;
        actions[6] = handler.claim.selector;
        actions[7] = handler.reconcileDust.selector;
        actions[8] = handler.borrow.selector;
        actions[9] = handler.repay.selector;
        actions[10] = handler.recover.selector;
        actions[11] = handler.advance.selector;
        actions[12] = handler.drawSelected.selector;
        actions[13] = handler.settleSelected.selector;
        actions[14] = handler.claimBacking.selector;
        actions[15] = handler.markAfterRecovery.selector;
        actions[16] = handler.synchronizeCredit.selector;
        actions[17] = handler.rejectUnapprovedOffset.selector;
        actions[18] = handler.redeemAll.selector;
        targetContract(address(handler));
        targetSelector(FuzzSelector({addr: address(handler), selectors: actions}));
    }

    function invariantWalletWeightsAndAggregateLocksReconcile() public view {
        uint256 totalEligible;
        for (uint256 i; i < actors.length; ++i) {
            address actor = actors[i];
            (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(actor);
            uint256 balance = IERC20(address(token)).balanceOf(actor);
            assertEq(eligible + pending, balance);
            totalEligible += eligible;
        }
        assertEq(ledger.effectiveEligibleShares(), totalEligible);
    }

    function invariantConstituentBackingMatchesAllRecordedPrincipal() public view {
        uint256[] memory loans = new uint256[](handler.loanCount());
        for (uint256 i; i < loans.length; ++i) {
            loans[i] = handler.loanAt(i);
        }
        address[] memory owners = new address[](actors.length);
        for (uint256 i; i < actors.length; ++i) {
            owners[i] = actors[i];
        }
        SelectiveCreditInvariantOracle.assertBasket(address(diamond), basketId, owners, loans);
    }

    function invariantRecoveryHistoryExplainsEveryReleasedAsset() public view {
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        uint256 step = SelectiveCreditInvariantOracle.increment(configured.bundleAmounts);
        for (uint256 i; i < actors.length; ++i) {
            IStaticsLending.WalletCredit memory wallet = lending.walletCredit(basketId, actors[i]);
            uint256 mostLots;
            uint256 burned;
            for (uint256 leg; leg < configured.assets.length; ++leg) {
                uint256 historicalLots;
                (burned, historicalLots) = _assertHistoryLeg(actors[i], wallet, configured, leg, step);
                if (historicalLots > mostLots) mostLots = historicalLots;
            }
            assertEq(burned, mostLots * step);
        }
    }

    function _assertHistoryLeg(
        address owner,
        IStaticsLending.WalletCredit memory wallet,
        IStaticsBasket.BasketView memory configured,
        uint256 leg,
        uint256 step
    ) private view returns (uint256 burned, uint256 historicalLots) {
        address asset = configured.assets[leg];
        uint256 defaults;
        uint256 withdrawals;
        uint256 markBurned;
        uint256 markPrincipal;
        (burned, defaults, withdrawals, markBurned, markPrincipal) = handler.creditHistory(owner, asset);
        bool impaired = handler.marked() && leg == handler.markedLeg();
        uint256 released = (impaired ? markBurned : burned) * configured.bundleAmounts[leg] / 1 ether;
        assertEq(wallet.entitlement[leg] + defaults + withdrawals, released);
        if (impaired) {
            uint256 expected = SelectiveCreditInvariantOracle.positiveDifference(wallet.entitlement[leg], markPrincipal);
            assertEq(wallet.frozenBacking[leg], expected);
        }
        uint256 units = step * configured.bundleAmounts[leg] / 1 ether;
        historicalLots = SelectiveCreditInvariantOracle.ceil(defaults + withdrawals, units);
    }

    function invariantEveryAcceptedRewardHasAReservePayoutOrTreasuryCredit() public view {
        uint256 supply = ledger.effectiveEligibleShares();
        for (uint256 i; i < assets.length; ++i) {
            address asset = assets[i];
            uint256 reserve = holderRewards.basketHolderRewardReserve(basketId, asset);
            assertEq(handler.acceptedRewards(asset), reserve + handler.paidRewards(asset) + handler.routedDust(asset));

            uint256 unpaid = ledger.treasuryDust(asset);
            for (uint256 j; j < actors.length; ++j) {
                unpaid += ledger.earned(actors[j], asset);
            }
            assertLe(unpaid, reserve);
            if (supply == 0) assertEq(unpaid, reserve);

            uint256 expected = custody.reservedByAccount(custody.basketCustodyAccount(basketId), asset)
                + custody.reservedByAccount(custody.feeCustodyAccount(), asset) + reserve
                + custody.reservedByAccount(SelectiveCreditInvariantOracle.recoveryAccount(basketId), asset);
            for (uint256 j; j < poolIds.length; ++j) {
                expected += custody.reservedByAccount(
                    custody.protocolPolCustodyAccount(PoolId.unwrap(poolIds[j])), asset
                );
            }
            assertEq(custody.globalReservedByToken(asset), expected);
            assertEq(IERC20(asset).balanceOf(address(diamond)), expected);
        }
    }

    function testComposedWalletSeedReachesEveryAccountingBoundary() public {
        handler.advance(25 hours);
        handler.fund(2, 0, 0.1 ether);
        handler.fund(2, 1, 0.1 ether);
        handler.fund(2, 2, 0.1 ether);
        handler.trade(0, 0, 1e14, false);
        handler.trade(1, 1, 1e14, true);
        uint256 acceptedConstituent = handler.acceptedRewards(address(assetA));
        uint256 acceptedShares = handler.acceptedRewards(address(token));
        handler.settle(0, false);
        handler.settle(1, true);
        assertGt(handler.acceptedRewards(address(assetA)), acceptedConstituent);
        assertGt(handler.acceptedRewards(address(token)), acceptedShares);
        acceptedConstituent = handler.acceptedRewards(address(assetA));
        handler.borrow(0, 1 ether);
        handler.borrow(1, 1 ether);
        assertGt(handler.acceptedRewards(address(assetA)), acceptedConstituent);
        assertEq(handler.loanCount(), 2);
        handler.repay(0, 2);
        handler.redeem(2, 1 ether);
        handler.claim(0, 1, 0);
        assertGt(handler.paidRewards(address(assetA)), 0);
        handler.advance(35 days);
        acceptedConstituent = handler.acceptedRewards(address(assetA));
        handler.recover(0, 2);
        assertGt(handler.acceptedRewards(address(assetA)), acceptedConstituent);
        assertEq(handler.loanCount(), 0);

        for (uint256 i; i < actors.length; ++i) {
            handler.redeem(i, token.spendableBalanceOf(actors[i]));
        }
        assertEq(ledger.effectiveEligibleShares(), 0);
        handler.claim(1, 1, 2);
        assertGt(handler.paidRewards(address(token)), 0);
        handler.reconcileDust(0);

        invariantWalletWeightsAndAggregateLocksReconcile();
        invariantConstituentBackingMatchesAllRecordedPrincipal();
        invariantEveryAcceptedRewardHasAReservePayoutOrTreasuryCredit();
    }
}
