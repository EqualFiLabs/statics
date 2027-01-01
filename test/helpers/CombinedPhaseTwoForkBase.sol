// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {IStaticsBasketCreditConversion} from "../../src/interfaces/IStaticsBasketCreditConversion.sol";
import {IDiamondLoupe} from "../../src/interfaces/IDiamondLoupe.sol";
import {IStaticsBasketConversion} from "../../src/interfaces/IStaticsBasketConversion.sol";
import {IStaticsLiquidityManager} from "../../src/interfaces/IStaticsLiquidityManager.sol";
import {StaticsBasketConversionHook} from "../../src/liquidity/StaticsBasketConversionHook.sol";
import {StaticsBasketConversionRouter} from "../../src/liquidity/StaticsBasketConversionRouter.sol";
import {StaticsBasketConversionZap} from "../../src/liquidity/StaticsBasketConversionZap.sol";
import {DeployBasketConversion} from "../../script/libraries/DeployBasketConversion.sol";
import {StaticsProtocolParts} from "../../script/libraries/StaticsProtocolPlan.sol";
import {PhaseTwoRehearsalBatch} from "../../scripts/phase-one-rehearsal/helpers/PhaseTwoRehearsalActors.sol";
import {ForkSafe, IForkSafe} from "./ForkSafe.sol";
import {PublicHookUpgradeForkBase} from "./PublicHookUpgradeForkBase.sol";

