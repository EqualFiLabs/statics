import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import release
import combined_bindings as bindings
from phase_two_runtime import abi, command, data, keccak, selector


def address(value):
    return f"0x{value:040x}"


def encode(signature, *args):
    return command("cast", "abi-encode", signature, *map(abi, args))


class CombinedBindingsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run = self.root / "run"
        self.run.mkdir()
        self.diamond, self.manager, self.weth = map(address, (1, 2, 3))
        self.factory, self.deployer, self.token, self.ledger = map(address, (4, 5, 6, 7))
        self.assets, self.custody = list(map(address, (8, 9))), list(map(address, (10, 11, 12)))
        self.candidate = dict(diamond=self.diamond, weth=self.weth, generalHook=address(13),
                              **dict(zip(("conversionHook", "conversionZap", "conversionRouter"), self.custody)))
        self.artifacts, self.code, self.contracts = {}, {}, {}
        self.broadcast = dict(chain=4663, pending=[], transactions=[], receipts=[])
        release.save(self.root / "deployments/robinhood-chain-4663.json",
                     dict(contracts=dict(poolManager=dict(address=self.manager))))

    def artifact(self, name, deployed, immutables, nested=b""):
        prefix = name.encode() + nested
        slots = {str(i): [dict(start=len(prefix) + i * 32, length=32)] for i in range(len(immutables))}
        runtime = prefix + bytes(32 * len(immutables))
        creation = b"create " + runtime
        self.artifacts[name] = dict(bytecode={"object": creation.hex()},
                                    deployedBytecode={"object": runtime.hex(), "immutableReferences": slots},
                                    immutableNames=dict(zip(slots, immutables)))
        self.code[deployed] = prefix + b"".join(release.hexbytes(value).rjust(32, b"\0") for value in immutables.values())
        return creation

    def broadcast_create(self, name, deployed, initcode, salt=None, children=()):
        tx_hash = hex(len(self.broadcast["transactions"]) + 1)
        to = bindings.CREATE2_DEPLOYER if salt is not None else None
        self.broadcast["transactions"].append(dict(hash=tx_hash, contractName=name, contractAddress=deployed,
            transactionType="CREATE2" if to else "CREATE", transaction=dict(to=to, input="0x" + ((salt or b"") + initcode).hex()),
            additionalContracts=list(children)))
        self.broadcast["receipts"].append(dict(status="0x1", transactionHash=tx_hash, blockHash="0x1234", to=to,
                                               contractAddress=None if to else deployed))

    def record(self, name, deployed):
        self.contracts[name] = dict(artifact=name, address=deployed,
                                    immutableValues=release.check_runtime(self.artifacts[name], self.code[deployed]))

    def stage(self):
        hook_args = release.hexbytes(encode("c(address,address,uint16,uint16,address)",
                                            self.manager, self.diamond, 0, 0, self.weth))
        for hook in (bindings.GENERAL, bindings.BASKET_HOOK):
            roles = dict(poolManager=self.manager, staticsDiamond=self.diamond, weth=self.weth)
            initcode = self.artifact(hook, hook, roles) + hook_args
            factory = b"\xff" + release.hexbytes(bindings.CREATE2_DEPLOYER)
            for i in range(2**20):
                salt = i.to_bytes(32, "big")
                deployed = "0x" + keccak(factory + salt + keccak(initcode))[-20:].hex()
                if hook == bindings.BASKET_HOOK or int(deployed, 16) & 0x3fff == 0x10ec:
                    break
            self.code[deployed] = self.code.pop(hook)
            self.broadcast_create(hook, deployed, initcode, salt=salt)
            self.record(hook, deployed)

        label = "Basket Shares"
        hashed_name, hashed_version = release.keccak(label.encode()), release.keccak(b"1")
        domain_type = release.keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
        domain = encode("d(bytes32,bytes32,bytes32,uint256,address)", domain_type, hashed_name, hashed_version, 4663, self.token)
        token_code = self.artifact(bindings.TOKEN, self.token, dict(protocol=self.diamond, poolManager=self.manager, basketId="0x02",
            _cachedDomainSeparator=release.keccak(release.hexbytes(domain)), _cachedChainId="0x1237", _cachedThis=self.token,
            _hashedName=hashed_name, _hashedVersion=hashed_version, _name="0x" + (label.encode().ljust(31, b"\0") + b"\x0d").hex(),
            _version="0x31" + "00" * 30 + "01"))
        terms = encode("c(bytes32,uint256,uint256,uint8,address,address,address[],address[3])",
                       release.keccak(b"statics.basket.wallet-rewards.v1"), 86400, 3600, 25,
                       self.diamond, self.manager, self.assets, self.custody)
        ledger_code = self.artifact(bindings.LEDGER, self.ledger, dict(protocol=self.diamond, poolManager=self.manager,
            basketToken=self.token, rewardTermsHash=release.keccak(release.hexbytes(terms))))
        deployer_code = self.artifact(bindings.DEPLOYER, self.deployer, dict(protocol=self.diamond, poolManager=self.manager,
            tokenFactory=self.factory), nested=ledger_code)
        factory_code = self.artifact(bindings.FACTORY, self.factory, dict(staticsDiamond=self.diamond, poolManager=self.manager,
            rewardLedgerDeployer=self.deployer, tokenCreationCodeHash=release.keccak(token_code)), nested=token_code + deployer_code)
        factory_args = encode("c(address,address)", self.diamond, self.manager)
        self.broadcast_create(bindings.FACTORY, self.factory, factory_code + release.hexbytes(factory_args), children=[
            dict(transactionType="CREATE", contractName=bindings.DEPLOYER, address=self.deployer,
                 initCode="0x" + deployer_code.hex() + factory_args[2:])])
        self.record(bindings.FACTORY, self.factory)

        params = (label, "BS", self.assets, [1, 2], [(0, 0)], [(0, 0)], 5, 100, 25, 9500, 500, 2592000)
        calldata = data(bindings.PREPARE, params, [(3000, 60, 2**96, 0, False)] * 2, [0, 0], 50000, 0)
        prepare_id = "0x" + "aa" * 32
        basket = "0x" + "00" * 31 + "02"
        token_word = "0x" + self.token[2:].zfill(64)
        def log(signature, emitter, topics, value):
            return dict(address=emitter, topics=[release.keccak(signature.encode()), *topics],
                        data="0x" + value[2:].zfill(64))

        actor, tx_hash, block_hash = address(14), "0x1234", "0x9876"
        self.receipt = dict(status="0x1", transactionHash=tx_hash, blockHash=block_hash, blockNumber="0x7",
            gasUsed="0x23456", to=self.diamond, **{"from": actor}, logs=[
                log("PreparedBasketTokenDeployed(bytes32,uint256,address)", self.diamond, [prepare_id, basket], self.token),
                log("BasketRewardLedgerDeployed(uint256,address,address)", self.factory, [basket, token_word], self.ledger)])
        token_args = encode("c(string,string,address,uint256,address)", label, "BS", self.diamond, 2, self.manager)
        ledger_args = encode("c(address,address,address,address[],address[3])", self.diamond, self.manager,
                             self.token, self.assets, self.custody)
        self.creations = [dict(type="CREATE", to=deployed, input="0x" + code.hex() + args[2:], output="0x" + self.code[deployed].hex())
                          for deployed, code, args in ((self.token, token_code, token_args), (self.ledger, ledger_code, ledger_args))]
        self.trace = dict(type="CALL", value="0x0", gasUsed="0x23456", to=self.diamond, **{"from": actor}, input=calldata,
            output=prepare_id + basket[2:] + token_word[2:], calls=[dict(type="CALL", to=self.factory,
                **{"from": self.diamond}, input=selector("deployBasketToken(bytes32,string,string,uint256,(address[],address[3]))"),
                calls=self.creations)])
        release.save(self.run / "transaction.json", dict(hash=tx_hash, blockHash=block_hash, blockNumber="0x7",
                                                         value="0x0", to=self.diamond, **{"from": actor}, input=calldata))
        release.save(self.run / "block.json", dict(hash=block_hash, number="0x7", transactions=[tx_hash]))
        row = dict(case="conversion-basket-prepare", transactionHash=tx_hash, blockHash=block_hash, blockNumber="0x7",
                   status="0x1", to=self.diamond, sender=actor, calldata=calldata, selector=calldata[:10], callPath=[],
                   **{key + "File": key + ".json" for key in ("receipt", "transaction", "trace", "block")})
        (self.run / "case-evidence.jsonl").write_text(json.dumps(row) + "\n")

    def check(self):
        release.save(self.root / "broadcast/DeployPhaseTwoRehearsal.s.sol/4663/runCombined-latest.json", self.broadcast)
        release.save(self.run / "trace.json", self.trace)
        release.save(self.run / "receipt.json", self.receipt)
        with patch.object(release, "ROOT", self.root):
            bindings.check_bindings(release, self.run, self.candidate, self.contracts, self.artifacts.__getitem__, self.code.__getitem__)

    def test_binds_staged_contracts_and_prepared_basket(self):
        self.stage()
        self.check()
        self.assertEqual({name: self.contracts[name]["address"] for name in (bindings.DEPLOYER, bindings.TOKEN, bindings.LEDGER)},
                         {bindings.DEPLOYER: self.deployer, bindings.TOKEN: self.token, bindings.LEDGER: self.ledger})

    def test_rejects_staged_v2_constructor_or_immutable_drift(self):
        self.stage()
        general = self.broadcast["transactions"][0]["transaction"]
        original = general["input"]
        general["input"] = original[:-66] + "01" + original[-64:]
        with self.assertRaisesRegex(ValueError, "staged hook initcode"):
            self.check()
        general["input"] = original
        self.contracts[bindings.GENERAL]["immutableValues"]["2"] = "0x" + "00" * 32
        with self.assertRaisesRegex(ValueError, "immutable binding differs"):
            self.check()

    def test_rejects_wrong_deployer_constructor_or_token_factory(self):
        self.stage()
        deployer = self.broadcast["transactions"][2]["additionalContracts"][0]
        original = deployer["initCode"]
        deployer["initCode"] = original[:-2] + "01"
        with self.assertRaisesRegex(ValueError, "reward deployer initcode"):
            self.check()
        deployer["initCode"] = original
        self.code[self.deployer] = self.code[self.deployer][:-1] + b"\x99"
        with self.assertRaisesRegex(ValueError, "immutable binding differs"):
            self.check()

    def test_rejects_zero_swapped_or_mismatched_conversion_exclusions(self):
        self.stage()
        for roles, message in (((address(0), *self.custody[1:]), "invalid conversion exclusions"),
                               ((self.custody[1], self.custody[0], self.custody[2]), "basket preparation initcode"),
                               ((address(15), *self.custody[1:]), "basket preparation initcode")):
            with self.subTest(roles=roles), self.assertRaisesRegex(ValueError, message):
                self.candidate.update(zip(("conversionHook", "conversionZap", "conversionRouter"), roles))
                self.check()

    def test_rejects_wrong_prepared_contract_runtime_or_reward_terms(self):
        self.stage()
        token = self.code[self.token]
        self.code[self.token] = token + b"\xff"
        with self.assertRaisesRegex(ValueError, "runtime differs from traced creation"):
            self.check()
        self.code[self.token] = token
        self.code[self.ledger] = self.code[self.ledger][:-1] + bytes([self.code[self.ledger][-1] ^ 1])
        self.creations[1]["output"] = "0x" + self.code[self.ledger].hex()
        with self.assertRaisesRegex(ValueError, "immutable binding differs"):
            self.check()


if __name__ == "__main__":
    unittest.main()
