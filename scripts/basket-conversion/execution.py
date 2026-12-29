#!/usr/bin/env python3
"""Mine conversion receipts against the upgraded Phase 2 Anvil fork."""
import argparse
from functools import lru_cache
from contextlib import contextmanager, ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from packed_amounts import pack_amounts_hex

spec = importlib.util.spec_from_file_location("conversion_fork", Path(__file__).with_name("run-fork.py"))
fork = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fork)
rpc = fork.rpc
CAP = 2**24 * 9 // 10
PM = "0x8366a39CC670B4001A1121B8F6A443A643e40951"
SWAP = subprocess.check_output(["cast", "keccak", "Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)"], text=True).strip().lower()


def wait_receipt(url, tx_hash):
    for _ in range(120):
        receipt = rpc(url, "eth_getTransactionReceipt", [tx_hash])
        if receipt is not None:
            return receipt
        time.sleep(.25)
    raise RuntimeError("local transaction did not produce a receipt")


@lru_cache(maxsize=1024)
def calldata(signature, *args):
    return subprocess.check_output(['cast','calldata',signature,*[str(x) for x in args]], text=True,
                                   stderr=subprocess.DEVNULL).strip()

def read(url, target, signature, *args):
    return int(rpc(url, 'eth_call', [{'to':target,'data':calldata(signature,*args)},'latest']),16)

def pending_rewards(url, f):
    totals=[0]*len(f['assets'])
    for position in f['eligibleStakingPositions']:
        raw = rpc(url, 'eth_call', [{'to':f['core'], 'data':calldata('pendingRewards(uint256,address[])',
            position, '['+','.join(f['assets'])+']')}, 'latest'])[2:]
        words = [int(raw[i:i+64],16) for i in range(0,len(raw),64)]
        assert words[0]==32 and words[1]==len(f['assets'])
        totals=[a+b for a,b in zip(totals,words[2:])]
    return totals

def read_words(url, target, signature, *args):
    raw = rpc(url, "eth_call", [{"to": target, "data": calldata(signature, *args)}, "latest"])[2:]
    if len(raw) % 64:
        raise ValueError("unexpected ABI word length")
    return [int(raw[i:i+64], 16) for i in range(0, len(raw), 64)]


def basket_reward_state(url, f, asset):
    ledger, core, basket = f["rewardLedger"], f["core"], f["basketId"]
    index, remainder, indexed, assigned = read_words(url, ledger, "rewardIndexState(address)", asset)
    return dict(indexRay=index, remainder=remainder, indexedReserve=indexed, assigned=assigned,
                reserve=read(url, core, "basketHolderRewardReserve(uint256,address)", basket, asset),
                holderEarned=read(url, core, "basketHolderEarned(uint256,address,address)", basket, f["holder"], asset),
                buyerEarned=read(url, core, "basketHolderEarned(uint256,address,address)", basket, f["buyer"], asset),
                dust=read(url, ledger, "treasuryDust(address)", asset))


def snapshot_books(url, f):
    buyer, token, ledger = f["buyer"], f["basket"], f["rewardLedger"]
    return {
        'supply':read(url,token,'totalSupply()'),
        'buyerShares':read(url,token,'balanceOf(address)',buyer),
        'buyerQuote':read(url,f['quote'],'balanceOf(address)',buyer),
        'buyerWallet':read_words(url,ledger,'walletEligibility(address)',buyer),
        'buyerLocks':read(url,token,'lockedBalanceOf(address)',buyer),
        'buyerPositions':read(url,f['core'],'balanceOf(address)',buyer),
        'eligibleShares':read(url,ledger,'effectiveEligibleShares()'),
        'ownTokenRewards':basket_reward_state(url,f,token),
        'stakerPending':pending_rewards(url,f),
        'assets':[{ 'token':a,
            'physical':read(url,a,'balanceOf(address)',f['core']),
            'reserved':read(url,f['core'],'globalReservedByToken(address)',a),
            'backing':read(url,f['core'],'vaultBalance(uint256,address)',f['basketId'],a),
            'hookBalance':read(url,a,'balanceOf(address)',f['hook']),
            'zapBalance':read(url,a,'balanceOf(address)',f['zap']),
            'hookAllowance':read(url,a,'allowance(address,address)',f['hook'],f['core']),
            'zapAllowance':read(url,a,'allowance(address,address)',f['zap'],f['core']),
            'treasuryAccrued':read(url,f['core'],'treasuryAccrued(address)',a),
            'basketRewards':basket_reward_state(url, f, a),
        } for a in f['assets']]
    }


