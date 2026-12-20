import importlib.util
import json
import io
import sys
import subprocess
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("public_hook_release", Path(__file__).with_name("release.py"))
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)


class PreDeploymentGateTest(unittest.TestCase):
    def test_pins_require_an_explicit_hash_and_a_distinct_recent_snapshot(self):
        from phase_two_pin import BLOCK_ENV, HASH_ENV, RECENT_PIN, fork_pin, historical_pin
        self.assertEqual(fork_pin({}), historical_pin())
        self.assertEqual(fork_pin({BLOCK_ENV: str(RECENT_PIN[0]), HASH_ENV: RECENT_PIN[1]}), RECENT_PIN)
        for env in ({BLOCK_ENV: str(RECENT_PIN[0])}, {HASH_ENV: RECENT_PIN[1]},
                    {BLOCK_ENV: str(RECENT_PIN[0]), HASH_ENV: "0x12"},
                    {BLOCK_ENV: str(historical_pin()[0]), HASH_ENV: RECENT_PIN[1]}):
            with self.assertRaises(ValueError):
                fork_pin(env)

    def test_combined_foundry_gate_rejects_missing_and_skipped_cases(self):
        for suite, names in r.COMBINED_FORK_SUITES.items():
            tests = {name + "()": {"status": "Success"} for name in names}
            passing = {suite: {"test_results": tests}}
            self.assertEqual(r.check_combined_test_results(passing, suite, names), sorted(tests))
            first = next(iter(tests))
            for status in ("Skipped", "Failure"):
                failed = {**tests, first: {"status": status}}
                with self.assertRaisesRegex(ValueError, "failed or skipped"):
                    r.check_combined_test_results({suite: {"test_results": failed}}, suite, names)
            incomplete = {key: item for key, item in tests.items() if key != first}
            with self.assertRaisesRegex(ValueError, "missing"):
                r.check_combined_test_results({suite: {"test_results": incomplete}}, suite, names)
            with self.assertRaisesRegex(ValueError, "suite did not execute"):
                r.check_combined_test_results({}, suite, names)

    def test_upgrade_evidence_binds_a_checksum_address_and_the_clean_retry(self):
        from copy import deepcopy
        from phase_two_runtime import ZERO, selector
        diamond, weth, pool = "0x" + "aB" * 20, "0x" + "03" * 20, "0x" + "04" * 32
        cut_selector = selector("diamondCut((address,uint8,bytes4[])[],address,bytes)")
        candidate = dict(diamond=diamond, weth=weth, generalHook="0x" + "05" * 20, generalHookV2="0x" + "06" * 20,
                         basketHook="0x" + "07" * 20, conversionFacet="0x" + "08" * 20)
        fixture = {"legacyPools": [{"poolId": pool}]}
        before = dict(phaseWord="0x01", safeNonce=5, conversionFacet=ZERO, poolCreationFee=10,
                      pools={pool: [pool, [ZERO, weth]]}, hooks={
                          role: dict(address=candidate[role], rates=[0, 0], basketAllocation=[0, 0, 0, 0],
                                     generalAllocation=[] if role == "basketHook" else [0, 0, 0],
                                     pools={pool: dict(registration=[ZERO, weth, 0, ZERO, role == "generalHook"])},
                                     books={currency: dict(pending=0, liability=0, claims=0) for currency in (ZERO, weth)})
                          for role in ("generalHook", "generalHookV2", "basketHook")})
        after = dict(deepcopy(before), phaseWord="0x02", safeNonce=6, poolCreationFee=0,
                     conversionFacet=candidate["conversionFacet"])
        cases = {"upgrade-cut": dict(to=diamond.lower(), selector=cut_selector, status="0x1", transactionHash="0x10"),
                 "upgrade-late-rollback": dict(status="0x0", requiredState=["upgradeHooks"], stateFile="state.json",
                                               requiredCalls=[dict(to=diamond, selector=cut_selector)])}
        snapshot = dict(topology=dict(fee=10), upgradeHooks=before)
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            r.save(run / "state.json", dict(before=snapshot, after=snapshot))
            transition = dict(before=before, after=after, cutTransactionHash="0x10")
            r.save(run / "combined-upgrade-state.json", transition)
            self.assertEqual(r.check_upgrade_evidence(run, cases, candidate, fixture), r.sha(r.canonical(transition)))
            cases["upgrade-late-rollback"]["requiredCalls"][0]["to"] = weth
            with self.assertRaisesRegex(ValueError, "never reached"):
                r.check_upgrade_evidence(run, cases, candidate, fixture)

    def test_multi_pool_funding_requires_exact_sources_and_custody(self):
        from copy import deepcopy
        from phase_two_runtime import REWARD_SWAPS, ZERO, keccak, validate_reward_funding
        address = lambda number: f"0x{number:040x}"
        word = lambda number: f"{number:064x}"
        diamond, weth = address(1), address(2)
        candidate = dict(diamond=diamond, generalHookV2=address(3), basketHook=address(4))
        amounts = {"generalFirst": 20, "generalSecond": 30, "basket": 40}
        pool_ids = {name: "0x" + word(index) for index, name in enumerate(amounts, 1)}
        def event(emitter, signature, indexed, values):
            return dict(address=emitter, topics=["0x" + keccak(signature.encode()).hex(),
                *("0x" + word(int(value, 16)) for value in indexed)], data="0x" + "".join(map(word, values)))

        source_receipts = {case: {"logs": []} for cases in REWARD_SWAPS.values() for case in cases}
        for name, amount in amounts.items():
            basket = name == "basket"
            hook = candidate["basketHook" if basket else "generalHookV2"]
            signature = "SwapLegFeeAccrued(bytes32,address,bool," + ",".join(["uint256"] * 7) + ")"
            source_receipts[REWARD_SWAPS[name][0]]["logs"].append(
                event(hook, signature, [pool_ids[name], weth if basket else ZERO, "0x01"],
                      [1000, 100, 0, 0, amount, 0, 100 - amount]))
        tx_hash = "0x" + word(100)
        funded = [(10, 90), (20, 70), (30, 40), (40, 0)]
        receipt = dict(transactionHash=tx_hash, logs=[
            *(event(diamond, "SwapRewardFunded(address,uint256,uint256)", [weth], values) for values in funded),
            *(event(diamond, "NativeRevenueWrappedToWeth(address,uint256)", [weth], [amount]) for amount in (10, 20, 30)),
        ])
        source_books = {"legacyNative": 10, "legacyWeth": 0, "generalNative": 50, "basketWeth": 40}
        before = dict(unfunded=100, balance=0, globalReserve=0, feeReserve=0, nativeBalance=13,
                      rewardBook=[1, 2, 3], positionRewards=[4],
                      sources={name: dict(pending=amount, liability=amount + 7, claims=amount + 7)
                               for name, amount in source_books.items()})
        after = dict(before, unfunded=0, balance=100, globalReserve=100, feeReserve=100,
                     sources={name: dict(pending=0, liability=7, claims=7) for name in source_books})
        evidence = dict(diamond=diamond, weth=weth, poolIds=pool_ids, before=before, after=after, transactionHash=tx_hash)
        result = validate_reward_funding(evidence, receipt, source_receipts, candidate)
        self.assertEqual(result, dict(amounts, legacyNative=10, legacyWeth=0, funded=100))
        corrupt = deepcopy(evidence)
        corrupt["after"]["sources"]["basketWeth"]["claims"] += 1
        with self.assertRaisesRegex(ValueError, "claims do not reconcile"):
            validate_reward_funding(corrupt, receipt, source_receipts, candidate)
        corrupt = deepcopy(evidence)
        corrupt["after"]["feeReserve"] -= 1
        with self.assertRaisesRegex(ValueError, "delta drift"):
            validate_reward_funding(corrupt, receipt, source_receipts, candidate)
        corrupt = deepcopy(receipt)
        corrupt["logs"][1], corrupt["logs"][2] = corrupt["logs"][2], corrupt["logs"][1]
        with self.assertRaisesRegex(ValueError, "source order"):
            validate_reward_funding(evidence, corrupt, source_receipts, candidate)

    @patch.object(r, "check_impaired_reward_evidence")
    def test_impaired_evidence_rejects_calls_or_weakened_frozen_state(self, reward_check):
        helpers = r.ROOT / "scripts/phase-one-rehearsal/helpers"
        sys.path.insert(0, str(helpers))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            failures = ("impaired-owner", "impaired-mint-blocked", "impaired-ordinary-blocked",
                        "impaired-minimum", "impaired-locked", "impaired-reward-unauthorized", "impaired-reward-frozen")
            successes = ("impaired-repay", "impaired-wallet-exit", "impaired-final-wallet-exit",
                         "impaired-reward-claim", "impaired-reward-replay", "impaired-reward-dust")
            requirements = {name: dict(status="0x0", requiredState=["impairment"]) for name in failures}
            requirements.update({name: dict(status="0x1") for name in successes})
            rows = [dict(case=name, traceFile="trace.json", stateFile="state.json", callPath=[]) for name in requirements]
            (root / "case-evidence.jsonl").write_text("\n".join(map(json.dumps, rows)))
            state = dict(before=dict(impairment=dict(asset="0x" + "a" * 40, flagged=True, frozen=True)))
            r.save(root / "state.json", state)
            r.save(root / "trace.json", dict(to="0x" + "b" * 40, output="0x" + "00" * 32))
            r.check_impairment_evidence(root, requirements)
            r.save(root / "trace.json", dict(to="0x" + "b" * 40, calls=[dict(type="STATICCALL", to=state["before"]["impairment"]["asset"])]))
            with self.assertRaisesRegex(ValueError, "impaired asset called"):
                r.check_impairment_evidence(root, requirements)
            r.save(root / "trace.json", {})
            state["before"]["impairment"]["frozen"] = False
            r.save(root / "state.json", state)
            with self.assertRaisesRegex(ValueError, "not impaired and frozen"):
                r.check_impairment_evidence(root, requirements)
            requirements["impaired-locked"]["requiredState"] = []
            with self.assertRaisesRegex(ValueError, "rollback evidence weakened"):
                r.check_impairment_evidence(root, requirements)

    def test_impaired_reward_gate_requires_bound_payout_and_preserved_frozen_credit(self):
        sys.path.insert(0, str(r.ROOT / "scripts/phase-one-rehearsal/helpers"))
        from phase_two_runtime import data
        from copy import deepcopy
        address = lambda x: "0x" + f"{x:040x}"
        word = lambda x: "0x" + f"{x:064x}"
        diamond, token, bad, wallet = map(address, range(1, 5))
        basket, healthy, frozen, reserve = 9, 7, 11, 12
        tx, block = word(20), word(21)
        event = dict(address=diamond, topics=[r.keccak(b"BasketHolderRewardClaimed(uint256,address,address,uint256)"),
                     word(basket), word(int(token, 16)), word(int(wallet, 16))], data=word(healthy))
        row = dict(to=diamond, sender=wallet, calldata=data("claimBasketHolderReward(uint256,address)", basket, token),
                   receiptFile="receipt.json", traceFile="trace.json", callPath=[])
        receipt = dict(transactionHash=tx, blockHash=block, blockNumber="0x2", logs=[event])
        frozen_earned = data("basketHolderEarned(uint256,address,address)", basket, wallet, bad)
        frozen_reserve = data("basketHolderRewardReserve(uint256,address)", basket, bad)
        healthy_earned = data("basketHolderEarned(uint256,address,address)", basket, wallet, token)
        views = [dict(blockHash=block if current else word(19), blockNumber="0x2" if current else "0x1",
                      to=diamond, request=dict(data=payload), result=word(amount))
                 for payload, amount in ((frozen_earned, frozen), (frozen_reserve, reserve))
                 for current in (True, False)]
        views.append(dict(blockHash=block, blockNumber="0x2", to=diamond,
                          request=dict(data=healthy_earned), result=word(0)))
        evidence = dict(transactionHash=tx, blockHash=block, basket=basket, wallet=wallet,
                        rewardToken=token, healthyCredit=healthy, frozenCredit=frozen, frozenReserve=reserve)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def write(observed_receipt=receipt, observed_evidence=evidence, observed_views=views, observed_output=word(healthy)):
                r.save(root / "receipt.json", observed_receipt)
                r.save(root / "trace.json", dict(output=observed_output))
                r.save(root / "impaired-reward-claim.json", observed_evidence)
                (root / "observed-views.jsonl").write_text("\n".join(map(json.dumps, observed_views)))

            def check():
                r.check_impaired_reward_evidence(root, {"impaired-reward-claim": row}, bad)

            write()
            check()
            altered = deepcopy(receipt)
            altered["logs"][0]["data"] = word(0)
            write(observed_receipt=altered)
            with self.assertRaisesRegex(ValueError, "event missing"):
                check()
            write(observed_evidence={**evidence, "transactionHash": word(99)})
            with self.assertRaisesRegex(ValueError, "receipt binding"):
                check()
            for index in range(len(views)):
                write(observed_views=[v for i, v in enumerate(views) if i != index])
                with self.assertRaisesRegex(ValueError, "observation"):
                    check()
            write(observed_output=word(frozen))
            with self.assertRaisesRegex(ValueError, "return differs"):
                check()

    def test_child_diagnostics_never_persist_private_rpc_identity(self):
        endpoint = "https://private-example.invalid/secret-path"
        environment = {**os.environ, "ROBINHOOD_MAINNET": endpoint}
        output = io.StringIO()
        program = ("import os,sys; from urllib.parse import urlsplit; "
                   "value=os.environ['ROBINHOOD_MAINNET']; "
                   "print(value); print(urlsplit(value).hostname,file=sys.stderr); sys.exit(2)")
        with self.assertRaises(subprocess.CalledProcessError):
            r.run_logged([sys.executable, "-c", program], output, environment)
        self.assertNotIn(endpoint, output.getvalue())
        self.assertNotIn("private-example.invalid", output.getvalue())
        self.assertEqual(output.getvalue().count("<private-rpc>"), 2)

    def test_phase_two_gas_evidence_is_bound_and_has_headroom(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            fixture = json.loads((r.ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
            r.save(run / "chain-gas-policy.json", dict(chainId=4663, blockHash=fixture["blockHash"], blockNumber=fixture["block"],
                transactionGasLimit=30_000_000, blockGasLimit=30_000_000,
                observation=dict(to="0x000000000000000000000000000000000000006c", data="0x612af178",
                                 result="0x" + "".join(f"{x:064x}" for x in [7_000_000,30_000_000,30_000_000]))))
            cases = []
            gas = []
            for index, name in enumerate(sorted(r.REQUIRED_PHASE_TWO_GAS_CASES)):
                transaction = "0x" + f"{index + 1:064x}"
                block = "0x" + f"{index + 101:064x}"
                receipt_file = f"execution/{index}-receipt.json"
                block_file = f"execution/{index}-block.json"
                transaction_file = f"execution/{index}-transaction.json"
                cases.append({"case": name, "transactionHash": transaction, "blockHash": block,
                              "receiptFile": receipt_file, "blockFile": block_file, "transactionFile": transaction_file})
                target_cap = name in r.TARGET_CAP_GAS_CASES
                used = 24_000_000 if target_cap else 12_000_000
                transaction_limit = 30_000_000 if target_cap else r.ETHEREUM_TRANSACTION_GAS_LIMIT
                headroom = (transaction_limit - used) * 10_000 // transaction_limit
                gas.append({"case": name, "transactionHash": transaction, "blockHash": block,
                            "gasUsed": used, "blockGasLimit": 30_000_000,
                            "transactionGasLimit": transaction_limit, "chainTransactionGasLimit": 30_000_000,
                            "effectiveGasLimit": transaction_limit,
                            "gasHeadroomBps": headroom, "minimumHeadroomBps": 1_000})
                r.save(run / receipt_file, {"transactionHash": transaction, "blockHash": block,
                                             "gasUsed": hex(used)})
                r.save(run / block_file, {"hash": block, "gasLimit": hex(30_000_000)})
                r.save(run / transaction_file,
                       {"hash": transaction, "blockHash": block, "gas": hex(transaction_limit)})
            (run / "case-evidence.jsonl").write_text("\n".join(map(json.dumps, cases)) + "\n")
            (run / "gas-evidence.jsonl").write_text("\n".join(map(json.dumps, gas)) + "\n")
            summary = dict(gasEvidence="gas-evidence.jsonl", forkBlock=fixture["block"], forkBlockHash=fixture["blockHash"])
            self.assertEqual(r.check_gas_evidence(run, summary),
                             {"cases": len(r.REQUIRED_PHASE_TWO_GAS_CASES), "minimumObservedHeadroomBps": 2_000})

            for field, value in (("transactionGasLimit", 100_000_000), ("chainTransactionGasLimit", 100_000_000),
                                 ("effectiveGasLimit", 100_000_000)):
                broken = [dict(row) for row in gas]
                broken[0][field] = value
                (run / "gas-evidence.jsonl").write_text("\n".join(map(json.dumps, broken)) + "\n")
                with self.assertRaises(ValueError):
                    r.check_gas_evidence(run, summary)

            broken = [dict(row) for row in gas]
            broken[0]["gasUsed"] += 1
            (run / "gas-evidence.jsonl").write_text("\n".join(map(json.dumps, broken)) + "\n")
            with self.assertRaises(ValueError):
                r.check_gas_evidence(run, summary)

            broken = [dict(row) for row in gas]
            broken[0]["blockGasLimit"] += 1
            broken[0]["gasHeadroomBps"] = ((broken[0]["blockGasLimit"] - broken[0]["gasUsed"]) * 10_000
                                            // broken[0]["blockGasLimit"])
            (run / "gas-evidence.jsonl").write_text("\n".join(map(json.dumps, broken)) + "\n")
            with self.assertRaises(ValueError):
                r.check_gas_evidence(run, summary)

            broken = [dict(row) for row in gas]
            broken[0]["transactionHash"] = "0x" + "ff" * 32
            (run / "gas-evidence.jsonl").write_text("\n".join(map(json.dumps, broken)) + "\n")
            with self.assertRaises(ValueError):
                r.check_gas_evidence(run, summary)

    def test_relative_rehearsal_pointer_is_anchored_to_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifacts = root / "artifacts/phase-two-rehearsal"
            artifacts.mkdir(parents=True)
            current = artifacts / "current.env"
            current.write_text("RUN_DIR=artifacts/phase-two-rehearsal/fresh\n")
            with patch.object(r, "ROOT", root):
                self.assertEqual(r.rehearsal_run_path(current, artifacts), artifacts / "fresh")
                current.write_text("RUN_DIR=../other-run\n")
                with self.assertRaises(ValueError):
                    r.rehearsal_run_path(current, artifacts)

    def test_metadata_none_and_truncated_trailers_fail(self):
        trailer = bytes.fromhex("a2646970667358221220") + bytes(32) + bytes.fromhex("64736f6c6343000821")
        self.assertEqual(len(trailer), 51)
        self.assertTrue(r.metadata_ipfs(b"code" + trailer + b"\x003"))
        self.assertFalse(r.metadata_ipfs(b"code" + bytes.fromhex("a164736f6c6343000821000a")))
        self.assertFalse(r.metadata_ipfs(b"code" + trailer + b"\x004"))

    def test_factory_creation_may_append_auxiliary_code_after_own_runtime(self):
        trailer = bytes.fromhex("a2646970667358221220") + bytes(32) + bytes.fromhex("64736f6c6343000821")
        runtime = b"runtime" + trailer + b"\x003"
        creation = b"constructor" + runtime + b"auxiliary code"
        settings = {"metadata": {"bytecodeHash": "ipfs"}}
        r.enforce_ipfs_metadata(settings, creation, runtime)
        for altered in ({"metadata": {"bytecodeHash": "none"}},
                        {"metadata": {"bytecodeHash": "ipfs", "appendCBOR": False}}, {}):
            with self.assertRaises(ValueError): r.enforce_ipfs_metadata(altered, creation, runtime)
        with self.assertRaises(ValueError): r.enforce_ipfs_metadata(settings, b"wrong payload", runtime)

    def test_factory_runtime_must_embed_exact_token_creation_code(self):
        token = b"token creation with exact metadata"
        r.enforce_embedded_token(b"factory" + token + b"trailer", token)
        for runtime, creation in ((b"factory", token), (b"factory" + token, token + b"drift"),
                                  (b"factory", b"")):
            with self.assertRaises(ValueError):
                r.enforce_embedded_token(runtime, creation)

    def test_factory_and_deployer_embed_the_exact_nested_wallet_creation_code(self):
        ledger = b"reward ledger metadata and creation"
        deployer_runtime = b"runtime" + ledger
        deployer = b"create" + deployer_runtime
        factory = b"factory" + deployer
        r.enforce_embedded_wallet_rewards(factory, deployer, deployer_runtime, ledger)
        for replacement in ((b"wrong factory", deployer, deployer_runtime, ledger),
                            (factory, deployer, b"wrong runtime", ledger),
                            (factory, b"", deployer_runtime, ledger),
                            (factory, deployer, deployer_runtime, b"")):
            with self.assertRaises(ValueError):
                r.enforce_embedded_wallet_rewards(*replacement)

    def test_wallet_release_binds_nested_immutable_roles_and_reward_terms(self):
        address = lambda n: "0x" + f"{n:040x}"
        diamond, manager, factory, deployer, token, asset = map(address, range(1, 7))
        zeroes = "[" + ",".join([address(0)] * 3) + "]"
        assets = "[" + asset + "]"
        enc = lambda sig, *args: subprocess.check_output(["cast", "abi-encode", sig, *args], text=True).strip()
        interface = "f(bytes32,uint256,uint256,uint8,address,address,address[],address[3])"
        terms = enc(interface, r.keccak(b"statics.basket.wallet-rewards.v1"), "86400", "3600", "25",
                    diamond, manager, assets, zeroes)
        ctor = enc("f(address,address,address,address[],address[3])", diamond, manager, token, assets, zeroes)
        factory_args = enc("f(address,address)", diamond, manager)
        ledger_code = b"ledger creation"
        deployer_code = b"deployer creation" + ledger_code
        factory_code = b"factory creation" + deployer_code
        token_code = b"token creation"
        roles = {
            "StaticsBasketTokenFactory": (factory_code, factory, factory_args,
                 dict(staticsDiamond=diamond, poolManager=manager, rewardLedgerDeployer=deployer,
                      tokenCreationCodeHash=r.keccak(token_code))),
            "StaticsBasketRewardLedgerDeployer": (deployer_code, deployer, factory_args,
                 dict(protocol=diamond, poolManager=manager, tokenFactory=factory)),
            "StaticsBasketRewardLedger": (ledger_code, address(7), ctor,
                 dict(protocol=diamond, poolManager=manager, basketToken=token, rewardTermsHash=r.keccak(r.hexbytes(terms)))),
            "StaticsBasketToken": (token_code, token, "0x", {}),
        }
        frozen, checked = {}, {}
        for name, (code, deployed, args, values) in roles.items():
            frozen[name] = {"bytecode": {"object": code.hex()},
                            "immutableNames": {str(i): k for i, k in enumerate(values)}}
            checked[name] = dict(address=deployed, constructorArgs=args, runtime=code.hex(),
                                 immutableValues={str(i): "0x" + v[2:].zfill(64)
                                                  for i, v in enumerate(values.values())})
        r._check_wallet_reward_deployments(frozen, checked, diamond)
        checked["StaticsBasketRewardLedger"]["constructorArgs"] = enc(
            "f(address,address,address,address[],address[3])", diamond, manager, address(8), assets, zeroes)
        with self.assertRaisesRegex(ValueError, "constructor differs"):
            r._check_wallet_reward_deployments(frozen, checked, diamond)

    def test_immutable_ranges_cannot_mask_cbor_metadata(self):
        trailer = bytes.fromhex("a2646970667358221220") + bytes(32) + bytes.fromhex("64736f6c6343000821")
        runtime = b"example runtime" + trailer + b"\x003"
        artifact = {"deployedBytecode": {"object": runtime.hex(), "immutableReferences": {
            "51": [{"start": len(b"example runtime") + 15, "length": 32}]}}}
        with self.assertRaisesRegex(ValueError, "immutable reference"):
            r.check_runtime(artifact, runtime)

    def test_creation_runtime_metadata_and_immutable_drift_fail(self):
        artifact = {"bytecode": {"object": "0x6000"},
                    "deployedBytecode": {"object": "0x6001", "immutableReferences": {}}, "rawMetadata": "exact"}
        compiled = {"evm": {"bytecode": {"object": "6000"},
                           "deployedBytecode": {"object": "6001", "immutableReferences": {}}}, "metadata": "exact"}
        r.enforce_reproduction(artifact, compiled)
        for field in ("creation", "runtime", "metadata", "immutables"):
            changed = json.loads(json.dumps(compiled))
            if field == "creation": changed["evm"]["bytecode"]["object"] = "6002"
            elif field == "runtime": changed["evm"]["deployedBytecode"]["object"] = "6002"
            elif field == "metadata": changed["metadata"] = "different"
            else: changed["evm"]["deployedBytecode"]["immutableReferences"] = {"1": [{"start": 0, "length": 1}]}
            with self.assertRaises(ValueError): r.enforce_reproduction(artifact, changed)

    def test_runtime_checks_metadata_and_repeated_immutable_values(self):
        artifact = {"deployedBytecode": {"object": "0xaa0000bb0000cc",
                    "immutableReferences": {"7": [{"start": 1, "length": 2}, {"start": 4, "length": 2}]}}}
        self.assertEqual(r.check_runtime(artifact, bytes.fromhex("aa1234bb1234cc")), {"7": "0x1234"})
        for bad in ("aa1234bb5678cc", "ab1234bb1234cc", "aa1234bb1234cd", "aa1234bb1234"):
            with self.subTest(runtime=bad), self.assertRaises(ValueError):
                r.check_runtime(artifact, bytes.fromhex(bad))

    def test_dry_run_requires_same_commit_chain_and_complete_deployments(self):
        fixture = json.loads((r.ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
        report = {"completed": True, "kind": "local-fork-simulation", "sourceCommit": "candidate", "chainId": 4663,
                  "forkBlock": 88_780_151, "contracts": {}, "diamond": fixture["diamond"],
                  "legacyGeneralHook": fixture["legacyHook"],
                  "legacyGeneralHookRuntimeKeccak": fixture["legacyHookRuntimeCodeHash"]}
        for key, value in (("completed", False), ("kind", "live"), ("sourceCommit", "old"), ("chainId", 1), ("forkBlock", 88_780_150)):
            with self.subTest(field=key), self.assertRaises(ValueError):
                r.check_dry_run({**report, key: value}, {}, Path("unused"), "candidate")
        with self.assertRaisesRegex(ValueError, "missing release deployments"):
            r.check_dry_run(report, {}, Path("unused"), "candidate")
        wrong_legacy = {**report, "legacyGeneralHookRuntimeKeccak": "0x" + "00" * 32}
        with self.assertRaisesRegex(ValueError, "deployed General V1 hook evidence drift"):
            r.check_dry_run(wrong_legacy, {}, Path("unused"), "candidate")

    def test_dry_run_binds_general_v2_to_frozen_constructor_roles(self):
        name = "StaticsSwapFeeHookV2"
        manager = "0x" + "aa" * 20
        diamond = "0x" + "22" * 20
        weth = "0x" + "ef" * 20
        legacy = "0x12" + "00" * 17 + "10ec"
        general_address = "0x34" + "00" * 17 + "10ec"
        args = subprocess.check_output(["cast", "abi-encode", "f(address,address,uint16,uint16,address)",
                                        manager, diamond, "0", "0", weth], text=True).strip()
        frozen = {name: {"immutableNames": {"0": "poolManager", "1": "staticsDiamond", "2": "weth"}}}
        general = {
            "address": general_address, "constructorArgs": args,
            "immutableValues": {str(index): "0x" + value[2:].zfill(64)
                                for index, value in enumerate((manager, diamond, weth))},
        }
        checked = {name: general,
                   "StaticsBasketHook": {"address": "0x56" + "00" * 17 + "1fec", "constructorArgs": args}}
        r._check_general_hook_v2(frozen, checked, diamond, legacy)
        with self.assertRaisesRegex(ValueError, "permissions drift"):
            r._check_general_hook_v2(frozen, checked, diamond, general_address)
        general["immutableValues"]["2"] = "0x" + "00" * 32
        with self.assertRaisesRegex(ValueError, "immutable binding differs"):
            r._check_general_hook_v2(frozen, checked, diamond, legacy)
        general["immutableValues"]["2"] = "0x" + weth[2:].zfill(64)
        seeded = subprocess.check_output(["cast", "abi-encode", "f(address,address,uint16,uint16,address)",
                                          manager, diamond, "1", "0", weth], text=True).strip()
        general["constructorArgs"] = seeded
        with self.assertRaisesRegex(ValueError, "staged constructor arguments drift"):
            r._check_general_hook_v2(frozen, checked, diamond, legacy)
        checked["StaticsBasketHook"]["constructorArgs"] = seeded
        with self.assertRaisesRegex(ValueError, "staged constructor arguments drift"):
            r._check_general_hook_v2(frozen, checked, diamond, legacy)

    def test_relative_compiler_path_executes_and_hashes_same_absolute_file(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            compiler = Path(directory) / "solc"
            compiler.write_text("test compiler")
            relative = "./" + str(compiler.relative_to(Path.cwd()))
            with patch.dict(os.environ, {"STATICS_SOLC": relative}), patch.object(r.subprocess, "check_output") as version:
                version.return_value = "Version: 0.8.33+commit.64118f21.Linux.g++"
                self.assertEqual(r.pinned_compiler(), compiler.resolve())
                self.assertEqual(version.call_args.args[0], [str(compiler.resolve()), "--version"])

    def test_filtered_failed_or_skipped_lifecycle_tests_cannot_pass_gate(self):
        names = ("testPinnedCutPreservesAllSixPoolsAndCreatesConnectedRestrictedBasket()",
                 "testPreUpgradeStakeAndBothManagedPositionsRemainLiveAcrossTheCut()",
                 "testApprovedDistributorTransfersPreserveSettlementAfterUpgrade()")
        key = "test/deployment/ImmutablePublicHookUpgradeFork.t.sol:ImmutablePublicHookUpgradeForkTest"
        tests = {name: {"status": "Success"} for name in names}
        r.check_test_results({key: {"test_results": tests}})
        for name in names:
            for status in ("Failure", "Skipped", None):
                altered = json.loads(json.dumps(tests))
                if status is None: del altered[name]
                else: altered[name]["status"] = status
                with self.subTest(name=name, status=status), self.assertRaises(ValueError):
                    r.check_test_results({key: {"test_results": altered}})
        with self.assertRaises(ValueError): r.check_test_results({})

    def test_dry_run_uses_only_the_isolated_release_artifacts_and_cache(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory)
            destination = root / "release"
            destination.mkdir()

            def run(command, log, environment):
                self.assertEqual(command[command.index("--out") + 1], str(destination / "build/out"))
                self.assertEqual(command[command.index("--cache-path") + 1], str(destination / "build/cache"))
                self.assertEqual(r.ROOT, root)
                report = Path(environment["STATICS_PUBLIC_HOOK_REPORT"])
                r.save(report, {"kind": "local-fork-simulation", "forkBlock": 88_780_151})
                r.save(destination / "dry-run-tests.json", {})

            with (patch.object(r, "ROOT", root),
                  patch.dict(os.environ, {"ROBINHOOD_MAINNET": "configured"}),
                  patch.object(r, "run_logged", side_effect=run) as execution,
                  patch.object(r, "check_test_results") as tests,
                  patch.object(r, "check_dry_run", return_value={"facetCount": 50, "selectorCount": 353}) as checks):
                result = r.simulate(destination, {}, "candidate")
                execution.assert_called_once()
                tests.assert_called_once_with({})
                checks.assert_called_once()
                self.assertEqual(result["facetCount"], 50)


if __name__ == "__main__":
    unittest.main()
