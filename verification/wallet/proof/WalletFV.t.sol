// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";
import {Vm} from "forge-std/Vm.sol";

contract OpenManagerFV {
    function exttload(bytes32) external pure returns (bytes32) {
        return bytes32(uint256(1));
    }
}

contract WalletFV {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    address constant A = address(0xa001);
    address constant B = address(0xb001);
    address constant X = address(0x1000);
    address constant Y = address(0x1001);
    address constant Z = address(0x2000);
    Token t;
    Ledger l;
    address m;

    function init(uint256 n) internal {
        vm.warp(100 hours);
        m = address(new OpenManagerFV());
        t = new Token("Basket", "B", address(this), 7, IPoolManager(m));
        address[] memory assets = new address[](n);
        for (uint256 i; i < n; i++) {
            assets[i] = address(uint160(0x1000 + i));
        }
        address[3] memory custody = [Z, address(0x2001), address(0x2002)];
        l = new Ledger(address(this), m, address(t), assets, custody);
        t.bindRewardLedger(l, l.rewardTermsHash());
    }

    function run(bytes memory data) internal {
        (bool ok, bytes memory ret) = address(this).call(data);
        assert(ok && ret.length == 32 && abi.decode(ret, (uint256)) == 42);
    }

    function check_topup(bool later) public {
        run(abi.encodeCall(this.topup, (later)));
    }

    function topup(bool later) external returns (uint256) {
        init(2);
        t.mint(A, 3);
        vm.warp(112 hours);
        t.mint(A, 1);
        (uint256 e, uint256 p, uint256 start, uint256 at) = l.walletEligibility(A);
        assert(e == 0 && p == 4 && start == 103 hours && at == 127 hours);
        vm.warp(124 hours);
        assert(l.effectiveEligibleShares() == 0 && !l.canAccrueReserved(X, 1));
        vm.warp(127 hours - 1);
        assert(l.effectiveEligibleShares() == 0);
        vm.warp(later ? 1000 hours : 127 hours);
        assert(l.effectiveEligibleShares() == 4);
        l.accrueReserved(X, 8);
        assert(l.takeReward(A, X) == 8);
        return 42;
    }

    function check_restart(bool who) public {
        run(abi.encodeCall(this.restart, (who)));
    }

    function restart(bool who) external returns (uint256) {
        init(2);
        t.mint(A, 1);
        t.mint(B, 2);
        vm.warp(124 hours);
        l.accrueReserved(X, 5);
        l.accrueReserved(Y, 9);
        address f = who ? A : B;
        address s = who ? B : A;
        uint256 a = l.takeReward(f, X);
        assert(l.takeReward(f, X) == 0);
        t.burn(f, t.balanceOf(f));
        t.burn(s, t.balanceOf(s));
        assert(l.effectiveEligibleShares() == 0 && l.treasuryDust(X) == 1);
        t.mint(f, 4);
        vm.warp(148 hours);
        l.accrueReserved(X, 8);
        assert(a == (who ? 1 : 3) && l.earned(s, X) == (who ? 3 : 1));
        assert(l.takeReward(f, X) == 8 && l.takeReward(s, X) + a + l.takeTreasuryDust(X) == 5);
        assert(l.takeTreasuryDust(X) == 0 && l.takeReward(A, Y) == 3 && l.takeReward(B, Y) == 6);
        return 42;
    }

    function check_sellBuy(bool exit) public {
        run(abi.encodeCall(this.sellBuy, (exit)));
    }

    function sellBuy(bool exit) external returns (uint256) {
        init(2);
        t.mint(A, 4);
        vm.warp(124 hours);
        l.accrueReserved(X, 4);
        t.mint(A, 2);
        uint256 q = exit ? 3 : 2;
        t.authorizePoolSettlement(q, q);
        vm.prank(A);
        assert(t.transfer(m, q));
        vm.prank(m);
        assert(t.transfer(B, q));
        (uint256 i, uint256 o) = t.settlementBudgets();
        assert(i == 0 && o == 0);
        (uint256 e, uint256 p,,) = l.walletEligibility(A);
        assert(p == 0 && e == 6 - q && l.effectiveEligibleShares() == e && l.earned(A, X) == 4);
        l.accrueReserved(X, e);
        assert(l.earned(B, X) == 0 && l.earned(m, X) == 0);
        vm.warp(148 hours);
        l.accrueReserved(X, 6);
        assert(l.takeReward(A, X) == 4 + 2 * e && l.takeReward(B, X) == q);
        return 42;
    }

    function check_exclusions() public {
        run(abi.encodeCall(this.exclusions, ()));
    }

    function exclusions() external returns (uint256) {
        init(2);
        t.mint(A, 2);
        t.mint(m, 1);
        t.mint(address(this), 2);
        t.mint(Z, 1);
        t.mint(address(0x2001), 1);
        t.mint(address(0x2002), 1);
        t.mint(address(l), 1);
        t.mint(address(t), 1);
        vm.warp(124 hours);
        assert(l.effectiveEligibleShares() == 2);
        t.authorizeProtocolTransfer(address(this), B, 2);
        assert(t.transfer(B, 2));
        l.accrueReserved(X, 6);
        assert(l.earned(A, X) == 6 && l.earned(B, X) == 0);
        vm.warp(148 hours);
        assert(l.effectiveEligibleShares() == 4);
        l.accrueReserved(X, 4);
        assert(l.takeReward(B, X) == 2 && l.takeReward(A, X) == 8);
        return 42;
    }

    function check_capacity(bool wide) public {
        run(abi.encodeCall(this.capacity, (wide)));
    }

    function capacity(bool wide) external returns (uint256) {
        init(2);
        uint256 q = wide ? 1e27 : 1;
        uint256 v = wide ? uint256(1) << 190 : type(uint256).max / 1e27;
        t.mint(A, q);
        vm.warp(124 hours);
        assert(l.canAccrueReserved(X, v));
        l.accrueReserved(X, v);
        if (!wide) assert(!l.canAccrueReserved(X, 1));
        t.burn(A, q);
        assert(l.takeReward(A, X) == v && l.treasuryDust(X) == 0);
        return 42;
    }

    function check_ring() public {
        run(abi.encodeCall(this.ring, ()));
    }

    function ring() external returns (uint256) {
        init(2);
        for (uint256 i; i < 25; i++) {
            vm.warp(100 hours + 1 + i * 1 hours);
            t.mint(address(uint160(0x3000 + i)), 1);
        }
        assert(l.effectiveEligibleShares() == 0);
        vm.warp(125 hours);
        l.accrueReserved(X, 3);
        vm.warp(500 hours);
        assert(l.effectiveEligibleShares() == 25);
        l.accrueReserved(X, 25);
        for (uint256 i; i < 25; i++) {
            assert(l.takeReward(address(uint160(0x3000 + i)), X) == (i == 0 ? 4 : 1));
        }
        return 42;
    }

    function check_maxBook() public {
        run(abi.encodeCall(this.maxBook, ()));
    }

    function maxBook() external returns (uint256) {
        init(16);
        t.mint(A, 4);
        vm.warp(124 hours);
        for (uint256 i; i < 16; i++) {
            l.accrueReserved(address(uint160(0x1000 + i)), i + 1);
        }
        l.accrueReserved(address(t), 21);
        t.burn(A, 4);
        for (uint256 i; i < 16; i++) {
            assert(l.takeReward(A, address(uint160(0x1000 + i))) == i + 1);
        }
        assert(l.takeReward(A, address(t)) == 21);
        return 42;
    }

    function test_topuptrue() public {
        check_topup(true);
    }

    function test_topupfalse() public {
        check_topup(false);
    }

    function test_restarttrue() public {
        check_restart(true);
    }

    function test_restartfalse() public {
        check_restart(false);
    }

    function test_sellBuytrue() public {
        check_sellBuy(true);
    }

    function test_sellBuyfalse() public {
        check_sellBuy(false);
    }

    function test_exclusions() public {
        check_exclusions();
    }

    function test_capacitytrue() public {
        check_capacity(true);
    }

    function test_capacityfalse() public {
        check_capacity(false);
    }

    function test_ring() public {
        check_ring();
    }

    function test_maxBook() public {
        check_maxBook();
    }
}
