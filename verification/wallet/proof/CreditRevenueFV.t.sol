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
        (uint256 holder, uint256 staker, uint256 treasury) =
            LibBasketCreditRevenue.split(gross, holderBps, stakerBps, holdersAvailable, stakersAvailable);

        assert(holder == (holdersAvailable ? uint256(gross) * holderBps / 10_000 : 0));
        assert(staker == (stakersAvailable ? uint256(gross) * stakerBps / 10_000 : 0));
        assert(holder <= gross && staker <= gross && treasury <= gross);
        // The three preceding bounds establish the sum fits uint256.
        unchecked {
            assert(holder + staker + treasury == gross);
        }
    }

    function test_BothEligibleWithDust() public pure {
        check_CreditRevenueSplit(0, 4500, 4500, true, true);
        check_CreditRevenueSplit(11, 4500, 4500, true, true);
        check_CreditRevenueSplit(type(uint16).max, 3333, 6667, true, true);
    }

    function test_OnlyHolderEligible() public pure {
        check_CreditRevenueSplit(11, 4500, 4500, true, false);
        check_CreditRevenueSplit(type(uint16).max, 10_000, 0, true, false);
    }

    function test_OnlyStakerEligible() public pure {
        check_CreditRevenueSplit(11, 4500, 4500, false, true);
        check_CreditRevenueSplit(type(uint16).max, 0, 10_000, false, true);
    }

    function test_NeitherEligible() public pure {
        check_CreditRevenueSplit(11, 4500, 4500, false, false);
        check_CreditRevenueSplit(type(uint16).max, 0, 0, false, false);
    }

    function test_FullWidthAmount() public pure {
        uint256 gross = type(uint256).max;
        (uint256 holder, uint256 staker, uint256 treasury) =
            LibBasketCreditRevenue.split(gross, 3333, 6667, true, true);
        uint256 quotient = gross / 10_000;
        uint256 remainder = gross % 10_000;
        assert(holder == quotient * 3333 + remainder * 3333 / 10_000);
        assert(staker == quotient * 6667 + remainder * 6667 / 10_000);
        assert(treasury == 1);
        assert(holder + staker + treasury == gross);
    }
}
