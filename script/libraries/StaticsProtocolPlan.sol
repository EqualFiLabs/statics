// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {StaticsSelectors} from "../../src/libraries/StaticsSelectors.sol";

/// @dev Addresses for every facet in the complete Statics Diamond. A phase deployment only
/// populates the fields it installs or extends. The complete deployment and every staged cut use
/// this same struct and the same cut builders so selector ownership cannot drift between paths.
struct StaticsProtocolParts {
    address cut;
    address loupe;
    address ownership;
    address governance;
    address position;
    address positionMarket;
    address positionPortfolio;
    address custody;
    address basketCreation;
    address basketPreparation;
    address basketSettlement;
    address basketMarkets;
    address basketArbitrageDeployment;
    address basketMint;
    address basketRedemption;
    address basketView;
    address basketHolderRewards;
    address globalRewards;
    address swapRewardFunding;
    address publicHookPolicy;
    address batchRewards;
    address basketAdmin;
    address basketLiquidity;
    address basketLiquidityLifecycle;
    address borrowLiquidity;
    address lending;
    address flashLoan;
    address interfaceInit;
    address dollarStaking;
    address seriesMigration;
    address feeRouter;
    address pairingVault;
    address dollarGateway;
    address init;
    address protocolPoolCreation;
    address protocolPoolAdmin;
    address protocolPoolMaintenance;
    address protocolPol;
    address protocolPoolView;
    address protocolRevenue;
    address rewardPolicy;
    address permissionedPoolCreation;
    address permissionedPoolAdmin;
    address permissionedPoolView;
    address rangeGauge;
    address rangeGaugePosition;
    address rangeGaugePositionManagement;
    address rangeGaugeLiveness;
    address rangeGaugeView;
    address rangeGaugeCallback;
    address marketTapeViews;
    address marketTapeObservations;
    address gaugeIncentiveActions;
    address gaugeAllocatorRewards;
    address gaugeIncentiveViews;
    address genesisNFT;
    address morphoActions;
    address morphoRecovery;
    address basketConversion;
    address morphoSettlement;
    address morphoAdmin;
    address morphoView;
    address basketCreditConversion;
    address lendingRecovery;
    address basketCreditPayment;
}

