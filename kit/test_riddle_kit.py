import pathlib

import pytest
from eth_utils import keccak

import riddle_kit as rk

KEY = b"\x01" * 32
PLAYER = "0x1a642f0E3c3aF545E7AcBD38b07251B3990914F1"
RIDDLE = "0x8464135c8f25da09e49bc8782676a84730c318bc"
CODE = bytes.fromhex("6080604052")

# The bex_sendBundle body for key 0x01..01, riddle 0x8464..18bc, tip 5000, target 100 and code
# 0x6080604052, written out by hand. Keys are sorted. Selectors from `cast sig`.
PINNED_BODY = (
    '{"id":1,"jsonrpc":"2.0","method":"bex_sendBundle","params":[{"bex":{"compute":{"calldata":"0x'
    "a4ccddd5000000000000000000000000"
    "1a642f0e3c3af545e7acbd38b07251b3990914f1"
    "0000000000000000000000000000000000000000000000000000000000001388"
    '","code":"0x6080604052","to":"0x6379b2af3e083960ed8de7e9fa79f1117c5c9da9"},'
    '"execute":{"appendComputeResult":true,"prefixArgs":"0x","selector":"0x3253d487","to":"0x8464135c8f25da09e49bc8782676a84730c318bc"}},'
    '"replacementSeqNumber":100,"replacementUuid":"00000000-0000-4000-8000-000000000000","targetBlock":100}]}'
)

# X-Flashbots-Signature for key 0x01..01 over the body {"a":1}: a pinned vector.
VECTOR = (
    "0x1a642f0E3c3aF545E7AcBD38b07251B3990914F1:0x"
    "fdb4a94c024b5be572edf6006fc8c329"
    "b1cfc3f2b89184ca996afecfb57f64a3"
    "00adbbec7eb58f187f2ac1fd236fa8e3"
    "c96443937d13cb400f60cb1c57daa7b2"
    "1b"
)


def request():
    return rk.claim_request(riddle=RIDDLE, key=KEY, tip_bps=5000, target=100,
                            uuid="00000000-0000-4000-8000-000000000000", code=CODE)


def test_bundle_body_is_pinned():
    assert rk.send_body(request()) == PINNED_BODY.encode()


def test_selectors_and_code_home():
    assert rk.solve_calldata(PLAYER, 5000)[:4].hex() == "a4ccddd5"
    assert request()["bex"]["execute"]["selector"] == "0x3253d487"
    assert rk.CODE_HOME == "0x" + keccak(b"riddle-kit-compute")[-20:].hex()


def test_flashbots_header_known_vector():
    assert rk.flashbots_header(KEY, b'{"a":1}') == VECTOR


def test_claim_overrides_write_slots_3_and_4():
    a, b = rk.claim_overrides(RIDDLE, 77), rk.claim_overrides(RIDDLE, 77)
    s3, s4 = "0x" + "00" * 31 + "03", "0x" + "00" * 31 + "04"
    diff = a[RIDDLE]["stateDiff"]
    assert sorted(diff) == [s3, s4]
    assert diff[s4] == "0x" + "00" * 31 + "4d"
    assert len(diff[s3]) == 66 and diff[s3] != b[RIDDLE]["stateDiff"][s3]  # a fresh challenge per call


def test_next_send_is_two_seconds_into_a_slot():
    assert rk.next_send(1000.5, 1000, 12) == 1002.0
    assert rk.next_send(1002.0, 1000, 12) == 1002.0
    assert rk.next_send(1002.1, 1000, 12) == 1014.0


def test_patch_placeholder_writes_every_copy():
    code = b"\x73" + rk.PLACEHOLDER + b"\x00\x73" + rk.PLACEHOLDER
    got = rk.patch_placeholder(code, RIDDLE)
    assert got == b"\x73" + bytes.fromhex(RIDDLE[2:]) + b"\x00\x73" + bytes.fromhex(RIDDLE[2:])
    with pytest.raises(SystemExit, match="no RIDDLE placeholder"):
        rk.patch_placeholder(b"\x60\x00", RIDDLE)


def artifact(code: bytes, **extra) -> dict:
    return {"abi": extra.pop("abi", []), "deployedBytecode": {"object": "0x" + code.hex(), **extra}}


