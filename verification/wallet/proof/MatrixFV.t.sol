// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {CustodyFV} from "./CustodyFV.t.sol";

contract MatrixFV is CustodyFV {
    function section(uint256 first) internal {
        uint256 id = vm.snapshotState();
        uint256 firstDeposits;
        for (uint256 i = first; i < first + 4; ++i) {
            uint256 secondDeposits;
            for (uint256 j = 1; j <= 256; ++j) {
                check_paysWalletAfterExitAndIsolatesSharedAsset(i, j);
                assert(vm.revertToState(id));
                uint256 secondBit = uint256(1) << (j - 1);
                assert(secondBit != 0 && (secondDeposits & secondBit) == 0);
                secondDeposits |= secondBit;
            }
            assert(secondDeposits == type(uint256).max);
            uint256 firstBit = uint256(1) << (i - 1);
            assert(firstBit != 0 && (firstDeposits & firstBit) == 0);
            firstDeposits |= firstBit;
        }
        emit log_named_bytes32("matrix coverage", bytes32(firstDeposits));
    }

    function test_pair0() public {
        section(1);
    }

    function test_pair1() public {
        section(5);
    }

    function test_pair2() public {
        section(9);
    }

    function test_pair3() public {
        section(13);
    }

    function test_pair4() public {
        section(17);
    }

    function test_pair5() public {
        section(21);
    }

    function test_pair6() public {
        section(25);
    }

    function test_pair7() public {
        section(29);
    }

    function test_pair8() public {
        section(33);
    }

    function test_pair9() public {
        section(37);
    }

    function test_pair10() public {
        section(41);
    }

    function test_pair11() public {
        section(45);
    }

    function test_pair12() public {
        section(49);
    }

    function test_pair13() public {
        section(53);
    }

    function test_pair14() public {
        section(57);
    }

    function test_pair15() public {
        section(61);
    }

    function test_pair16() public {
        section(65);
    }

    function test_pair17() public {
        section(69);
    }

    function test_pair18() public {
        section(73);
    }

    function test_pair19() public {
        section(77);
    }

    function test_pair20() public {
        section(81);
    }

    function test_pair21() public {
        section(85);
    }

    function test_pair22() public {
        section(89);
    }

    function test_pair23() public {
        section(93);
    }

    function test_pair24() public {
        section(97);
    }

    function test_pair25() public {
        section(101);
    }

    function test_pair26() public {
        section(105);
    }

    function test_pair27() public {
        section(109);
    }

    function test_pair28() public {
        section(113);
    }

    function test_pair29() public {
        section(117);
    }

    function test_pair30() public {
        section(121);
    }

    function test_pair31() public {
        section(125);
    }

    function test_pair32() public {
        section(129);
    }

    function test_pair33() public {
        section(133);
    }

    function test_pair34() public {
        section(137);
    }

    function test_pair35() public {
        section(141);
    }

    function test_pair36() public {
        section(145);
    }

    function test_pair37() public {
        section(149);
    }

    function test_pair38() public {
        section(153);
    }

    function test_pair39() public {
        section(157);
    }

    function test_pair40() public {
        section(161);
    }

    function test_pair41() public {
        section(165);
    }

    function test_pair42() public {
        section(169);
    }

    function test_pair43() public {
        section(173);
    }

    function test_pair44() public {
        section(177);
    }

    function test_pair45() public {
        section(181);
    }

    function test_pair46() public {
        section(185);
    }

    function test_pair47() public {
        section(189);
    }

    function test_pair48() public {
        section(193);
    }

    function test_pair49() public {
        section(197);
    }

    function test_pair50() public {
        section(201);
    }

    function test_pair51() public {
        section(205);
    }

    function test_pair52() public {
        section(209);
    }

    function test_pair53() public {
        section(213);
    }

    function test_pair54() public {
        section(217);
    }

    function test_pair55() public {
        section(221);
    }

    function test_pair56() public {
        section(225);
    }

    function test_pair57() public {
        section(229);
    }

    function test_pair58() public {
        section(233);
    }

    function test_pair59() public {
        section(237);
    }

    function test_pair60() public {
        section(241);
    }

    function test_pair61() public {
        section(245);
    }

    function test_pair62() public {
        section(249);
    }

    function test_pair63() public {
        section(253);
    }
}