def state_batches(actions):
    # Anvil's default request-body cap is 2 MB. Large test/deployer runtimes
    # need their own batch even when fewer than 200 slot writes are present.
    chunk, size = [], 2
    for action in actions:
        method, params = action
        cost = len(json.dumps({"jsonrpc":"2.0", "id":len(chunk), "method":method, "params":params})) + 1
        if chunk and (len(chunk) == 200 or size + cost > 1_500_000):
            yield chunk
            chunk, size = [], 2
        chunk.append(action)
        size += cost
    if chunk:
        yield chunk


def batch(url, actions):
    for chunk in state_batches(actions):
        request = urllib.request.Request(url, json.dumps([
            {"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(chunk)
        ]).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            result = json.load(response)
        if not isinstance(result, list) or len(result) != len(chunk) or any("error" in row for row in result):
            raise ValueError("local fork batch failed")
        responses = {row["id"]: row["result"] for row in result}
        for i in range(len(chunk)):
            yield responses[i]


def install(url, state):
    """Apply Foundry fixture deltas inside a snapshot. Never replace deployed bytecode."""
    alloc = state.get("alloc", state)
    accounts = {"0x" + addr.removeprefix("0x").zfill(40).lower(): account for addr, account in alloc.items()
                if isinstance(account, dict) and "balance" in account}
    code = batch(url, [("eth_getCode", [a, "latest"]) for a in accounts])
    actions, slots = [], []
    for address, runtime in zip(accounts, code, strict=True):
        account = accounts[address]
        exported = account.get("code", "0x")
        if runtime != "0x":
            if runtime.lower() != exported.lower():
                raise ValueError("fixture attempts to change a deployed contract")
        else:
            if exported != "0x":
                actions.append(("anvil_setCode", [address, exported]))
            for field, method in (("balance", "anvil_setBalance"), ("nonce", "anvil_setNonce")):
                if field in account:
                    actions.append((method, [address, hex(int(str(account[field]), 0))]))
        for key, value in account.get("storage", {}).items():
            slots.append((address, "0x" + key.removeprefix("0x").zfill(64),
                          "0x" + value.removeprefix("0x").zfill(64)))
    previous = batch(url, [("eth_getStorageAt", [a, k, "latest"]) for a, k, _ in slots])
    for (address, key, value), old in zip(slots, previous, strict=True):
        if int(old, 16) != int(value, 16):
            actions.append(("anvil_setStorageAt", [address, key, value]))
    list(batch(url, actions))


def trace_calls(trace):
    calls = []
    def visit(node):
        calls.append({k: node[k] for k in ("type", "from", "to", "input", "value", "gasUsed", "error") if k in node})
        for child in node.get("calls", []):
            visit(child)
    visit(trace)
    return calls


def check_trace_binding(trace, transaction, receipt):
    if (not isinstance(trace, dict) or trace.get("type") != "CALL"
            or receipt["status"] not in ("0x0", "0x1")
            or bool(trace.get("error")) != (receipt["status"] == "0x0")
            or trace.get("input", "").lower() != transaction["input"].lower()
            or "gasUsed" not in trace or int(trace["gasUsed"], 16) != int(receipt["gasUsed"], 16)
            or "value" not in trace or int(trace["value"], 16) != int(transaction["value"], 16)
            or any(trace.get(key, "").lower() != transaction[key].lower()
                   or trace.get(key, "").lower() != receipt[key].lower() for key in ("from", "to"))):
        raise ValueError("conversion trace is not bound to its transaction and receipt")


def qualify(before, after, fixture, receipt, path):
    mode = fixture["mode"]
    shares = int(fixture["shares"])
    buying = mode in ("buy", "premium")
    assert after["supply"] - before["supply"] == (shares if buying else -shares), "supply delta"
    expected_shares = shares if mode == "buy" else -shares if mode == "sell" else 0
    assert after["buyerShares"] - before["buyerShares"] == expected_shares, "wallet shares"
    quote = after["buyerQuote"] - before["buyerQuote"]
    assert quote < 0 if mode == "buy" else quote > 0, "quote bound"
    for i, asset in enumerate(after["assets"]):
        assert asset["backing"] == (int(fixture["bundleAmounts"][i]) * after["supply"] + 10**18 - 1) // 10**18, "backing"
        assert asset["reserved"] <= asset["physical"], "custody solvency"
        for label in ("hookBalance", "zapBalance", "hookAllowance", "zapAllowance"):
            assert asset[label] == before["assets"][i][label], "adapter dust or allowance"
        assert after["stakerPending"][i] >= before["stakerPending"][i], "reward ownership"
        if mode in ("buy", "sell"):
            charged = (int(fixture["bundleAmounts"][i]) * 10**15 + 10**18 - 1) // 10**18
            indexed = asset["basketRewards"]["reserve"] - before["assets"][i]["basketRewards"]["reserve"]
            treasury = asset["treasuryAccrued"] - before["assets"][i]["treasuryAccrued"]
            assert before["eligibleShares"] > 0, "eligible wallet balance is missing"
            assert indexed == charged * fixture["basketFeeStakerShareBps"] // 10_000, "basket fee allocation"
            assert indexed + treasury == charged, "fee conservation"
            assert after["stakerPending"][i] == before["stakerPending"][i], "primary fee accrued to global stake"
    swaps = [entry for entry in receipt["logs"] if entry["address"].lower() == PM.lower() and entry["topics"][0].lower() == SWAP]
    # The four-asset fixture includes the quote as a zero-hop constituent.
    underlying = sum(fixture["routeLengths"])
    outer = 0 if path == "zap" else 1 if mode in ("buy", "sell") else 2
    assert len(swaps) == underlying + outer, "swap receipt count"
    conversion = [entry for entry in swaps if entry["topics"][1].lower() == fixture["conversionPool"].lower()]
    assert len(conversion) == (1 if path == "hook" else 0), "conversion identity"
    for entry in conversion:
        words = [int(entry["data"][2:][i:i+64],16) for i in range(0, len(entry["data"])-2, 64)]
        assert words[3] == 0 and words[5] == 0, "conversion LP or fee"
    return quote, underlying


def original_deployment(fixture):
    original = json.loads((ROOT / "test/fixtures/immutable-hooks-phase-one.json").read_text())
    if (fixture["core"].lower() != original["diamond"].lower()
            or fixture["owner"].lower() != original["owner"].lower() or fixture["poolManager"].lower() != PM.lower()):
        raise ValueError("conversion requires the deployed Diamond, Safe and PoolManager")


def require_tip(local, expected):
    fork.require_loopback(local)
    header = rpc(local, "eth_getBlockByNumber", ["latest", False])
    if not header or any(header[key] != expected[key] for key in ("number", "hash")):
        raise ValueError("unexpected Anvil tip")


@contextmanager
def isolated_fork(local, fixture, expected):
    if not __debug__:
        raise ValueError("conversion requires enabled assertions")
    original_deployment(fixture)
    require_tip(local, expected)
    core = fixture["core"]
    runtime = rpc(local, "eth_getCode", [core, "latest"])
    if runtime == "0x" or read(local, core, "owner()") != int(fixture["owner"], 16):
        raise ValueError("deployed Diamond unavailable")
    checkpoint = rpc(local, "evm_snapshot", [])
    try:
        with ExitStack() as stack:
            yield stack
    finally:
        if (rpc(local, "evm_revert", [checkpoint]) is not True
                or rpc(local, "eth_getCode", [core, "latest"]) != runtime
                or read(local, core, "owner()") != int(fixture["owner"], 16)):
            raise ValueError("conversion did not restore its original fork")
        require_tip(local, expected)


def check_candidate(fixture, candidate, post_cut):
    original_deployment(fixture)
    roles = {"core": "diamond", "hook": "conversionHook", "zap": "conversionZap",
             "router": "conversionRouter", "facet": "conversionFacet"}
    if (fixture["postCutBlockHash"] != post_cut["hash"] or not post_cut["hash"]
            or fixture["postCutBlock"] != int(post_cut["number"], 16)
            or any(fixture[key].lower() != candidate[role].lower() for key, role in roles.items())):
        raise ValueError("conversion fixture differs from the local Safe upgrade")


@contextmanager
def prepared_fixture(output, name, local, pin):
    f = json.loads((output / f"{name}-fixture.json").read_text())
    candidate = json.loads(Path(os.environ["STATICS_CONVERSION_CANDIDATE"]).read_text())
    post_cut = {"number": hex(f["postCutBlock"]), "hash": os.environ["STATICS_CONVERSION_POSTCUT_HASH"]}
    if f["postCutBlock"] <= int(pin["number"], 16):
        raise ValueError("conversion fixture predates the cut")
    check_candidate(f, candidate, post_cut)
    with isolated_fork(local, f, post_cut) as stack:
        if read(local, f["core"], "basketCount()") != 0:
            raise ValueError("conversion must begin before basket creation")
        base = json.loads((output / f"{name}-base-state.json").read_text())
        for address, account in json.loads((output / f"{name}-state.json").read_text()).items():
            previous = base.get(address, {})
            account["storage"] = previous.get("storage", {}) | account.get("storage", {})
            base[address] = previous | account
        install(local, base)
        rpc(local, "evm_setNextBlockTimestamp", [int(f["blockTimestamp"]) + 1])
        rpc(local, "evm_mine", [])
        assert read(local, f["basket"], "totalSupply()") == int(f["seedSupply"])
        rpc(local, "anvil_impersonateAccount", [f["buyer"]])
        stack.callback(rpc, local, "anvil_stopImpersonatingAccount", [f["buyer"]])
        assert read(local, f["basket"], "rewardLedger()") == int(f["rewardLedger"], 16), "wallet ledger binding"
        yield local, f


def run(output, count, mode, endpoint, pin, hops=1):
    name = f"{count}-{mode}" + ("-4hop" if hops == 4 else "")
    with prepared_fixture(output, name, endpoint, pin) as (local, f):
        baseline = rpc(local,"evm_snapshot",[])
        rows = []
        for path in (["hook","zap"] if mode in ("buy","sell") else ["hook"]):
            for idle in ((26*3600,) if hops == 4 else (0,3600,26*3600)):
                assert rpc(local,"evm_revert",[baseline])
                baseline = rpc(local,"evm_snapshot",[])
                rpc(local,"evm_setNextBlockTimestamp",[int(f["blockTimestamp"])+idle+2])
                rpc(local,"evm_mine",[])
                for repeat in (False, True):
                    case = f"{name}-{path}-idle{idle//3600}h-{'repeat' if repeat else 'first'}"
                    before = snapshot_books(local,f)
                    tx = {"from":f["buyer"], "to":f["router"] if path == "hook" else f["zap"], "data":f[path+"Data"], "gas":hex(CAP)}
                    # Only the isolated loopback fork receives eth_sendTransaction.
                    rpc(local,"evm_setNextBlockTimestamp",[int(f["blockTimestamp"])+idle+3+int(repeat)])
                    h = rpc(local,"eth_sendTransaction",[tx])
                    receipt = wait_receipt(local,h)
                    if not receipt or int(receipt["status"],16) != 1:
                        failure = rpc(local,"debug_traceTransaction",[h,{"tracer":"callTracer"}])
                        (output/f"{case}-failure.json").write_text(json.dumps(failure,indent=2))
                        raise AssertionError(f"{case} reverted: " + failure.get("output", ""))
                    after = snapshot_books(local,f)
                    quote, underlying = qualify(before, after, f, receipt, path)
                    gas = int(receipt["gasUsed"],16)
                    assert gas < CAP, "Ethereum transaction headroom"
                    transaction = rpc(local,"eth_getTransactionByHash",[h])
                    assert (transaction["from"].lower() == tx["from"].lower() and transaction["to"].lower() == tx["to"].lower()
                            and transaction["input"] == tx["data"]), "transaction binding"
                    trace = rpc(local,"debug_traceTransaction",[h,{"tracer":"callTracer"}])
                    check_trace_binding(trace, transaction, receipt)
                    assert any(call.get("to","").lower() == f["core"].lower() for call in trace_calls(trace)), "missing Diamond call"
                    result = {"case":case, "count":count, "mode":mode, "routeHops":hops, "path":path, "idleSeconds":idle,
                        "repeat":repeat, "gasUsed":gas, "quoteDelta":quote, "underlyingSwaps":underlying,
                        "before":before, "after":after, "receipt":receipt, "transaction":transaction, "trace":trace}
                    (output/f"{case}.json").write_text(json.dumps(result,indent=2)+"\n")
                    rows.append({k:v for k,v in result.items() if k not in ("before","after","receipt","transaction","trace")})
                    print(f"{case}: {gas:,} gas",flush=True)
        if mode in ("buy", "sell"):
            for idle in ((26,) if hops == 4 else (0,1,26)):
                for suffix in ("first","repeat"):
                    a = json.loads((output/f"{name}-hook-idle{idle}h-{suffix}.json").read_text())
                    b = json.loads((output/f"{name}-zap-idle{idle}h-{suffix}.json").read_text())
                    assert a["quoteDelta"] == b["quoteDelta"] and a["before"] == b["before"] and a["after"] == b["after"], "hook/zap accounting equivalence"
        return rows


def run_wallet_round_trip(directory, profile, endpoint, pin):
    name = f"16-buy-4hop-{profile}"
    rows = []
    with prepared_fixture(directory, name, endpoint, pin) as (local, fixture):
        assert fixture["walletProfile"] == profile and sum(h == 0 for h in fixture["routeLengths"]) == 1
        timestamp = int(fixture["blockTimestamp"]) + 26 * 3600 + 3
        rpc(local, "evm_setNextBlockTimestamp", [timestamp - 1])
        rpc(local, "evm_mine", [])
        baseline = rpc(local, "evm_snapshot", [])
        for path in ("hook", "zap"):
            assert rpc(local, "evm_revert", [baseline])
            baseline = rpc(local, "evm_snapshot", [])
            prebuy = snapshot_books(local, fixture)
            assert not prebuy["buyerLocks"] and not prebuy["buyerPositions"]
            assert bool(prebuy["buyerWallet"][0]) == (profile == "established")
            assert prebuy["ownTokenRewards"]["reserve"] > 0
            assert all(asset["basketRewards"]["reserve"] > 0 for asset in prebuy["assets"])
            adapter = fixture["router"] if path == "hook" else fixture["zap"]
            sell_data = fixture["roundTripRouterSellData" if path == "hook" else "roundTripZapSellData"]
            purchase = wallet_receipt(
                local, directory, fixture, profile, path, "buy", adapter, fixture[path+"Data"], timestamp)
            liquidation = wallet_receipt(local, directory, fixture, profile, path, "sell", adapter, sell_data, timestamp + 1)
            assert purchase["after"] == liquidation["before"], "wallet round trip states are discontinuous"
            assert purchase["after"]["buyerWallet"][1] == int(fixture["shares"]), "quote buy did not start warm-up"
            assert liquidation["after"]["buyerShares"] == 0 and liquidation["after"]["buyerWallet"][:2] == [0, 0]
            assert liquidation["after"]["buyerPositions"] == 0
            for old, new in zip(purchase["after"]["assets"], liquidation["after"]["assets"]):
                assert new["basketRewards"]["buyerEarned"] == old["basketRewards"]["buyerEarned"]
            claim_asset = fixture["assets"][0]
            claim_data = calldata("claimBasketHolderReward(uint256,address)", fixture["basketId"], claim_asset)
            claim = wallet_receipt(
                local, directory, fixture, profile, path, "claim", fixture["core"], claim_data, timestamp + 2)
            assert liquidation["after"] == claim["before"], "post-exit claim state is discontinuous"
            assert bool(claim["paid"]) == (profile == "established")
            for item in (purchase, liquidation, claim):
                rows.append({key: value for key, value in item.items()
                             if key not in ("before", "after", "receipt", "transaction", "trace")})
    return rows


def wallet_receipt(url, directory, fixture, profile, path, direction, target, payload, timestamp):
    name = f"wallet-{profile}-{path}-{direction}"
    before = snapshot_books(url, fixture)
    claim_asset = fixture["assets"][0]
    old_balance = read(url, claim_asset, "balanceOf(address)", fixture["buyer"]) if direction == "claim" else None
    tx = {"from": fixture["buyer"], "to": target, "data": payload, "gas": hex(CAP)}
    rpc(url, "evm_setNextBlockTimestamp", [timestamp])
    tx_hash = rpc(url, "eth_sendTransaction", [tx])
    receipt = wait_receipt(url, tx_hash)
    trace = rpc(url, "debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
    if int(receipt["status"], 16) != 1:
        (directory/f"{name}-failure.json").write_text(json.dumps(trace, indent=2)+"\n")
        raise ValueError(f"{name} reverted: " + trace.get("output", ""))
    transaction = rpc(url, "eth_getTransactionByHash", [tx_hash])
    assert (transaction["from"].lower() == fixture["buyer"].lower() and transaction["to"].lower() == target.lower()
            and transaction["input"] == payload), "wallet transaction binding"
    check_trace_binding(trace, transaction, receipt)
    after = snapshot_books(url, fixture)
    gas = int(receipt["gasUsed"], 16)
    assert gas < CAP, "wallet receipt exceeds execution budget"
    row = dict(case=name, profile=profile, path=path, direction=direction, gasUsed=gas,
               before=before, after=after, receipt=receipt, transaction=transaction, trace=trace)
    if direction == "claim":
        earned = before["assets"][0]["basketRewards"]["buyerEarned"]
        payout = read(url, claim_asset, "balanceOf(address)", fixture["buyer"]) - old_balance
        assert payout == earned and after["assets"][0]["basketRewards"]["buyerEarned"] == 0
        assert before["assets"][0]["backing"] == after["assets"][0]["backing"]
        assert before["assets"][0]["physical"] - after["assets"][0]["physical"] == payout
        assert before["buyerShares"] == after["buyerShares"] == 0
        row["paid"] = payout
    else:
        shares = fixture["roundTripSellShares"] if direction == "sell" else fixture["shares"]
        quote, swaps = qualify(before, after, {**fixture, "mode": direction, "shares": shares}, receipt, path)
        row.update(quoteDelta=quote, underlyingSwaps=swaps)
    (directory/f"{name}.json").write_text(json.dumps(row, indent=2)+"\n")
    print(f"{name}: {gas:,} gas", flush=True)
    return row


def export_fixture(directory, commit, count, mode, hops, profile=""):
    env = {**os.environ, "CONVERSION_ASSETS": str(count), "CONVERSION_ROUTE_HOPS": str(hops), "CONVERSION_MODE": mode,
           "CONVERSION_EVIDENCE_OUT": str(directory)+"/", "STATICS_CONVERSION_COMMIT": commit,
           "CONVERSION_WALLET_PROFILE": profile}
    command = ["forge", "test", "--match-path", "test/liquidity/BasketConversionExecutionFixture.t.sol",
               "--match-test", "testExportExecutionFixture", "--no-storage-caching", "--threads", "1", "--rpc-timeout", "120", "-vv"]
    with (directory/f"{count}-{mode}{'-' + profile if profile else ''}-export.log").open("w") as log:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            log.write(fork.redact(line, env))
            log.flush()
        if process.wait():
            raise ValueError(f"fixture export failed: {count} {mode} {profile}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", nargs="+", type=int, default=[2,3,4,7,16])
    parser.add_argument("--modes", nargs="+", choices=["buy","sell","premium","discount"], default=["buy","sell","premium","discount"])
    parser.add_argument("--output", default=".tooling/basket-conversion/execution")
    parser.add_argument("--route-hops", type=int, choices=[1,4], default=1)
    parser.add_argument("--wallet-roundtrips", action="store_true")
    args = parser.parse_args()
    if args.wallet_roundtrips:
        args.counts, args.modes, args.route_hops = [16], ["buy"], 4
    elif args.route_hops == 4 and (args.counts != [16] or set(args.modes) != {"buy","sell"}):
        parser.error("four-hop qualification uses --counts 16 --modes buy sell")
    endpoint = os.environ["STATICS_CONVERSION_POSTCUT_RPC"]
    pin = fork.verify_pin(endpoint, os.environ)
    output = (ROOT/args.output).resolve()
    output.mkdir(parents=True,exist_ok=False)
    commit = subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    rows = []
    if args.wallet_roundtrips:
        for profile in ("fresh", "established"):
            export_fixture(output, commit, 16, "buy", 4, profile)
            rows.extend(run_wallet_round_trip(output, profile, endpoint, pin))
    else:
        for count in args.counts:
            for mode in args.modes:
                export_fixture(output, commit, count, mode, args.route_hops)
                rows.extend(run(output, count, mode, endpoint, pin, args.route_hops))
    manifest = {"commit":commit,"fork":pin,"kind":"local-anvil-receipts","gasLimit":2**24,"qualifiedGasMaximum":CAP,
        "counts":args.counts,"modes":args.modes,"routeHops":args.route_hops,"walletRoundTrips":args.wallet_roundtrips,
        "liquidityScope":"one pinned hop plus three local ERC-20 bridge hops" if args.route_hops == 4 else "pinned underlying pools","results":rows,
        "sourceSha256":{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/"src").rglob("*.sol"))},
        "evidenceSha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.glob("*.json")) if p.name != "manifest.json"}}
    (output/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Conversion receipt qualification failed:",type(error).__name__,fork.redact(str(error),os.environ),flush=True)
        raise SystemExit(1)