@pytest.mark.parametrize("art, word", [
    (artifact(CODE, abi=[{"type": "constructor"}]), "constructor"),
    (artifact(CODE, immutableReferences={"7": [{"start": 1, "length": 32}]}), "immutable"),
    (artifact(bytes.fromhex("600054")), "storage"),  # PUSH1 0, SLOAD
    (artifact(b"\x00" * (rk.MAX_CODE + 1)), "at most 24576"),
])
def test_runtime_code_refuses_what_the_builder_cannot_install(art, word):
    with pytest.raises(SystemExit, match=word):
        rk.runtime_code(art)


def test_runtime_code_skips_push_data():
    assert rk.runtime_code(artifact(bytes.fromhex("6054605500"))) == bytes.fromhex("6054605500")


def test_claim_states():
    assert rk.claim_state((False, False, 0), None, 0) == "not claimed"
    assert rk.claim_state((True, False, 10**15), 2, 0) == "claimed (place 2, tip 0.001000 ETH), awaiting settlement"
    assert rk.claim_state((True, True, 10**15), 2, 2 * 10**17) == "paid 0.200000 ETH (place 2)"


def test_common_failures_are_explained(capsys):
    rk.say("error: rpc: method bex_simulate access rejected. If you need access")
    rk.say("issue: Bundle not profitable on latest state")
    err = capsys.readouterr().err
    assert "has not admitted your signer" in err and "Raise --tip-bps" in err


def test_the_key_never_comes_from_argv():
    flags = " ".join(a for action in rk.parser()._subparsers._group_actions for c in action.choices.values()
                     for a in c._option_string_actions)
    assert "--key-file" in flags and "--key " not in flags + " "


def test_simulation_prints_accepted_and_compute_gas_against_both_caps(capsys):
    rk.print_simulation({"accepted": True, "compute": {"gasUsed": 100_000_000}, "execute": {"gasUsed": 150_000}},
                        60_000_000)
    assert capsys.readouterr().out == "accepted: true\ncompute gas: 100,000,000 (6.0× a transaction, 1.7× a block)\n"
    rk.print_simulation({"accepted": True, "compute": {"gasUsed": 35_770_830}, "execute": {"gasUsed": 150_000}},
                        60_000_000)
    assert capsys.readouterr().out == "accepted: true\ncompute gas: 35,770,830 (2.1× a transaction)\n"
    rk.print_simulation({"accepted": True, "compute": {"gasUsed": 123_456}, "execute": {"gasUsed": 150_000}})
    assert capsys.readouterr().out == "accepted: true\ncompute gas: 123,456\n"


def test_landing_is_one_line():
    assert rk.landing_line(101, 2, 97_300_000, 60_000_000) == (
        "Claimed in block 101, place 2, against a challenge valid only in that block. "
        "Your solver's compute in the simulate before the claim: 97,300,000 gas (5.8× a transaction, 1.6× a block).")
    assert rk.landing_line(101, 1, 123_456, 60_000_000) == (
        "Claimed in block 101, place 1, against a challenge valid only in that block. "
        "Your solver's compute in the simulate before the claim: 123,456 gas.")


def test_claim_waits_100_slots_by_default():
    assert rk.parser().parse_args(["claim", "--code", "solver.bin"]).slots == 100


def test_an_unwritten_find_nonce_is_first_contact(capsys):
    res = {"accepted": False, "issues": ["Compute reverted"], "compute": {"gasUsed": 9, "revertData": "0xd6234725"}}
    assert not rk.print_simulation(res)
    out = capsys.readouterr().out
    assert "it reverted NotImplemented. Now write findNonce." in out and "make test" not in out
    res["compute"]["revertData"] = "0x"
    rk.print_simulation(res)
    assert "make test" in capsys.readouterr().out


