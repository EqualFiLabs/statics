import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from packed_amounts import pack_amounts, pack_amounts_hex, unpack_amounts


class PackedAmountsTest(unittest.TestCase):
    def test_golden_vectors(self):
        cases = (
            ([0, 0], "010000"),
            ([255, 0, 1], "01ff0001"),
            ([255, 0, 256], "0200ff00000100"),
            ([0] * 16, "0100000000000000000000000000000000"),
            ([0, (1 << 256) - 1, 258],
             "200000000000000000000000000000000000000000000000000000000000000000"
             "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
             "0000000000000000000000000000000000000000000000000000000000000102"),
        )
        for amounts, encoded in cases:
            with self.subTest(amounts=amounts):
                self.assertEqual(pack_amounts(amounts), bytes.fromhex(encoded))
                self.assertEqual(pack_amounts_hex(amounts), "0x" + encoded)
                self.assertEqual(unpack_amounts(bytes.fromhex(encoded), len(amounts)), tuple(amounts))

    def test_invalid_vectors_fail_before_abi_encoding(self):
        for amounts in ([], [0] * 17, [-1, 0], [1 << 256], [1.5], [True], ["1"]):
            with self.subTest(amounts=amounts), self.assertRaises(ValueError):
                pack_amounts(amounts)

    def test_decoder_rejects_noncanonical_route_limits(self):
        for encoded, count in (
            ("", 2), ("0100", 2), ("01000001", 2), ("0200000001", 2),
            ("000000", 2), ("210001", 2), ("01", 0), ("01" + "00" * 17, 17),
        ):
            with self.subTest(encoded=encoded, count=count), self.assertRaises(ValueError):
                unpack_amounts(bytes.fromhex(encoded), count)

    def test_cast_quote_and_calldata_round_trip(self):
        quote = "0x" + "".join(f"{word:064x}" for word in (32, 3, 255, 0, 256))
        decoded = subprocess.check_output(
            ["cast", "decode-abi", "--json", "quoteMint()(uint256[])", quote], text=True
        )
        amounts = json.loads(decoded)["data"][0]
        encoded = subprocess.check_output(
            ["cast", "calldata", "mint(uint256,uint256,address,bytes)", "7", "128", "0x" + "11" * 20,
             pack_amounts_hex(map(int, amounts))], text=True
        ).strip()
        self.assertEqual(encoded[:10], "0x5ca5933a")
        self.assertEqual(encoded[-64:], "0200ff00000100" + "00" * 25)
        self.assertEqual(int(encoded[-128:-64], 16), 7)

    def test_sixteen_constituent_mint_calldata_sizes(self):
        receiver = "0x" + "11" * 20
        common = ["7", str(10**18), receiver]

        def calldata_size(signature, amounts):
            encoded = subprocess.check_output(
                ["cast", "calldata", signature, *common, amounts], text=True
            ).strip()
            return len(bytes.fromhex(encoded.removeprefix("0x")))

        amounts = [10**18] * 16
        packed_signature = "mint(uint256,uint256,address,bytes)"
        self.assertEqual(calldata_size(packed_signature, pack_amounts_hex(amounts)), 324)
        self.assertEqual(calldata_size("mint(uint256,uint256,address,uint256[])", str(amounts)), 676)
        self.assertEqual(calldata_size(packed_signature, pack_amounts_hex([(1 << 256) - 1] * 16)), 708)


if __name__ == "__main__":
    unittest.main()
