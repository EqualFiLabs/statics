// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {BasketMintFacet} from "../../src/facets/BasketMintFacet.sol";
import {BasketRedemptionFacet} from "../../src/facets/BasketRedemptionFacet.sol";
import {LendingFacet} from "../../src/facets/LendingFacet.sol";
import {LendingRecoveryFacet} from "../../src/facets/LendingRecoveryFacet.sol";
import {IStaticsBasket} from "../../src/interfaces/IStaticsBasket.sol";
import {IStaticsLending} from "../../src/interfaces/IStaticsLending.sol";
import {LibBasket} from "../../src/libraries/LibBasket.sol";
import {LibBasketMint} from "../../src/libraries/LibBasketMint.sol";
import {LibLoanSettlement} from "../../src/libraries/LibLoanSettlement.sol";
import {LibCustody} from "../../src/libraries/LibCustody.sol";
import {LibGlobalRewards} from "../../src/libraries/LibGlobalRewards.sol";
import {StaticsBasketToken} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsBasketRewardLedger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {CreditFVAsset} from "./CreditFV.t.sol";

/// @dev Installs a two-asset basket without a launch market. Production mint and redemption
/// run directly, and lending runs in the same storage context by delegate call.
contract PackedSettlementHost is BasketMintFacet, BasketRedemptionFacet, LendingRecoveryFacet {
    StaticsBasketToken public immutable token;
    address private immutable lending;

    constructor(address first, address second) {
        lending = address(new LendingFacet());
        address manager = address(0xB005);
        token = new StaticsBasketToken("Shares", "SHARES", address(this), 0, IPoolManager(manager));
        address[] memory assets = new address[](2);
        assets[0] = first;
        assets[1] = second;
        address[3] memory excluded;
        StaticsBasketRewardLedger ledger =
            new StaticsBasketRewardLedger(address(this), manager, address(token), assets, excluded);
        token.bindRewardLedger(ledger, ledger.rewardTermsHash());

        LibBasket.BasketStorage storage baskets = LibBasket.basketStorage();
        baskets.basketCount = 1;
        LibBasket.registerToken(address(token), 0);
        LibBasket.Basket storage basket = baskets.baskets[0];
        basket.token = address(token);
        basket.status = IStaticsBasket.BasketStatus.Active;
        basket.assets = assets;
        basket.bundleAmounts.push(3 ether);
        basket.bundleAmounts.push(5 ether);
        basket.creditIncrement = 1;
        basket.mintFeeTiers.push(IStaticsBasket.FeeTier(1, 4));
        basket.redemptionFeeTiers.push(IStaticsBasket.FeeTier(1, 4));
        baskets.mintRedemptionStakerShare[0] = 5001;
        basket.ltvBps = 5000;
        basket.recoveryPenaltyBps = 2000;
        basket.extensionFeeBps = 2000;
        basket.loanDuration = 1 hours;
    }

    function basketStatus(uint256 basketId) external view returns (IStaticsBasket.BasketStatus) {
        return LibBasket.basketStorage().baskets[basketId].status;
    }

    function mintArray(uint256 shares, uint256[] memory maximums) external returns (uint256[] memory) {
        return LibBasketMint.mintFromPayer(0, shares, msg.sender, msg.sender, maximums);
    }

    // Restrict the synthetic shortcut to setting the mode. The real impairment
    // transition is covered by PackedBasketAmountsTest in the integration stage.
    function markSecondAsset() external {
        LibBasket.basketStorage().impairedAssets[0] = 2;
    }

    function accounting(address asset)
        external
        view
        returns (uint256 vault, uint256 backing, uint256 fee, uint256 rewards, uint256 treasury, uint256 reserved)
    {
        vault = LibBasket.basketStorage().vaultBalances[0][asset];
        backing = LibCustody.accountReserved(LibCustody.basketAccount(0), asset);
        fee = LibCustody.accountReserved(LibCustody.feeAccount(), asset);
        rewards = LibCustody.accountReserved(LibCustody.basketHolderRewardAccount(0), asset);
        treasury = LibGlobalRewards.rewardStorage().treasuryAccrued[asset];
        reserved = LibCustody.globalReserved(asset);
    }

    fallback() external {
        address implementation = lending;
        assembly ("memory-safe") {
            calldatacopy(0, 0, calldatasize())
            let ok := delegatecall(gas(), implementation, 0, calldatasize(), 0, 0)
            returndatacopy(0, 0, returndatasize())
            if iszero(ok) { revert(0, returndatasize()) }
            return(0, returndatasize())
        }
    }
}

