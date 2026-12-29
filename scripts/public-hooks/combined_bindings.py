"""Bind frozen constructor payloads and immutable roles to the combined rehearsal."""
import json

from execution_evidence import at_path, calls, read_inside, require, validate_row
from phase_two_runtime import BASKET, LAUNCH, command, decoded, event_words, selector


GENERAL = "StaticsSwapFeeHookV2"
BASKET_HOOK = "StaticsBasketHook"
FACTORY = "StaticsBasketTokenFactory"
DEPLOYER = "StaticsBasketRewardLedgerDeployer"
TOKEN = "StaticsBasketToken"
LEDGER = "StaticsBasketRewardLedger"
CREATE2_DEPLOYER = "0x4e59b44847b379578588920ca78fbf26c0b4956c"
PREPARE = f"prepareBasketToken({BASKET},{LAUNCH},uint256[],uint256,uint256)"


def _word(number):
    return number.to_bytes(32, "big")


def _creation(release, frozen, name):
    return release.hexbytes(frozen(name)["bytecode"]["object"])


def _mined_deployment(release, broadcast, name, address, initcode, create2=False):
    kind = "CREATE2" if create2 else "CREATE"
    matches = [tx for tx in broadcast["transactions"] if (tx.get("contractAddress") or "").lower() == address]
    require(len(matches) == 1, "missing or duplicate combined deployment: " + name)
    tx = matches[0]
    receipts = [receipt for receipt in broadcast["receipts"] if receipt["transactionHash"] == tx["hash"]]
    require(len(receipts) == 1 and receipts[0]["status"] == "0x1" and receipts[0].get("blockHash")
            and tx["transactionType"] == kind and tx["contractName"] == name,
            "combined deployment receipt mismatch: " + name)
    payload = release.hexbytes(tx["transaction"]["input"])
    if create2:
        require(tx["transaction"]["to"].lower() == receipts[0]["to"].lower() == CREATE2_DEPLOYER
                and len(payload) == len(initcode) + 32 and payload[32:] == initcode,
                "staged hook initcode differs from frozen constructor: " + name)
        commitment = b"\xff" + release.hexbytes(CREATE2_DEPLOYER) + payload[:32]
        deployed = release.keccak(commitment + release.hexbytes(release.keccak(initcode)))
        require(address == "0x" + deployed[-40:], "staged hook CREATE2 address mismatch: " + name)
    else:
        require(payload == initcode and (receipts[0]["contractAddress"] or "").lower() == address,
                "combined deployment initcode differs from frozen constructor: " + name)
    require(len(initcode) <= 49_152, "combined deployment exceeds EIP-3860: " + name)
    return tx


