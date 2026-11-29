# /// script
# requires-python = ">=3.11"
# dependencies = ["eth-account==0.14.0", "eth-abi==6.0.0", "eth-utils==6.0.0", "requests==2.34.2"]
# ///
"""The BEX Riddle kit: compile your solver, simulate and send a claim, check your payment.
Your key comes from --key-file, RIDDLE_KEY or ./riddle.key, never from the command line."""

import argparse
import dataclasses
import hashlib
import json
import os
import pathlib
import platform
import random
import subprocess
import sys
import time
import uuid
from urllib.parse import urlparse

import requests
from eth_abi import decode, encode
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import keccak, to_checksum_address

# The session: updated at each release.
DEFAULTS = {
    "riddle": "0x4A805401E83F59D75c0311Fab3330D1b0a157C06",
    "rpc": "https://rpc.eurekabuilder.xyz",
    "chain_rpc": "https://ethereum-rpc.publicnode.com",
}

SOLVE = "solve(address,uint16)"
CLAIM = "claim(address,uint16,uint32[64])"
CHALLENGE_SLOT, BLOCK_SLOT = 3, 4  # Riddle storage: challengeHash, challengeBlock
DIFFICULTY_SLOT = 5  # open (byte 0), k (byte 1), d (byte 2) and settledCount, from the low end
# keccak256("riddle-kit-compute")[-20:]: an empty address, where the builder installs the solver code
CODE_HOME = "0x6379b2af3e083960ed8de7e9fa79f1117c5c9da9"
PLACEHOLDER = bytes.fromhex("7123581321345589144233377610987159725844")
MAX_CODE = 24_576
# solc 0.8.24 and its sha256, from binaries.soliditylang.org/<platform>/list.json. The macOS build is universal.
SOLC_BUILDS = {
    "linux": ("linux-amd64/solc-linux-amd64-v0.8.24+commit.e11b9ed9",
              "fb03a29a517452b9f12bcf459ef37d0a543765bb3bbc911e70a87d6a37c30d5f"),
    "darwin": ("macosx-amd64/solc-macosx-amd64-v0.8.24+commit.e11b9ed9",
               "cc2d44c706905ccc382f484625dff61d741e0c24232d226f139a6835fc644f3f"),
    "win32": ("windows-amd64/solc-windows-amd64-v0.8.24+commit.e11b9ed9.exe",
              "580ee56b61bbcaad953117e1e4a0874d90e6af5cb4ce4359571d7da25f6620e9"),
}
# foundry.toml's settings, so `compile` writes the same bytes as `make build`.
SOLC_SETTINGS = {
    "optimizer": {"enabled": True, "runs": 200},
    "evmVersion": "cancun",
    "metadata": {"bytecodeHash": "none", "appendCBOR": False},
    "outputSelection": {"*": {"Solver": ["abi", "evm.deployedBytecode.object",
                                         "evm.deployedBytecode.immutableReferences"]}},
}
GENESIS, SLOT_SECONDS = 1606824023, 12  # mainnet
WINNERS = 20
LOG_WINDOW = 7200  # ~1 day of blocks: for a round older than that, status sees only part of its logs
TX_GAS_CAP = 16_777_216  # EIP-7825: the most gas one transaction may use
NOT_IMPLEMENTED = "0xd6234725"  # NotImplemented(): the template before findNonce is written
KEY_FILE = "riddle.key"
LOG_RETRIES, LOG_RETRY_S = 3, 1.5  # eth_getLogs on a node a block behind: retry, it catches up
# The builder runs few simulates at once and answers the rest "busy" at once: retry after a random pause.
BUSY_RETRIES, BUSY_PAUSE_S = 10, (0.5, 2.0)
# A public node answers too many requests from one address (a room on one Wi-Fi) with 403 or 429: retry.
RATE_RETRIES, RATE_PAUSE_S = 5, (1.0, 3.0)
# A claim lands only in a block of ours won by a BEX arm: one in tens of blocks. 100 slots is about 20 minutes.
DEFAULT_SLOTS = 100

