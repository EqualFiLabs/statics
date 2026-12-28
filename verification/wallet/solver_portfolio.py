"""Race pinned solver strategies for one unchanged Halmos query."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sys
import tempfile

MODEL_UNAVAILABLE = b'(error "cannot get model unless after a SAT or UNKNOWN response.")'
Z3_MODEL_UNAVAILABLE = re.compile(rb'\(error "line [1-9][0-9]* column [1-9][0-9]*: model is not available"\)')


def complete_model(data):
    """Check one balanced model list; Halmos retains its normal parsing and refinement checks."""
    depth, index, quoted, symbol, closed = 0, 0, False, False, False
    while index < len(data):
        value = data[index]
        if quoted:
            if value == 34:
                if index + 1 < len(data) and data[index + 1] == 34:
                    index += 2
                    continue
                quoted = False
        elif symbol:
            if value == 124:
                symbol = False
        elif value == 59:
            end = data.find(b"\n", index)
            index = len(data) if end < 0 else end
            continue
        elif value in b" \t\r\n":
            pass
        elif closed:
            return False
        elif value == 40:
            depth += 1
        elif value == 41:
            depth -= 1
            if depth < 0:
                return False
            closed = depth == 0
        elif depth < 2:
            return False
        elif value == 34:
            quoted = True
        elif value == 124:
            symbol = True
        index += 1
    return closed and depth == 0 and not quoted and not symbol


def answer(returncode, output, *, solver=None, error=b""):
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return None
    # Halmos requests a model after every query. Pinned Z3 exits 1 after a
    # completed UNSAT answer solely because that subsequent request has no model.
    if (solver == "z3" and returncode == 1 and not error and len(lines) == 2
            and lines[0] == b"unsat" and Z3_MODEL_UNAVAILABLE.fullmatch(lines[1])):
        return "unsat"
    if returncode != 0:
        return None
    if lines[0] == b"unsat" and lines[1:] in ([], [MODEL_UNAVAILABLE]):
        return "unsat"
    if (lines[0] == b"sat" and len(lines) > 1
            and not any(line.startswith(b"(error") or line in (b"sat", b"unsat", b"unknown")
                        for line in lines[1:]) and complete_model(b"\n".join(lines[1:]))):
        return "sat"
    return None


def commands(query):
    base = ["cvc5", "--lang=smt2", "--produce-models", "--bv-solver=bitblast"]
    first = (base + [str(query)] if query.name.endswith(".refined.smt2")
             else ["z3", "-smt2", str(query)])
    return [first, base + ["--bv-abstraction", str(query)]]


async def race(arguments, record=None):
    children, tasks = [], {}
    winner, failure, reason = None, None, "incomplete"
    try:
        for index, args in enumerate(arguments):
            child = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            children.append(child)
            tasks[asyncio.create_task(child.communicate())] = index
        pending = set(tasks)
        while pending and winner is None:
            finished, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            accepted = []
            for task in finished:
                index = tasks[task]
                output, error = task.result()
                status = answer(children[index].returncode, output,
                                solver=Path(arguments[index][0]).name, error=error)
                if status is not None:
                    accepted.append((index, status, output, error))
            if len({row[1] for row in accepted}) > 1:
                break
            if accepted:
                winner = min(accepted, key=lambda row: row[0])
    except BaseException as error:
        failure = error
    finally:
        for child in children:
            if child.returncode is None:
                try:
                    child.kill()
                except ProcessLookupError:
                    pass
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(child.wait() for child in children), return_exceptions=True)
        records = []
        for task, index in tasks.items():
            row = dict(strategy=index, returncode=children[index].returncode, status="incomplete")
            if not task.cancelled() and task.exception() is None:
                output, error = task.result()
                row.update(status=answer(children[index].returncode, output,
                                         solver=Path(arguments[index][0]).name, error=error) or "incomplete",
                           stdout=output, stderr=error)
            records.append(row)
        statuses = {row["status"] for row in records if row["status"] in ("sat", "unsat")}
        if failure is not None:
            winner, reason = None, type(failure).__name__
        elif len(statuses) > 1:
            winner, reason = None, "conflicting responses"
        elif winner is not None:
            reason = "accepted"
        if record is not None:
            record(winner, records, reason)
    if failure is not None:
        raise failure
    return winner, records


async def solve(query, record):
    current = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, current.cancel)
    return await race(commands(query), record)


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9]+(?:\.refined)?\.smt2", Path(sys.argv[1]).name):
        return 2
    os.umask(0o077)
    content = Path(sys.argv[1]).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    parent = Path.cwd() / "accounting-solvers"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix=digest + "-", dir=parent))
    refined = Path(sys.argv[1]).name.endswith(".refined.smt2")
    query = destination / ("query.refined.smt2" if refined else "query.smt2")
    query.write_bytes(content)

    def record(winner, records, reason):
        metadata = []
        for row in records:
            data = dict(row)
            for stream in ("stdout", "stderr"):
                (destination / f"strategy-{row['strategy']}.{stream}").write_bytes(data.pop(stream, b""))
            data["configuration"] = commands(query)[row["strategy"]][:-1]
            metadata.append(data)
        (destination / "result.json").write_text(json.dumps(dict(
            querySha256=digest, inputFile=query.name, phase="refined" if refined else "raw",
            winner=winner[0] if winner else None,
            termination=reason, strategies=metadata), indent=2))

    try:
        winner, _ = asyncio.run(solve(query, record))
    except (Exception, asyncio.CancelledError, KeyboardInterrupt):
        return 2
    if winner is None:
        sys.stdout.buffer.write(b"unknown\n")
        return 1
    # Archive the exact worker response above; the caller only needs the UNSAT
    # status, not the expected error from the subsequent model request.
    sys.stdout.buffer.write(b"unsat\n" if winner[1] == "unsat" else winner[2])
    sys.stderr.buffer.write(winner[3])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