def _check_candidate_deployments(release, broadcast, candidate, contracts, frozen, code_at, manager):
    diamond, weth = candidate["diamond"], candidate["weth"]
    general, basket = contracts[GENERAL]["address"], contracts[BASKET_HOOK]["address"]
    require(general not in (candidate["generalHook"].lower(), basket) and int(general, 16) & 0x3fff == 0x10ec,
            "combined General V2 address or permissions drift")
    authority = release.hexbytes(manager).rjust(32, b"\0") + release.hexbytes(diamond).rjust(32, b"\0")
    hook_args = authority + bytes(64) + release.hexbytes(weth).rjust(32, b"\0")
    for name in (GENERAL, BASKET_HOOK):
        entry = contracts[name]
        _mined_deployment(release, broadcast, name, entry["address"], _creation(release, frozen, name) + hook_args,
                          create2=True)
        release.check_named_immutables(frozen(name), entry["immutableValues"],
                                      dict(poolManager=manager, staticsDiamond=diamond, weth=weth))

    factory = contracts[FACTORY]["address"]
    factory_args = release.hexbytes(diamond).rjust(32, b"\0") + release.hexbytes(manager).rjust(32, b"\0")
    factory_creation = _creation(release, frozen, FACTORY)
    deployer_creation = _creation(release, frozen, DEPLOYER)
    factory_tx = _mined_deployment(release, broadcast, FACTORY, factory, factory_creation + factory_args)
    children = factory_tx["additionalContracts"]
    require(len(children) == 1 and children[0]["transactionType"] == "CREATE" and children[0]["contractName"] == DEPLOYER
            and release.hexbytes(children[0]["initCode"]) == deployer_creation + factory_args,
            "reward deployer initcode differs from frozen factory constructor")
    deployer = children[0]["address"].lower()
    deployer_code = code_at(deployer)
    values = release.check_runtime(frozen(DEPLOYER), deployer_code)
    release.check_named_immutables(frozen(DEPLOYER), values, dict(protocol=diamond, poolManager=manager, tokenFactory=factory))
    token_creation = _creation(release, frozen, TOKEN)
    release.enforce_embedded_token(code_at(factory), token_creation)
    release.enforce_embedded_wallet_rewards(factory_creation, deployer_creation, deployer_code,
                                            _creation(release, frozen, LEDGER))
    release.check_named_immutables(frozen(FACTORY), contracts[FACTORY]["immutableValues"],
                                  dict(staticsDiamond=diamond, poolManager=manager, rewardLedgerDeployer=deployer,
                                       tokenCreationCodeHash=release.keccak(token_creation)))
    contracts[DEPLOYER] = dict(artifact=DEPLOYER, address=deployer, runtimeKeccak=release.keccak(deployer_code),
                              immutableValues=values)


def _check_creation(release, frozen, code_at, trace, name, address, args):
    matches = [call for _, call, ok in calls(trace) if ok and not call.get("error") and call["type"] == "CREATE"
               and (call.get("to") or "").lower() == address]
    require(len(matches) == 1, "missing or duplicate successful creation in basket preparation: " + name)
    call = matches[0]
    initcode = release.hexbytes(call["input"])
    require(len(initcode) <= 49_152 and initcode == _creation(release, frozen, name) + args,
            "basket preparation initcode differs from frozen constructor: " + name)
    deployed = code_at(address)
    require(release.hexbytes(call["output"]) == deployed, "basket preparation runtime differs from traced creation: " + name)
    values = release.check_runtime(frozen(name), deployed)
    return dict(artifact=name, address=address, runtimeKeccak=release.keccak(deployed), immutableValues=values)


def _check_token_immutables(release, frozen, token, name, chain, diamond, manager, basket_id):
    def short_string(value):
        return (value.ljust(31, b"\0") + bytes([len(value)])) if len(value) <= 31 else _word(255)

    label, version = name.encode(), b"1"
    hashed_name = release.keccak(label)
    hashed_version = release.keccak(version)
    domain_type = b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
    domain = (release.hexbytes(release.keccak(domain_type)) + release.hexbytes(hashed_name)
              + release.hexbytes(hashed_version) + _word(chain) + release.hexbytes(token["address"]).rjust(32, b"\0"))
    release.check_named_immutables(frozen(TOKEN), token["immutableValues"], dict(
        protocol=diamond, poolManager=manager, basketId=hex(basket_id), _cachedDomainSeparator=release.keccak(domain),
        _cachedChainId=hex(chain), _cachedThis=token["address"], _hashedName=hashed_name, _hashedVersion=hashed_version,
        _name="0x" + short_string(label).hex(), _version="0x" + short_string(version).hex()))