HINTS = {
    "access rejected": "access rejected: this builder has not admitted your signer to BEX. Send your address to the organizers.",
    "not profitable": "not profitable: your tip pays the claim's gas (it is taken from your reward), and it is "
                      "below that gas. Raise --tip-bps.",
    "Compute reverted": "your solver reverted: check it with `make test`.",
    "Execute reverted": "Riddle.claim reverted: a wrong nonce, a second claim this round, or a closed round.",
    "HTTP 403": "rate-limited by the node: run the same command again in a few seconds.",
    "HTTP 429": "rate-limited by the node: run the same command again in a few seconds.",
}
# At the full tip --tip-bps cannot rise: the round's max tip is below the claim's gas at today's base fee.
MAX_TIP_HINT = ("not profitable: your tip is already the round's max tip (--tip-bps 10000), and it is below the "
                "claim's gas at today's base fee.")
MAX_TIP_BPS = 10_000

_clock, _sleep, _run = time.time, time.sleep, subprocess.run


class RpcError(Exception):
    pass


def hexs(b: bytes) -> str:
    return "0x" + b.hex()


def word(n: int) -> str:
    return hexs(n.to_bytes(32, "big"))


def solve_calldata(player: str, tip_bps: int) -> bytes:
    return keccak(text=SOLVE)[:4] + encode(["address", "uint16"], [player, tip_bps])


def claim_request(*, riddle: str, key: bytes, tip_bps: int, target: int, uuid: str, code: bytes) -> dict:
    calldata = solve_calldata(Account.from_key(key).address, tip_bps)
    return {
        "targetBlock": target,
        "replacementUuid": uuid,
        "replacementSeqNumber": target,
        "bex": {
            "compute": {"to": CODE_HOME, "calldata": hexs(calldata), "code": hexs(code)},
            "execute": {"to": riddle.lower(), "selector": hexs(keccak(text=CLAIM)[:4]),
                        "prefixArgs": "0x", "appendComputeResult": True},
        },
    }


def send_body(request: dict, method: str = "bex_sendBundle") -> bytes:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": [request]}
    return json.dumps(body, separators=(",", ":"), sort_keys=True).encode()


def flashbots_header(key: bytes, body: bytes) -> str:
    acct = Account.from_key(key)
    sig = acct.sign_message(encode_defunct(text=hexs(keccak(body))))
    return f"{acct.address}:{hexs(sig.signature)}"


def claim_overrides(riddle: str, block: int, challenge: bytes | None = None) -> dict:
    """This block's challenge, as if the setter had written it."""
    challenge = os.urandom(32) if challenge is None else challenge
    return {riddle: {"stateDiff": {word(CHALLENGE_SLOT): hexs(challenge), word(BLOCK_SLOT): word(block)}}}


def set_difficulty(slot: int, k: int | None, d: int | None) -> int:
    """The difficulty slot with k and d replaced, the other fields kept."""
    for shift, value in ((8, k), (16, d)):
        if value is not None:
            slot = slot & ~(0xFF << shift) | value << shift
    return slot


def next_send(now: float, genesis: int, sps: int, send_ms: int = 2000) -> float:
    """`send_ms` into the current slot, or into the next one if that time has passed."""
    t = genesis + (now - genesis) // sps * sps + send_ms / 1000
    return t if t >= now else t + sps


def say(message: str, stream=None, tip_bps: int | None = None) -> None:
    stream = stream or sys.stderr
    print(message, file=stream)
    if "not profitable" in message and tip_bps == MAX_TIP_BPS:
        print(MAX_TIP_HINT, file=stream)
    elif hint := next((h for needle, h in HINTS.items() if needle in message), None):
        print(hint, file=stream)


def host(url: str) -> str:
    return urlparse(url).netloc or url  # a URL path can carry an API key


