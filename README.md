# The BEX Riddle

You send our builder a solver, not an answer. With BEX, the builder runs your solver as a compute
function inside the block it is building: it reads that block's fresh challenge, finds the answers
and sends your claim. The search can use more gas than a block holds, because only the small claim
enters the block. It runs where the claim lands, so there is nothing to guess, spam or back up.

## The puzzle

For each `i` from 0 to k − 1, find a `uint32` nonce such that

```
keccak256(challenge | round | player | uint32(i) | nonce | 1732 zero bytes)
```

starts with d zero bits. `challenge` is the 32 bytes the setter writes in every block of ours, and
`player` is the address that claims and is paid. The challenge was valid for a claim only in that
block. At k = 64 and d = 10 a solve uses about 36M gas, twice what one transaction may use (EIP-7825).

## How a claim lands

With BEX (Builder Execution Extension), the builder runs your solver read-only inside the block it
builds. Then it signs and pays for your claim.

```
you ── bex_sendBundle ──> builder
         compute: your solver's bytecode, called with solve(player, tipBps)
         execute: Riddle.claim, with the compute's return appended

block N, as the builder builds it:
  setChallenge(c)                  the setter writes this block's challenge
  solve(player, tipBps)            your solver runs read-only and finds the nonces
  claim(player, tipBps, nonces)    the builder signs and pays this transaction
```

## Before the session

- Install [uv](https://docs.astral.sh/uv/), then run `uv run kit/riddle_kit.py key`. It writes a new key
  to `riddle.key`, where every command finds it. The key needs no ETH: the builder pays for the claim.
- Send the address it prints (never the key) to the organizers, who admit it to the builder. Until
  then `simulate` and `claim` stop with `access rejected`: the builder answers only admitted addresses.
- Run the `compile` command below once. It downloads solc 0.8.24 and checks its sha256.

## Play

Write `findNonce` in `template/Solver.sol`. The TODO above it gives the loop. Then compile and claim:

```
uv run kit/riddle_kit.py compile
uv run kit/riddle_kit.py claim
```

`claim` simulates first, then sends one bundle per slot until the claim lands. It prints your block
and your place. The facilitator projects `board`, which lists our blocks and the claims in each.

After the round settles, `uv run kit/riddle_kit.py status` shows your payment.

## Reference

### Commands

- `compile` builds contract `Solver` with the settings in `foundry.toml`, so its bytes match
  `make build`. It patches in the Riddle's address. It refuses a constructor, immutables, storage,
  and code over 24,576 bytes.
- `simulate` (optional) asks the builder to run your claim in the next block, with
  a made-up challenge. It needs an admitted address, like `claim`. `accepted: true` means the claim
  would pass, not that it lands. It prints the compute gas as a multiple of one transaction's cap
  (16,777,216) and of a block. `--k` and `--d` change the puzzle.
- `claim` gives up after `--slots` slots (default 100, about 20 minutes). `--tip-bps` sets your tip (default 5000).
- `status` prints the round, your claim, which places pay at your tip, and any reward held for you.
  `--round N` shows another round, and `--from-block` widens the log scan (default: 7,200 blocks).
- `board` needs no key. Every slot, it prints our last 10 blocks (`--blocks N`). `--once` prints once.
- `--riddle`, `--rpc` (the builder) and `--chain-rpc` override the defaults. Pass one `--riddle`
  to every command, and recompile per Riddle.
- The key comes from `--key-file`, else `RIDDLE_KEY`, else `./riddle.key`.

### When something fails

| The kit says | Fix |
|---|---|
| `access rejected` | The builder has not admitted your address. Send it to the organizers. |
| `not profitable` | Your tip is below the claim's gas cost. Raise `--tip-bps`. |
| `Compute reverted` | Your solver reverted. `make test` (optional, needs Docker) shows where. |

### Rules and rewards

- One claim per player per round. Your player address is your signing address.
- A claim pays a tip of max tip × `tipBps` / 10,000 to the block's coinbase. You choose `tipBps`,
  from 1 to 10,000. The tip pays for the claim's gas and comes out of your reward.
- Your place is your claim's position in `Claimed` log order (block, then log index), from 1.
  Place p gets max(pool × tierBps[p−1] / 10,000 − tip, 0), about 30% × 0.7^(p−1) of the pool
  minus your tip. Each tier is rounded down to whole basis points. Places after 20 get nothing.
- After the round closes, the owner settles in `Claimed` log order. Anyone can check the order and
  the payments on chain.
- If a payout fails, or the contract's balance is short, the contract holds it. Call
  `withdrawReward()` to pull it.

### Run your own

`make test` runs every test in the pinned Foundry image. `FORGE=forge make test` uses your own Forge.
Deploy with a local Forge 1.8.3, or the same command in the pinned image:

```
RIDDLE_OWNER=0x… RIDDLE_SETTER=0x… RIDDLE_COINBASES=0x… \
  forge script script/Deploy.s.sol --rpc-url "$RPC" --private-key "$KEY" --broadcast
```

The owner opens a round with `openRound{value: pool + tip reserve}(k, d, tipUnit, pool)`, where
`tipUnit` is the max tip. Every claim tips from the reserve, winner or not. A claim lands only in a
block whose coinbase is in `RIDDLE_COINBASES`, after the setter's `setChallenge` in that block. To
end a round, call `close()`, then `settle(players)` in `Claimed` log order, then `withdraw(to)`.