contract PackedSettlementFV is Test {
    CreditFVAsset[2] private assets;
    PackedSettlementHost private host;
    StaticsBasketToken private shares;

    function setUp() public {
        vm.warp(1 hours);
        assets[0] = new CreditFVAsset(address(this));
        assets[1] = new CreditFVAsset(address(this));
        host = new PackedSettlementHost(address(assets[0]), address(assets[1]));
        shares = host.token();
        for (uint256 i; i < 2; ++i) {
            assets[i].approve(address(host), 10_000);
        }
        host.mint(0, 300, address(this), _packed(912, 1520));
        vm.warp(25 hours);
    }

    function check_PackedMint(bool upper) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Mint, (upper)));
        assert(reached);
    }

    function path_Mint(bool upper) external {
        uint256 quantity = upper ? 131 : 120;
        uint16 first = uint16(quantity * 3 + 12);
        uint16 second = uint16(quantity * 5 + 20);
        bytes32 before = _snapshot();
        (bool ok, bytes memory failure) =
            address(host).call(abi.encodeCall(host.mint, (0, quantity, address(this), _packed(first, second - 1))));
        _assertRollback(ok, failure, LibBasketMint.MaximumInputExceeded.selector, second, second - 1, before);

        uint256[] memory actual = host.mint(0, quantity, address(this), _packed(first, second));
        assert(actual.length == 2 && actual[0] == first && actual[1] == second);
        assert(shares.balanceOf(address(this)) == 300 + quantity && shares.totalSupply() == 300 + quantity);
        _account(0, (300 + quantity) * 3, 18, 6, 912 + uint256(first), 912 + uint256(first));
        _account(1, (300 + quantity) * 5, 30, 10, 1520 + uint256(second), 1520 + uint256(second));
    }

    function check_PackedRedemption(bool impaired) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Redemption, (impaired)));
        assert(reached);
    }

    function path_Redemption(bool impaired) external {
        if (impaired) host.markSecondAsset();
        bytes32 before = _snapshot();
        bytes4 selector = impaired ? host.redeemImpaired.selector : host.redeem.selector;
        uint16 second = impaired ? 0 : 580;
        (bool ok, bytes memory failure) =
            address(host).call(abi.encodeWithSelector(selector, 0, 120, address(this), _packed(348, second + 1)));
        _assertRollback(ok, failure, BasketRedemptionFacet.MinimumOutputNotMet.selector, second, second + 1, before);

        uint256[] memory actual = impaired
            ? host.redeemImpaired(0, 120, address(this), _packed(348, second))
            : host.redeem(0, 120, address(this), _packed(348, second));
        assert(actual.length == 2 && actual[0] == 348 && actual[1] == second);
        assert(shares.balanceOf(address(this)) == 180 && shares.totalSupply() == 180);
        _account(0, 540, 18, 6, 564, 912);
        if (impaired) _account(1, 1500, 20, 0, 1520, 1520);
        else _account(1, 900, 30, 10, 940, 1520);
    }

    function check_PackedExtension(bool overpay) public {
        (bool reached,) = address(this).call(abi.encodeCall(this.path_Extension, (overpay)));
        assert(reached);
    }

    function path_Extension(bool overpay) external {
        IStaticsLending credit = IStaticsLending(address(host));
        IStaticsLending.Draw memory draw = IStaticsLending.Draw(0, false, 0, _creditAmounts(150, 250), 100, "");
        (uint256 loanId,) = credit.borrow(draw, address(this));
        uint40 maturity = credit.loan(loanId).maturity;
        bytes32 before = _snapshot();
        bytes memory invalid = overpay ? _creditAmounts(256, 50) : _creditAmounts(30, 49);
        (bool ok, bytes memory failure) = address(host).call(abi.encodeCall(credit.extend, (loanId, invalid)));
        if (overpay) {
            bytes memory expected = abi.encodeWithSelector(
                LibLoanSettlement.InexactLoanPayment.selector, address(assets[0]), 30, 256
            );
            assert(!ok && keccak256(failure) == keccak256(expected));
            assert(_snapshot() == before);
        } else {
            _assertRollback(ok, failure, LibLoanSettlement.InexactLoanPayment.selector, 50, 49, before);
        }
        _loan(credit, loanId, maturity);

        uint256[] memory actual = credit.extend(loanId, _creditAmounts(30, 50));
        assert(actual.length == 2 && actual[0] == 30 && actual[1] == 50);
        _loan(credit, loanId, maturity + 1 hours);
        _account(0, 750, 29, 13, 792, 942);
        _account(1, 1250, 48, 22, 1320, 1570);
    }

    function test_ExactWidthPackedMint() public {
        check_PackedMint(false);
    }

    function test_LargerPackedMint() public {
        check_PackedMint(true);
    }

    function test_HealthyPackedRedemption() public {
        check_PackedRedemption(false);
    }

    function test_ImpairedPackedRedemption() public {
        check_PackedRedemption(true);
    }

    function test_ExactPackedExtension() public {
        check_PackedExtension(false);
    }

    function test_OverpaidPackedExtension() public {
        check_PackedExtension(true);
    }

    function test_ArrayMintAndPackedMintMatch() public {
        uint256 snap = vm.snapshotState();
        uint256[] memory maximums = new uint256[](2);
        maximums[0] = 372;
        maximums[1] = 620;
        uint256[] memory arrayResult = host.mintArray(120, maximums);
        bytes32 afterArray = _snapshot();
        assertTrue(vm.revertToState(snap));
        assertEq(host.mint(0, 120, address(this), _packed(372, 620)), arrayResult);
        assertEq(_snapshot(), afterArray);
    }

    function _assertRollback(
        bool ok,
        bytes memory failure,
        bytes4 selector,
        uint256 actual,
        uint256 bound,
        bytes32 before
    ) private view {
        bytes memory secondLegFailure = abi.encodeWithSelector(selector, address(assets[1]), actual, bound);
        assert(!ok && keccak256(failure) == keccak256(secondLegFailure));
        assert(_snapshot() == before);
    }

    function _loan(IStaticsLending credit, uint256 id, uint40 maturity) private view {
        IStaticsLending.LoanView memory current = credit.loan(id);
        assert(current.borrower == address(this) && current.maturity == maturity);
        assert(current.principals[0] == 150 && current.principals[1] == 250);
        assert(credit.outstandingPrincipal(0, address(assets[0])) == 150);
        assert(credit.outstandingPrincipal(0, address(assets[1])) == 250);
        assert(shares.lockedBalanceOf(address(this)) == 100 && shares.totalSupply() == 300);
    }

    function _account(uint256 i, uint256 vault, uint256 fee, uint256 rewards, uint256 balance, uint256 debits)
        private
        view
    {
        CreditFVAsset asset = assets[i];
        (uint256 v, uint256 backing, uint256 fees, uint256 reward, uint256 treasury, uint256 reserved) =
            host.accounting(address(asset));
        assert(v == vault && backing == vault && fees == fee && treasury == fee && reward == rewards);
        assert(reserved == balance && balance == backing + fees + reward);
        assert(asset.balanceOf(address(host)) == balance && asset.balanceOf(address(this)) == 10_000 - balance);
        assert(asset.allowance(address(this), address(host)) == 10_000 - debits);
    }

    function _snapshot() private view returns (bytes32) {
        return keccak256(
            abi.encode(
                shares.balanceOf(address(this)),
                shares.totalSupply(),
                shares.lockedBalanceOf(address(this)),
                shares.rewardLedger().effectiveEligibleShares(),
                _assetSnapshot(assets[0]),
                _assetSnapshot(assets[1])
            )
        );
    }

    function _assetSnapshot(CreditFVAsset asset) private view returns (bytes32) {
        address currency = address(asset);
        return keccak256(
            abi.encode(
                _reservationSnapshot(currency),
                asset.balanceOf(address(host)),
                asset.balanceOf(address(this)),
                asset.allowance(address(this), address(host)),
                shares.rewardLedger().earned(address(this), currency)
            )
        );
    }

    function _reservationSnapshot(address asset) private view returns (bytes32) {
        (uint256 vault, uint256 backing, uint256 fee, uint256 rewards, uint256 treasury, uint256 reserved) =
            host.accounting(asset);
        return keccak256(abi.encode(vault, backing, fee, rewards, treasury, reserved));
    }

    function _creditAmounts(uint256 first, uint256 second) private pure returns (bytes memory) {
        return first <= 255 && second <= 255
            ? abi.encodePacked(bytes1(0x01), uint8(first), uint8(second))
            : _packed(uint16(first), uint16(second));
    }

    function _packed(uint16 first, uint16 second) private pure returns (bytes memory) {
        return abi.encodePacked(bytes1(0x02), first, second);
    }
}
