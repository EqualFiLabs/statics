// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IDiamondCut} from "../../src/interfaces/IDiamondCut.sol";
import {IStaticsGenesisIntegration} from "../../src/interfaces/IStaticsGenesisIntegration.sol";
import {IStaticsPosition} from "../../src/interfaces/IStaticsPosition.sol";
import {GenesisCreditConfig, GenesisPurchaseQuote} from "../../src/interfaces/IStaticsGenesisVault.sol";
import {GenesisNFTFacet} from "../../src/facets/GenesisNFTFacet.sol";
import {GenesisActivationRegistry} from "../../src/genesis/GenesisActivationRegistry.sol";
import {StaticsFeeReceiver} from "../../src/genesis/StaticsFeeReceiver.sol";
import {StaticsGenesisVault} from "../../src/genesis/StaticsGenesisVault.sol";
import {LibGenesisIntegration} from "../../src/libraries/LibGenesisIntegration.sol";
import {StaticsSelectors} from "../../src/libraries/StaticsSelectors.sol";
import {StaticsAvatarSVG} from "../../src/metadata/StaticsAvatarSVG.sol";
import {StaticsGenesisRenderer} from "../../src/metadata/StaticsGenesisRenderer.sol";
import {StaticsGenesis} from "../../src/tokens/StaticsGenesis.sol";
import {StaticsTestBase} from "./StaticsTestBase.sol";
import {MockERC20} from "../mocks/MockERC20.sol";

contract GenesisIntegrationFeeSource {
    address public statics;
    address public numeraire;
    address public beneficiary;
    uint256 public pendingStatics;
    uint256 public pendingNumeraire;

    function configure(address statics_, address numeraire_, address beneficiary_) external {
        statics = statics_;
        numeraire = numeraire_;
        beneficiary = beneficiary_;
    }

    function queue(uint256 staticsAmount, uint256 numeraireAmount) external {
        if (staticsAmount != 0) IERC20(statics).transferFrom(msg.sender, address(this), staticsAmount);
        if (numeraireAmount != 0) IERC20(numeraire).transferFrom(msg.sender, address(this), numeraireAmount);
        pendingStatics += staticsAmount;
        pendingNumeraire += numeraireAmount;
    }

    function collectFees(bytes32) external returns (uint128 fees0, uint128 fees1) {
        uint256 staticsAmount = pendingStatics;
        uint256 numeraireAmount = pendingNumeraire;
        delete pendingStatics;
        delete pendingNumeraire;
        if (staticsAmount != 0) IERC20(statics).transfer(msg.sender, staticsAmount);
        if (numeraireAmount != 0) IERC20(numeraire).transfer(msg.sender, numeraireAmount);
        return (uint128(staticsAmount), uint128(numeraireAmount));
    }

    function getShares(bytes32, address account) external view returns (uint256) {
        return account == beneficiary ? 0.95 ether : 0;
    }

    function getPoolKey(bytes32)
        external
        view
        returns (address currency0, address currency1, uint24 fee, int24 tickSpacing, address hooks)
    {
        (currency0, currency1) = statics < numeraire ? (statics, numeraire) : (numeraire, statics);
        return (currency0, currency1, 30_000, 100, address(this));
    }
}

contract GenesisIntegrationInitHarness {
    function initializeGenesisIntegration(LibGenesisIntegration.InitArgs calldata args) external {
        LibGenesisIntegration.initialize(args);
    }
}

