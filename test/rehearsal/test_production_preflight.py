from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from test_selector_evidence import qualified_fixture
from selector_evidence import INSTALLERS
from phase_two_pin import CONVERSION_EXECUTION_STATE


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/phase-two-rehearsal/production-preflight.py"
spec = importlib.util.spec_from_file_location("production_preflight", SCRIPT)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


class ProductionPreflightInputTest(unittest.TestCase):
    def setUp(self):
        self.owner = "0x" + "11" * 20
        self.diamond = "0x" + "22" * 20
        self.initializer = "0x" + "44" * 20
        self.facet = "0x" + "55" * 20
        self.basket_hook = "0x" + "77" * 20
        self.general_hook = "0x00000000000000000000000000000000000010ec"
        self.general_hook_v2 = "0x11110000000000000000000000000000000010ec"
        self.basket_factory = "0x" + "88" * 20
        self.manager = "0x" + "99" * 20
        self.pool_manager = "0x" + "aa" * 20
        self.basket_token = "0x" + "dd" * 20
        self.general_pool_id = "0x" + "12" * 32
        self.preparation_id = "0x" + "23" * 32
        self.basket_pool_id = "0x" + "34" * 32
        self.safe = {
            "version": "1.0",
            "chainId": "4663",
            "meta": {"createdFromSafeAddress": self.owner},
            "transactions": [
                {"to": self.diamond, "value": "0", "data": "0x1f931c1c"},
            ],
        }
        self.candidate = {
            "owner": self.owner,
            "diamond": self.diamond,
            "sourceCommit": "candidate",
            "releaseId": "release",
            "bindings": {"poolManager": self.pool_manager},
            "policy": {
                "generalHook": self.general_hook,
                "weth": "0x" + "ef" * 20,
                "defaultFeeRate": [100, 200],
                "basketFeeAllocation": [1500, 3000, 3000, 2000],
                "generalFeeAllocation": [4000, 3500, 2000],
            },
            "contracts": {
                "initializer": {"address": self.initializer, "artifact": "StaticsPublicHookReleaseInit"},
                "generalHookV2": {"address": self.general_hook_v2, "artifact": "StaticsSwapFeeHookV2"},
                "basketHook": {"address": self.basket_hook, "artifact": "StaticsBasketHook"},
                "basketTokenFactory": {"address": self.basket_factory, "artifact": "StaticsBasketTokenFactory"},
                "manager": {"address": self.manager, "artifact": "StaticsLiquidityManager"},
                "facet": {"address": self.facet, "artifact": "FacetArtifact"},
            },
        }
        self.candidate["safeSha256"] = p.digest(self.safe)

    def test_zap_calldata_sizes_for_explicit_routes_and_committed_preset(self):
        from packed_amounts import pack_amounts_hex

        def address(value):
            return f"0x{value:040x}"

        quote = address(1)
        routes = [
            ([quote, address(index)], [(quote, address(index), 3000, 60, address(0))], ["0x"])
            for index in range(2, 18)
        ]
        route_type = "(address[],(address,address,uint24,int24,address)[],bytes[])[]"
        commitment = p.command("cast", "keccak", p.command("cast", "abi-encode", "paths(" + route_type + ")", p.abi(routes)))
        vector = [100_000_000] * 16
        compact = pack_amounts_hex(vector)
        common = ("0x" + "ab" * 32, 10**18, self.owner)
        old_signature = "buy(bytes32,uint256,address,(uint256,uint256,uint256[],bool," + route_type + "))"
        new_signature = "buy(bytes32,uint256,address,(uint256,uint256,bytes,bytes32," + route_type + "))"
        self.assertEqual("buy" + p.CONVERSION_ZAP_ARGS, new_signature)
        cases = (
            (old_signature, (200, 100_000_000, vector, False, routes), 9060),
            (old_signature, (200, 100_000_000, vector, True, []), 868),
            (new_signature, (200, 100_000_000, compact, "0x" + "00" * 32, routes), 8644),
            (new_signature, (200, 100_000_000, compact, commitment, []), 452),
        )
        for signature, request, length in cases:
            with self.subTest(signature=signature, length=length):
                payload = p.data(signature, *common, request)
                self.assertEqual(len(bytes.fromhex(payload[2:])), length)

    def test_default_helper_output_is_under_a_foundry_write_permission(self):
        wrapper = SCRIPT.with_name("run-production-preflight.sh")
        prefix = 'export STATICS_REHEARSAL_ARTIFACT_ROOT=${STATICS_REHEARSAL_ARTIFACT_ROOT:-"$SCRIPT_DIR/'
        assignment = next(line for line in wrapper.read_text().splitlines() if line.startswith(prefix))
        directory = (wrapper.parent / assignment.removeprefix(prefix).removesuffix('"}')).resolve()
        helper = directory / "pinned-block-run/helper.json"
        config = tomllib.loads((p.ROOT / "foundry.toml").read_text())
        write_roots = {(p.ROOT / item["path"]).resolve() for item in config["profile"]["default"]["fs_permissions"]
                       if item["access"] in ("write", "read-write")}
        self.assertIn("production-preflight", directory.parts)
        self.assertTrue(any(helper.is_relative_to(root) for root in write_roots))

    def test_safe_json_binds_cut_initializer_and_artifacts(self):
        initializer = p.data(
            "initialize(address,address,address,address,uint256,uint256)",
            self.general_hook_v2, self.basket_hook, self.basket_factory, self.manager,
            p.EXPECTED_BASKET_FEE, p.EXPECTED_FLASH_FEE_BPS,
        )
        decoded = [json.dumps({"success": True, "errors": [],
                               "data": [[[self.facet, 0, ["0x12345678"]]], self.initializer, initializer]})]
        with patch.object(p, "command", side_effect=decoded):
            transactions, routes = p.validate_safe(
                self.candidate, self.safe, {"0x12345678": "FacetArtifact"})
        self.assertEqual(transactions, self.safe["transactions"])
        self.assertEqual(routes, {"0x12345678": self.facet})

        changed = json.loads(json.dumps(self.safe))
        changed["transactions"][0]["value"] = "1"
        with self.assertRaises(ValueError):
            p.validate_safe(self.candidate, changed, {"0x12345678": "FacetArtifact"})

        wrong_facet = json.loads(json.dumps(decoded))
        wrong_facet[0] = json.dumps({"success": True, "errors": [],
                                    "data": [[[self.facet, 0, ["0x12345678"]]], self.initializer, initializer]})
        with patch.object(p, "command", side_effect=wrong_facet), self.assertRaises(ValueError):
            p.validate_safe(self.candidate, self.safe, {"0x12345678": "DifferentFacet"})

        for bad_init in (
            "0x01",
            p.data("initialize(address,address,address,uint256,uint256)",
                   self.basket_hook, self.basket_factory, self.manager,
                   p.EXPECTED_BASKET_FEE, p.EXPECTED_FLASH_FEE_BPS),
            p.data("initialize(address,address,address,address,uint256,uint256)",
                   self.general_hook, self.basket_hook, self.basket_factory, self.manager,
                   p.EXPECTED_BASKET_FEE, p.EXPECTED_FLASH_FEE_BPS),
        ):
            wrong_init = [json.dumps({"success": True, "errors": [],
                         "data": [[[self.facet, 0, ["0x12345678"]]], self.initializer, bad_init]})]
            with patch.object(p, "command", side_effect=wrong_init), self.assertRaisesRegex(ValueError, "calldata drift"):
                p.validate_safe(self.candidate, self.safe, {"0x12345678": "FacetArtifact"})

    def _smoke(self):
        selectors = {**{name: "0x12345678" for name in p.REQUIRED_SMOKE}, **p.REQUIRED_DIAMOND_SMOKE}
        entities = {
            "generalPoolId": self.general_pool_id,
            "preparationId": self.preparation_id,
            "basketPoolId": self.basket_pool_id,
            "generalHook": self.general_hook_v2, "basketHook": self.basket_hook,
            "basketId": 7,
            "basketToken": self.basket_token,
        }
        views = p.expected_smoke_views(self.candidate, entities)
        view_rows = []
        for name in sorted(p.REQUIRED_SMOKE_VIEWS):
            requirement = views[name]
            expected = requirement["expected"]
            if expected is None:
                expected = "0xabcd"
            elif expected == "positive-uint256":
                expected = p.uint_word(1)
            view_rows.append({"case": name, "to": requirement["to"],
                              "data": requirement["data"], "expected": expected})
        return {
            "format": p.SMOKE_FORMAT,
            "sourceCommit": "candidate",
            "releaseId": "release",
            "entities": entities,
            "safeBatches": [{"case": name, "transactions": [
                                {"to": self.diamond, "value": "0", "data": selectors[name]}]}
                            for name in p.REQUIRED_SMOKE_SEQUENCE],
            "transactions": [],
            "views": view_rows,
        }

    def test_smoke_requires_successful_calls_and_protocol_derived_entities_and_views(self):
        smoke = self._smoke()
        actions, entities, view_requirements = p.validate_smoke(self.candidate, smoke)
        self.assertEqual(set(actions), p.REQUIRED_SMOKE)
        self.assertEqual(entities["generalPoolId"], self.general_pool_id)
        self.assertEqual(set(view_requirements), p.REQUIRED_SMOKE_VIEWS)

        legacy_smoke = json.loads(json.dumps(smoke))
        legacy_smoke["entities"]["generalHook"] = self.general_hook
        with self.assertRaisesRegex(ValueError, "smoke hook addresses differ"):
            p.validate_smoke(self.candidate, legacy_smoke)

        missing = json.loads(json.dumps(smoke))
        missing["safeBatches"].pop()
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, missing)

        reordered = json.loads(json.dumps(smoke))
        reordered["safeBatches"][0], reordered["safeBatches"][1] = (
            reordered["safeBatches"][1], reordered["safeBatches"][0])
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, reordered)

        bundled = json.loads(json.dumps(smoke))
        bundled["safeBatches"][0]["transactions"].append(
            {"to": self.diamond, "value": "0", "data": "0x12345678"})
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, bundled)

        failed = json.loads(json.dumps(smoke))
        entry = failed["safeBatches"].pop()
        call = entry["transactions"][0]
        failed["transactions"].append({"case": entry["case"], "from": self.owner, **call,
                                       "status": "0x0", "expectedError": "0x12345678"})
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, failed)

        empty_view = json.loads(json.dumps(smoke))
        empty_view["views"][0]["expected"] = "0x"
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, empty_view)

        wrong_view = json.loads(json.dumps(smoke))
        wrong_view["views"][0]["data"] = "0x87654321"
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, wrong_view)

        self_declared = json.loads(json.dumps(smoke))
        self_declared["requirements"] = {"actions": {}, "views": {}}
        with self.assertRaises(ValueError):
            p.validate_smoke(self.candidate, self_declared)

    def test_candidate_policy_snapshot_is_complete_and_normalized(self):
        self.assertEqual(p.validate_policy(self.candidate)["generalHook"], self.candidate["policy"]["generalHook"])
        changed = json.loads(json.dumps(self.candidate))
        changed["policy"]["generalFeeAllocation"] = [4000, 3500, 1999]
        with self.assertRaises(ValueError):
            p.validate_policy(changed)

    def test_staged_hook_constructors_bind_roles_and_zero_fees(self):
        weth = self.candidate["policy"]["weth"]
        signature = "f(address,address,uint16,uint16,address)"
        args = p.command("cast", "abi-encode", signature, self.pool_manager, self.diamond, "0", "0", weth)
        roles = ("generalHookV2", "basketHook")
        for role in roles:
            self.candidate["contracts"][role]["constructorArgs"] = args
        p.validate_staged_hook_constructors(self.candidate)
        for role in roles:
            for manager, diamond, in_fee, out_fee, wrapped in (
                (self.manager, self.diamond, "0", "0", weth),
                (self.pool_manager, self.initializer, "0", "0", weth),
                (self.pool_manager, self.diamond, "1", "0", weth),
                (self.pool_manager, self.diamond, "0", "1", weth),
                (self.pool_manager, self.diamond, "0", "0", self.basket_token),
            ):
                with self.subTest(role=role, manager=manager, diamond=diamond, in_fee=in_fee, out_fee=out_fee, weth=wrapped):
                    self.candidate["contracts"][role]["constructorArgs"] = p.command(
                        "cast", "abi-encode", signature, manager, diamond, in_fee, out_fee, wrapped)
                    with self.assertRaisesRegex(ValueError, role + " staged constructor arguments drift"):
                        p.validate_staged_hook_constructors(self.candidate)
            self.candidate["contracts"][role]["constructorArgs"] = args

    def test_phase_two_switches_general_integration_and_copies_policy(self):
        self.assertNotIn("generalHook", p.ROLES)
        self.assertEqual(p.ROLES["generalHookV2"], "StaticsSwapFeeHookV2")
        preflight = p.Preflight.__new__(p.Preflight)
        preflight.candidate = self.candidate
        preflight.policy = self.candidate["policy"]
        policy = preflight.policy
        integration_hook = self.general_hook
        rates = {hook: policy["defaultFeeRate"] for hook in (self.general_hook_v2, self.basket_hook)}

        def call(target, signature, *args):
            if signature.startswith("liquidityIntegration"):
                return [self.pool_manager, integration_hook, True]
            if signature.startswith("defaultFeeRate"):
                return rates[target]
            raise AssertionError(signature)

        def scalar(target, signature, *args):
            if signature.startswith("weth"):
                return policy["weth"]
            if signature.startswith("basketFeeAllocation"):
                self.assertEqual(target, self.basket_hook)
                return policy["basketFeeAllocation"]
            if signature.startswith("generalFeeAllocation"):
                self.assertEqual(target, self.general_hook_v2)
                return policy["generalFeeAllocation"]
            raise AssertionError(signature)

        with patch.object(preflight, "call", side_effect=call), patch.object(preflight, "scalar", side_effect=scalar), \
                patch.object(preflight, "_assert_legacy_policy") as legacy_policy:
            preflight._assert_pre_cut_policy()
            with self.assertRaisesRegex(ValueError, "liquidity integration drift"):
                preflight._assert_copied_policy()
            integration_hook = self.general_hook_v2
            preflight._assert_copied_policy()
            self.assertEqual(legacy_policy.call_count, 2)
            rates[self.general_hook_v2] = [0, 0]
            with self.assertRaisesRegex(ValueError, "General V2 seeded default fee rate drift"):
                preflight._assert_copied_policy()

    def test_general_smoke_rejects_the_legacy_hook(self):
        preflight = p.Preflight.__new__(p.Preflight)
        preflight.candidate = self.candidate
        preflight.policy = self.candidate["policy"]
        with patch.object(preflight, "_require_code"), self.assertRaisesRegex(ValueError, "generalHookV2"):
            preflight._assert_hook_binding(self.general_hook, self.general_pool_id, 2, "general pool")

    def test_swap_semantics_require_pool_manager_event_for_exact_pool_and_value(self):
        preflight = p.Preflight.__new__(p.Preflight)
        preflight.candidate = self.candidate
        with tempfile.TemporaryDirectory() as directory:
            preflight.root = Path(directory)
            negative = ((1 << 256) - 5).to_bytes(32, "big").hex()
            positive = (4).to_bytes(32, "big").hex()
            receipt = {"logs": [{
                "address": self.pool_manager,
                "topics": [p.SWAP_TOPIC, self.general_pool_id, "0x" + "00" * 32],
                "data": "0x" + negative + positive + "00" * (32 * 4),
            }]}
            preflight._assert_swap_event(receipt, self.general_pool_id, "general-swap")

            wrong_pool = json.loads(json.dumps(receipt))
            wrong_pool["logs"][0]["topics"][1] = self.basket_pool_id
            with self.assertRaises(ValueError):
                preflight._assert_swap_event(wrong_pool, self.general_pool_id, "general-swap")

            no_value = json.loads(json.dumps(receipt))
            no_value["logs"][0]["data"] = "0x" + "00" * (32 * 6)
            with self.assertRaises(ValueError):
                preflight._assert_swap_event(no_value, self.general_pool_id, "general-swap")

    def _wallet_ledger_fixture(self, preflight):
        release_spec = importlib.util.spec_from_file_location(
            "release_gate", p.ROOT / "scripts/public-hooks/release.py")
        release_gate = importlib.util.module_from_spec(release_spec)
        release_spec.loader.exec_module(release_gate)
        preflight.release_gate = release_gate

        ledger = "0x" + "66" * 20
        assets = ["0x" + "bb" * 20, "0x" + "cc" * 20]
        adapters = ["0x" + byte * 20 for byte in ("ab", "bc", "cd")]
        basket_view = "basket(uint256)((address,address,uint8,address[],uint256[],(uint256,uint256)[],(uint256,uint256)[],uint16,uint16,uint16,uint16,uint16,uint40))"
        calls = {
            (self.basket_token, "rewardLedger()(address)"): ledger,
            (self.diamond, basket_view, 7): (self.owner, self.basket_token, 1, assets),
            (self.diamond, "basketConversionConfiguration()((address,address,address,address))"):
                (*adapters, self.basket_hook),
            **{(ledger, "isExcluded(address)(bool)", account): True
               for account in (self.diamond, self.pool_manager, *adapters)},
            **{(ledger, "isRewardAsset(address)(bool)", asset): True
               for asset in (*assets, self.basket_token)},
        }
        domain = "0x" + p.keccak(b"statics.basket.wallet-rewards.v1").hex()
        terms = p.command(
            "cast", "abi-encode", "f(bytes32,uint256,uint256,uint8,address,address,address[],address[3])",
            domain, "86400", "3600", "25", self.diamond, self.pool_manager, p.abi(assets), p.abi(adapters))
        runtime_words = [self.diamond, self.pool_manager, self.basket_token,
                         release_gate.keccak(bytes.fromhex(terms[2:]))]
        artifact = {
            "immutableNames": dict(enumerate(("protocol", "poolManager", "basketToken", "rewardTermsHash"))),
            "deployedBytecode": {
                "object": "0x60" + "00" * 128,
                "immutableReferences": {key: [{"start": 1 + key * 32, "length": 32}]
                                        for key in range(4)},
            },
        }

        def rpc(method, args):
            self.assertEqual((method, args), ("eth_getCode", [ledger, "latest"]))
            return "0x60" + "".join(word[2:].zfill(64) for word in runtime_words)

        preflight.call = lambda *args: [calls[args]]
        preflight.rpc = rpc
        preflight._release_artifact = {"StaticsBasketRewardLedger": artifact}.__getitem__
        return calls, runtime_words, ledger, assets, adapters

    def test_wallet_ledger_rejects_immutable_exclusion_and_reward_asset_drift(self):
        preflight = p.Preflight.__new__(p.Preflight)
        preflight.candidate = self.candidate
        calls, runtime_words, ledger, assets, adapters = self._wallet_ledger_fixture(preflight)
        preflight._assert_reward_ledger(self.basket_token, 7)
        for index, expected in enumerate(runtime_words):
            with self.subTest(immutable=index):
                runtime_words[index] = p.ZERO
                with self.assertRaisesRegex(ValueError, "immutable binding differs"):
                    preflight._assert_reward_ledger(self.basket_token, 7)
                runtime_words[index] = expected
        for signature, addresses, message in (
            ("isExcluded(address)(bool)", (self.diamond, self.pool_manager, *adapters),
             "wallet reward custody exclusion drift"),
            ("isRewardAsset(address)(bool)", (*assets, self.basket_token), "wallet reward asset set drift"),
        ):
            for address in addresses:
                with self.subTest(signature=signature, address=address):
                    calls[(ledger, signature, address)] = False
                    with self.assertRaisesRegex(ValueError, message):
                        preflight._assert_reward_ledger(self.basket_token, 7)
                    calls[(ledger, signature, address)] = True

    def test_lifecycle_receipts_thread_exact_pool_preparation_basket_and_token(self):
        preflight = p.Preflight.__new__(p.Preflight)
        preflight.candidate = self.candidate
        preflight.smoke_entities = self._smoke()["entities"]
        preflight.lifecycle_step = 0
        self._wallet_ledger_fixture(preflight)

        def address_word(value):
            return p.uint_word(int(value, 16))

        def event(emitter, name, topics=(), words=()):
            return {"address": emitter, "topics": [p.EVENT_TOPICS[name], *topics],
                    "data": "0x" + "".join(word.removeprefix("0x") for word in words)}

        negative = p.uint_word((1 << 256) - 5)
        positive = p.uint_word(4)
        swap_data = "0x" + negative[2:] + positive[2:] + "00" * (32 * 4)
        receipts = {
            "general-create": {"logs": [
                event(self.diamond, "ProtocolPoolCreated", [self.general_pool_id]),
            ]},
            "general-swap": {"logs": [{"address": self.pool_manager,
                "topics": [p.SWAP_TOPIC, self.general_pool_id], "data": swap_data}]},
            "basket-prepare": {"logs": [
                event(self.diamond, "PreparedBasketTokenDeployed",
                      [self.preparation_id, p.uint_word(7)], [address_word(self.basket_token)]),
                event(self.basket_factory, "BasketTokenDeployed",
                      [self.preparation_id, p.uint_word(7)], [address_word(self.basket_token)]),
            ]},
            "basket-finalize": {"logs": [
                event(self.diamond, "BasketCreated", [p.uint_word(7), address_word(self.basket_token)]),
                event(self.diamond, "BasketLaunched", [p.uint_word(7), address_word(self.basket_token)]),
                event(self.diamond, "CanonicalPoolInitialized",
                      [p.uint_word(7), address_word(self.owner), self.basket_pool_id]),
            ]},
            "basket-mint": {"logs": [
                event(self.diamond, "BasketMinted", [p.uint_word(7)], [p.uint_word(1)]),
            ]},
            "basket-swap": {"logs": [{"address": self.pool_manager,
                "topics": [p.SWAP_TOPIC, self.basket_pool_id], "data": swap_data}]},
        }

        with tempfile.TemporaryDirectory() as directory:
            preflight.root = Path(directory)
            with patch.object(preflight, "_assert_general_entity"), \
                    patch.object(preflight, "_assert_basket_entity"), \
                    patch.object(preflight, "_require_code"):
                for name in p.REQUIRED_SMOKE_SEQUENCE:
                    preflight._assert_action_semantics(name, receipts[name])
            self.assertEqual(preflight.lifecycle_step, len(p.REQUIRED_SMOKE_SEQUENCE))

            broken = p.Preflight.__new__(p.Preflight)
            broken.candidate = self.candidate
            broken.smoke_entities = preflight.smoke_entities
            broken.lifecycle_step = 2
            broken.root = Path(directory)
            wrong = json.loads(json.dumps(receipts["basket-prepare"]))
            wrong["logs"][0]["topics"][1] = self.basket_pool_id
            with self.assertRaises(ValueError):
                broken._assert_action_semantics("basket-prepare", wrong)
            missing_factory = json.loads(json.dumps(receipts["basket-prepare"]))
            missing_factory["logs"].pop()
            with self.assertRaises(ValueError):
                broken._assert_action_semantics("basket-prepare", missing_factory)

    def test_release_manifest_and_artifact_digests_are_recomputed(self):
        from selector_evidence import REVERTED_SIGNATURES

        retained_installers = tuple(item for item in REVERTED_SIGNATURES
                                    if item in {signature for _, signature, _ in INSTALLERS})
        reverted_policy = patch("selector_evidence.REVERTED_SIGNATURES", retained_installers)
        reverted_policy.start()
        self.addCleanup(reverted_policy.stop)
        outcomes = {"fixture": "named outcomes"}
        outcome_counts = {"mainSuccessful": 1, "mainReverted": 1}
        validate = patch.object(p, "validate_outcomes", return_value=outcome_counts)
        validate.start()
        self.addCleanup(validate.stop)
        original = json.loads((p.ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
        conversion = {p.selector(signature): "BasketConversionFacet" for signature in p.CONVERSION_FACET_SIGNATURES}
        credit = {p.selector(signature): p.ROLES[role]
                  for role, signatures in p.CREDIT_FACET_SIGNATURES.items() for signature in signatures}
        lending = {p.selector(signature): "LendingFacet" for signature in p.LENDING_FACET_SIGNATURES}
        borrowing = {p.selector(p.BORROW_LP_SIGNATURE): "BorrowLiquidityFacet"}
        recovery = {p.selector(signature): "LendingRecoveryFacet" for signature in p.LENDING_RECOVERY_FACET_SIGNATURES}
        credit_routes = conversion | credit | lending | borrowing | recovery
        named_facets = sorted(set(credit_routes.values()))
        other_facets = p.FACET_COUNT - len(named_facets)
        selectors = {selected: "Facet" for facet in original["facets"] for selected in facet["selectors"]
                     if selected not in credit_routes}
        selectors.update({p.selector(signature): "Facet" for _, signature, _ in INSTALLERS})
        selectors.update({f"0x{index:08x}": "Facet" for index in range(p.SELECTOR_COUNT - len(credit_routes) - len(selectors))})
        self.assertEqual(len(selectors | credit_routes), p.SELECTOR_COUNT)
        block, block_hash = 150_000_000, "0x" + "c" * 64
        simulated = dict(facetCount=p.FACET_COUNT, selectorCount=p.SELECTOR_COUNT, sourceCommit="candidate", forkBlock=block,
                         forkBlockHash=block_hash, contracts={
                             **{f"facet-{index}": {"artifact": "Facet", "selectors": []} for index in range(other_facets)},
                             **{f"facet-{name}": {"artifact": name, "selectors": [selected for selected, facet in
                                 credit_routes.items() if facet == name]} for name in named_facets},
                             **{name: {"artifact": name} for name in p.ROLES.values()},
                         })
        for index, selected in enumerate(selectors):
            simulated["contracts"][f"facet-{index % other_facets}"]["selectors"].append(selected)
        wallets = dict(core=original["diamond"].lower(), sha256="a" * 64,
                       postUpgradeBlock=dict(number=hex(block + 99), hash="0x" + "b" * 64),
                       cases={case: dict(receipts=count, reverted=errors)
                              for case, count, errors in (("assets", 40, 2), ("payouts", 72, 7),
                                                          ("edges", 62, 18), ("rounding", 85, 24),
                                                          ("walk-11480", 806, 85), ("walk-27738", 806, 85))})
        from credit_evidence import SIZES, _matrix

        credits = dict(core=wallets["core"], postUpgradeBlock=wallets["postUpgradeBlock"], sha256="e" * 64,
                       cases={f"credit-{size}": dict(receipts=100, reverted=len(_matrix(size)[1]) + (size == 4),
                                                    feeKinds=[0, 1, 2] if size == 4 else [0, 1],
                                                    maxGas=dict.fromkeys(p.CREDIT_SIGNATURES, 100_000))
                              for size in SIZES})
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        destination = Path(temporary.name)
        coverage, witnesses, artifacts = qualified_fixture(destination, original, simulated, wallets["postUpgradeBlock"])
        evidence = dict(chainId=4663, checkedSha256=p.digest(simulated), sourceCommit="candidate",
                        walletCases=wallets, creditCases=credits, forkBlock=block, forkBlockHash=block_hash)
        evidence["selectorCoverage"] = dict(sha256=p.digest(coverage), counts=coverage["counts"],
                                            cutTransactionHash=coverage["cutTransactionHash"],
                                            witnessesSha256=p.digest(witnesses))
        evidence["functionalOutcomes"] = dict(sha256=p.digest(outcomes), counts=outcome_counts)
        release = dict(format=3, commit="candidate", rehearsal=evidence,
                       conversion=dict(forkBlock=block, forkBlockHash=block_hash,
                                       postUpgradeBlock=wallets["postUpgradeBlock"]),
                       contracts={name: {"artifactSha256": p.digest(artifacts[name])} if name in artifacts else {}
                                  for name in set(p.ROLES.values()) | set(artifacts)})
        release["releaseId"] = p.digest(release)
        self.assertEqual(p.validate_release_manifest(release, simulated, coverage, witnesses, destination, outcomes=outcomes), selectors | credit_routes)
        with self.assertRaisesRegex(ValueError, "functional outcome evidence digest"):
            p.validate_release_manifest(release, simulated, coverage, witnesses, destination, outcomes={})
        revised = deepcopy(release)
        revised["rehearsal"]["functionalOutcomes"]["counts"] = {"mainSuccessful": 99}
        del revised["releaseId"]
        revised["releaseId"] = p.digest(revised)
        with self.assertRaisesRegex(ValueError, "functional outcome evidence counts"):
            p.validate_release_manifest(revised, simulated, coverage, witnesses, destination, outcomes=outcomes)
        with patch.object(p, "validate_outcomes", side_effect=ValueError("missing named outcome")):
            with self.assertRaisesRegex(ValueError, "missing named outcome"):
                p.validate_release_manifest(release, simulated, coverage, witnesses, destination, outcomes=outcomes)
        wrong_facet = json.loads(json.dumps(simulated))
        wrong_facet["contracts"]["facet-LendingFacet"]["artifact"] = "BasketAdminFacet"
        with self.assertRaisesRegex(ValueError, "lending selector routing"):
            p.selector_inventory(wrong_facet)
        with self.assertRaisesRegex(ValueError, "coverage digest"):
            p.validate_release_manifest(release, simulated, {}, witnesses, destination, outcomes=outcomes)
        for field, value in [("counts", {}), ("selectors", {}), ("postUpgradeBlock", {}),
                             ("sourceCommit", "other"), ("cutTransactionHash", "0x" + "5" * 64)]:
            drift = coverage | {field: value}
            changed = json.loads(json.dumps(release))
            changed["rehearsal"]["selectorCoverage"]["sha256"] = p.digest(drift)
            del changed["releaseId"]
            changed["releaseId"] = p.digest(changed)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "selector coverage"):
                p.validate_release_manifest(changed, simulated, drift, witnesses, destination, outcomes=outcomes)
        no_wallets = json.loads(json.dumps(release))
        del no_wallets["rehearsal"]["walletCases"]
        del no_wallets["releaseId"]
        no_wallets["releaseId"] = p.digest(no_wallets)
        with self.assertRaises(ValueError):
            p.validate_release_manifest(no_wallets, simulated, coverage, witnesses, destination, outcomes=outcomes)

        missing = {key: value for key, value in release.items() if key != "releaseId"}
        missing["contracts"] = {}
        missing["releaseId"] = p.digest(missing)
        with self.assertRaisesRegex(ValueError, "qualified deployment"):
            p.validate_release_manifest(missing, simulated, coverage, witnesses, destination, outcomes=outcomes)
        changed = json.loads(json.dumps(release))
        changed["format"] = 1
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            p.validate_release_manifest(changed, simulated, coverage, witnesses, destination, outcomes=outcomes)
        with self.assertRaisesRegex(ValueError, "inventory digest"):
            p.validate_release_manifest(release, simulated | {"forkBlock": block + 1}, coverage, witnesses, destination, outcomes=outcomes)
        for field, value in [("forkBlock", block + 1), ("forkBlockHash", "0x" + "a" * 64),
                             ("postUpgradeBlock", {})]:
            changed = json.loads(json.dumps(release))
            changed["conversion"][field] = value
            del changed["releaseId"]
            changed["releaseId"] = p.digest(changed)
            with self.subTest(field=field), self.assertRaises(ValueError):
                p.validate_release_manifest(changed, simulated, coverage, witnesses, destination, outcomes=outcomes)

        def reject(adjust, message):
            report = deepcopy(coverage)
            proof = deepcopy(witnesses)
            adjust(report, proof)
            revised = deepcopy(release)
            revised["rehearsal"]["selectorCoverage"].update(
                sha256=p.digest(report), witnessesSha256=p.digest(proof), counts=report["counts"])
            del revised["releaseId"]
            revised["releaseId"] = p.digest(revised)
            with self.assertRaisesRegex(ValueError, message):
                p.validate_release_manifest(revised, simulated, report, proof, destination, outcomes=outcomes)

        from selector_evidence import _witness_key, totals

        case, signature, _ = INSTALLERS[0]
        rejected = p.selector(signature)
        ref = coverage["selectors"][rejected]["evidence"]["main"]["reverted"]
        rejected_file = _witness_key("main", ref)
        writes = {key for key, item in coverage["selectors"].items() if "direct" in item["evidence"]["main"]}
        write = sorted(writes)[0]
        write_ref = coverage["selectors"][write]["evidence"]["main"]["direct"]
        write_file = _witness_key("main", write_ref)
        execution_state = p.selector(CONVERSION_EXECUTION_STATE)
        read = coverage["selectors"][execution_state]["evidence"]["main"]["read"]
        read_file = _witness_key("main", read)

        reject(lambda report, proof: proof["rejections"].pop(case), "witness set")
        reject(lambda report, proof: proof["rejections"][case]["row"].update(sender=self.owner), "case identity drift")
        reject(lambda report, proof: proof["observations"][rejected_file]["trace"]["calls"][0].update(
            {"from": self.owner}), "exact already-installed guard")
        reject(lambda report, proof: proof["observations"][rejected_file]["trace"]["calls"][0].update(
            output="0x" + "00" * 4), "exact already-installed guard")
        reject(lambda report, proof: proof["observations"][rejected_file]["trace"]["calls"][0].update(
            output=ref.get("output", proof["rejections"][case]["row"]["expectedError"]) + "00"), "exact already-installed guard")
        reject(lambda report, proof: proof["rejections"][case]["row"].update(case="arbitrary"),
               "case identity drift")
        reject(lambda report, proof: report["selectors"][rejected]["evidence"]["main"]["reverted"].update(case="arbitrary"),
               "exact installed-state case")
        reject(lambda report, proof: proof["rejections"][case]["row"].update(selector=write), "case identity drift")
        reject(lambda report, proof: proof["rejections"][case]["state"]["after"].update(tokens={}),
               "rollback evidence drift")
        reject(lambda report, proof: proof["observations"][write_file]["trace"]["calls"][0].update(to=self.owner),
               "unexpected facet")
        reject(lambda report, proof: proof["observations"][write_file]["trace"]["calls"][0].update(error="reverted"),
               "facet outcome differs")
        reject(lambda report, proof: proof["observations"][rejected_file]["trace"]["calls"][0]["calls"][0].update(
            output="0x" + "00" * 4), "installed facet returned different revert data")
        reject(lambda report, proof: proof["observations"][rejected_file]["trace"]["calls"][0]["calls"][0].pop("error"),
               "facet outcome differs")
        reject(lambda report, proof: report["selectors"][write]["evidence"]["main"]["direct"].update(callPath=[-1]),
               "invalid trace path")
        reject(lambda report, proof: proof["observations"].pop(read_file), "witness set")
        reject(lambda report, proof: proof["observations"][read_file]["row"].update(result="0x01"), "ABI witness drift")
        reject(lambda report, proof: report["selectors"][write].update(mutability="view"), "frozen ABI")
        reject(lambda report, proof: report["selectors"].pop(write), "inventory drift")
        reject(lambda report, proof: report["selectors"].update({"0xff000000": report["selectors"][write]}),
               "inventory drift")

        def replace_qualified_rejection(report, _):
            rows = report["selectors"]
            rows[write]["evidence"], rows[rejected]["evidence"] = rows[rejected]["evidence"], rows[write]["evidence"]
            report["counts"] = totals(rows)

        reject(replace_qualified_rejection, "exact installed-state case")

        def roll_back_parent(report, proof):
            sample = proof["observations"][write_file]
            nested = sample["trace"]
            payload = "0x12345678"
            sample["trace"] = nested | {"to": self.owner, "input": payload, "error": "reverted", "calls": [nested]}
            sample["transaction"].update(to=self.owner, input=payload)
            sample["receipt"].update(to=self.owner, status="0x0")
            occurrence = report["selectors"][write]["evidence"]["main"].pop("direct")
            report["selectors"][write]["evidence"]["main"]["nested"] = occurrence | {"callPath": [0]}

        reject(roll_back_parent, "success rolled back")

        misrouted = json.loads(json.dumps(simulated))
        misrouted["contracts"]["facet-BasketConversionFacet"]["selectors"][0], misrouted["contracts"]["facet-0"]["selectors"][0] = (
            misrouted["contracts"]["facet-0"]["selectors"][0], misrouted["contracts"]["facet-BasketConversionFacet"]["selectors"][0])
        with self.assertRaisesRegex(ValueError, "conversion selector routing differs"):
            p.selector_inventory(misrouted)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = {"bytecode": {"object": "0x6000"}}
            path = root / "contracts/Facet/artifact.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(artifact))
            preflight = p.Preflight.__new__(p.Preflight)
            preflight.release_dir = root
            preflight.release = {"contracts": {"Facet": {"artifactSha256": p.digest(artifact)}}}
            self.assertEqual(preflight._release_artifact("Facet"), artifact)
            artifact["extra"] = True
            path.write_text(json.dumps(artifact))
            with self.assertRaises(ValueError):
                preflight._release_artifact("Facet")


if __name__ == "__main__":
    unittest.main()