/// @dev All deployments, approvals and transactions execute in Foundry's local EVM.
abstract contract CombinedPhaseTwoForkBase is PublicHookUpgradeForkBase, ForkSafe {
    address internal conversionFacet;
    StaticsBasketConversionHook internal conversionHook;
    StaticsBasketConversionZap internal conversionZap;
    StaticsBasketConversionRouter internal conversionRouter;

    function setUp() public virtual override {
        super.setUp();
        _assertOriginalBindings();
    }

    function _selectFork(string memory fixture, uint256 originalBlock) internal override returns (uint256 forkBlock) {
        bool hasBlock = vm.envExists("STATICS_REHEARSAL_FORK_BLOCK");
        bool hasHash = vm.envExists("STATICS_REHEARSAL_FORK_HASH");
        assertEq(hasBlock, hasHash, "fork override requires block and hash");
        bytes32 originalHash = vm.parseJsonBytes32(fixture, ".blockHash");
        forkBlock = hasBlock ? vm.envUint("STATICS_REHEARSAL_FORK_BLOCK") : originalBlock;
        bytes32 forkHash = hasHash ? vm.envBytes32("STATICS_REHEARSAL_FORK_HASH") : originalHash;
        assertGe(forkBlock, originalBlock);
        assertNotEq(forkHash, bytes32(0), "empty fork hash");
        if (forkBlock == originalBlock) assertEq(forkHash, originalHash, "original fork hash");
        vm.createSelectFork(vm.envString("ROBINHOOD_MAINNET"), forkBlock);

        string memory header = vm.rpcJson("eth_getBlockByHash", string.concat('["', vm.toString(forkHash), '",false]'));
        assertEq(vm.parseJsonUint(header, ".number"), forkBlock, "pinned header number");
        string memory canonical =
            vm.rpcJson("eth_getBlockByNumber", string.concat('["', vm.parseJsonString(header, ".number"), '",false]'));
        assertEq(vm.parseJsonBytes32(canonical, ".hash"), forkHash, "canonical fork hash");
        // Robinhood exposes the parent-chain height through the EVM BLOCKNUMBER opcode.
        assertEq(vm.getBlockNumber(), vm.parseJsonUint(canonical, ".l1BlockNumber"), "fork L1 block");
        assertEq(vm.getBlockTimestamp(), vm.parseJsonUint(canonical, ".timestamp"), "fork timestamp");
    }

    function _assertOriginalBindings() private view {
        string memory deployment = vm.readFile("deployments/robinhood-chain-4663.json");
        (address manager, address hook, bool integrationInstalled) = basketLiquidity.liquidityIntegration();
        assertTrue(integrationInstalled);
        assertEq(manager, vm.parseJsonAddress(deployment, ".contracts.poolManager.address"));
        assertEq(hook, address(swapFeeHook));
        assertEq(swapFeeHook.staticsDiamond(), DIAMOND);
        assertEq(address(swapFeeHook.poolManager()), manager);
        assertEq(swapFeeHook.weth(), vm.parseJsonAddress(deployment, ".contracts.weth.address"));

        (address oldManager, bool managerInstalled) = basketLiquidity.liquidityManager();
        assertTrue(managerInstalled);
        IStaticsLiquidityManager legacy = IStaticsLiquidityManager(oldManager);
        assertEq(legacy.staticsDiamond(), DIAMOND);
        assertEq(legacy.poolManager(), manager);
        assertEq(legacy.positionManager(), vm.parseJsonAddress(deployment, ".contracts.positionManager.address"));
        assertEq(legacy.permit2(), vm.parseJsonAddress(deployment, ".contracts.permit2.address"));
        assertEq(
            IDiamondLoupe(DIAMOND).facetAddress(IStaticsBasketConversion.basketConversionConfiguration.selector),
            address(0)
        );
    }

    function _upgradeCombined() internal returns (StaticsProtocolParts memory parts) {
        _deployConversionStack();
        address manager;
        address[] memory targets;
        bytes[] memory payloads;
        (parts, manager, targets, payloads) = _prepareUpgrade(conversionFacet);
        uint256 nonce = IForkSafe(owner).nonce();
        _executeSafe(owner, targets, new uint256[](targets.length), payloads, "combined-phase-two-cut");
        assertEq(IForkSafe(owner).nonce(), nonce + 1);
        _assertUpgrade(parts, manager);
        _assertConversionBindings(parts.basketCreditConversion, parts.basketCreditPayment);
    }

    function _deployConversionStack() private {
        IStaticsBasketConversion.Configuration memory config;
        (conversionFacet, config) = DeployBasketConversion.deploy(DIAMOND, poolManager, address(this));
        conversionHook = StaticsBasketConversionHook(config.hook);
        conversionZap = StaticsBasketConversionZap(config.zap);
        conversionRouter = StaticsBasketConversionRouter(config.router);
        safeBatch = new PhaseTwoRehearsalBatch();
    }

    function _assertConversionBindings(address creditFacet, address paymentFacet) private view {
        assertEq(
            IDiamondLoupe(DIAMOND).facetAddress(IStaticsBasketCreditConversion.borrowToQuote.selector), creditFacet
        );
        assertEq(
            IDiamondLoupe(DIAMOND).facetAddress(IStaticsBasketCreditConversion.repayWithQuote.selector), paymentFacet
        );
        assertEq(
            IDiamondLoupe(DIAMOND).facetAddress(IStaticsBasketCreditConversion.extendWithQuote.selector), paymentFacet
        );
        assertTrue(IERC165(DIAMOND).supportsInterface(type(IStaticsBasketCreditConversion).interfaceId));
        assertEq(
            IDiamondLoupe(DIAMOND).facetAddress(IStaticsBasketConversion.basketConversionConfiguration.selector),
            conversionFacet
        );
        IStaticsBasketConversion.Configuration memory config =
            IStaticsBasketConversion(DIAMOND).basketConversionConfiguration();
        assertEq(config.hook, address(conversionHook));
        assertEq(config.zap, address(conversionZap));
        assertEq(config.router, address(conversionRouter));
        assertEq(config.poolManager, address(poolManager));

        IDiamondLoupe.Facet[] memory facets = IDiamondLoupe(DIAMOND).facets();
        assertEq(facets.length, 54);
        uint256 selectors;
        for (uint256 i; i < facets.length; ++i) {
            selectors += facets[i].functionSelectors.length;
        }
        assertEq(selectors, 371);
    }
}
