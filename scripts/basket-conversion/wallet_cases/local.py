"""Capture execution evidence and control impersonation on the rehearsal fork."""

from contextlib import ExitStack, contextmanager
from time import sleep


# At most six seconds of retry delays; each RPC retains its own timeout.
MINED_TRANSACTION_ATTEMPTS = 120


def _mined_transaction(rpc, tx_hash, receipt):
    fields = ("blockHash", "blockNumber", "transactionIndex")
    if receipt.get("transactionHash") != tx_hash or any(receipt.get(field) is None for field in fields):
        raise ValueError("wallet receipt has no matching mined identity")
    expected = {"hash": tx_hash, **{field: receipt[field] for field in fields}}
    for attempt in range(MINED_TRANSACTION_ATTEMPTS):
        transaction = rpc("eth_getTransactionByHash", [tx_hash])
        if isinstance(transaction, dict) and all(transaction.get(field) == value for field, value in expected.items()):
            return transaction
        pending = (isinstance(transaction, dict) and transaction.get("hash") == tx_hash
                   and all(field in transaction and transaction[field] is None for field in fields))
        if transaction is not None and not pending:
            raise ValueError("wallet transaction differs from the receipt's mined identity")
        if attempt + 1 < MINED_TRANSACTION_ATTEMPTS:
            sleep(0.05)
    raise ValueError("wallet transaction did not match the receipt's mined identity")


@contextmanager
def impersonated(run, actors):
    with ExitStack() as cleanup:
        for actor in dict.fromkeys(actors):
            run.rpc("anvil_impersonateAccount", [actor])
            cleanup.callback(run.rpc, "anvil_stopImpersonatingAccount", [actor])
        yield


def mined_evidence(rpc, tx_hash, request, receipt, block=None):
    """Capture each trace once before the wallet case snapshot is reverted."""
    transaction = _mined_transaction(rpc, tx_hash, receipt)
    if block is None:
        block = rpc("eth_getBlockByHash", [receipt["blockHash"], False])
    if (not isinstance(block, dict) or block.get("hash") != receipt["blockHash"]
            or block.get("number") != receipt["blockNumber"]):
        raise ValueError("wallet block differs from mined receipt")
    trace = rpc("debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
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
