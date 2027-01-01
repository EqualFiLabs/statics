// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {BasketCreditTestSupport} from "../helpers/BasketCreditTestSupport.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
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
import {IStaticsBasketHolderRewards} from "../../src/interfaces/IStaticsBasketHolderRewards.sol";
import {IStaticsBasketRewardLedger} from "../../src/interfaces/IStaticsBasketRewardLedger.sol";
import {IStaticsBasketToken} from "../../src/interfaces/IStaticsBasketToken.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {IStaticsProtocolPools} from "../../src/interfaces/IStaticsProtocolPools.sol";
import {CanonicalPoolTestBase, CanonicalV4Router} from "../helpers/CanonicalPoolTestBase.sol";

contract BasketWalletHandler is Test {
    using PoolIdLibrary for PoolKey;

    bytes32 private constant INDEXED_REWARD = keccak256("RewardIndexed(address,uint256,uint256)");
    bytes32 private constant ROUTED_DUST = keccak256("BasketHolderRewardDustRouted(uint256,address,uint256)");
    uint256 private constant MAX_OPEN_LOANS = 12;

    address private immutable diamond;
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
        uint256[] memory minimums = baskets.quoteRedeem(basketId, shares);
        vm.recordLogs();
        vm.prank(actor);
        baskets.redeem(basketId, shares, actor, LibPackedAmounts.pack(minimums));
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
        vm.recordLogs();
        rewards.syncBasketHolderRewardDust(basketId, assets[assetSeed % 3]);
        _recordRewards();
    }

    function borrow(uint256 actorSeed, uint256 rawShares) external {
        if (openLoans.length == MAX_OPEN_LOANS) return;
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
        uint256 loanId = openLoans[index];
        bytes memory paid = LibPackedAmounts.pack(lending.loan(loanId).principals);
        vm.prank(_actor(payerSeed));
        lending.repay(loanId, paid);
        _forgetLoan(index);
    }

    function recover(uint256 loanSeed, uint256 callerSeed) external {
        if (openLoans.length == 0) return;
        uint256 index = loanSeed % openLoans.length;
        uint256 id = openLoans[index];
        if (block.timestamp <= lending.quoteRecovery(id).recoverableAt) return;
        vm.recordLogs();
        vm.prank(_actor(callerSeed));
        lending.recover(id);
        _recordRewards();
        _forgetLoan(index);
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
        bytes4[] memory actions = new bytes4[](12);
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
        targetContract(address(handler));
        targetSelector(FuzzSelector({addr: address(handler), selectors: actions}));
    }

    function invariantWalletWeightsAndAggregateLocksReconcile() public view {
        uint256[2][3] memory requirements;
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        uint256 count = handler.loanCount();
        for (uint256 i; i < count; ++i) {
            IStaticsLending.LoanView memory loan = lending.loan(handler.loanAt(i));
            assertEq(loan.basketId, basketId);
            uint256 ownerIndex;
            for (; ownerIndex < actors.length; ++ownerIndex) {
                if (loan.borrower == actors[ownerIndex]) break;
            }
            assertLt(ownerIndex, actors.length);
            for (uint256 j; j < loan.principals.length; ++j) {
                uint256 p = loan.principals[j];
                requirements[
                    ownerIndex
                ][
                    j
                ] += Math.max(
                    Math.mulDiv(p, 10_000, configured.ltvBps, Math.Rounding.Ceil),
                    p + Math.mulDiv(p, configured.recoveryPenaltyBps, 10_000, Math.Rounding.Ceil)
                );
            }
        }

        uint256 totalEligible;
        for (uint256 i; i < actors.length; ++i) {
            address actor = actors[i];
            (uint256 eligible, uint256 pending,,) = ledger.walletEligibility(actor);
            uint256 balance = IERC20(address(token)).balanceOf(actor);
            assertEq(eligible + pending, balance);
            uint256 lock = _expectedLock(actor, requirements[i], configured.bundleAmounts);
            assertEq(token.lockedBalanceOf(actor), lock);
            assertEq(token.spendableBalanceOf(actor) + lock, balance);
            totalEligible += eligible;
        }
        assertEq(ledger.effectiveEligibleShares(), totalEligible);
    }

    function _expectedLock(address actor, uint256[2] memory requirements, uint256[] memory bundle)
        private
        view
        returns (uint256 lock)
    {
        IStaticsLending.WalletCredit memory wallet = lending.walletCredit(basketId, actor);
        for (uint256 i; i < requirements.length; ++i) {
            assertEq(wallet.requiredBacking[i], requirements[i]);
            uint256 shortfall = requirements[i] > wallet.entitlement[i] ? requirements[i] - wallet.entitlement[i] : 0;
            uint256 units = bundle[i] / (1 ether / wallet.creditIncrement);
            lock = Math.max(lock, Math.ceilDiv(shortfall, units) * wallet.creditIncrement);
        }
    }

    function invariantConstituentBackingMatchesAllRecordedPrincipal() public view {
        uint256[2] memory principal;
        uint256 count = handler.loanCount();
        for (uint256 i; i < count; ++i) {
            IStaticsLending.LoanView memory loan = lending.loan(handler.loanAt(i));
            for (uint256 j; j < principal.length; ++j) {
                assertEq(loan.assets[j], assets[j]);
                principal[j] += loan.principals[j];
            }
        }

        uint256 supply = IERC20(address(token)).totalSupply();
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        bytes32 backingAccount = custody.basketCustodyAccount(basketId);
        for (uint256 i; i < principal.length; ++i) {
            address asset = assets[i];
            assertEq(lending.outstandingPrincipal(basketId, asset), principal[i]);
            uint256 available = baskets.vaultBalance(basketId, asset);
            assertEq(custody.reservedByAccount(backingAccount, asset), available);
            _assertRecoveryCashAndReceivable(
                i, available, Math.mulDiv(configured.bundleAmounts[i], supply, 1 ether, Math.Rounding.Ceil)
            );
        }
    }

    function _assertRecoveryCashAndReceivable(uint256 index, uint256 vault, uint256 backing) private view {
        uint256 receivable = 0;
        uint256 reserve = 0;
        for (uint256 i; i < actors.length; ++i) {
            IStaticsLending.WalletCredit memory wallet = lending.walletCredit(basketId, actors[i]);
            uint256 principal = wallet.principals[index];
            uint256 entitlement = wallet.entitlement[index];
            if (principal > entitlement) receivable += principal - entitlement;
            else reserve += entitlement - principal;
        }
        assertEq(vault + receivable, backing);
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), assets[index]), reserve);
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
                + custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), asset);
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
