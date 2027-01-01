// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {Test} from "forge-std/Test.sol";
import {LibBasketCreditRevenue} from "../../src/libraries/LibBasketCreditRevenue.sol";

contract CreditRevenueFV is Test {
    function check_CreditRevenueSplit(
        uint16 gross,
        uint16 holderBps,
        uint16 stakerBps,
        bool holdersAvailable,
        bool stakersAvailable
    ) public pure {
        vm.assume(uint256(holderBps) + stakerBps <= 10_000);
        _proveSplit(gross, holderBps, stakerBps, holdersAvailable, stakersAvailable);
    }

    function check_DefaultCreditRevenueSplit(uint64 gross, bool holdersAvailable, bool stakersAvailable) public pure {
        _proveSplit(gross, 4500, 4500, holdersAvailable, stakersAvailable);
    }

    function _proveSplit(uint64 gross, uint16 holderBps, uint16 stakerBps, bool holdersAvailable, bool stakersAvailable)
        private
        pure
    {
        uint256 holderProduct = _lowWord(gross, holderBps);
        uint256 stakerProduct = _lowWord(gross, stakerBps);
        // creditRevenueFloorSumFitsGross proves this bound even before eligibility.
        unchecked {
            vm.assume(holderProduct / 10_000 + stakerProduct / 10_000 <= gross);
        }
        _assertSplit(
            gross,
            holderBps,
            stakerBps,
            holdersAvailable,
            stakersAvailable,
            holdersAvailable ? holderProduct / 10_000 : 0,
            stakersAvailable ? stakerProduct / 10_000 : 0
        );
    }

    function _lowWord(uint64 gross, uint16 rate) private pure returns (uint256 low) {
        // creditRevenueLowWordProductBound and creditRevenueLowWordMulmod
        // prove the product fits a word and agrees with mul512's mulmod operand.
        unchecked {
            low = uint256(gross) * rate;
        }
        vm.assume(mulmod(gross, rate, type(uint256).max) == low);
    }

    function _assertSplit(
        uint256 gross,
        uint16 holderBps,
        uint16 stakerBps,
        bool holdersAvailable,
        bool stakersAvailable,
        uint256 expectedHolder,
        uint256 expectedStaker
    ) private pure {
        uint256 nominalHolder = LibBasketCreditRevenue.nominalHolderAmount(gross, holderBps, stakerBps);
        (uint256 holder, uint256 staker, uint256 treasury) =
            LibBasketCreditRevenue.split(gross, nominalHolder, stakerBps, holdersAvailable, stakersAvailable);

        assert(holder == expectedHolder);
        assert(staker == expectedStaker);
        // The bound on the independent floors also bounds their eligible subset.
        unchecked {
            assert(treasury == gross - expectedHolder - expectedStaker);
        }
    }

    function testFuzz_FullWidthCreditRevenue(
        uint256 gross,
        uint16 holderRate,
        uint16 stakerRate,
        bool holdersAvailable,
        bool stakersAvailable
    ) public pure {
        uint16 holderBps = uint16(uint256(holderRate) % 10_001);
        uint16 stakerBps = uint16(uint256(stakerRate) % (10_001 - holderBps));
        uint256 holder = holdersAvailable ? _fullWidthReference(gross, holderBps) : 0;
        uint256 staker = stakersAvailable ? _fullWidthReference(gross, stakerBps) : 0;
        assert(holder + staker <= gross);
        _assertSplit(gross, holderBps, stakerBps, holdersAvailable, stakersAvailable, holder, staker);
    }

    function _fullWidthReference(uint256 gross, uint256 bps) private pure returns (uint256) {
        return gross / 10_000 * bps + gross % 10_000 * bps / 10_000;
    }

    function test_BothEligibleWithDust() public pure {
        check_DefaultCreditRevenueSplit(type(uint64).max, true, true);
        check_CreditRevenueSplit(0, 4500, 4500, true, true);
        check_CreditRevenueSplit(11, 4500, 4500, true, true);
        check_CreditRevenueSplit(type(uint16).max, 3333, 6667, true, true);
    }

    function test_OnlyHolderEligible() public pure {
        check_DefaultCreditRevenueSplit(11, true, false);
        check_CreditRevenueSplit(11, 4500, 4500, true, false);
        check_CreditRevenueSplit(type(uint16).max, 10_000, 0, true, false);
    }

    function test_OnlyStakerEligible() public pure {
        check_DefaultCreditRevenueSplit(11, false, true);
        check_CreditRevenueSplit(11, 4500, 4500, false, true);
        check_CreditRevenueSplit(type(uint16).max, 0, 10_000, false, true);
    }

    function test_NeitherEligible() public pure {
        check_DefaultCreditRevenueSplit(0, false, false);
        check_CreditRevenueSplit(11, 4500, 4500, false, false);
        check_CreditRevenueSplit(type(uint16).max, 0, 0, false, false);
    }

    function test_FullWidthAmount() public pure {
        uint256 gross = type(uint256).max;
        uint256 nominalHolder = LibBasketCreditRevenue.nominalHolderAmount(gross, 3333, 6667);
        (uint256 holder, uint256 staker, uint256 treasury) =
            LibBasketCreditRevenue.split(gross, nominalHolder, 6667, true, true);
        assert(holder == _fullWidthReference(gross, 3333));
        assert(staker == _fullWidthReference(gross, 6667));
        assert(treasury == 1);
        assert(holder + staker + treasury == gross);
    }
}