def test_key_writes_a_private_riddle_key_once(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "riddle.key"
    assert rk.main(["key"]) == 0
    address = rk.Account.from_key(rk.read_key(str(path))).address
    assert capsys.readouterr().out == f"{address}: send this address to the organizers\n"
    assert path.stat().st_mode & 0o777 == 0o600
    before = path.read_text()
    assert rk.main(["key"]) == 1
    assert path.read_text() == before and "exists" in capsys.readouterr().err
    assert rk.main(["key", "--out", "other.key"]) == 0 and (tmp_path / "other.key").is_file()


def test_key_comes_from_the_flag_then_the_env_then_riddle_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RIDDLE_KEY", raising=False)
    assert rk.read_key(None, default="riddle.key") is None
    (tmp_path / "riddle.key").write_text("0x" + "03" * 32)
    assert rk.read_key(None, default="riddle.key") == b"\x03" * 32
    assert rk.read_key(None) is None  # no default file unless asked: the owner key has none
    monkeypatch.setenv("RIDDLE_KEY", "0x" + "02" * 32)
    assert rk.read_key(None, default="riddle.key") == b"\x02" * 32
    (tmp_path / "flag.key").write_text("0x" + KEY.hex())
    assert rk.read_key("flag.key", default="riddle.key") == KEY


class DeadSession:
    def post(self, *a, **k):
        raise rk.requests.ConnectionError()


def test_defaults_stay_quiet_and_an_error_names_the_riddle(monkeypatch, capsys):
    monkeypatch.setenv("RIDDLE_KEY", "0x" + KEY.hex())
    monkeypatch.setattr(rk.requests, "Session", DeadSession)
    assert rk.main(["status"]) == 1
    err = capsys.readouterr().err
    assert "default" not in err and f"riddle {rk.DEFAULTS['riddle']}" in err and "ConnectionError" in err


def test_payout_line_names_the_last_paying_place():
    tiers = [3000, 2100, 10, 4]
    assert rk.payout_line(10**18, tiers, 5 * 10**14) == (
        "at a tip of 0.000500 ETH, places 1–3 pay; place 1 pays 0.299500 ETH, place 3 pays 0.000500 ETH")
    assert rk.payout_line(10**15, tiers, 10**15) == "at a tip of 0.001000 ETH, no place pays"


# keccak256 of each source as committed, and of forge's runtime bytes for it (`make build`,
# deployedBytecode) with the placeholder patched to RIDDLE.
FORGE_BYTES = {
    "template/Solver.sol": ("7449c97a2361ed38ca9ce6371faf1298df718a9c8b296c53b2405961cb7125cc",
                            "e91208045b4c896551aa4e83ff9a27f3bad0d67957dbb41e807b401741da720e"),
    "solution/Solver.sol": ("7866d5fbd298eb3fdf6b0d3d68b0ff0c89249ed91cf796e34fee325ff9738a58",
                            "f22e8f385b1cd499db4d35c6cf439d4764b49d67aa6ae56834724b0b5f5502b9"),
}


@pytest.mark.parametrize("name", sorted(FORGE_BYTES))
def test_compile_writes_the_same_bytes_as_forge(name):
    path = pathlib.Path(__file__).resolve().parent.parent / name
    if not path.is_file() or keccak(path.read_bytes()).hex() != FORGE_BYTES[name][0]:
        pytest.skip(f"{name} is missing or edited")
    try:
        rk.solc()
    except SystemExit as e:
        pytest.skip(f"no solc: {e}")
    assert keccak(rk.compile_solver(path, RIDDLE)).hex() == FORGE_BYTES[name][1]


def test_compile_reports_solc_errors(tmp_path):
    try:
        rk.solc()
    except SystemExit as e:
        pytest.skip(f"no solc: {e}")
    bad = tmp_path / "Solver.sol"
    bad.write_text("pragma solidity 0.8.24; contract Solver { function f() { } }")
    with pytest.raises(SystemExit, match="Error"):
        rk.compile_solver(bad, RIDDLE)


def test_not_profitable_at_full_tip_asks_for_a_higher_tip_unit(capsys):
    rk.say("issue: Bundle not profitable on latest state", tip_bps=10_000)
    err = capsys.readouterr().err
    assert "already the round's max tip" in err and "Raise --tip-bps" not in err


def test_not_profitable_below_full_tip_says_raise_tip_bps(capsys):
    rk.say("issue: Bundle not profitable on latest state", tip_bps=5000)
    err = capsys.readouterr().err
    assert "Raise --tip-bps" in err and "already the round's max tip" not in err


def test_send_bundle_returns_the_bundle_hash(monkeypatch):
    monkeypatch.setattr(rk, "bex_call", lambda *a, **k: {"bundleHash": "0xabc"})
    assert rk.send_bundle(None, rk.Config(RIDDLE, "https://builder", "https://node", KEY), {}) == "0xabc"


def test_send_bundle_without_a_hash_is_a_failed_send(monkeypatch, capsys):
    monkeypatch.setattr(rk, "bex_call", lambda *a, **k: {})
    assert rk.send_bundle(None, rk.Config(RIDDLE, "https://builder", "https://node", KEY), {}) == ""
    assert "no bundleHash" in capsys.readouterr().err


def test_rate_limit_hint_says_wait_and_rerun(capsys):
    rk.say("error: ethereum-rpc.publicnode.com: HTTP 403")
    err = capsys.readouterr().err
    assert "rate-limited by the node: run the same command again in a few seconds." in err


class _RateLimitedSession:
    """Answers HTTP `status` for the first `fails` posts, then a JSON-RPC result."""

    def __init__(self, fails: int, status: int = 403):
        self.fails, self.status, self.calls = fails, status, 0

    def post(self, *a, **k):
        self.calls += 1
        r = rk.requests.Response()
        r.status_code = self.status if self.calls <= self.fails else 200
        r._content = b'{"jsonrpc":"2.0","id":1,"result":"0x10"}'
        return r


def test_chain_retries_a_rate_limited_node(monkeypatch, capsys):
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    for status in (403, 429):
        session = _RateLimitedSession(fails=2, status=status)
        assert rk.Chain("https://node", session).block_number() == 16
        assert session.calls == 3
    assert capsys.readouterr().err.count("rate-limiting") == 2


def test_chain_gives_up_after_the_rate_limit_retries(monkeypatch):
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    session = _RateLimitedSession(fails=rk.RATE_RETRIES + 1)
    with pytest.raises(rk.RpcError, match="HTTP 403"):
        rk.Chain("https://node", session).block_number()
    assert session.calls == rk.RATE_RETRIES + 1


def test_chain_does_not_retry_other_errors(monkeypatch):
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    session = _RateLimitedSession(fails=1, status=500)
    with pytest.raises(rk.RpcError, match="HTTP 500"):
        rk.Chain("https://node", session).block_number()
    assert session.calls == 1


class _LaggingChain:
    """eth_getLogs fails `fails` times with the lagging-node error, then answers."""

    def __init__(self, fails: int):
        self.fails, self.calls = fails, 0

    def rpc(self, method, params):
        self.calls += 1
        if self.calls <= self.fails:
            raise rk.RpcError("node: block range extends beyond current head block")
        return []


def test_log_query_retries_a_node_a_block_behind(monkeypatch):
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    chain = _LaggingChain(fails=2)
    assert rk.Riddle(chain, RIDDLE).events("Claimed(uint256,address,uint256,uint256)", 1) == []
    assert chain.calls == 3


def test_log_query_gives_up_after_the_retries(monkeypatch):
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    chain = _LaggingChain(fails=rk.LOG_RETRIES + 1)
    with pytest.raises(rk.RpcError):
        rk.Riddle(chain, RIDDLE).events("Claimed(uint256,address,uint256,uint256)", 1)


def test_simulate_retries_while_the_builder_is_busy(monkeypatch, capsys):
    calls = []

    def busy_twice(session, url, method, request, key, timeout):
        calls.append(method)
        if len(calls) <= 2:
            raise rk.RpcError("builder: bex_simulate is busy, retry")
        return {"accepted": True}

    monkeypatch.setattr(rk, "bex_call", busy_twice)
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    cfg = rk.Config(RIDDLE, "https://builder", "https://node", KEY)
    assert rk.simulate_call(None, cfg, {}) == {"accepted": True}
    assert len(calls) == 3
    assert capsys.readouterr().err.count("retrying") == 1


def test_simulate_gives_up_after_the_busy_retries(monkeypatch):
    def always_busy(*a, **k):
        raise rk.RpcError("builder: bex_simulate is busy, retry")

    monkeypatch.setattr(rk, "bex_call", always_busy)
    monkeypatch.setattr(rk, "_sleep", lambda s: None)
    with pytest.raises(rk.RpcError):
        rk.simulate_call(None, rk.Config(RIDDLE, "https://builder", "https://node", KEY), {})


class _HeadChain:
    def __init__(self, number, ts):
        self.block = {"number": hex(number), "timestamp": hex(ts)}

    def rpc(self, method, params):
        return self.block


def _send_target(monkeypatch, head_ts_offset):
    cfg = rk.Config(RIDDLE, "https://builder", "https://node", KEY)
    slot_start = cfg.genesis_time + 1000 * cfg.sps
    monkeypatch.setattr(rk, "_clock", lambda: slot_start + 2.0)  # 2 s into the slot
    monkeypatch.setattr(rk, "Chain", lambda url, session: _HeadChain(500, slot_start + head_ts_offset))
    return rk.send_target(cfg, None)


def test_send_target_is_the_next_block_when_the_node_has_this_slot(monkeypatch):
    assert _send_target(monkeypatch, 0) == 501


def test_send_target_skips_the_block_being_proposed_when_the_node_lags(monkeypatch):
    assert _send_target(monkeypatch, -12) == 502
