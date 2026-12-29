// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {FundingArithmeticFV} from "./FundingArithmeticFV.t.sol";

/// @dev Finite exhaustive execution of all uint16 quotients and three residues.
/// Each section covers four high bytes, every low byte and every residue.
contract FundingArithmeticMatrixFV is FundingArithmeticFV {
    function _checkQuotient(uint256 quotient) private view returns (uint256 histories, uint256 mixedHistories) {
        assert(quotient <= type(uint16).max);
        uint256 residueCoverage;
        for (uint256 residue; residue < 3; ++residue) {
            mixedHistories += this.path_FundingArithmetic(quotient, residue);
            uint256 residueBit = uint256(1) << residue;
            assert(residueBit != 0 && (residueCoverage & residueBit) == 0);
            residueCoverage |= residueBit;
            ++histories;
        }
        assert(residueCoverage == 7);
    }

    function _section(uint256 first) private {
        uint256 highCoverage;
        uint256 histories;
        uint256 mixedPayoutHistories;
        for (uint256 high = first; high < first + 4; ++high) {
            uint256 lowCoverage;
            for (uint256 low = 1; low <= 256; ++low) {
                uint256 quotient = ((high - 1) << 8) | (low - 1);
                (uint256 fundingCount, uint256 mixedCount) = _checkQuotient(quotient);
                histories += fundingCount;
                mixedPayoutHistories += mixedCount;
                uint256 lowBit = uint256(1) << (low - 1);
                assert(lowBit != 0 && (lowCoverage & lowBit) == 0);
                lowCoverage |= lowBit;
            }
            assert(lowCoverage == type(uint256).max);
            uint256 highBit = uint256(1) << (high - 1);
            assert(highBit != 0 && (highCoverage & highBit) == 0);
            highCoverage |= highBit;
        }
        assert(histories == 3072);
        assert(mixedPayoutHistories == 12288);
        emit log_named_bytes32("matrix coverage", bytes32(highCoverage));
        emit log_named_uint("funding arithmetic histories", histories);
        emit log_named_uint("mixed payout histories", mixedPayoutHistories);
    }

    function test_quotient0() public {
        _section(1);
    }

    function test_quotient1() public {
        _section(5);
    }

    function test_quotient2() public {
        _section(9);
    }

    function test_quotient3() public {
        _section(13);
    }

    function test_quotient4() public {
        _section(17);
    }

    function test_quotient5() public {
        _section(21);
    }

    function test_quotient6() public {
        _section(25);
    }

    function test_quotient7() public {
        _section(29);
    }

    function test_quotient8() public {
        _section(33);
    }

    function test_quotient9() public {
        _section(37);
    }

    function test_quotient10() public {
        _section(41);
    }

    function test_quotient11() public {
        _section(45);
    }

    function test_quotient12() public {
        _section(49);
    }

    function test_quotient13() public {
        _section(53);
    }

    function test_quotient14() public {
        _section(57);
    }

    function test_quotient15() public {
        _section(61);
    }

    function test_quotient16() public {
        _section(65);
    }

    function test_quotient17() public {
        _section(69);
    }

    function test_quotient18() public {
        _section(73);
    }

    function test_quotient19() public {
        _section(77);
    }

    function test_quotient20() public {
        _section(81);
    }

    function test_quotient21() public {
        _section(85);
    }

    function test_quotient22() public {
        _section(89);
    }

    function test_quotient23() public {
        _section(93);
    }

    function test_quotient24() public {
        _section(97);
    }

    function test_quotient25() public {
        _section(101);
    }

    function test_quotient26() public {
        _section(105);
    }

    function test_quotient27() public {
        _section(109);
    }

    function test_quotient28() public {
        _section(113);
    }

    function test_quotient29() public {
        _section(117);
    }

    function test_quotient30() public {
        _section(121);
    }

    function test_quotient31() public {
        _section(125);
    }

    function test_quotient32() public {
        _section(129);
    }

    function test_quotient33() public {
        _section(133);
    }

    function test_quotient34() public {
        _section(137);
    }

    function test_quotient35() public {
        _section(141);
    }

    function test_quotient36() public {
        _section(145);
    }

    function test_quotient37() public {
        _section(149);
    }

    function test_quotient38() public {
        _section(153);
    }

    function test_quotient39() public {
        _section(157);
    }

    function test_quotient40() public {
        _section(161);
    }

    function test_quotient41() public {
        _section(165);
    }

    function test_quotient42() public {
        _section(169);
    }

    function test_quotient43() public {
        _section(173);
    }

    function test_quotient44() public {
        _section(177);
    }

    function test_quotient45() public {
        _section(181);
    }

    function test_quotient46() public {
        _section(185);
    }

    function test_quotient47() public {
        _section(189);
    }

    function test_quotient48() public {
        _section(193);
    }

    function test_quotient49() public {
        _section(197);
    }

    function test_quotient50() public {
        _section(201);
    }

    function test_quotient51() public {
        _section(205);
    }

    function test_quotient52() public {
        _section(209);
    }

    function test_quotient53() public {
        _section(213);
    }

    function test_quotient54() public {
        _section(217);
    }

    function test_quotient55() public {
        _section(221);
    }

    function test_quotient56() public {
        _section(225);
    }

    function test_quotient57() public {
        _section(229);
    }

    function test_quotient58() public {
        _section(233);
    }

    function test_quotient59() public {
        _section(237);
    }

    function test_quotient60() public {
        _section(241);
    }

    function test_quotient61() public {
        _section(245);
    }

    function test_quotient62() public {
        _section(249);
    }

    function test_quotient63() public {
        _section(253);
    }
}
