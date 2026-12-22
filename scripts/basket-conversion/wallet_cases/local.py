"""Capture execution evidence and control impersonation on the rehearsal fork."""

from contextlib import ExitStack, contextmanager


@contextmanager
def impersonated(run, actors):
    with ExitStack() as cleanup:
        for actor in dict.fromkeys(actors):
            run.rpc("anvil_impersonateAccount", [actor])
            cleanup.callback(run.rpc, "anvil_stopImpersonatingAccount", [actor])
        yield


def mined_evidence(rpc, tx_hash, request, receipt, block=None):
    """Capture each trace once before the wallet case snapshot is reverted."""
    transaction = rpc("eth_getTransactionByHash", [tx_hash])
    if block is None:
        block = rpc("eth_getBlockByNumber", [receipt["blockNumber"], False])
    trace = rpc("debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
    if receipt["transactionHash"] != tx_hash or transaction["hash"] != tx_hash:
        raise ValueError("wallet transaction hash differs")
    return {
        "tx": request,
        "receipt": receipt,
        "transaction": transaction,
        "block": {key: block[key] for key in ("hash", "number", "timestamp", "transactions")},
        "trace": trace,
    }


class ViewRecorder:
    """Retain the first successful original-Diamond read for each selector."""

    def __init__(self, root, core, rpc):
        self.root = root
        self.core = core.lower()
        self.rpc = rpc
        self.selectors = set()

    def prepare(self, calls):
        """Anchor new Diamond selectors without replaying or delaying the other reads."""
        pending = set()
        block = None
        params = []
        for target, payload in calls:
            selector = payload[:10].lower()
            tag = "latest"
            if (target.lower() == self.core and len(selector) == 10
                    and selector not in self.selectors and selector not in pending):
                if block is None:
                    block = self.rpc("eth_getBlockByNumber", ["latest", False])
                tag = block["number"]
                pending.add(selector)
            params.append([{"to": target, "data": payload}, tag])
        return params, block

    def record(self, params, block, result):
        request, tag = params
        if tag == "latest":
            return
        from execution_evidence import append, view_block

        selector = request["data"][:10]
        append(self.root / "observed-views.jsonl", {
            "scenario": self.root.name,
            "status": "0x1",
            "request": request,
            "to": request["to"],
            "selector": selector,
            "result": result,
            "blockHash": block["hash"],
            "blockNumber": tag,
            "blockFile": view_block(self.root, block),
        })
        self.selectors.add(selector.lower())

    def call(self, target, payload):
        (params,), block = self.prepare([(target, payload)])
        result = self.rpc("eth_call", params)
        self.record(params, block, result)
        return result

    def read_words(self, target, payload):
        raw = self.call(target, payload)[2:]
        if len(raw) % 64:
            raise ValueError("unexpected ABI word length")
        return [int(raw[i : i + 64], 16) for i in range(0, len(raw), 64)]