def _check_prepared_basket(release, run, candidate, contracts, frozen, code_at, manager, chain):
    rows = [row for row in map(json.loads, (run / "case-evidence.jsonl").read_text().splitlines())
            if row["case"] == "conversion-basket-prepare"]
    require(len(rows) == 1, "missing or duplicate mined conversion basket preparation")
    row = validate_row(run, rows[0])
    diamond, factory = candidate["diamond"], contracts[FACTORY]["address"]
    require(row["status"] == "0x1" and row["to"].lower() == diamond.lower() and row["selector"] == selector(PREPARE),
            "mined conversion basket preparation differs from candidate")
    receipt = read_inside(run, row["receiptFile"])
    prepare, _ = at_path(read_inside(run, row["traceFile"]), row["callPath"])
    output = release.hexbytes(prepare["output"])
    require(len(output) == 96 and output[64:76] == bytes(12), "invalid basket preparation return")
    preparation = "0x" + output[:32].hex()
    basket_id, token_address = int.from_bytes(output[32:64], "big"), "0x" + output[76:].hex()
    require(list(event_words(receipt, diamond, "PreparedBasketTokenDeployed(bytes32,uint256,address)",
                             [preparation, hex(basket_id)], 1)) == [[int(token_address, 16)]],
            "prepared token differs from mined Diamond event")
    ledgers = list(event_words(receipt, factory, "BasketRewardLedgerDeployed(uint256,address,address)",
                               [hex(basket_id), token_address], 1))
    require(len(ledgers) == 1 and 0 < ledgers[0][0] < 2**160, "missing unique mined wallet ledger deployment")
    ledger_address = f"0x{ledgers[0][0]:040x}"
    deploy = selector("deployBasketToken(bytes32,string,string,uint256,(address[],address[3]))")
    factory_calls = [call for _, call, ok in calls(prepare) if ok and not call.get("error") and call["type"] == "CALL"
                     and call["from"].lower() == diamond.lower() and call["to"].lower() == factory
                     and call["input"].startswith(deploy)]
    require(len(factory_calls) == 1, "missing unique successful factory call in basket preparation")
    params = decoded(command("cast", "decode-calldata", "--json", PREPARE, row["calldata"]))[0]
    name, symbol, assets = params[:3]
    roles = [candidate[role] for role in ("conversionHook", "conversionZap", "conversionRouter")]
    require(len({int(role, 16) for role in roles}) == 3 and all(int(role, 16) for role in roles)
            and 1 <= len(assets) <= 16, "invalid conversion exclusions or constituents")
    token_args = release.hexbytes(command("cast", "abi-encode", "c(string,string,address,uint256,address)",
                                         name, symbol, diamond, str(basket_id), manager))
    ledger_args = release.hexbytes(command("cast", "abi-encode", "c(address,address,address,address[],address[3])",
                                          diamond, manager, token_address, "[" + ",".join(assets) + "]", "[" + ",".join(roles) + "]"))
    token = _check_creation(release, frozen, code_at, factory_calls[0], TOKEN, token_address, token_args)
    ledger = _check_creation(release, frozen, code_at, factory_calls[0], LEDGER, ledger_address, ledger_args)
    _check_token_immutables(release, frozen, token, name, chain, diamond, manager, basket_id)
    # The terms tuple replaces the ledger constructor's basket address with the
    # domain and timing words. Its constituents offset moves from 224 to 320.
    domain = release.hexbytes(release.keccak(b"statics.basket.wallet-rewards.v1"))
    terms = domain + _word(86400) + _word(3600) + _word(25) + ledger_args[:64] + _word(320) + ledger_args[128:]
    release.check_named_immutables(frozen(LEDGER), ledger["immutableValues"],
                                  dict(protocol=diamond, poolManager=manager, basketToken=token_address,
                                       rewardTermsHash=release.keccak(terms)))
    contracts.update({TOKEN: token, LEDGER: ledger})


def check_bindings(release, run, candidate, contracts, frozen, code_at):
    network = json.loads((release.ROOT / "deployments/robinhood-chain-4663.json").read_text())
    manager = network["contracts"]["poolManager"]["address"]
    broadcast = read_inside(run.parent, "broadcast/DeployPhaseTwoRehearsal.s.sol/4663/runCombined-latest.json")
    require(broadcast["chain"] == 4663 and not broadcast["pending"], "incomplete combined deployment broadcast")
    _check_candidate_deployments(release, broadcast, candidate, contracts, frozen, code_at, manager)
    _check_prepared_basket(release, run, candidate, contracts, frozen, code_at, manager, broadcast["chain"])
