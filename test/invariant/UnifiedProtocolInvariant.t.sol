// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {SelectiveCreditInvariantOracle} from "../helpers/SelectiveCreditInvariantOracle.sol";
import {StaticsTestBase} from "../helpers/StaticsTestBase.sol";
import {BasketCreditTestSupport} from "../helpers/BasketCreditTestSupport.sol";
import {LibPackedAmounts} from "../../src/libraries/LibPackedAmounts.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC721} from "@openzeppelin/contracts/token/ERC721/IERC721.sol";
import {IERC721Receiver} from "@openzeppelin/contracts/token/ERC721/IERC721Receiver.sol";
import {IERC1155Receiver} from "@openzeppelin/contracts/token/ERC1155/IERC1155Receiver.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Hooks} from "@uniswap/v4-core/src/libraries/Hooks.sol";
import {HookMiner} from "@uniswap/v4-periphery/src/utils/HookMiner.sol";
import {IPositionManager} from "@uniswap/v4-periphery/src/interfaces/IPositionManager.sol";
import {IAllowanceTransfer} from "permit2/src/interfaces/IAllowanceTransfer.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Test} from "forge-std/Test.sol";

import {
    DeployStaticsDollar,
    StaticsDollarLocalConfig,
    StaticsDollarStackDeployment
} from "script/dollar/DeployStaticsDollar.s.sol";
import {StaticsDollar} from "src/dollar/StaticsDollar.sol";
import {StaticsDollarRiskShares} from "src/dollar/StaticsDollarRiskShares.sol";
import {CoreGovernanceFacet} from "src/dollar/core/facets/CoreGovernanceFacet.sol";
import {IStaticsDollarCore} from "src/dollar/core/interfaces/IStaticsDollarCore.sol";
import {IStaticsDollarCoreTypes} from "src/dollar/interfaces/IStaticsDollarCoreTypes.sol";
import {IStaticsDollarGateway} from "src/dollar/interfaces/IStaticsDollarGateway.sol";
import {CanonicalWETH9} from "src/dollar/mocks/CanonicalWETH9.sol";
import {MockETHUSDOracle} from "src/dollar/mocks/MockETHUSDOracle.sol";
import {FeeRouterFacet} from "src/dollar/periphery/facets/FeeRouterFacet.sol";
import {StakingFacet} from "src/dollar/periphery/facets/StakingFacet.sol";
import {IStaticsBasket} from "src/interfaces/IStaticsBasket.sol";
import {IStaticsBasketAdmin} from "src/interfaces/IStaticsBasketAdmin.sol";
import {IStaticsBasketLiquidity} from "src/interfaces/IStaticsBasketLiquidity.sol";
import {IStaticsBasketToken} from "src/interfaces/IStaticsBasketToken.sol";
import {IStaticsBasketRewardLedger} from "src/interfaces/IStaticsBasketRewardLedger.sol";
import {LibCustody} from "src/libraries/LibCustody.sol";
import {StaticsBasketRewardLedger} from "src/tokens/StaticsBasketRewardLedger.sol";
import {IStaticsCustody} from "src/interfaces/IStaticsCustody.sol";
import {IStaticsGlobalRewards} from "src/interfaces/IStaticsGlobalRewards.sol";
import {IStaticsLending} from "src/interfaces/IStaticsLending.sol";
import {IStaticsPosition} from "src/interfaces/IStaticsPosition.sol";
import {LibPosition} from "src/position/LibPosition.sol";
import {StaticsSwapFeeHook} from "src/liquidity/StaticsSwapFeeHook.sol";
import {StaticsLiquidityManager} from "src/liquidity/StaticsLiquidityManager.sol";
import {StaticsBasketTokenFactory} from "src/liquidity/StaticsBasketTokenFactory.sol";
import {PublicHookPolicyFacet} from "src/facets/PublicHookPolicyFacet.sol";
import {MockERC20, MockReentrantERC20, MockSenderExtraFeeERC20} from "test/mocks/MockERC20.sol";
import {BasketFactoryTestTools} from "test/helpers/BasketFactoryTestTools.sol";

struct UnifiedHandlerConfig {
    address diamond;
    address core;
    address weth;
    address staticsDollar;
    address staticsDollarRisk;
    address oracle;
    address peggedOracle;
    address senderExtraToken;
    address reentrantToken;
    uint256 peggedProfileId;
    uint256 firstBasketId;
    uint256 secondBasketId;
    address firstBasketToken;
    address secondBasketToken;
}