/// @notice Canonical selector-to-phase assignment for both fresh and staged deployments.
library StaticsProtocolPlan {
    uint8 internal constant PHASE_ONE = 1;
    uint8 internal constant PHASE_TWO = 2;
    uint8 internal constant PHASE_THREE = 3;
    uint8 internal constant PHASE_FOUR = 4;

    error InvalidPhase(uint256 phase);
    error CreditConversionRequiresConversion();

    function phaseOne(StaticsProtocolParts memory parts) internal pure returns (IDiamondCut.FacetCut[] memory cut) {
        cut = new IDiamondCut.FacetCut[](35);
        cut[0] = _add(parts.cut, StaticsSelectors.diamondCut());
        cut[1] = _add(parts.loupe, StaticsSelectors.diamondLoupe());
        cut[2] = _add(parts.ownership, StaticsSelectors.ownership());
        cut[3] = _add(parts.governance, StaticsSelectors.phaseOneGovernance());
        cut[4] = _add(parts.position, StaticsSelectors.position());
        cut[5] = _add(parts.positionMarket, StaticsSelectors.positionMarket());
        cut[6] = _add(parts.custody, StaticsSelectors.phaseOneCustody());
        cut[7] = _add(parts.basketAdmin, StaticsSelectors.phaseOneTreasuryAdmin());
        cut[8] = _add(parts.basketLiquidity, StaticsSelectors.phaseOneLiquidityIntegration());
        cut[9] = _add(parts.globalRewards, StaticsSelectors.globalRewards());
        cut[10] = _add(parts.interfaceInit, StaticsSelectors.interfaceInit());
        cut[11] = _add(parts.protocolPoolCreation, StaticsSelectors.phaseOneProtocolPoolCreation());
        cut[12] = _add(parts.protocolPoolAdmin, StaticsSelectors.phaseOneProtocolPoolAdmin());
        cut[13] = _add(parts.protocolPoolMaintenance, StaticsSelectors.protocolPoolMaintenance());
        cut[14] = _add(parts.protocolPol, StaticsSelectors.protocolPol());
        cut[15] = _add(parts.protocolPoolView, StaticsSelectors.phaseOneProtocolPoolView());
        cut[16] = _add(parts.protocolRevenue, StaticsSelectors.phaseOneProtocolRevenue());
        cut[17] = _add(parts.rewardPolicy, StaticsSelectors.rewardPolicy());
        cut[18] = _add(parts.permissionedPoolCreation, StaticsSelectors.permissionedPoolCreation());
        cut[19] = _add(parts.permissionedPoolAdmin, StaticsSelectors.permissionedPoolAdmin());
        cut[20] = _add(parts.permissionedPoolView, StaticsSelectors.permissionedPoolView());
        cut[21] = _add(parts.rangeGauge, StaticsSelectors.rangeGaugeActions());
        cut[22] = _add(parts.rangeGaugePosition, StaticsSelectors.rangeGaugePositionIngress());
        cut[23] = _add(parts.rangeGaugePositionManagement, StaticsSelectors.rangeGaugePositionManagement());
        cut[24] = _add(parts.rangeGaugeLiveness, StaticsSelectors.rangeGaugeLiveness());
        cut[25] = _add(parts.rangeGaugeView, StaticsSelectors.rangeGaugeViews());
        cut[26] = _add(parts.rangeGaugeCallback, StaticsSelectors.rangeGaugeCallback());
        cut[27] = _add(parts.gaugeIncentiveActions, StaticsSelectors.gaugeRoutingActions());
        cut[28] = _add(parts.gaugeIncentiveViews, StaticsSelectors.gaugeIncentiveViews());
        cut[29] = _add(parts.marketTapeViews, StaticsSelectors.marketTapeViews());
        cut[30] = _add(parts.marketTapeObservations, StaticsSelectors.marketTapeObservations());
        cut[31] = _add(parts.batchRewards, StaticsSelectors.batchRewards());
        cut[32] = _add(parts.swapRewardFunding, StaticsSelectors.swapRewardFunding());
        cut[33] = _add(parts.gaugeAllocatorRewards, StaticsSelectors.gaugeAllocatorRewards());
        cut[34] = _add(parts.publicHookPolicy, StaticsSelectors.publicHookPolicy());
    }

    function phaseTwo(StaticsProtocolParts memory parts) internal pure returns (IDiamondCut.FacetCut[] memory cut) {
        bool conversion = parts.basketConversion != address(0);
        bool creditConversion = parts.basketCreditConversion != address(0);
        if (creditConversion != (parts.basketCreditPayment != address(0)) || (creditConversion && !conversion)) {
            revert CreditConversionRequiresConversion();
        }
        cut = new IDiamondCut.FacetCut[](23 + (conversion ? 1 : 0) + (creditConversion ? 2 : 0));
        cut[0] = _add(parts.governance, StaticsSelectors.phaseTwoGovernance());
        cut[1] = _add(parts.custody, StaticsSelectors.phaseTwoCustody());
        cut[2] = _add(parts.basketAdmin, StaticsSelectors.phaseTwoBasketAdmin());
        cut[3] = _add(parts.basketLiquidity, StaticsSelectors.phaseTwoBasketLiquidity());
        cut[4] = _add(parts.protocolPoolAdmin, StaticsSelectors.phaseTwoProtocolPoolAdmin());
        cut[5] = _add(parts.protocolPoolView, StaticsSelectors.phaseTwoProtocolPoolView());
        cut[6] = _add(parts.protocolRevenue, StaticsSelectors.phaseTwoProtocolRevenue());
        cut[7] = _add(parts.positionPortfolio, StaticsSelectors.phaseTwoPositionPortfolio());
        cut[8] = _add(parts.basketCreation, StaticsSelectors.basketCreation());
        cut[9] = _add(parts.basketMint, StaticsSelectors.basketMint());
        cut[10] = _add(parts.basketRedemption, StaticsSelectors.basketRedemption());
        cut[11] = _add(parts.basketView, StaticsSelectors.basketView());
        cut[12] = _add(parts.basketHolderRewards, StaticsSelectors.basketHolderRewards());
        cut[13] = _add(parts.basketLiquidityLifecycle, StaticsSelectors.basketLiquidityLifecycle());
        cut[14] = _add(parts.lending, StaticsSelectors.lending());
        cut[15] = _add(parts.flashLoan, StaticsSelectors.flashLoan());
        cut[16] = _add(parts.genesisNFT, StaticsSelectors.genesisNFT());
        cut[17] = _add(parts.borrowLiquidity, StaticsSelectors.borrowLiquidity());
        cut[18] = _add(parts.basketPreparation, StaticsSelectors.basketPreparation());
        cut[19] = _add(parts.basketSettlement, StaticsSelectors.basketSettlement());
        cut[20] = _add(parts.basketMarkets, StaticsSelectors.basketMarkets());
        cut[21] = _add(parts.basketArbitrageDeployment, StaticsSelectors.basketArbitrageDeployment());
        cut[22] = _add(parts.lendingRecovery, StaticsSelectors.lendingRecovery());
        if (conversion) cut[23] = _add(parts.basketConversion, StaticsSelectors.basketConversion());
        if (creditConversion) {
            cut[24] = _add(parts.basketCreditConversion, StaticsSelectors.basketCreditConversion());
            cut[25] = _add(parts.basketCreditPayment, StaticsSelectors.basketCreditPayment());
        }
    }

    function phaseThree(StaticsProtocolParts memory parts) internal pure returns (IDiamondCut.FacetCut[] memory cut) {
        cut = new IDiamondCut.FacetCut[](7);
        cut[0] = _add(parts.custody, StaticsSelectors.phaseThreeCustody());
        cut[1] = _add(parts.positionPortfolio, StaticsSelectors.phaseThreePositionPortfolio());
        cut[2] = _add(parts.dollarStaking, StaticsSelectors.dollarStaking());
        cut[3] = _add(parts.feeRouter, StaticsSelectors.dollarFeeRouter());
        cut[4] = _add(parts.pairingVault, StaticsSelectors.dollarPairingVault());
        cut[5] = _add(parts.dollarGateway, StaticsSelectors.dollarGateway());
        cut[6] = _add(parts.seriesMigration, StaticsSelectors.dollarSeriesMigration());
    }

    function phaseFour(StaticsProtocolParts memory parts) internal pure returns (IDiamondCut.FacetCut[] memory cut) {
        cut = new IDiamondCut.FacetCut[](6);
        cut[0] = _add(parts.positionPortfolio, StaticsSelectors.phaseFourPositionPortfolio());
        cut[1] = _add(parts.morphoAdmin, StaticsSelectors.morphoAdmin());
        cut[2] = _add(parts.morphoActions, StaticsSelectors.morphoActions());
        cut[3] = _add(parts.morphoSettlement, StaticsSelectors.morphoSettlement());
        cut[4] = _add(parts.morphoView, StaticsSelectors.morphoView());
        cut[5] = _add(parts.morphoRecovery, StaticsSelectors.morphoRecovery());
    }

    function cumulative(StaticsProtocolParts memory parts, uint8 throughPhase)
        internal
        pure
        returns (IDiamondCut.FacetCut[] memory cut)
    {
        if (throughPhase == 0 || throughPhase > PHASE_FOUR) revert InvalidPhase(throughPhase);
        IDiamondCut.FacetCut[] memory one = phaseOne(parts);
        IDiamondCut.FacetCut[] memory two = throughPhase >= PHASE_TWO ? phaseTwo(parts) : new IDiamondCut.FacetCut[](0);
        IDiamondCut.FacetCut[] memory three =
            throughPhase >= PHASE_THREE ? phaseThree(parts) : new IDiamondCut.FacetCut[](0);
        IDiamondCut.FacetCut[] memory four =
            throughPhase >= PHASE_FOUR ? phaseFour(parts) : new IDiamondCut.FacetCut[](0);
        cut = new IDiamondCut.FacetCut[](one.length + two.length + three.length + four.length);
        uint256 cursor = _copy(one, cut, 0);
        cursor = _copy(two, cut, cursor);
        cursor = _copy(three, cut, cursor);
        _copy(four, cut, cursor);
    }

    function selectorCount(IDiamondCut.FacetCut[] memory cut) internal pure returns (uint256 count) {
        for (uint256 i; i < cut.length; ++i) {
            count += cut[i].functionSelectors.length;
        }
    }

    function _add(address facet, bytes4[] memory selectors) private pure returns (IDiamondCut.FacetCut memory) {
        return IDiamondCut.FacetCut({
            facetAddress: facet, action: IDiamondCut.FacetCutAction.Add, functionSelectors: selectors
        });
    }

    function _copy(IDiamondCut.FacetCut[] memory source, IDiamondCut.FacetCut[] memory destination, uint256 cursor)
        private
        pure
        returns (uint256)
    {
        for (uint256 i; i < source.length; ++i) {
            destination[cursor++] = source[i];
        }
        return cursor;
    }
}