abstract contract GenesisPositionIntegrationFixture is StaticsTestBase {
    uint256 internal constant GENESIS_PRICE = 180_000 ether;
    uint256 internal constant ORIGINATION_FEE = 0.003 ether;
    uint256 internal constant EXTENSION_FEE = 0.003 ether;
    bytes32 private constant POOL_ID = keccak256("GENESIS_POSITION_INTEGRATION");

    MockERC20 internal numeraire;
    GenesisIntegrationFeeSource internal feeSource;
    StaticsFeeReceiver internal feeReceiver;
    GenesisActivationRegistry internal activationRegistry;
    StaticsGenesisVault internal vault;
    StaticsGenesis internal genesis;
    IStaticsGenesisIntegration internal integration;
    uint256 internal epochEnd;

    function setUp() public virtual override {
        super.setUp();
        numeraire = new MockERC20("Wrapped Native", "WETH", 18);
        feeSource = new GenesisIntegrationFeeSource();
        feeReceiver = new StaticsFeeReceiver(address(feeSource), address(numeraire), address(this));
        feeSource.configure(address(stakingAsset), address(numeraire), address(feeReceiver));
        feeReceiver.bindMarket(address(stakingAsset), POOL_ID);

        activationRegistry = new GenesisActivationRegistry(stakingAsset, address(this), address(this), treasury);
        epochEnd = block.timestamp + 7 days;
        GenesisCreditConfig memory creditConfig = GenesisCreditConfig({
            feeReceiver: address(feeReceiver),
            treasury: treasury,
            originationFee: ORIGINATION_FEE,
            extensionFee: EXTENSION_FEE,
            recoveryCallerShareBps: 2_000
        });
        vault = new StaticsGenesisVault(stakingAsset, address(this), address(this), epochEnd, creditConfig);
        genesis = new StaticsGenesis(
            address(vault),
            address(this),
            address(activationRegistry),
            new StaticsGenesisRenderer(new StaticsAvatarSVG()),
            address(this),
            treasury,
            "ipfs://statics-genesis/contract.json"
        );
        activationRegistry.bindGenesisCollection(address(genesis));
        stakingAsset.mint(address(vault), vault.INITIAL_TOKEN_BACKING());
        vault.finalizeGenesisCollection(address(genesis));
        feeReceiver.bindReserveVault(address(vault));

        _installGenesisIntegration();
        integration = IStaticsGenesisIntegration(address(diamond));
        GenesisIntegrationInitHarness(address(diamond))
            .initializeGenesisIntegration(
                LibGenesisIntegration.InitArgs({
                    genesis: address(genesis),
                    vault: address(vault),
                    activationRegistry: address(activationRegistry),
                    feeReceiver: address(feeReceiver),
                    statics: address(stakingAsset),
                    numeraire: address(numeraire),
                    genesisRewardShareBps: 9_000
                })
            );

        feeReceiver.proposeDistributor(address(diamond));
        integration.acceptGenesisDistributorRole();
        activationRegistry.proposeConsumer(address(diamond));
        integration.acceptGenesisConsumerRole();
        genesis.bindProtocol(address(diamond));
        assertTrue(integration.genesisIntegrationReady());
        stakingAsset.approve(address(feeSource), type(uint256).max);
        numeraire.approve(address(feeSource), type(uint256).max);
        vm.deal(alice, 100 ether);
        vm.deal(bob, 100 ether);
    }

    function _installGenesisIntegration() private {
        GenesisNFTFacet genesisFacet = new GenesisNFTFacet();
        GenesisIntegrationInitHarness initHarness = new GenesisIntegrationInitHarness();
        IDiamondCut.FacetCut[] memory cut = new IDiamondCut.FacetCut[](2);
        cut[0] = IDiamondCut.FacetCut({
            facetAddress: address(genesisFacet),
            action: IDiamondCut.FacetCutAction.Add,
            functionSelectors: StaticsSelectors.genesisNFT()
        });
        bytes4[] memory initSelectors = new bytes4[](1);
        initSelectors[0] = GenesisIntegrationInitHarness.initializeGenesisIntegration.selector;
        cut[1] = IDiamondCut.FacetCut({
            facetAddress: address(initHarness), action: IDiamondCut.FacetCutAction.Add, functionSelectors: initSelectors
        });
        IDiamondCut(address(diamond)).diamondCut(cut, address(0), "");
    }

    function _buyGenesis(address owner, uint256 genesisId) internal {
        stakingAsset.mint(owner, GENESIS_PRICE);
        GenesisPurchaseQuote memory quote = vault.quoteGenesisPurchase();
        vm.startPrank(owner);
        stakingAsset.approve(address(vault), GENESIS_PRICE);
        vault.buyGenesis{value: quote.requiredNative}(genesisId, owner);
        vm.stopPrank();
    }

    function _buyAndRegister(address owner, uint256 genesisId) internal {
        _buyGenesis(owner, genesisId);
        vm.prank(owner);
        integration.registerGenesis(genesisId);
    }

    function _queueRewards(uint256 staticsAmount, uint256 numeraireAmount) internal {
        if (staticsAmount != 0) stakingAsset.mint(address(this), staticsAmount);
        if (numeraireAmount != 0) numeraire.mint(address(this), numeraireAmount);
        feeSource.queue(staticsAmount, numeraireAmount);
    }

    function _createPosition(address owner) internal returns (uint256 positionId) {
        vm.prank(owner);
        positionId = IStaticsPosition(address(diamond)).createPosition(owner);
    }

    function _activate(address owner, uint256 genesisId, uint8 tier) internal {
        uint256 amount = tier == 1 ? 10_000 ether : 100_000 ether;
        _fundActivation(owner, amount);
        vm.prank(owner);
        activationRegistry.activate(genesisId, tier);
    }

    function _fundActivation(address owner, uint256 amount) internal {
        stakingAsset.mint(owner, amount);
        vm.prank(owner);
        stakingAsset.approve(address(activationRegistry), type(uint256).max);
    }
}
