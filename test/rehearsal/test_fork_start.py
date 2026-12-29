"""Exercise the actual tmux handoff with local command doubles and no RPC."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts/phase-one-rehearsal"
ENDPOINT = "https://fixture-user:fixture-pass@fixture.invalid/api/fixture-token?k=fixture-query"
BLOCK = "150000000"
HASH = "0x" + "aa" * 32
STUB = '''
import os
from pathlib import Path
import signal
import sys
from urllib.parse import urlsplit

command, *args = sys.argv[1:]
mode = Path(command).name
tmp = Path(__file__).parent
secret = os.environ['ROBINHOOD_MAINNET']
if mode == 'python3':
    if Path(args[0]).name == 'chain_gas_policy.py':
        Path(args[2]).write_text('{}')
    else:
        os.execv(sys.executable, [sys.executable, *args])
elif mode == 'anvil':
    assert args[args.index('--fork-url') + 1] == secret == ENDPOINT
    assert args[args.index('--fork-block-number') + 1] == BLOCK
    assert args[args.index('--host') + 1] == '127.0.0.1'
    p = urlsplit(secret)
    print(secret, p.netloc, p.hostname, p.username, p.password, p.path, p.query, flush=True)
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    (tmp / 'ready').touch()
    while True:
        signal.pause()
elif mode == 'cast':
    local = os.environ['STATICS_REHEARSAL_RPC_URL']
    if args[0] == 'wallet':
        print('0x' + '11' * (20 if args[1] == 'address' else 32))
        sys.exit(0)
    url = args[args.index('--rpc-url') + 1]
    if url == secret:
        assert args[0] in ('block', 'block-number')
    else:
        assert url == local
        if not (tmp / 'ready').exists():
            sys.exit(1)
    if args[0] == 'block':
        print('0x' + 'bb' * 32 if url == local and os.environ.get('TEST_BAD_PIN') else HASH)
    elif args[0] == 'block-number':
        print(BLOCK)
    elif args[0] == 'chain-id':
        print('4663')
    elif args[0] == 'code':
        print('0x01')
    else:
        assert args[0] == 'rpc'
'''


@unittest.skipUnless(shutil.which("tmux") and shutil.which("jq"), "requires tmux and jq")
class ForkStartTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="statics-fork-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.artifacts = self.root / "fork artifacts"
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        stub = self.root / "stub.py"
        stub.write_text(f"ENDPOINT = {ENDPOINT!r}\nBLOCK = {BLOCK!r}\nHASH = {HASH!r}\n" + STUB)
        binaries = self.root / "bin"
        binaries.mkdir()
        for name in ("anvil", "cast", "python3"):
            executable = binaries / name
            executable.write_text(f'#!/usr/bin/env bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(stub))} "$0" "$@"\n')
            executable.chmod(0o700)
        self.env = {**os.environ, "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
                    "TMUX_TMPDIR": str(self.runtime), "TMPDIR": str(self.runtime),
                    "UNRELATED_RPC": "https://unrelated.invalid/private",
                    "STATICS_REHEARSAL_ARTIFACT_ROOT": str(self.artifacts),
                    "STATICS_REHEARSAL_RPC_URL": "http://127.0.0.1:18545", "ROBINHOOD_MAINNET": ENDPOINT,
                    "STATICS_REHEARSAL_FORK_BLOCK": BLOCK, "STATICS_REHEARSAL_FORK_HASH": HASH,
                    "STATICS_REHEARSAL_ANVIL_SESSION_SUFFIX": "phase-two"}
        self.env.pop("TMUX", None)
        self.addCleanup(self.clean_sessions)

    def run_script(self, name):
        return subprocess.run(["bash", "-x", str(SCRIPTS / name)], cwd=ROOT, env=self.env,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)

    def tmux(self, session, *args):
        env = {key: value for key, value in self.env.items() if key != "ROBINHOOD_MAINNET"}
        return subprocess.run(["tmux", "-L", session, *args], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=5)

    def clean_sessions(self):
        for socket in self.runtime.glob("tmux-*/statics-p1-*"):
            self.tmux(socket.name, "kill-server")

    def assert_redacted(self, text):
        for value in (ENDPOINT, "fixture.invalid", "fixture-user", "fixture-pass", "fixture-token", "fixture-query"):
            self.assertNotIn(value, text)

    def test_handoff_keeps_private_data_out_of_tmux_and_logs_and_stops(self):
        result = self.run_script("start-fork.sh")
        self.assertEqual(result.returncode, 0, result.stdout)
        [run] = [path for path in self.artifacts.iterdir() if path.is_dir()]
        state = (run / "state.env").read_text()
        session = next(line.split("=", 1)[1] for line in state.splitlines() if line.startswith("ANVIL_SESSION="))
        tmux_environment = self.tmux(session, "show-environment", "-g")
        tmux_command = self.tmux(session, "list-panes", "-F", "#{pane_start_command}")
        self.assertEqual(tmux_environment.returncode, 0, tmux_environment.stdout)
        self.assertEqual(tmux_command.returncode, 0, tmux_command.stdout)
        self.assertNotIn("ROBINHOOD_MAINNET=", tmux_environment.stdout)
        self.assertNotIn("UNRELATED_RPC=", tmux_environment.stdout)
        log = (run / "anvil.log").read_text()
        self.assertIn("<private-rpc>", log)
        self.assert_redacted("\n".join((log, state, tmux_environment.stdout, tmux_command.stdout, result.stdout)))
        self.assertEqual(list(self.runtime.glob("statics-anvil.*")), [])
        stopped = self.run_script("stop-fork.sh")
        self.assertEqual(stopped.returncode, 0, stopped.stdout)
        self.assertNotEqual(self.tmux(session, "has-session", "-t", "=" + session).returncode, 0)

    def test_pin_failure_stops_the_new_session_and_removes_handoff(self):
        self.env["TEST_BAD_PIN"] = "1"
        result = self.run_script("start-fork.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fork block hash", result.stdout)
        self.assert_redacted(result.stdout)
        self.assertFalse((self.artifacts / "current.env").exists())
        for socket in self.runtime.glob("tmux-*/statics-p1-*"):
            self.assertNotEqual(self.tmux(socket.name, "has-session", "-t", "=" + socket.name).returncode, 0)
        self.assertEqual(list(self.runtime.glob("statics-anvil.*")), [])

    def test_rejects_non_loopback_before_any_rpc(self):
        self.env["STATICS_REHEARSAL_RPC_URL"] = "https://outside.invalid:443"
        result = self.run_script("start-fork.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("http://127.0.0.1:<port>", result.stdout)
        self.assertFalse(self.artifacts.exists())
