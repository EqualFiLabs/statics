// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;

import {ProductionAccountingFV} from "./ProductionAccountingFV.t.sol";

/// @dev Exhaust every uint16 headroom from a restored production-ledger fixture.
/// Each section covers four high bytes and every low byte. Full histories include
/// prediction, commitment, rejection, burns, payouts and final dust conservation.
abstract contract CapacityMatrixFV is ProductionAccountingFV {
    function _history(uint256 headroom) internal virtual;

    function _section(uint256 first) private {
        uint256 snapshot = vm.snapshotState();
        uint256 highCoverage;
        for (uint256 high = first; high < first + 4; ++high) {
            uint256 lowCoverage;
            for (uint256 low = 1; low <= 256; ++low) {
                uint256 headroom = ((high - 1) << 8) | (low - 1);
                assert(headroom <= type(uint16).max);
                vm.warp(100 hours);
                _history(headroom);
                assert(vm.revertToState(snapshot));
                uint256 lowBit = uint256(1) << (low - 1);
                assert(lowBit != 0 && (lowCoverage & lowBit) == 0);
                lowCoverage |= lowBit;
            }
            assert(lowCoverage == type(uint256).max);
            uint256 highBit = uint256(1) << (high - 1);
            assert(highBit != 0 && (highCoverage & highBit) == 0);
            highCoverage |= highBit;
        }
        emit log_named_bytes32("matrix coverage", bytes32(highCoverage));
    }

    function test_headroom0() public {
        _section(1);
    }

    function test_headroom1() public {
        _section(5);
    }

    function test_headroom2() public {
        _section(9);
    }

    function test_headroom3() public {
        _section(13);
    }

    function test_headroom4() public {
        _section(17);
    }

    function test_headroom5() public {
        _section(21);
    }

    function test_headroom6() public {
        _section(25);
    }

    function test_headroom7() public {
        _section(29);
    }

    function test_headroom8() public {
        _section(33);
    }

    function test_headroom9() public {
        _section(37);
    }

    function test_headroom10() public {
        _section(41);
    }

    function test_headroom11() public {
        _section(45);
    }

    function test_headroom12() public {
        _section(49);
    }

    function test_headroom13() public {
        _section(53);
    }

    function test_headroom14() public {
        _section(57);
    }

    function test_headroom15() public {
        _section(61);
    }

    function test_headroom16() public {
        _section(65);
    }

    function test_headroom17() public {
        _section(69);
    }

    function test_headroom18() public {
        _section(73);
    }

    function test_headroom19() public {
        _section(77);
    }

    function test_headroom20() public {
        _section(81);
    }

    function test_headroom21() public {
        _section(85);
    }

    function test_headroom22() public {
        _section(89);
    }

    function test_headroom23() public {
        _section(93);
    }

    function test_headroom24() public {
        _section(97);
    }

    function test_headroom25() public {
        _section(101);
    }

    function test_headroom26() public {
        _section(105);
    }

    function test_headroom27() public {
        _section(109);
    }

    function test_headroom28() public {
        _section(113);
    }

    function test_headroom29() public {
        _section(117);
    }

    function test_headroom30() public {
        _section(121);
    }

    function test_headroom31() public {
        _section(125);
    }

    function test_headroom32() public {
        _section(129);
    }

    function test_headroom33() public {
        _section(133);
    }

    function test_headroom34() public {
        _section(137);
    }

    function test_headroom35() public {
        _section(141);
    }

    function test_headroom36() public {
        _section(145);
    }

    function test_headroom37() public {
        _section(149);
    }

    function test_headroom38() public {
        _section(153);
    }

    function test_headroom39() public {
        _section(157);
    }

    function test_headroom40() public {
        _section(161);
    }

    function test_headroom41() public {
        _section(165);
    }

    function test_headroom42() public {
        _section(169);
    }

    function test_headroom43() public {
        _section(173);
    }

    function test_headroom44() public {
        _section(177);
    }

    function test_headroom45() public {
        _section(181);
    }

    function test_headroom46() public {
        _section(185);
    }

    function test_headroom47() public {
        _section(189);
    }

    function test_headroom48() public {
        _section(193);
    }

    function test_headroom49() public {
        _section(197);
    }

    function test_headroom50() public {
        _section(201);
    }

    function test_headroom51() public {
        _section(205);
    }

    function test_headroom52() public {
        _section(209);
    }

    function test_headroom53() public {
        _section(213);
    }

    function test_headroom54() public {
        _section(217);
    }

    function test_headroom55() public {
        _section(221);
    }

    function test_headroom56() public {
        _section(225);
    }

    function test_headroom57() public {
        _section(229);
    }

    function test_headroom58() public {
        _section(233);
    }

    function test_headroom59() public {
        _section(237);
    }

    function test_headroom60() public {
        _section(241);
    }

    function test_headroom61() public {
        _section(245);
    }

    function test_headroom62() public {
        _section(249);
    }

    function test_headroom63() public {
        _section(253);
    }
}

contract IndexCapacityMatrixFV is CapacityMatrixFV {
    function _history(uint256 headroom) internal override {
        this.path_IndexCapacityFrontier(headroom);
    }
}

contract IndexedAmountCapacityMatrixFV is CapacityMatrixFV {
    function _history(uint256 headroom) internal override {
        this.path_IndexedAmountCapacityFrontier(headroom);
    }
}
