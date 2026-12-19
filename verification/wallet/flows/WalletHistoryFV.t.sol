// SPDX-License-Identifier: BUSL-1.1
pragma solidity 0.8.33;
import {Test} from "forge-std/Test.sol";
import {StaticsBasketToken as Token} from "../../src/tokens/StaticsBasketToken.sol";
import {StaticsBasketRewardLedger as Ledger} from "../../src/tokens/StaticsBasketRewardLedger.sol";
import {IPoolManager} from "@uniswap/v4-core/src/interfaces/IPoolManager.sol";

contract WalletHistoryFV is Test {
    uint256 constant R = 1e27;
    Token t;
    Ledger l;

    struct Wallet {
        uint256 mature;
        uint256 pending;
        uint256 start;
        uint256 due;
        uint256[3] entitlement;
    }

    struct Book {
        uint256 funded;
        uint256 paid;
        uint256 swept;
        uint256 dust;
        uint256 carry;
        uint256 lost;
        uint256 index;
    }
    Wallet[5] ws;
    Book[3] bs;
    address[3] assets;
    uint256 eligible;
    uint256 clock;

    function addrOf(uint256 i) internal pure returns (address) {
        return address(uint160(0xA000 + i));
    }

    function isBasketDistributor(uint256, address) external pure returns (bool) {
        return true;
    }

    function basketStatus(uint256) external pure returns (uint8) {
        return 0;
    }

    function setUp() public {
        clock = 100 hours;
        vm.warp(clock);
        address manager = address(0x7231);
        t = new Token("Basket", "B", address(this), 1, IPoolManager(manager));
        address[] memory legs = new address[](2);
        legs[0] = address(0x1001);
        legs[1] = address(0x1002);
        assets = [legs[0], legs[1], address(t)];
        address[3] memory excluded;
        l = new Ledger(address(this), manager, address(t), legs, excluded);
        t.bindRewardLedger(l, l.rewardTermsHash());
    }

    function flush() internal {
        for (uint256 a; a < 3; ++a) {
            Book storage b = bs[a];
            b.dust += b.carry / R;
            b.lost += b.carry % R;
            b.carry = 0;
        }
    }

    function advance(uint256 gap) internal {
        clock += gap;
        vm.warp(clock);
        uint256 matured;
        for (uint256 i; i < 5; ++i) {
            Wallet storage w = ws[i];
            if (w.pending > 0 && clock >= w.due) {
                matured += w.pending;
                w.mature += w.pending;
                w.start = 0;
                w.due = 0;
                w.pending = 0;
            }
        }
        if (matured != 0) {
            flush();
            eligible += matured;
        }
        assertEq(l.effectiveEligibleShares(), eligible, "pre-roll weight");
    }

    function credit(uint256 i, uint256 q) internal {
        Wallet storage w = ws[i];
        uint256 age = clock - w.start;
        if (age > 86400) age = 86400;
        w.start = clock - w.pending * age / (w.pending + q);
        w.pending += q;
        w.due = ((w.start + 89999) / 3600) * 3600;
    }

    function debit(uint256 i, uint256 q) internal {
        Wallet storage w = ws[i];
        if (q < w.pending) {
            w.pending -= q;
            return;
        }
        q -= w.pending;
        w.pending = 0;
        w.start = 0;
        w.due = 0;
        if (q == 0) return;
        flush();
        w.mature -= q;
        eligible -= q;
        if (eligible != 0) return;
        for (uint256 a; a < 3; ++a) {
            Book storage b = bs[a];
            uint256 scrap = b.lost;
            for (uint256 j; j < 5; ++j) {
                uint256 frac = ws[j].entitlement[a] % R;
                scrap += frac;
                ws[j].entitlement[a] -= frac;
            }
            assertEq(scrap % R, 0, "nonintegral closed period");
            b.dust += scrap / R;
            b.lost = 0;
        }
    }

    function fund(uint256 a, uint256 q) internal {
        Book storage b = bs[a];
        assertTrue(l.canAccrueReserved(assets[a], q));
        l.accrueReserved(assets[a], q);
        uint256 raw = q * R + b.carry;
        b.funded += q;
        uint256 d = raw / eligible;
        b.carry = raw % eligible;
        b.index += d;
        for (uint256 i; i < 5; ++i) {
            ws[i].entitlement[a] += d * ws[i].mature;
        }
    }

    function claim(uint256 i, uint256 a) internal {
        uint256 due = ws[i].entitlement[a] / R;
        assertEq(l.takeReward(addrOf(i), assets[a]), due, "claim");
        bs[a].paid += due;
        ws[i].entitlement[a] %= R;
        assertEq(l.takeReward(addrOf(i), assets[a]), 0, "second claim");
    }

    function sweep(uint256 a) internal {
        Book storage b = bs[a];
        assertEq(l.takeTreasuryDust(assets[a]), b.dust, "dust");
        b.swept += b.dust;
        b.dust = 0;
    }

    function audit() internal view {
        uint256 total;
        uint256[3] memory scaled;
        for (uint256 i; i < 5; ++i) {
            Wallet storage w = ws[i];
            (uint256 m, uint256 p, uint256 s, uint256 e) = l.walletEligibility(addrOf(i));
            assertEq(m, w.mature, "mature");
            assertEq(p, w.pending, "pending");
            assertEq(s, w.start, "age");
            assertEq(e, w.due, "due");
            assertEq(m + p, t.balanceOf(addrOf(i)), "balance");
            total += m + p;
            for (uint256 a; a < 3; ++a) {
                scaled[a] += w.entitlement[a];
                assertEq(l.earned(addrOf(i), assets[a]), w.entitlement[a] / R, "lazy vs eager");
            }
        }
        assertEq(total, t.totalSupply(), "total");
        assertEq(l.effectiveEligibleShares(), eligible, "eligible");
        for (uint256 a; a < 3; ++a) {
            Book storage b = bs[a];
            (uint256 index, uint256 rem, uint256 indexedAmt, uint256 assigned) = l.rewardIndexState(assets[a]);
            assertEq(index, b.index, "index");
            assertEq(rem, b.carry, "residue");
            assertLe(assigned, indexedAmt);
            assertEq(l.treasuryDust(assets[a]), b.dust, "treasury");
            assertEq((b.funded - b.paid - b.swept - b.dust) * R, scaled[a] + b.carry + b.lost, "conservation");
        }
    }

    function step(uint256 seed) internal {
        uint256 i = seed % 5;
        uint256 a = (seed >> 16) % 3;
        uint256 op = (seed >> 32) % 10;
        uint256 g = (seed >> 56) % 7;
        advance(g == 0 ? 0 : g == 1 ? 1 : g == 2 ? 3599 : g == 3 ? 86400 : g == 4 ? 48 hours : (seed >> 96) % 91000);
        uint256 balance = ws[i].mature + ws[i].pending;
        uint256 q = seed >> 128;
        if (op < 3 && eligible > 0) {
            fund(a, 1 + q % 1e15);
        } else if (op == 3) {
            claim(i, a);
        } else if (op == 4) {
            sweep(a);
        } else if (op >= 5 && op <= 8 && balance > 0) {
            uint256 value = (op == 5 || op == 7) ? balance : 1 + q % balance;
            uint256 j = (i + 1 + (seed >> 80) % 4) % 5;
            if (op < 7) {
                t.burn(addrOf(i), value);
            } else {
                vm.prank(addrOf(i));
                assert(t.transfer(addrOf(j), value));
            }
            debit(i, value);
            if (op >= 7) credit(j, value);
        } else {
            uint256 value = 1 + q % ((q & 1) == 0 ? 100 : 4 * R);
            t.mint(addrOf(i), value);
            credit(i, value);
        }
        audit();
    }

    function testFuzz_history(uint256 seed) public {
        for (uint256 k; k < 64; ++k) {
            seed = uint256(keccak256(abi.encode(seed, k)));
            step(seed);
        }
        for (uint256 i; i < 5; ++i) {
            uint256 q = t.balanceOf(addrOf(i));
            if (q > 0) {
                t.burn(addrOf(i), q);
                debit(i, q);
                audit();
            }
        }
        for (uint256 a; a < 3; ++a) {
            for (uint256 i; i < 5; ++i) {
                claim(i, a);
            }
            sweep(a);
            assertEq(bs[a].funded, bs[a].paid + bs[a].swept, "terminal");
        }
        audit();
    }
}