contract UnifiedProtocolHandler is Test, IERC721Receiver, IERC1155Receiver {
    uint256 internal constant POSITION_CREATION_FEE = 0.001 ether;
    uint256 internal constant SERIES_ID = 1;
    uint256 internal constant PRICE_WAD = 2_500e18;
    uint256 internal constant SHARE_SCALE = 1e18;
    uint256 internal constant RECOVERY_GRACE_PERIOD = 1 hours;

    address internal immutable DIAMOND;
    IStaticsDollarCore internal immutable CORE;
    IStaticsDollarGateway internal immutable GATEWAY;
    CanonicalWETH9 internal immutable WETH;
    StaticsDollar internal immutable STATICS_DOLLAR;
    StaticsDollarRiskShares internal immutable STATICS_DOLLAR_RISK;
    MockETHUSDOracle internal immutable ORACLE;
    MockETHUSDOracle internal immutable PEGGED_ORACLE;
    MockSenderExtraFeeERC20 internal immutable SENDER_EXTRA;
    MockReentrantERC20 internal immutable REENTRANT;
    IStaticsBasket internal immutable BASKETS;
    IStaticsLending internal immutable LENDING;
    IStaticsCustody internal immutable CUSTODY;
    IStaticsPosition internal immutable POSITIONS;
    IERC721 internal immutable POSITION_NFT;
    StakingFacet internal immutable STAKING;
    FeeRouterFacet internal immutable FEE_ROUTER;
    IStaticsGlobalRewards internal immutable GLOBAL_REWARDS;

    uint256 internal immutable FIRST_BASKET_ID;
    uint256 internal immutable SECOND_BASKET_ID;
    uint256 internal immutable PEGGED_PROFILE_ID;
    address internal immutable FIRST_BASKET_TOKEN;
    address internal immutable SECOND_BASKET_TOKEN;
    bytes32 internal immutable FIRST_BASKET_ACCOUNT;
    bytes32 internal immutable SECOND_BASKET_ACCOUNT;
    bytes32 internal immutable DOLLAR_ACCOUNT;

    uint256 internal sharedPositionId;
    uint256[] internal activeLoanIds;
    mapping(uint256 basketId => uint256 shares) public creditBurnedShares;
    mapping(uint256 basketId => mapping(address asset => uint256 cost)) public creditDefaultCost;
    mapping(uint256 basketId => mapping(address asset => uint256 credit)) public priorPeriodCredit;

    bool public crossModuleReservationChanged;
    bool public siblingBasketReservationChanged;
    bool public directGatewayFeeParityBroken;
    bool public peggedGatewayFeeParityBroken;
    bool public livePositionClosed;

    constructor(UnifiedHandlerConfig memory config) payable {
        DIAMOND = config.diamond;
        CORE = IStaticsDollarCore(config.core);
        GATEWAY = IStaticsDollarGateway(config.diamond);
        WETH = CanonicalWETH9(payable(config.weth));
        STATICS_DOLLAR = StaticsDollar(config.staticsDollar);
        STATICS_DOLLAR_RISK = StaticsDollarRiskShares(config.staticsDollarRisk);
        ORACLE = MockETHUSDOracle(config.oracle);
        PEGGED_ORACLE = MockETHUSDOracle(config.peggedOracle);
        SENDER_EXTRA = MockSenderExtraFeeERC20(config.senderExtraToken);
        REENTRANT = MockReentrantERC20(config.reentrantToken);
        BASKETS = IStaticsBasket(config.diamond);
        LENDING = IStaticsLending(config.diamond);
        CUSTODY = IStaticsCustody(config.diamond);
        POSITIONS = IStaticsPosition(config.diamond);
        POSITION_NFT = IERC721(config.diamond);
        STAKING = StakingFacet(config.diamond);
        FEE_ROUTER = FeeRouterFacet(config.diamond);
        GLOBAL_REWARDS = IStaticsGlobalRewards(config.diamond);
        FIRST_BASKET_ID = config.firstBasketId;
        SECOND_BASKET_ID = config.secondBasketId;
        PEGGED_PROFILE_ID = config.peggedProfileId;
        FIRST_BASKET_TOKEN = config.firstBasketToken;
        SECOND_BASKET_TOKEN = config.secondBasketToken;
        FIRST_BASKET_ACCOUNT = CUSTODY.basketCustodyAccount(config.firstBasketId);
        SECOND_BASKET_ACCOUNT = CUSTODY.basketCustodyAccount(config.secondBasketId);
        DOLLAR_ACCOUNT = CUSTODY.dollarCustodyAccount();

        WETH.deposit{value: msg.value}();
        IERC20(config.weth).approve(config.diamond, type(uint256).max);
        IERC20(config.senderExtraToken).approve(config.diamond, type(uint256).max);
        IERC20(config.reentrantToken).approve(config.diamond, type(uint256).max);
        IERC20(config.firstBasketToken).approve(config.diamond, type(uint256).max);
        IERC20(config.secondBasketToken).approve(config.diamond, type(uint256).max);
        STATICS_DOLLAR.approve(config.diamond, type(uint256).max);
        STATICS_DOLLAR.approve(config.core, type(uint256).max);
        STATICS_DOLLAR_RISK.setApprovalForAll(config.diamond, true);

        REENTRANT.setCallback(
            config.diamond,
            config.diamond,
            abi.encodeCall(
                IStaticsBasket.redeem,
                (config.firstBasketId, uint256(1), config.reentrantToken, LibPackedAmounts.zeros(3))
            )
        );
    }

    function depositAndStakeDollar(uint256 rawAmount) external {
        bytes32 basketReservationsBefore = _basketReservationsHash();
        uint256 amount = bound(rawAmount, 0.001 ether, 2 ether);
        vm.deal(address(this), address(this).balance + amount);
        ORACLE.setPriceWad(PRICE_WAD);
        ORACLE.setUpdatedAt(block.timestamp);

        try GATEWAY.depositETH{value: amount}(address(this), address(this), 0, 0) returns (
            uint256, uint256, uint256 sharesMinted
        ) {
            uint256 stakeAmount = sharesMinted / 2;
            if (stakeAmount != 0) {
                if (sharedPositionId == 0) {
                    try STAKING.createAndStakeRiskShares{value: POSITION_CREATION_FEE}(
                        SERIES_ID, stakeAmount, address(this)
                    ) returns (
                        uint256 newPositionId
                    ) {
                        sharedPositionId = newPositionId;
                    } catch {}
                } else {
                    try STAKING.stakeRiskShares(sharedPositionId, SERIES_ID, stakeAmount) {} catch {}
                }
            }
        } catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function claimDollarProceeds() external {
        if (sharedPositionId == 0) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        StakingFacet.RiskLiquidityView memory state = STAKING.riskLiquidity(sharedPositionId, SERIES_ID);
        if (state.claimableCollateral != 0 || state.claimableStaticsDollar != 0 || state.claimableStatics != 0) {
            try STAKING.claimRiskProceeds(sharedPositionId, SERIES_ID, address(this)) {} catch {}
        }
        _observeDollarIsolation(basketReservationsBefore);
    }

    function routeDollarInsurance() external {
        bytes32 basketReservationsBefore = _basketReservationsHash();
        try FEE_ROUTER.routePendingInsurance(1) {} catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function mintPeggedDollar(uint256 rawAmount) external {
        bytes32 basketReservationsBefore = _basketReservationsHash();
        PEGGED_ORACLE.setPriceWad(1e18);
        PEGGED_ORACLE.setUpdatedAt(block.timestamp);
        uint256 amount = bound(rawAmount, 1e12, 100 ether);
        try GATEWAY.previewPeggedMint(PEGGED_PROFILE_ID, amount) returns (
            IStaticsDollarCoreTypes.PeggedMintPreview memory preview
        ) {
            if (SENDER_EXTRA.balanceOf(address(this)) >= preview.totalCollateralIn) {
                try GATEWAY.mintPegged(PEGGED_PROFILE_ID, amount, preview.totalCollateralIn, address(this)) {} catch {}
            }
        } catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function redeemPeggedDollar(uint256 rawAmount) external {
        IStaticsDollarCoreTypes.StableCollateralProfile memory profile = CORE.collateralProfile(PEGGED_PROFILE_ID);
        uint256 available = STATICS_DOLLAR.balanceOf(address(this));
        if (profile.seniorOutstanding < available) available = profile.seniorOutstanding;
        if (available == 0) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        ORACLE.setPriceWad(PRICE_WAD);
        ORACLE.setUpdatedAt(block.timestamp);
        PEGGED_ORACLE.setPriceWad(1e18);
        PEGGED_ORACLE.setUpdatedAt(block.timestamp);
        (IStaticsDollarCoreTypes.ExitStatus status,,,) = GATEWAY.peggedRedemptionStatus();
        if (status != IStaticsDollarCoreTypes.ExitStatus.Available) {
            _observeDollarIsolation(basketReservationsBefore);
            return;
        }
        uint256 amount = bound(rawAmount, 1, available);
        try GATEWAY.redeemPegged(PEGGED_PROFILE_ID, amount, 0, address(this)) returns (
            IStaticsDollarCoreTypes.ExitStatus, uint256
        ) {}
            catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function compareDirectAndGatewayPeggedRedemption(uint256 rawAmount) external {
        IStaticsDollarCoreTypes.StableCollateralProfile memory profile = CORE.collateralProfile(PEGGED_PROFILE_ID);
        uint256 available = STATICS_DOLLAR.balanceOf(address(this)) / 2;
        if (profile.seniorOutstanding / 2 < available) available = profile.seniorOutstanding / 2;
        if (available < 1e12) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        ORACLE.setPriceWad(PRICE_WAD);
        ORACLE.setUpdatedAt(block.timestamp);
        PEGGED_ORACLE.setPriceWad(1e18);
        PEGGED_ORACLE.setUpdatedAt(block.timestamp);
        (IStaticsDollarCoreTypes.ExitStatus status,,,) = GATEWAY.peggedRedemptionStatus();
        if (status != IStaticsDollarCoreTypes.ExitStatus.Available) {
            _observeDollarIsolation(basketReservationsBefore);
            return;
        }
        uint256 amount = bound(rawAmount, 1e12, available);
        IStaticsDollarCoreTypes.PeggedRedemptionPreview memory gatewayPreview =
            GATEWAY.previewPeggedRedemption(PEGGED_PROFILE_ID, amount);

        try GATEWAY.redeemPegged(PEGGED_PROFILE_ID, amount, gatewayPreview.collateralOut, address(this)) returns (
            IStaticsDollarCoreTypes.ExitStatus gatewayStatus, uint256 gatewayOut
        ) {
            if (
                gatewayStatus != IStaticsDollarCoreTypes.ExitStatus.Available
                    || gatewayOut != gatewayPreview.collateralOut
            ) {
                peggedGatewayFeeParityBroken = true;
            } else {
                IStaticsDollarCoreTypes.PeggedRedemptionPreview memory directPreview =
                    CORE.previewPeggedRedemption(PEGGED_PROFILE_ID, amount);
                try CORE.redeemPegged(PEGGED_PROFILE_ID, amount, directPreview.collateralOut, address(this)) returns (
                    IStaticsDollarCoreTypes.ExitStatus directStatus, uint256 directOut
                ) {
                    if (
                        directStatus != IStaticsDollarCoreTypes.ExitStatus.Available
                            || directOut != directPreview.collateralOut
                            || directPreview.feeAmount != gatewayPreview.feeAmount
                    ) {
                        peggedGatewayFeeParityBroken = true;
                    }
                } catch {
                    peggedGatewayFeeParityBroken = true;
                }
            }
        } catch {
            peggedGatewayFeeParityBroken = true;
        }
        _observeDollarIsolation(basketReservationsBefore);
    }

    function distributePeggedTreasuryFees(uint256) external {
        uint256 available = GLOBAL_REWARDS.treasuryAccrued(address(SENDER_EXTRA));
        if (available == 0) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        try GLOBAL_REWARDS.distributeTreasuryFees(address(SENDER_EXTRA)) returns (uint256) {} catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function recombineThroughGateway(uint256 rawAmount) external {
        uint256 available = _loosePairBalance();
        if (available < 1e12) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        ORACLE.setPriceWad(PRICE_WAD);
        ORACLE.setUpdatedAt(block.timestamp);
        uint256 amount = bound(rawAmount, 1e12, available);
        try GATEWAY.recombineToWETH(SERIES_ID, amount, amount, address(this), 0) returns (
            IStaticsDollarCoreTypes.ExitStatus, uint256
        ) {}
            catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function compareDirectAndGatewayRecombination(uint256 rawAmount) external {
        uint256 available = _loosePairBalance() / 2;
        if (available < 1e12) return;
        bytes32 basketReservationsBefore = _basketReservationsHash();
        ORACLE.setPriceWad(PRICE_WAD);
        ORACLE.setUpdatedAt(block.timestamp);
        uint256 amount = bound(rawAmount, 1e12, available);
        IStaticsDollarCoreTypes.RedemptionPreview memory gatewayPreview = CORE.previewRecombine(SERIES_ID, amount);

        try GATEWAY.recombineToWETH(SERIES_ID, amount, amount, address(this), 0) returns (
            IStaticsDollarCoreTypes.ExitStatus gatewayStatus, uint256 gatewayOut
        ) {
            if (gatewayStatus == IStaticsDollarCoreTypes.ExitStatus.Available) {
                if (gatewayOut != gatewayPreview.collateralOut) directGatewayFeeParityBroken = true;
                IStaticsDollarCoreTypes.RedemptionPreview memory directPreview =
                    CORE.previewRecombine(SERIES_ID, amount);
                try CORE.recombine(SERIES_ID, amount, amount, 0, address(this)) returns (
                    IStaticsDollarCoreTypes.ExitStatus directStatus, uint256 directOut
                ) {
                    if (
                        directStatus != IStaticsDollarCoreTypes.ExitStatus.Available
                            || directOut != directPreview.collateralOut
                    ) {
                        directGatewayFeeParityBroken = true;
                    }
                } catch {
                    directGatewayFeeParityBroken = true;
                }
            }
        } catch {}
        _observeDollarIsolation(basketReservationsBefore);
    }

    function mintBasketToWallet(uint256 rawBasket, uint256 rawShares) external {
        (uint256 basketId,, bytes32 otherAccount) = _basket(rawBasket);
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        uint256 shares = bound(rawShares, 0.02 ether, 10 ether);
        uint256[] memory maximums = BASKETS.quoteMint(basketId, shares);
        try BASKETS.mint(basketId, shares, address(this), LibPackedAmounts.pack(maximums)) {} catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function redeemBasketFromWallet(uint256 rawBasket, uint256 rawShares) external {
        (uint256 basketId,, bytes32 otherAccount) = _basket(rawBasket);
        uint256 unlocked = _walletSpendable(basketId);
        if (unlocked == 0) return;
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        uint256 shares = bound(rawShares, 1, unlocked);
        try BASKETS.redeem(basketId, shares, address(this), LibPackedAmounts.zeros(3)) {
            _recordWalletExit(basketId);
        } catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function _walletSpendable(uint256 basketId) private view returns (uint256) {
        address basketToken = basketId == FIRST_BASKET_ID ? FIRST_BASKET_TOKEN : SECOND_BASKET_TOKEN;
        return IStaticsBasketToken(basketToken).spendableBalanceOf(address(this));
    }

    function borrowAndLoop(uint256 rawBasket, uint256 rawShares) external {
        (uint256 basketId, uint256 wethBundle, bytes32 otherAccount) = _basket(rawBasket);
        uint256 unlocked = _walletSpendable(basketId);
        if (unlocked < 1e12) return;
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        uint256 shares = bound(rawShares, 1e12, unlocked);

        IStaticsLending.Draw memory draw = BasketCreditTestSupport.drawForBacking(BASKETS, basketId, shares);
        IStaticsLending.BorrowQuote memory quote = LENDING.quoteBorrow(address(this), draw);
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(quote.releasedBackingUsed);
        try LENDING.borrow(draw, address(this)) returns (uint256 loanId, uint256[] memory principals) {
            activeLoanIds.push(loanId);
            uint256 nextLayerShares = Math.mulDiv(principals[0], SHARE_SCALE, wethBundle);
            if (nextLayerShares != 0) {
                uint256[] memory maximums = BASKETS.quoteMint(basketId, nextLayerShares);
                try BASKETS.mint(basketId, nextLayerShares, address(this), LibPackedAmounts.pack(maximums)) {} catch {}
            }
        } catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function repayLoan(uint256 rawIndex) external {
        uint256 length = activeLoanIds.length;
        if (length == 0) return;
        uint256 index = rawIndex % length;
        uint256 loanId = activeLoanIds[index];
        IStaticsLending.LoanView memory current = LENDING.loan(loanId);
        (,, bytes32 otherAccount) = _basket(current.basketId == FIRST_BASKET_ID ? 0 : 1);
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        try LENDING.repay(loanId, LibPackedAmounts.pack(current.principals)) {
            _removeLoan(index);
        } catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function extendLoan(uint256 rawIndex, uint256 rawOverpayment) external {
        uint256 length = activeLoanIds.length;
        if (length == 0) return;
        uint256 loanId = activeLoanIds[rawIndex % length];
        IStaticsLending.LoanView memory current = LENDING.loan(loanId);
        if (block.timestamp > current.maturity) return;
        (,, bytes32 otherAccount) = _basket(current.basketId == FIRST_BASKET_ID ? 0 : 1);
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        (, uint256[] memory requiredFees) = LENDING.quoteExtension(loanId);
        uint256 feeLength = requiredFees.length;
        uint256[] memory grossAmountsIn = new uint256[](feeLength);
        for (uint256 i; i < feeLength; ++i) {
            grossAmountsIn[i] = requiredFees[i] + (rawOverpayment % 2);
        }
        try LENDING.extend(loanId, LibPackedAmounts.pack(grossAmountsIn)) returns (uint256[] memory) {} catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function recoverLoan(uint256 rawIndex) external {
        uint256 length = activeLoanIds.length;
        if (length == 0) return;
        uint256 index = rawIndex % length;
        uint256 loanId = activeLoanIds[index];
        IStaticsLending.LoanView memory current = LENDING.loan(loanId);
        (,, bytes32 otherAccount) = _basket(current.basketId == FIRST_BASKET_ID ? 0 : 1);
        bytes32 dollarReservationsBefore = _dollarReservationsHash();
        bytes32 siblingBefore = _accountReservationsHash(otherAccount);
        address token = current.basketId == FIRST_BASKET_ID ? FIRST_BASKET_TOKEN : SECOND_BASKET_TOKEN;
        uint256 supplyBefore = IERC20(token).totalSupply();
        uint256 recoverableAt = uint256(current.maturity) + RECOVERY_GRACE_PERIOD;
        if (block.timestamp <= recoverableAt) vm.warp(recoverableAt + 1);
        try LENDING.recover(loanId) {
            _recordCreditRecovery(current, supplyBefore - IERC20(token).totalSupply());
            _removeLoan(index);
            _recordWalletExit(current.basketId);
        } catch {}
        _observeBasketIsolation(dollarReservationsBefore, siblingBefore, otherAccount);
    }

    function _recordCreditRecovery(IStaticsLending.LoanView memory loan, uint256 burnedShares) private {
        creditBurnedShares[loan.basketId] += burnedShares;
        uint256 penaltyBps = BASKETS.basket(loan.basketId).recoveryPenaltyBps;
        for (uint256 i; i < loan.assets.length; ++i) {
            creditDefaultCost[
                loan.basketId
            ][loan.assets[i]] += SelectiveCreditInvariantOracle.recoveryCost(loan.principals[i], penaltyBps);
        }
    }

    // The handler is the only eligible wallet. At a full exit all its remaining
    // rewards belong to closed periods, and the handler never claims them.
    function _recordWalletExit(uint256 basketId) private {
        address token = basketId == FIRST_BASKET_ID ? FIRST_BASKET_TOKEN : SECOND_BASKET_TOKEN;
        if (IERC20(token).balanceOf(address(this)) != 0) return;
        IStaticsBasketRewardLedger ledger = IStaticsBasketToken(token).rewardLedger();
        address[] memory assets = BASKETS.basket(basketId).assets;
        for (uint256 i; i < assets.length; ++i) {
            priorPeriodCredit[basketId][assets[i]] = ledger.earned(address(this), assets[i]);
        }
        priorPeriodCredit[basketId][token] = ledger.earned(address(this), token);
    }

    function transferPositionRoundTrip(uint256 rawActor) external {
        if (sharedPositionId == 0) return;
        bytes32 allReservationsBefore = _allReservationsHash();
        address actor = address(uint160(bound(rawActor, 100, type(uint160).max)));
        if (actor == address(this) || actor == DIAMOND || actor.code.length != 0) return;
        try POSITION_NFT.transferFrom(address(this), actor, sharedPositionId) {
            vm.prank(actor);
            POSITION_NFT.transferFrom(actor, address(this), sharedPositionId);
        } catch {}
        if (_allReservationsHash() != allReservationsBefore) crossModuleReservationChanged = true;
    }

    function attemptCloseLivePosition() external {
        if (sharedPositionId == 0 || POSITIONS.activeLegCount(sharedPositionId) == 0) return;
        try POSITIONS.closePosition(sharedPositionId) {
            livePositionClosed = true;
        } catch {}
    }

    function setSenderExtraTax(uint256 enabled) external {
        SENDER_EXTRA.setTaxedSender(enabled % 2 == 0 ? address(0) : DIAMOND);
    }

    function positionId() external view returns (uint256) {
        return sharedPositionId;
    }

    function loanCount() external view returns (uint256) {
        return activeLoanIds.length;
    }

    function loanIdAt(uint256 index) external view returns (uint256) {
        return activeLoanIds[index];
    }

    function _ensureSharedPosition() private {
        if (sharedPositionId != 0) return;
        try POSITIONS.createPosition{value: POSITION_CREATION_FEE}(address(this)) returns (uint256 positionId_) {
            sharedPositionId = positionId_;
        } catch {}
    }

    function _removeLoan(uint256 index) private {
        uint256 last = activeLoanIds.length - 1;
        activeLoanIds[index] = activeLoanIds[last];
        activeLoanIds.pop();
    }

    function _loosePairBalance() private view returns (uint256 available) {
        available = STATICS_DOLLAR.balanceOf(address(this));
        uint256 riskBalance = STATICS_DOLLAR_RISK.balanceOf(address(this), SERIES_ID);
        if (riskBalance < available) available = riskBalance;
    }

    function _basket(uint256 rawBasket)
        private
        view
        returns (uint256 basketId, uint256 wethBundle, bytes32 otherAccount)
    {
        if (rawBasket % 2 == 0) {
            return (FIRST_BASKET_ID, 0.001 ether, SECOND_BASKET_ACCOUNT);
        }
        return (SECOND_BASKET_ID, 0.002 ether, FIRST_BASKET_ACCOUNT);
    }

    function _observeDollarIsolation(bytes32 basketReservationsBefore) private {
        if (_basketReservationsHash() != basketReservationsBefore) crossModuleReservationChanged = true;
    }

    function _observeBasketIsolation(bytes32 dollarReservationsBefore, bytes32 siblingBefore, bytes32 siblingAccount)
        private
    {
        if (_dollarReservationsHash() != dollarReservationsBefore) crossModuleReservationChanged = true;
        if (_accountReservationsHash(siblingAccount) != siblingBefore) siblingBasketReservationChanged = true;
    }

    function _basketReservationsHash() private view returns (bytes32) {
        return keccak256(
            abi.encode(_accountReservationsHash(FIRST_BASKET_ACCOUNT), _accountReservationsHash(SECOND_BASKET_ACCOUNT))
        );
    }

    function _dollarReservationsHash() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                CUSTODY.reservedByAccount(DOLLAR_ACCOUNT, address(WETH)),
                CUSTODY.reservedByAccount(DOLLAR_ACCOUNT, address(STATICS_DOLLAR)),
                CUSTODY.reservedByAccount(DOLLAR_ACCOUNT, address(SENDER_EXTRA))
            )
        );
    }

    function _accountReservationsHash(bytes32 account) private view returns (bytes32) {
        uint256 basketId = account == FIRST_BASKET_ACCOUNT ? FIRST_BASKET_ID : SECOND_BASKET_ID;
        bytes32 recovery = SelectiveCreditInvariantOracle.recoveryAccount(basketId);
        bytes32 recovering = keccak256(
            abi.encode(
                CUSTODY.reservedByAccount(recovery, address(WETH)),
                CUSTODY.reservedByAccount(recovery, address(SENDER_EXTRA)),
                CUSTODY.reservedByAccount(recovery, address(REENTRANT)),
                CUSTODY.reservedByAccount(recovery, FIRST_BASKET_TOKEN),
                CUSTODY.reservedByAccount(recovery, SECOND_BASKET_TOKEN)
            )
        );
        return keccak256(
            abi.encode(
                CUSTODY.reservedByAccount(account, address(WETH)),
                CUSTODY.reservedByAccount(account, address(SENDER_EXTRA)),
                CUSTODY.reservedByAccount(account, address(REENTRANT)),
                CUSTODY.reservedByAccount(account, FIRST_BASKET_TOKEN),
                CUSTODY.reservedByAccount(account, SECOND_BASKET_TOKEN),
                recovering
            )
        );
    }

    function _allReservationsHash() private view returns (bytes32) {
        return keccak256(abi.encode(_dollarReservationsHash(), _basketReservationsHash()));
    }

    receive() external payable {}

    function onERC721Received(address, address, uint256, bytes calldata) external pure returns (bytes4) {
        return IERC721Receiver.onERC721Received.selector;
    }

    function onERC1155Received(address, address, uint256, uint256, bytes calldata) external pure returns (bytes4) {
        return IERC1155Receiver.onERC1155Received.selector;
    }

    function onERC1155BatchReceived(address, address, uint256[] calldata, uint256[] calldata, bytes calldata)
        external
        pure
        returns (bytes4)
    {
        return IERC1155Receiver.onERC1155BatchReceived.selector;
    }

    function supportsInterface(bytes4 interfaceId) external pure returns (bool) {
        return interfaceId == type(IERC1155Receiver).interfaceId || interfaceId == type(IERC721Receiver).interfaceId;
    }
}

contract UnifiedProtocolInvariantTest is StdInvariant, BasketFactoryTestTools {
    uint160 private constant REQUIRED_HOOK_FLAGS = Hooks.AFTER_INITIALIZE_FLAG | Hooks.BEFORE_SWAP_FLAG
        | Hooks.BEFORE_SWAP_RETURNS_DELTA_FLAG | Hooks.AFTER_SWAP_FLAG | Hooks.AFTER_SWAP_RETURNS_DELTA_FLAG
        | Hooks.BEFORE_DONATE_FLAG;
    uint256 internal constant FIRST_WETH_BUNDLE = 0.001 ether;
    uint256 internal constant SECOND_WETH_BUNDLE = 0.002 ether;
    uint256 internal constant MAX_LTV_BPS = 9_500;
    uint256 internal constant BPS = 10_000;

    StaticsDollarStackDeployment internal deployment;
    IStaticsBasket internal baskets;
    IStaticsBasketAdmin internal basketAdmin;
    IStaticsBasketLiquidity internal basketLiquidity;
    IStaticsLending internal lending;
    IStaticsCustody internal custody;
    IStaticsPosition internal positions;
    FeeRouterFacet internal feeRouter;
    IStaticsGlobalRewards internal globalRewards;
    StakingFacet internal staking;
    CanonicalWETH9 internal weth;
    StaticsDollar internal staticsDollar;
    MockSenderExtraFeeERC20 internal senderExtra;
    MockReentrantERC20 internal reentrant;
    MockETHUSDOracle internal peggedOracle;
    UnifiedProtocolHandler internal handler;
    StaticsBasketTokenFactory internal basketFactory;

    uint256 internal firstBasketId;
    uint256 internal secondBasketId;
    address internal firstBasketToken;
    address internal secondBasketToken;
    uint256 internal peggedProfileId;

    function setUp() public {
        vm.warp(1_700_000_000);
        StaticsDollarLocalConfig memory config;
        config.owner = address(this);
        config.profileGuardian = address(this);
        config.deployMockWeth = true;
        config.deployMockOracle = true;
        config.mockOraclePriceWad = 2_500e18;
        config.positionCreationFeeAmount = 0.001 ether;
        deployment = new DeployStaticsDollar().deployLocal(config);

        baskets = IStaticsBasket(deployment.diamond);
        basketAdmin = IStaticsBasketAdmin(deployment.diamond);
        basketLiquidity = IStaticsBasketLiquidity(deployment.diamond);
        lending = IStaticsLending(deployment.diamond);
        custody = IStaticsCustody(deployment.diamond);
        positions = IStaticsPosition(deployment.diamond);
        feeRouter = FeeRouterFacet(deployment.diamond);
        globalRewards = IStaticsGlobalRewards(deployment.diamond);
        staking = StakingFacet(deployment.diamond);
        weth = CanonicalWETH9(payable(deployment.weth));
        staticsDollar = StaticsDollar(deployment.staticsDollar);
        senderExtra = new MockSenderExtraFeeERC20();
        reentrant = new MockReentrantERC20();
        peggedOracle = new MockETHUSDOracle(1e18, type(uint256).max);
        _installBasketLaunchLiquidity();

        vm.deal(address(this), 1_000_000 ether);
        (firstBasketId, firstBasketToken) =
            _createSharedBasket("Static Shared One", "sSHARE1", FIRST_WETH_BUNDLE, 2 ether, 3 ether);
        (secondBasketId, secondBasketToken) =
            _createSharedBasket("Static Shared Two", "sSHARE2", SECOND_WETH_BUNDLE, 5 ether, 7 ether);
        peggedProfileId = CoreGovernanceFacet(deployment.core)
            .createPeggedCollateralProfile(
                address(senderExtra), address(peggedOracle), 0.995e18, 1.005e18, 5, 7, 1_000_000e18
            );
        CoreGovernanceFacet(deployment.core).setProfileMode(peggedProfileId, IStaticsDollarCoreTypes.ProfileMode.Active);

        UnifiedHandlerConfig memory handlerConfig = UnifiedHandlerConfig({
            diamond: deployment.diamond,
            core: deployment.core,
            weth: deployment.weth,
            staticsDollar: deployment.staticsDollar,
            staticsDollarRisk: deployment.staticsDollarRisk,
            oracle: deployment.oracle,
            peggedOracle: address(peggedOracle),
            senderExtraToken: address(senderExtra),
            reentrantToken: address(reentrant),
            peggedProfileId: peggedProfileId,
            firstBasketId: firstBasketId,
            secondBasketId: secondBasketId,
            firstBasketToken: firstBasketToken,
            secondBasketToken: secondBasketToken
        });
        handler = new UnifiedProtocolHandler{value: 100_000 ether}(handlerConfig);
        vm.deal(address(handler), 1 ether);
        senderExtra.mint(address(handler), 1e36);
        reentrant.mint(address(handler), 1e36);
        basketAdmin.setTreasury(address(handler));
        _seedCombinedValueFlows();
        targetContract(address(handler));
    }

    function invariantPhysicalBalancesCoverGlobalAndModuleReservations() public view {
        bytes32 dollarAccount = custody.dollarCustodyAccount();
        bytes32 firstAccount = custody.basketCustodyAccount(firstBasketId);
        bytes32 secondAccount = custody.basketCustodyAccount(secondBasketId);
        bytes32 feeAccount = custody.feeCustodyAccount();
        bytes32 stakingAccount = custody.stakingCustodyAccount();

        _assertCovered(address(weth));
        _assertCovered(address(senderExtra));
        _assertCovered(address(reentrant));
        _assertCovered(address(staticsDollar));
        _assertCovered(firstBasketToken);
        _assertCovered(secondBasketToken);

        assertEq(
            custody.globalReservedByToken(address(weth)),
            custody.reservedByAccount(dollarAccount, address(weth))
                + custody.reservedByAccount(firstAccount, address(weth))
                + custody.reservedByAccount(secondAccount, address(weth))
                + custody.reservedByAccount(feeAccount, address(weth))
                + custody.reservedByAccount(stakingAccount, address(weth)) + _holderRewardReservations(address(weth))
                + _recoveryReservations(address(weth))
        );
        assertEq(
            custody.globalReservedByToken(address(senderExtra)),
            custody.reservedByAccount(dollarAccount, address(senderExtra))
                + custody.reservedByAccount(firstAccount, address(senderExtra))
                + custody.reservedByAccount(secondAccount, address(senderExtra))
                + custody.reservedByAccount(feeAccount, address(senderExtra))
                + custody.reservedByAccount(stakingAccount, address(senderExtra))
                + _holderRewardReservations(address(senderExtra)) + _recoveryReservations(address(senderExtra))
        );
        assertEq(
            custody.globalReservedByToken(address(reentrant)),
            custody.reservedByAccount(firstAccount, address(reentrant))
                + custody.reservedByAccount(secondAccount, address(reentrant))
                + custody.reservedByAccount(feeAccount, address(reentrant))
                + custody.reservedByAccount(stakingAccount, address(reentrant))
                + _holderRewardReservations(address(reentrant)) + _recoveryReservations(address(reentrant))
        );
        assertEq(
            custody.globalReservedByToken(address(staticsDollar)),
            custody.reservedByAccount(dollarAccount, address(staticsDollar))
                + custody.reservedByAccount(feeAccount, address(staticsDollar))
                + custody.reservedByAccount(stakingAccount, address(staticsDollar))
        );
        assertEq(
            custody.globalReservedByToken(firstBasketToken),
            custody.reservedByAccount(firstAccount, firstBasketToken)
                + custody.reservedByAccount(feeAccount, firstBasketToken)
                + custody.reservedByAccount(stakingAccount, firstBasketToken)
                + _holderRewardReservations(firstBasketToken)
        );
        assertEq(
            custody.globalReservedByToken(secondBasketToken),
            custody.reservedByAccount(secondAccount, secondBasketToken)
                + custody.reservedByAccount(feeAccount, secondBasketToken)
                + custody.reservedByAccount(stakingAccount, secondBasketToken)
                + _holderRewardReservations(secondBasketToken)
        );
    }

    function invariantPositionCreationFeesNeverRemainInDiamond() public view {
        assertEq(address(deployment.diamond).balance, 0);
    }

    function testRecoveryThenRedemptionReconcilesBasketAndTreasuryRewards() public {
        handler.recoverLoan(2235);
        handler.mintBasketToWallet(0, 1 ether);
        handler.redeemBasketFromWallet(128, 4304);
        assertGt(_holderRewardReservations(address(senderExtra)), 0);
        invariantEveryModuleReservationEqualsItsInternalBooks();
    }

    function testWalletExitKeepsClosedPeriodCreditsInTheRewardReservation() public {
        handler.recoverLoan(0);
        handler.mintBasketToWallet(0, 1 ether);
        uint256 spendable = IStaticsBasketToken(firstBasketToken).spendableBalanceOf(address(handler));
        handler.redeemBasketFromWallet(0, spendable);

        assertEq(IERC20(firstBasketToken).balanceOf(address(handler)), 0);
        assertGt(handler.priorPeriodCredit(firstBasketId, address(senderExtra)), 0);
        invariantEveryModuleReservationEqualsItsInternalBooks();
    }

    function invariantEveryModuleReservationEqualsItsInternalBooks() public view {
        _assertBasketBooks(firstBasketId, firstBasketToken);
        _assertBasketBooks(secondBasketId, secondBasketToken);

        bytes32 dollarAccount = custody.dollarCustodyAccount();
        uint256 wethLiabilities = staking.reservedBalance(address(weth)) + feeRouter.pendingInsurance(1);
        assertEq(custody.reservedByAccount(dollarAccount, address(weth)), wethLiabilities);
        assertEq(
            custody.reservedByAccount(dollarAccount, address(staticsDollar)),
            staking.reservedBalance(address(staticsDollar))
        );
        assertEq(
            custody.reservedByAccount(custody.feeCustodyAccount(), address(senderExtra)),
            globalRewards.treasuryAccrued(address(senderExtra))
        );
        assertEq(custody.reservedByAccount(custody.stakingCustodyAccount(), address(weth)), globalRewards.totalStaked());
        assertEq(staticsDollar.totalSupply(), IStaticsDollarCore(deployment.core).seniorLiabilities());
    }

    function _recoveryReservations(address asset) private view returns (uint256) {
        return custody.reservedByAccount(SelectiveCreditInvariantOracle.recoveryAccount(firstBasketId), asset)
            + custody.reservedByAccount(SelectiveCreditInvariantOracle.recoveryAccount(secondBasketId), asset);
    }

    function _holderRewardReservations(address asset) private view returns (uint256) {
        return custody.reservedByAccount(LibCustody.basketHolderRewardAccount(firstBasketId), asset)
            + custody.reservedByAccount(LibCustody.basketHolderRewardAccount(secondBasketId), asset);
    }

    function invariantCrossModuleAndSiblingActionsRemainIsolated() public view {
        assertFalse(handler.crossModuleReservationChanged());
        assertFalse(handler.siblingBasketReservationChanged());
        assertFalse(handler.directGatewayFeeParityBroken());
        assertFalse(handler.peggedGatewayFeeParityBroken());
        assertFalse(handler.livePositionClosed());
        assertFalse(reentrant.reentrySucceeded());
    }

    function invariantLiveValuesKeepTheirPositionLegsAttached() public view {
        uint256 positionId = handler.positionId();
        if (positionId == 0) return;
        IERC721(deployment.diamond).ownerOf(positionId);

        uint256 expectedActiveLegs;
        StakingFacet.RiskLiquidityView memory dollarLeg = staking.riskLiquidity(positionId, 1);
        bool dollarHasValue = dollarLeg.effectiveShares != 0 || dollarLeg.claimableCollateral != 0
            || dollarLeg.claimableStaticsDollar != 0 || dollarLeg.claimableStatics != 0;
        if (dollarHasValue) {
            assertTrue(positions.isLegActive(positionId, LibPosition.dollarLegKey(deployment.diamond, 1)));
        }
        if (positions.isLegActive(positionId, LibPosition.dollarLegKey(deployment.diamond, 1))) {
            ++expectedActiveLegs;
        }

        assertEq(positions.activeLegCount(positionId), expectedActiveLegs);

        assertEq(positions.positionState(positionId).unresolvedObligationCount, 0);
    }

    function invariantWalletLocksCoverEachLiveLoan() public view {
        uint256[] memory loanIds = new uint256[](handler.loanCount());
        for (uint256 i; i < loanIds.length; ++i) {
            uint256 loanId = handler.loanIdAt(i);
            IStaticsLending.LoanView memory current = lending.loan(loanId);
            assertEq(current.borrower, address(handler));
            assertTrue(current.basketId == firstBasketId || current.basketId == secondBasketId);
            loanIds[i] = loanId;
        }
        address[] memory owner = new address[](1);
        owner[0] = address(handler);
        SelectiveCreditInvariantOracle.assertBasket(deployment.diamond, firstBasketId, owner, loanIds);
        SelectiveCreditInvariantOracle.assertBasket(deployment.diamond, secondBasketId, owner, loanIds);
    }

    function invariantRecoveryBurnsReconcileAcrossModules() public view {
        _assertCreditHistory(firstBasketId);
        _assertCreditHistory(secondBasketId);
    }

    function _assertCreditHistory(uint256 basketId) private view {
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        IStaticsLending.WalletCredit memory wallet = lending.walletCredit(basketId, address(handler));
        uint256 burned = handler.creditBurnedShares(basketId);
        uint256 step = SelectiveCreditInvariantOracle.increment(configured.bundleAmounts);
        uint256 expected;
        for (uint256 i; i < configured.assets.length; ++i) {
            uint256 cost = handler.creditDefaultCost(basketId, configured.assets[i]);
            uint256 bundle = configured.bundleAmounts[i];
            uint256 units = step * bundle / 1 ether;
            assertEq(wallet.entitlement[i] + cost, burned * bundle / 1 ether);
            uint256 lots = SelectiveCreditInvariantOracle.ceil(cost, units);
            if (lots > expected) expected = lots;
        }
        assertEq(burned, expected * step);
    }

    function invariantRecursiveBorrowingRemainsBoundedAtNinetyFivePercent() public view {
        _assertDebtBound(firstBasketToken, firstBasketId, FIRST_WETH_BUNDLE);
        _assertDebtBound(secondBasketToken, secondBasketId, SECOND_WETH_BUNDLE);
    }

    function _assertCovered(address token) private view {
        assertGe(IERC20(token).balanceOf(deployment.diamond), custody.globalReservedByToken(token));
    }

    function _seedCombinedValueFlows() private {
        handler.mintPeggedDollar(100 ether);
        assertEq(IStaticsDollarCore(deployment.core).collateralProfile(peggedProfileId).seniorOutstanding, 100 ether);

        handler.compareDirectAndGatewayPeggedRedemption(1 ether);
        assertEq(IStaticsDollarCore(deployment.core).collateralProfile(peggedProfileId).seniorOutstanding, 98 ether);

        uint256 revenueBefore = globalRewards.treasuryAccrued(address(senderExtra));
        assertGt(revenueBefore, 1);
        uint256 treasuryBalanceBefore = senderExtra.balanceOf(address(handler));
        handler.distributePeggedTreasuryFees(revenueBefore);
        assertEq(globalRewards.treasuryAccrued(address(senderExtra)), 0);
        assertEq(senderExtra.balanceOf(address(handler)), treasuryBalanceBefore + revenueBefore);

        handler.mintBasketToWallet(0, 1 ether);
        handler.mintBasketToWallet(1, 1 ether);
        handler.borrowAndLoop(0, 0.5 ether);
        assertGt(handler.loanCount(), 0);
        uint256 loanId = handler.loanIdAt(0);
        uint40 maturityBefore = lending.loan(loanId).maturity;
        handler.extendLoan(0, 0);
        assertEq(lending.loan(loanId).maturity, uint256(maturityBefore) + 30 days);
    }

    function _assertBasketBooks(uint256 basketId, address basketToken) private view {
        IStaticsBasket.BasketView memory configured = baskets.basket(basketId);
        bytes32 account = custody.basketCustodyAccount(basketId);
        bytes32 rewardsAccount = LibCustody.basketHolderRewardAccount(basketId);
        StaticsBasketRewardLedger ledger =
            StaticsBasketRewardLedger(address(IStaticsBasketToken(basketToken).rewardLedger()));
        uint256 supply = IERC20(basketToken).totalSupply();
        for (uint256 i; i < configured.assets.length; ++i) {
            address asset = configured.assets[i];
            uint256 recorded = baskets.vaultBalance(basketId, asset);
            assertEq(custody.reservedByAccount(account, asset), recorded);
            _assertCreditBooks(
                basketId, i, asset, recorded, Math.mulDiv(configured.bundleAmounts[i], supply, 1e18, Math.Rounding.Ceil)
            );
            _assertHolderRewardBook(ledger, basketId, rewardsAccount, asset);
        }
        _assertHolderRewardBook(ledger, basketId, rewardsAccount, basketToken);
        assertEq(
            custody.reservedByAccount(account, basketToken) + custody.reservedByAccount(rewardsAccount, basketToken),
            IERC20(basketToken).balanceOf(deployment.diamond)
        );
    }

    function _assertCreditBooks(uint256 basketId, uint256 index, address asset, uint256 vault, uint256 backing)
        private
        view
    {
        IStaticsLending.WalletCredit memory wallet = lending.walletCredit(basketId, address(handler));
        uint256 principal = wallet.principals[index];
        uint256 entitlement = wallet.entitlement[index];
        uint256 receivable = principal > entitlement ? principal - entitlement : 0;
        uint256 reserve = entitlement > principal ? entitlement - principal : 0;
        assertEq(vault + receivable, backing);
        assertEq(custody.reservedByAccount(LibCustody.basketRecoveryAccount(basketId), asset), reserve);
    }

    function _assertHolderRewardBook(StaticsBasketRewardLedger ledger, uint256 basketId, bytes32 account, address asset)
        private
        view
    {
        (,, uint256 indexedAmount,) = ledger.rewardIndexState(asset);
        uint256 closedPeriodCredit = handler.priorPeriodCredit(basketId, asset);
        assertEq(
            custody.reservedByAccount(account, asset), indexedAmount + ledger.treasuryDust(asset) + closedPeriodCredit
        );
    }

    function _assertDebtBound(address token, uint256 basketId, uint256 wethBundle) private view {
        uint256 lockedShares = IStaticsBasketToken(token).lockedBalanceOf(address(handler));
        uint256 walletShares = IERC20(token).balanceOf(address(handler));
        uint256 wethPrincipal = lending.outstandingPrincipal(basketId, address(weth));
        uint256 entitlement = lending.walletCredit(basketId, address(handler)).entitlement[0];
        uint256 backing = Math.mulDiv(wethBundle, lockedShares, 1 ether) + entitlement;
        assertLe(wethPrincipal, Math.mulDiv(backing, MAX_LTV_BPS, BPS));
        assertLe(lockedShares, walletShares);
    }

    function _createSharedBasket(
        string memory name,
        string memory symbol,
        uint256 wethBundle,
        uint256 senderExtraBundle,
        uint256 reentrantBundle
    ) private returns (uint256 basketId, address basketToken) {
        address[] memory assets = new address[](3);
        assets[0] = address(weth);
        assets[1] = address(senderExtra);
        assets[2] = address(reentrant);
        uint256[] memory amounts = new uint256[](3);
        amounts[0] = wethBundle;
        amounts[1] = senderExtraBundle;
        amounts[2] = reentrantBundle;
        IStaticsBasket.FeeTier[] memory mintFees = new IStaticsBasket.FeeTier[](1);
        mintFees[0] = IStaticsBasket.FeeTier({minActionShares: 0, feeShares: 0.01 ether});
        IStaticsBasket.FeeTier[] memory redemptionFees = new IStaticsBasket.FeeTier[](1);
        redemptionFees[0] = IStaticsBasket.FeeTier({minActionShares: 0, feeShares: 0.005 ether});
        IStaticsBasket.CreateBasketParams memory params = IStaticsBasket.CreateBasketParams({
            name: name,
            symbol: symbol,
            assets: assets,
            bundleAmounts: amounts,
            mintFeeTiers: mintFees,
            redemptionFeeTiers: redemptionFees,
            flashFeeBps: 5,
            originationFeeBps: 100,
            extensionFeeBps: 25,
            ltvBps: uint16(MAX_LTV_BPS),
            recoveryPenaltyBps: 500,
            loanDuration: 30 days
        });
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](3);
        uint256[] memory maximums = new uint256[](3);
        for (uint256 i; i < 3; ++i) {
            pools[i] = IStaticsBasket.PoolLaunchParams({
                lpFee: 3_000,
                tickSpacing: 10,
                sqrtPriceAssetPerBasketX96: 1 << 96,
                pairedAssetAmount: 1 ether,
                activateManagedPol: true
            });
            maximums[i] = 1_000_000 ether;
        }
        weth.deposit{value: 1_000 ether}();
        senderExtra.mint(address(this), 1_000_000 ether);
        reentrant.mint(address(this), 1_000_000 ether);
        IERC20(address(weth)).approve(deployment.diamond, type(uint256).max);
        IERC20(address(senderExtra)).approve(deployment.diamond, type(uint256).max);
        IERC20(address(reentrant)).approve(deployment.diamond, type(uint256).max);
        return baskets.createBasket{value: basketAdmin.creationFee()}(params, pools, maximums, type(uint256).max);
    }

    function _installBasketLaunchLiquidity() private {
        IPoolManager poolManager =
            IPoolManager(deployCode("out/PoolManager.sol/PoolManager.json", abi.encode(address(this))));
        bytes memory constructorArgs =
            abi.encode(poolManager, deployment.diamond, uint16(25), uint16(25), deployment.weth);
        (address expected, bytes32 salt) =
            HookMiner.find(address(this), REQUIRED_HOOK_FLAGS, type(StaticsSwapFeeHook).creationCode, constructorArgs);
        StaticsSwapFeeHook hook =
            new StaticsSwapFeeHook{salt: salt}(poolManager, deployment.diamond, 25, 25, deployment.weth);
        assertEq(address(hook), expected);
        IAllowanceTransfer permit2 = IAllowanceTransfer(deployCode("out/Permit2.sol/Permit2.json"));
        IPositionManager positionManager = IPositionManager(
            deployCode(
                "out/PositionManager.sol/PositionManager.json",
                abi.encode(address(poolManager), address(permit2), uint256(100_000), address(0), address(0))
            )
        );
        StaticsLiquidityManager manager = new StaticsLiquidityManager(
            deployment.diamond, address(positionManager), address(poolManager), address(permit2)
        );
        basketLiquidity.installCanonicalPoolIntegration(address(poolManager), address(hook));
        basketLiquidity.installLiquidityManager(address(manager));
        basketFactory = _deployTestBasketFactory(deployment.diamond, poolManager, hook);
        PublicHookPolicyFacet(deployment.diamond)
            .installBasketHook(
                address(_deployTestBasketHook(poolManager, deployment.diamond, deployment.weth)), address(basketFactory)
            );
    }

    receive() external payable {}
}

/// @dev Nested shares remain ordinary units in the parent reserve. Settlement
/// in either basket must leave the other basket's debt and supply intact.
contract NestedSelectiveCreditInvariantTest is StaticsTestBase {
    uint256[2] private ids;
    address[2] private shares;
    uint256[2] private openLoans;
    bool[2] private live;

    function setUp() public override {
        super.setUp();
        _fundAndApprove(alice, 1_000 ether, 1_000 ether);
        _fundAndApprove(bob, 1_000 ether, 1_000 ether);
        IStaticsBasket.CreateBasketParams memory params = _defaultParams(0, 0);
        params.ltvBps = 5000;
        params.recoveryPenaltyBps = 2000;
        (ids[0], shares[0]) = _launchNestedFixture(params);
        _mintShares(ids[0], alice, 40 ether);
        _mintShares(ids[0], bob, 10 ether);

        params.assets[0] = shares[0];
        params.bundleAmounts[0] = 1 ether;
        (ids[1], shares[1]) = _launchNestedFixture(params);
        vm.prank(alice);
        IERC20(shares[0]).approve(address(diamond), type(uint256).max);
        vm.prank(bob);
        IERC20(shares[0]).approve(address(diamond), type(uint256).max);
        _mintShares(ids[1], alice, 10 ether);
        vm.warp(block.timestamp + 25 hours);

        _draw(0, 0);
        _draw(1, 0);
        bytes4[] memory actions = new bytes4[](3);
        actions[0] = this.nestedDraw.selector;
        actions[1] = this.nestedSettle.selector;
        actions[2] = this.nestedExit.selector;
        targetSelector(FuzzSelector(address(this), actions));
        targetContract(address(this));
    }

    function _launchNestedFixture(IStaticsBasket.CreateBasketParams memory params)
        private
        returns (uint256 basketId, address token)
    {
        IStaticsBasket.PoolLaunchParams[] memory pools = new IStaticsBasket.PoolLaunchParams[](2);
        for (uint256 i; i < 2; ++i) {
            pools[i] = IStaticsBasket.PoolLaunchParams(3000, 10, DEFAULT_LAUNCH_SQRT_PRICE, 0, false);
        }
        return baskets.createBasket{value: basketAdmin.creationFee()}(params, pools, new uint256[](2), block.timestamp);
    }

    function _mintShares(uint256 basketId, address receiver, uint256 amount) private {
        bytes memory maximums = LibPackedAmounts.pack(baskets.quoteMint(basketId, amount));
        vm.prank(receiver);
        baskets.mint(basketId, amount, receiver, maximums);
    }

    function nestedDraw(uint256 selection, uint256 leg) external {
        _draw(selection % 2, leg % 2);
    }

    function _draw(uint256 basket, uint256 leg) private {
        if (live[basket]) return;
        uint256[] memory gross = new uint256[](2);
        gross[leg] = 1 ether;
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(
            ids[basket], false, 0, LibPackedAmounts.pack(gross), IERC20(shares[basket]).balanceOf(alice), ""
        );
        if (draw.maxLockedShares < 2 ether) return;
        IStaticsLending.BorrowQuote memory quote = lending.quoteBorrow(alice, draw);
        draw.maxReleasedBackingUsed = LibPackedAmounts.pack(quote.releasedBackingUsed);
        vm.prank(alice);
        (openLoans[basket],) = lending.borrow(draw, alice);
        live[basket] = true;
    }

    function nestedSettle(uint256 selection, bool recoverLoan) external {
        uint256 basket = selection % 2;
        if (!live[basket]) return;
        uint256 loanId = openLoans[basket];
        IStaticsLending.LoanView memory selected = lending.loan(loanId);
        bytes32 sibling = _siblingState(1 - basket);
        if (recoverLoan) {
            if (block.timestamp <= selected.recoverableAt) vm.warp(selected.recoverableAt + 1);
            vm.prank(bob);
            lending.recover(loanId);
        } else {
            for (uint256 i; i < selected.assets.length; ++i) {
                if (IERC20(selected.assets[i]).balanceOf(bob) < selected.principals[i]) return;
            }
            bytes memory payment = LibPackedAmounts.pack(selected.principals);
            vm.prank(bob);
            lending.repay(loanId, payment);
        }
        live[basket] = false;
        assertEq(_siblingState(1 - basket), sibling);
    }

    function nestedExit(uint256 selection) external {
        uint256 basket = selection % 2;
        uint256 quantity = IStaticsBasketToken(shares[basket]).spendableBalanceOf(alice);
        if (quantity < 1e12) return;
        bytes memory minimums = LibPackedAmounts.pack(baskets.quoteRedeem(ids[basket], quantity));
        vm.prank(alice);
        baskets.redeem(ids[basket], quantity, alice, minimums);
    }

    function _siblingState(uint256 basket) private view returns (bytes32) {
        bytes32 loan = live[basket] ? keccak256(abi.encode(lending.loan(openLoans[basket]))) : bytes32(0);
        return keccak256(abi.encode(loan, IERC20(shares[basket]).totalSupply()));
    }

    function invariantNestedCustodyPreservesBothCreditBooks() public view {
        address[] memory owners = new address[](1);
        owners[0] = alice;
        for (uint256 i; i < ids.length; ++i) {
            uint256[] memory active = new uint256[](live[i] ? 1 : 0);
            if (live[i]) active[0] = openLoans[i];
            SelectiveCreditInvariantOracle.assertBasket(address(diamond), ids[i], owners, active);
        }
        assertEq(IERC20(shares[0]).balanceOf(address(diamond)), custody.globalReservedByToken(shares[0]));
        bytes32 parentBacking = custody.basketCustodyAccount(ids[1]);
        assertEq(custody.reservedByAccount(parentBacking, shares[0]), baskets.vaultBalance(ids[1], shares[0]));
    }
}
