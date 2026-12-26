"""Validate the rehearsal endpoints and hand off the upstream without logging it."""
import errno
import os
import re
import sys
import time
from urllib.parse import parse_qsl, unquote, urlsplit


def loopback_port(endpoint):
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
        if port and endpoint == f"http://127.0.0.1:{port}":
            return port
    except ValueError:
        pass
    raise ValueError("rehearsal RPC must be http://127.0.0.1:<port>")


def upstream_url(environment):
    endpoint = environment.get("ROBINHOOD_MAINNET", "")
    if not endpoint:
        raise ValueError("export ROBINHOOD_MAINNET before starting the rehearsal")
    try:
        parsed = urlsplit(endpoint)
        if (parsed.scheme in ("http", "https") and parsed.hostname
                and not parsed.fragment and all(char.isprintable() and not char.isspace() for char in endpoint)):
            return endpoint
    except ValueError:
        pass
    raise ValueError("ROBINHOOD_MAINNET must be an HTTP or HTTPS RPC URL")


def rpc_identities(endpoint):
    parsed = urlsplit(endpoint)
    values = {endpoint, parsed.netloc, parsed.hostname, parsed.username, parsed.password,
              *(value for _, value in parse_qsl(parsed.query)), *parsed.path.split("/")}
    return sorted({value for item in values if item for value in (item, unquote(item))}, key=len, reverse=True)


def redact(line, identities):
    if not identities:
        return line
    return re.sub("|".join(map(re.escape, identities)), "<private-rpc>", line)


def handoff(path, endpoint, timeout=10):
    """Write once when the detached process opens the private FIFO for reading."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError as error:
            if error.errno != errno.ENXIO or time.monotonic() >= deadline:
                raise ValueError("Anvil did not accept the upstream RPC handoff") from None
            time.sleep(0.05)
    with os.fdopen(descriptor, "wb", buffering=0) as writer:
        payload = (endpoint + "\n").encode()
        if len(payload) > os.fpathconf(writer.fileno(), "PC_PIPE_BUF"):
            raise ValueError("upstream RPC is too long for the Anvil handoff")
        if writer.write(payload) != len(payload):
            raise ValueError("Anvil upstream RPC handoff was incomplete")


if __name__ == "__main__":
    try:
        mode, *arguments = sys.argv[1:]
        if mode == "port":
            print(loopback_port(arguments[0]))
        elif mode == "validate-upstream":
            upstream_url(os.environ)
        elif mode == "handoff":
            handoff(arguments[0], upstream_url(os.environ))
        elif mode == "redact":
            identities = rpc_identities(upstream_url(os.environ))
            for line in sys.stdin:
                print(redact(line, identities), end="", flush=True)
        else:
            raise ValueError("unknown rehearsal RPC operation")
    except (OSError, ValueError) as error:
        # A URL decoding or transport exception can contain endpoint details.
        if type(error) is not ValueError:
            raise SystemExit("Anvil RPC setup failed") from None
        raise SystemExit(str(error)) from None
