"""Validate mined calls and ABI data shared by the Phase 2 outcome witnesses."""

from eth_abi import decode
from eth_abi.grammar import parse

from execution_evidence import require
from phase_two_runtime import keccak
from selector_evidence import _bound_transaction, _frame_at, _verify_abi, _verify_frame, selector


def _require_receipt(sample):
    receipt = sample.get("receipt") if isinstance(sample, dict) else None
    require(isinstance(receipt, dict) and receipt.get("status") in ("0x0", "0x1")
            and isinstance(receipt.get("logs"), list)
            and all(isinstance(receipt.get(field), str) for field in
                    ("transactionHash", "blockHash", "blockNumber", "to", "from")),
            "missing or malformed outcome receipt")
    return receipt


def signature_types(signature):
    args = signature[signature.index("("):]
    return tuple(part.to_type_str() for part in parse(args).components) if args != "()" else ()


def input_args(signature, calldata):
    return decode(signature_types(signature), bytes.fromhex(calldata[10:]))


def typed_revert(output, error):
    require(isinstance(output, str) and output.lower().startswith(selector(error)), "wrong typed outcome error")
    _verify_abi(signature_types(error), output[10:])


def bound_case(row, sample, target, signature, diamond, selectors, minimum, *, root_only=False):
    selected = selector(signature)
    _require_receipt(sample)
    receipt, trace = _bound_transaction(sample, row, require_block=True)
    path = row["callPath"]
    frame, parents = _frame_at(trace, path)
    require(int(receipt["blockNumber"], 16) > minimum and row["blockNumber"] == receipt["blockNumber"],
            "outcome receipt does not follow its checkpoint")
    require((not root_only or not path) and frame["type"] == "CALL"
            and row["to"].lower() == frame["to"].lower() == target
            and row["sender"].lower() == frame["from"].lower()
            and row["selector"].lower() == frame["input"][:10].lower() == selected
            and row["calldata"].lower() == frame["input"].lower(), "outcome target, sender or selector drift")
    _verify_abi(signature_types(signature), frame["input"][10:])
    if target == diamond:
        require(selected in selectors and selectors[selected]["signature"] == signature,
                "outcome selector missing from installed Diamond ABI")
        _verify_frame(frame, diamond, selected, selectors[selected])
    return receipt, trace, frame, parents


def check_result(receipt, frame, parents, row, error):
    status = "0x0" if error else "0x1"
    require(row["status"] == receipt["status"] == status, "wrong mined outcome status")
    if not error:
        require(not any(node.get("error") for node in [frame, *parents]), "successful outcome rolled back")
        return
    require(frame.get("error") and not receipt["logs"], "rejected outcome did not revert")
    typed_revert(frame.get("output"), error)


def row_for_receipt(sample):
    receipt, tx = _require_receipt(sample), sample["transaction"]
    return dict(blockHash=receipt["blockHash"], transactionHash=receipt["transactionHash"],
                blockNumber=receipt["blockNumber"], callPath=[], to=receipt["to"], sender=receipt["from"],
                calldata=tx["input"], selector=tx["input"][:10], status=receipt["status"])


def ordered(rows, *labels):
    heights = [int(rows[name]["blockNumber"], 16) for name in labels]
    require(all(a < b for a, b in zip(heights, heights[1:])), "outcome recovery order drift: " + labels[0])


def same_call(rows, first, second):
    ordered(rows, first, second)
    require(all(rows[first][key].lower() == rows[second][key].lower() for key in ("to", "sender", "calldata")),
            "outcome retry changed target, sender or calldata: " + first)


def transfers(receipt, asset, sender=None, receiver=None):
    topic = "0x" + keccak(b"Transfer(address,address,uint256)").hex()
    return [int(log["data"], 16) for log in receipt["logs"]
            if log["address"].lower() == asset and len(log["topics"]) == 3 and log["topics"][0] == topic
            and (sender is None or int(log["topics"][1], 16) == int(sender, 16))
            and (receiver is None or int(log["topics"][2], 16) == int(receiver, 16))]