def post(session, url: str, body: bytes, headers: dict, timeout: float):
    try:
        r = session.post(url, data=body, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise RpcError(f"{host(url)}: {type(e).__name__}") from None
    if r.status_code != 200:
        raise RpcError(f"{host(url)}: HTTP {r.status_code}")
    try:
        j = r.json()
    except ValueError:
        raise RpcError(f"{host(url)}: answer is not JSON") from None
    if "error" in j:
        msg = str((j["error"] or {}).get("message", j["error"])).splitlines()[0][:200]
        raise RpcError(f"{host(url)}: {msg}")
    return j.get("result")


class Chain:
    def __init__(self, url: str, session):
        self.url, self.session = url, session

    def rpc(self, method: str, params: list):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        for attempt in range(RATE_RETRIES):
            try:
                res = post(self.session, self.url, body, {"Content-Type": "application/json"}, 10)
                break
            except RpcError as e:
                if not ("HTTP 403" in str(e) or "HTTP 429" in str(e)):
                    raise
                if attempt == 0:
                    print("the node is rate-limiting requests, retrying", file=sys.stderr, flush=True)
                _sleep(random.uniform(*RATE_PAUSE_S))
        else:
            # the last try: its error goes up as is, with the rate-limit hint
            res = post(self.session, self.url, body, {"Content-Type": "application/json"}, 10)
        if res is None and method != "eth_getTransactionReceipt":
            raise RpcError(f"{host(self.url)}: empty result for {method}")
        return res

    def block_number(self) -> int:
        return int(self.rpc("eth_blockNumber", []), 16)

    def gas_limit(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", ["latest", False])["gasLimit"], 16)

    def call(self, to: str, data: bytes) -> bytes:
        return bytes.fromhex(self.rpc("eth_call", [{"to": to, "data": hexs(data)}, "latest"])[2:])


class Riddle:
    def __init__(self, chain: Chain, address: str):
        self.chain, self.address = chain, address

    def view(self, sig: str, out_types: list, in_types: tuple = (), args: tuple = ()) -> tuple:
        return decode(out_types, self.chain.call(self.address, keccak(text=sig)[:4] + encode(list(in_types), list(args))))

    def challenge(self) -> tuple[bytes, int, int, bool]:
        return self.view("challenge()", ["bytes32", "uint256", "uint256", "bool"])

    def claims(self, round_: int, player: str) -> tuple[bool, bool, int]:
        return self.view("claims(uint256,address)", ["bool", "bool", "uint128"], ["uint256", "address"], [round_, player])

    def uint(self, sig: str) -> int:
        return self.view(sig, ["uint256"])[0]

    def events(self, sig: str, from_block: int, to_block="latest") -> list[tuple]:
        """(block, *fields) in log order: block, then log index."""
        types = sig[sig.index("(") + 1:-1].split(",")
        query = [{"address": self.address, "topics": [hexs(keccak(text=sig))],
                  "fromBlock": hex(from_block), "toBlock": to_block}]
        for attempt in range(LOG_RETRIES + 1):
            try:
                logs = self.chain.rpc("eth_getLogs", query)
                break
            except RpcError as e:
                # A public node is several nodes behind one URL: the one answering can be a block behind the one
                # that gave the head. It catches up in a second or two.
                if "beyond current head" not in str(e) or attempt == LOG_RETRIES:
                    raise
                _sleep(LOG_RETRY_S)
        logs.sort(key=lambda l: (int(l["blockNumber"], 16), int(l["logIndex"], 16)))
        return [(int(l["blockNumber"], 16), *decode(types, bytes.fromhex(l["data"][2:]))) for l in logs]

    def claimed(self, from_block: int, round_: int, to_block="latest") -> list[tuple[str, int, int]]:
        """(player, tip, block) in log order: the order the owner settles in."""
        rows = self.events("Claimed(uint256,address,uint256,uint256)", from_block, to_block)
        return [(to_checksum_address(p), tip, b) for _, rd, p, tip, b in rows if rd == round_]

    def settled(self, from_block: int, round_: int) -> dict[str, tuple[int, int]]:
        """player -> (place, reward). `Settled.position` is 0-based; a place is 1-based."""
        rows = self.events("Settled(uint256,uint256,address,uint256)", from_block)
        return {p.lower(): (pos + 1, reward) for _, rd, pos, p, reward in rows if rd == round_}

    def last_set(self, head: int) -> int | None:
        """The block of the setter's last write in the last 300 blocks (~1 h)."""
        rows = self.events("ChallengeSet(uint256,bytes32,uint256)", max(0, head - 300), hex(head))
        return rows[-1][0] if rows else None


@dataclasses.dataclass
class Config:
    riddle: str
    rpc: str
    chain_rpc: str
    key: bytes = dataclasses.field(repr=False)
    code: bytes = b""
    tip_bps: int = 5000
    slots: int = DEFAULT_SLOTS
    genesis_time: int = GENESIS
    sps: int = SLOT_SECONDS
    round: int | None = None  # status: default = the current round
    from_block: int | None = None  # log scans start here; None = head - LOG_WINDOW
    k: int | None = None  # simulate: override the round's k and d
    d: int | None = None

    @property
    def player(self) -> str:
        return Account.from_key(self.key).address


def bex_call(session, url: str, method: str, request: dict, key: bytes, timeout: float):
    body = send_body(request, method)
    headers = {"Content-Type": "application/json", "X-Flashbots-Signature": flashbots_header(key, body)}
    res = post(session, url, body, headers, timeout)
    if res is None:
        raise RpcError(f"{host(url)}: empty result for {method}")
    return res


def send_bundle(session, cfg: Config, request: dict) -> str:
    """The bundle hash the builder returned, or "" when the send failed."""
    try:
        res = bex_call(session, cfg.rpc, "bex_sendBundle", request, cfg.key, 2)
    except RpcError as e:
        say(f"send failed: {e}")
        return ""
    if not (isinstance(res, dict) and res.get("bundleHash")):
        say(f"send failed: {host(cfg.rpc)}: no bundleHash")
        return ""
    return str(res["bundleHash"])


def head_block(cfg: Config, session) -> int:
    return Chain(cfg.chain_rpc, session).block_number()


def send_target(cfg: Config, session) -> int:
    """The block to send a claim for now: the one after this slot's block.

    The node often shows this slot's block only 1.5-3 s into the slot. While its head is still the previous
    slot's block, this slot's block is already being proposed, so the claim goes to the one after it. The
    only miss is a slot that has no block.
    """
    block = Chain(cfg.chain_rpc, session).rpc("eth_getBlockByNumber", ["latest", False])
    number, ts = int(block["number"], 16), int(block["timestamp"], 16)
    slot_start = cfg.genesis_time + (_clock() - cfg.genesis_time) // cfg.sps * cfg.sps
    return number + (1 if ts >= slot_start else 2)


def bundle(cfg: Config, target: int, run: str) -> dict:
    return claim_request(riddle=cfg.riddle, key=cfg.key, tip_bps=cfg.tip_bps, target=target, uuid=run, code=cfg.code)


def simulate(cfg: Config, session, head=head_block) -> dict:
    """`claim`'s pre-check, with this block's challenge overridden."""
    target = head(cfg, session) + 1  # the builder simulates at its head + 1
    riddle, extra = cfg.riddle.lower(), {}
    if cfg.k is not None or cfg.d is not None:
        slot = Chain(cfg.chain_rpc, session).rpc("eth_getStorageAt", [riddle, word(DIFFICULTY_SLOT), "latest"])
        extra = {word(DIFFICULTY_SLOT): word(set_difficulty(int(slot, 16), cfg.k, cfg.d))}
    for _ in range(2):
        req = bundle(cfg, target, str(uuid.uuid4()))
        req["stateOverrides"] = claim_overrides(riddle, target)
        req["stateOverrides"][riddle]["stateDiff"] |= extra
        res = simulate_call(session, cfg, req)
        snapshot = res.get("snapshotBlock") if isinstance(res, dict) else None
        if not isinstance(snapshot, int) or snapshot + 1 == target:
            break
        target = snapshot + 1  # the builder's head moved: aim at the block it simulated
    return res


def simulate_call(session, cfg: Config, req: dict):
    """bex_simulate, retried while the builder answers "busy" (it caps how many run at once)."""
    for attempt in range(BUSY_RETRIES):
        try:
            return bex_call(session, cfg.rpc, "bex_simulate", req, cfg.key, 30)  # a heavy solve takes seconds
        except RpcError as e:
            if "busy" not in str(e):
                raise
            if attempt == 0:
                print("the builder is busy with other simulations, retrying", file=sys.stderr, flush=True)
            _sleep(random.uniform(*BUSY_PAUSE_S))
    return bex_call(session, cfg.rpc, "bex_simulate", req, cfg.key, 30)  # the last try: its error goes up as is


def times(gas: int, block_gas: int = 0) -> str:
    """How many transactions (EIP-7825 cap) and blocks this much gas fills, when more than one."""
    over = [f"{gas / cap:.1f}× {what}" for cap, what in ((TX_GAS_CAP, "a transaction"), (block_gas, "a block"))
            if cap and gas > cap]
    return f" ({', '.join(over)})" if over else ""


def landing_line(block: int, place: int, gas: int, block_gas: int) -> str:
    # `gas` is the pre-claim simulate's, on a made-up challenge: the landed solve searched its own block's challenge.
    return (f"Claimed in block {block}, place {place}, against a challenge valid only in that block. "
            f"Your solver's compute in the simulate before the claim: {gas:,} gas{times(gas, block_gas)}.")


def print_simulation(res: dict, block_gas: int = 0, tip_bps: int | None = None) -> bool:
    try:
        ok = bool(res["accepted"])
        print(f"accepted: {'true' if ok else 'false'}")
        if ok:
            gas = res["compute"]["gasUsed"]
            print(f"compute gas: {gas:,}{times(gas, block_gas)}")
    except (KeyError, TypeError, ValueError):
        print(f"unexpected bex_simulate answer: {json.dumps(res, default=str)[:300]}")
        return False
    unwritten = str((res.get("compute") or {}).get("revertData", "")).startswith(NOT_IMPLEMENTED)
    for issue in res.get("issues") or []:
        if unwritten:
            print(f"issue: {issue}\nThe builder ran your solver: it reverted NotImplemented. Now write findNonce.")
        else:
            say(f"issue: {issue}", sys.stdout, tip_bps)
    return ok


def solc() -> pathlib.Path:
    """solc 0.8.24, downloaded once into ~/.cache/riddle-kit and checked against its sha256."""
    if sys.platform not in SOLC_BUILDS or sys.platform == "linux" and platform.machine() != "x86_64":
        raise SystemExit(f"no official solc 0.8.24 binary for {sys.platform} {platform.machine()}")
    path, sha256 = SOLC_BUILDS[sys.platform]
    exe = pathlib.Path.home() / ".cache" / "riddle-kit" / path.split("/")[1]
    if exe.is_file() and hashlib.sha256(exe.read_bytes()).hexdigest() == sha256:
        return exe
    print(f"downloading solc 0.8.24 to {exe}", file=sys.stderr)
    try:
        r = requests.get("https://binaries.soliditylang.org/" + path, timeout=300)
        r.raise_for_status()
    except requests.RequestException as e:
        raise SystemExit(f"cannot download solc: {type(e).__name__}") from None
    if hashlib.sha256(r.content).hexdigest() != sha256:
        raise SystemExit("the solc download does not match its sha256")
    exe.parent.mkdir(parents=True, exist_ok=True)
    tmp = exe.with_name(f"{exe.name}.{os.getpid()}")
    tmp.write_bytes(r.content)
    tmp.chmod(0o755)
    os.replace(tmp, exe)
    return exe


def opcodes(code: bytes):
    i = 0
    while i < len(code):
        yield code[i]
        i += 1 + (code[i] - 0x5F if 0x60 <= code[i] <= 0x7F else 0)  # skip PUSH data


def runtime_code(art: dict) -> bytes:
    """The builder installs only the runtime bytes, at an address with no storage."""
    if any(x.get("type") == "constructor" for x in art.get("abi", [])):
        raise SystemExit("the solver has a constructor: remove it, the builder installs the runtime bytes only")
    if art["deployedBytecode"].get("immutableReferences"):
        raise SystemExit("the solver has an immutable: use a constant")
    code = bytes.fromhex(art["deployedBytecode"]["object"].removeprefix("0x"))
    if any(op in (0x54, 0x55) for op in opcodes(code)):  # SLOAD, SSTORE
        raise SystemExit("the solver uses storage: use constants")
    if len(code) > MAX_CODE:
        raise SystemExit(f"the solver is {len(code)} bytes: the builder takes at most {MAX_CODE}")
    return code


def patch_placeholder(code: bytes, riddle: str) -> bytes:
    if PLACEHOLDER not in code:
        raise SystemExit("no RIDDLE placeholder in the runtime bytes: keep `RIDDLE` as the template has it")
    return code.replace(PLACEHOLDER, bytes.fromhex(riddle.removeprefix("0x")))


def compile_solver(solver: pathlib.Path, riddle: str) -> bytes:
    """The runtime bytes of contract Solver in `solver`, with the Riddle's address patched in."""
    try:
        job = {"language": "Solidity", "sources": {solver.name: {"content": solver.read_text()}},
               "settings": SOLC_SETTINGS}
    except OSError:
        raise SystemExit(f"cannot read {solver}") from None
    cmd = [str(solc()), "--standard-json", "--base-path", str(solver.resolve().parent)]  # for relative imports
    try:
        r = _run(cmd, input=json.dumps(job), capture_output=True, text=True, timeout=600)
        out = json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        raise SystemExit(f"solc failed: {type(e).__name__}") from None
    if errors := [e["formattedMessage"].strip() for e in out.get("errors", []) if e["severity"] == "error"]:
        raise SystemExit("\n".join(errors))
    contract = out.get("contracts", {}).get(solver.name, {}).get("Solver")
    if contract is None:
        raise SystemExit(f"{solver} has no contract Solver")
    art = {"abi": contract["abi"], "deployedBytecode": contract["evm"]["deployedBytecode"]}
    return patch_placeholder(runtime_code(art), riddle)


def read_code(path: str) -> bytes:
    try:
        code = bytes.fromhex(pathlib.Path(path).read_text().strip().removeprefix("0x"))
    except (OSError, ValueError):
        raise SystemExit(f"cannot read bytecode from {path}: run compile first") from None
    if not code:
        raise SystemExit(f"{path} is empty: run compile first")
    return code


def eth(wei: int) -> str:
    return f"{wei / 10**18:.6f} ETH"


def claim_state(claim: tuple[bool, bool, int], place: int | None, reward: int) -> str:
    done, paid, tip = claim
    at = f"place {place}" if place else "place unknown"
    if not done:
        return "not claimed"
    if not paid:
        return f"claimed ({at}, tip {eth(tip)}), awaiting settlement"
    return f"paid {eth(reward)} ({at})"


def payout_line(pool: int, tiers: list[int], tip: int) -> str:
    pays = [pool * bps // 10_000 - tip for bps in tiers[:WINNERS] if pool * bps // 10_000 > tip]  # tiers fall
    if not pays:
        return f"at a tip of {eth(tip)}, no place pays"
    return (f"at a tip of {eth(tip)}, places 1–{len(pays)} pay; "
            f"place 1 pays {eth(pays[0])}, place {len(pays)} pays {eth(pays[-1])}")


def short(address: str) -> str:
    a = to_checksum_address(address)
    return f"{a[:6]}…{a[-4:]}"


def round_line(riddle: Riddle) -> tuple[str, int]:
    _, _, current, is_open = riddle.challenge()
    k, d = riddle.view("difficulty()", ["uint8", "uint8"])
    state = "open" if is_open else "closed"
    return f"riddle {riddle.address}: round {current} {state}, k={k}, d={d}, pool {eth(riddle.uint('pool()'))}", current


def cmd_status(cfg: Config, session) -> int:
    chain = Chain(cfg.chain_rpc, session)
    riddle, me, head = Riddle(chain, cfg.riddle), cfg.player, chain.block_number()
    line, current = round_line(riddle)
    print(line)
    round_ = current if cfg.round is None else cfg.round
    claim, place, reward = riddle.claims(round_, me), None, 0
    if claim[0]:
        start = max(0, head - LOG_WINDOW) if cfg.from_block is None else cfg.from_block
        order = [p.lower() for p, _, _ in riddle.claimed(start, round_)]
        place = order.index(me.lower()) + 1 if me.lower() in order else None
        place, reward = riddle.settled(start, round_).get(me.lower(), (place, 0))
    print(f"player {me}{'' if round_ == current else f', round {round_}'}: {claim_state(claim, place, reward)}")
    if round_ == current:  # the pool and the max tip are the current round's
        tip = claim[2] if claim[0] else riddle.uint("tipUnit()") * cfg.tip_bps // 10_000
        print(payout_line(riddle.uint("pool()"), riddle.view("tierBps()", ["uint16[]"])[0], tip))
    if held := riddle.view("rewards(address)", ["uint256"], ["address"], [me])[0]:
        print(f"{eth(held)} held by the contract: call withdrawReward()")
    last = riddle.last_set(head)
    print(f"setter: last write in block {last}" if last else "setter: no write in the last hour")
    return 0


def board(riddle: Riddle, blocks: int) -> list[str]:
    """The round's last `blocks` blocks of ours, each with its claims and their places."""
    head = riddle.chain.block_number()
    line, round_ = round_line(riddle)
    start = max(0, head - LOG_WINDOW)
    claims = riddle.claimed(start, round_)
    sets = [(b, c) for b, rd, c, _ in riddle.events("ChallengeSet(uint256,bytes32,uint256)", start) if rd == round_]
    out = [f"{line}, {len(claims)} claims so far, head {head}"]
    for b, _ in sets[-blocks:]:
        out.append(f"block {b}: challenge set")
        out += [f"  place {n:>2}  {short(p)}" for n, (p, _, at) in enumerate(claims, 1) if at == b]
    return out if sets else out + ["no block of ours in this round yet"]


def cmd_board(riddle: Riddle, blocks: int, once: bool) -> int:
    while True:
        try:
            text = "\n".join(board(riddle, blocks))
        except RpcError as e:
            if once:
                raise
            text = f"refresh failed: {e}"
        else:
            if sys.stdout.isatty():
                text = "\033[H\033[2J" + text  # clear the screen
        print(text, flush=True)
        if once:
            return 0
        _sleep(max(0.0, next_send(_clock() + 0.001, GENESIS, SLOT_SECONDS, 4000) - _clock()))


def cmd_key(path: str) -> int:
    acct = Account.create()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(f"{path} exists: pick another file") from None
    with os.fdopen(fd, "w") as f:
        f.write(hexs(acct.key) + "\n")
    print(f"{acct.address}: send this address to the organizers")
    return 0


def require_open(riddle: Riddle) -> int:
    _, _, round_, is_open = riddle.challenge()
    if not is_open:
        raise SystemExit(f"round {round_} is closed: wait for the next round")
    return round_


def cmd_simulate(cfg: Config, session, head=head_block) -> int:
    chain = Chain(cfg.chain_rpc, session)
    require_open(Riddle(chain, cfg.riddle))
    return 0 if print_simulation(simulate(cfg, session, head), chain.gas_limit(), cfg.tip_bps) else 1


def send_until_landed(cfg: Config, session, riddle: Riddle, round_: int, send, head, target_of=None) -> bool:
    """One bundle per slot for the next block, until the claim is on chain or the slots run out."""
    target_of = target_of or (lambda: head(cfg, session) + 1)
    run, sent_for, t = str(uuid.uuid4()), 0, 0.0
    for i in range(cfg.slots + 1):  # the last pass only looks for the last send's claim
        t = next_send(max(_clock(), t + 0.001), cfg.genesis_time, cfg.sps)
        _sleep(max(0.0, t - _clock()))
        try:
            if riddle.claims(round_, cfg.player)[0]:
                return True
            target = target_of()
        except RpcError as e:
            print(f"slot skipped: {e}", file=sys.stderr)
            continue
        if i < cfg.slots and target > sent_for and (sent := send(session, cfg, bundle(cfg, target, run))):
            sent_for = target
            # The bundle hash is the handle to give the organizers when a claim does not land.
            print(f"block {target}: sent bundle {sent}, waiting for our block", flush=True)
    return False


def cmd_claim(cfg: Config, session, send=send_bundle, head=head_block) -> int:
    chain = Chain(cfg.chain_rpc, session)
    riddle, me = Riddle(chain, cfg.riddle), cfg.player
    round_ = riddle.challenge()[2]
    if riddle.claims(round_, me)[0]:
        print(f"{me} already claimed round {round_}: run status")
        return 0
    require_open(riddle)
    silent = riddle.last_set(chain.block_number()) is None
    if silent:
        print("warning: the setter has not written a challenge in the last hour: no claim lands until it does",
              file=sys.stderr)
    block_gas, res = chain.gas_limit(), simulate(cfg, session, head)
    if not print_simulation(res, block_gas, cfg.tip_bps):
        return 1
    # With the real node, aim past a head that lags this slot's block; an injected head keeps head + 1.
    target_of = (lambda: send_target(cfg, session)) if head is head_block else None
    if not send_until_landed(cfg, session, riddle, round_, send, head, target_of):
        why = ("the setter wrote no challenge" if silent
               else "your claim was valid, but no block of ours came. Run claim again")
        print(f"no claim after {cfg.slots} slots: {why}", file=sys.stderr)
        return 1
    order = riddle.claimed(max(0, chain.block_number() - LOG_WINDOW), round_)
    mine = next(((i + 1, tip, b) for i, (p, tip, b) in enumerate(order) if p.lower() == me.lower()), None)
    if mine is None:
        print("claimed: the Claimed log is not visible yet, run status for your place")
        return 0
    place, _, block = mine
    print(landing_line(block, place, res["compute"]["gasUsed"], block_gas))
    return 0


def read_key(key_file: str | None, env: str = "RIDDLE_KEY", default: str | None = None) -> bytes | None:
    """--key-file, else $env, else the `default` file if it exists."""
    if not key_file and not os.environ.get(env) and default and pathlib.Path(default).is_file():
        key_file = default
    try:
        text = pathlib.Path(key_file).read_text() if key_file else os.environ.get(env)
    except OSError:
        raise SystemExit(f"cannot read {key_file}") from None
    if not text:
        return None
    try:
        key = bytes.fromhex(text.strip().removeprefix("0x"))
        Account.from_key(key)
        return key
    except ValueError:
        raise SystemExit("invalid private key") from None


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="riddle_kit.py", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for name, about in [("key", "write a new key to a file"), ("compile", "build a solver into runtime bytes"),
                        ("simulate", "would the builder accept your claim now?"), ("claim", "send your claim"),
                        ("status", "your claim and payment"), ("board", "the round's claims, block by block")]:
        c = sub.add_parser(name, help=about)
        if name == "key":
            c.add_argument("--out", default=KEY_FILE, help=f"the file to write (default {KEY_FILE}; it must not exist)")
            continue
        c.add_argument("--riddle", help="the Riddle contract")
        if name == "compile":
            c.add_argument("--solver", default="template/Solver.sol", help="the Solver.sol to build (default template/Solver.sol)")
            c.add_argument("--out", default="solver.bin", help="where to write the bytecode (default solver.bin)")
            continue
        c.add_argument("--chain-rpc", help="an Ethereum node, for reads")
        if name == "board":
            c.add_argument("--blocks", type=int, default=10, help="how many of our blocks to show")
            c.add_argument("--once", action="store_true", help="print once and exit")
            continue
        c.add_argument("--rpc", help="the builder's RPC")
        c.add_argument("--key-file", help=f"a file holding your private key (default: env RIDDLE_KEY, then {KEY_FILE})")
        c.add_argument("--tip-bps", type=int, default=5000, help="your tip, in bps of the max tip")
        if name == "status":
            c.add_argument("--round", type=int, help="the round to show (default: the current one)")
            c.add_argument("--from-block", type=int, help="scan logs from this block (default: the last 7,200)")
        else:
            c.add_argument("--code", default="solver.bin", help="the bytecode file from compile (default solver.bin)")
        if name == "simulate":
            c.add_argument("--k", type=int, help="simulate with this k instead of the round's (1 to 64)")
            c.add_argument("--d", type=int, help="simulate with this d instead of the round's (1 to 20)")
        if name == "claim":
            c.add_argument("--slots", type=int, default=DEFAULT_SLOTS, help="give up after this many slots")
    return p


def guard(fn, riddle: str | None = None) -> int:
    """Runs a command: every failure is one line on stderr (plus the riddle, for an RPC error), never a traceback."""
    try:
        return fn()
    except RpcError as e:
        say(f"error: {e}")
        if riddle:
            print(f"riddle {riddle}", file=sys.stderr)
        return 1
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 1
        return e.code or 0
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print(f"riddle_kit: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}", file=sys.stderr)
        return 1


def run(ns) -> int:
    if ns.command == "key":
        return cmd_key(ns.out)
    if ns.command == "board":
        return cmd_board(Riddle(Chain(ns.chain_rpc, requests.Session()), ns.riddle), ns.blocks, ns.once)
    if getattr(ns, "k", None) not in (None, *range(1, 65)) or getattr(ns, "d", None) not in (None, *range(1, 21)):
        raise SystemExit("--k is 1 to 64 and --d is 1 to 20")
    if ns.command == "compile":
        code = compile_solver(pathlib.Path(ns.solver), ns.riddle)
        pathlib.Path(ns.out).write_text(hexs(code) + "\n")
        print(f"compiled {ns.solver} -> {ns.out}: {len(code)} bytes")
        return 0
    key = read_key(ns.key_file, default=KEY_FILE)
    if key is None:
        raise SystemExit("no key: run `key`, set RIDDLE_KEY or pass --key-file FILE")
    builder = ns.command != "status"
    cfg = Config(riddle=ns.riddle, rpc=ns.rpc if builder else "", chain_rpc=ns.chain_rpc,
                 key=key, code=read_code(ns.code) if builder else b"",
                 tip_bps=ns.tip_bps, slots=getattr(ns, "slots", DEFAULT_SLOTS), round=getattr(ns, "round", None),
                 from_block=getattr(ns, "from_block", None), k=getattr(ns, "k", None), d=getattr(ns, "d", None))
    return {"status": cmd_status, "simulate": cmd_simulate, "claim": cmd_claim}[ns.command](cfg, requests.Session())


def main(argv: list[str] | None = None) -> int:
    ns = parser().parse_args(argv)
    for name, value in DEFAULTS.items():
        if hasattr(ns, name) and getattr(ns, name) is None:
            setattr(ns, name, value)
    return guard(lambda: run(ns), getattr(ns, "riddle", None))


if __name__ == "__main__":
    sys.exit(main())
