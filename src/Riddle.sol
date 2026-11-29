// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// The BEX Riddle. In each block the setter writes a fresh challenge. A player proves with `claim`
/// that it solved the puzzle for that challenge, and tips the block's coinbase. After the round the
/// owner pays the first 20 claims, in `Claimed` log order, their share of the pool minus their tip.
///
/// Read-set rule: `claim` reads no slot that another claim writes, and no balance. BEX re-runs a
/// compute when the state its execute reads changes, so a shared counter would redo every later
/// claim's search. That is why places are not stored: `settle` takes them from the log order.
contract Riddle {
	event RoundOpened(uint256 round, uint256 pool, uint8 k, uint8 d, uint256 tipUnit);
	event ChallengeSet(uint256 round, bytes32 challenge, uint256 blockNumber);
	event Claimed(uint256 round, address player, uint256 tip, uint256 blockNumber);
	event RoundClosed(uint256 round);
	/// `position` counts from 0: place p is position p - 1.
	event Settled(uint256 round, uint256 position, address player, uint256 reward);

	// `claim` reverts with the first failing check, in this order
	error NotOpen();
	error StaleChallenge();
	error NotCoinbase();
	error AlreadyClaimed();
	error BadTip(); // tipBps outside 1..10_000 (before the nonces), or a tip that rounds to 0 (after)
	error BadNonce(uint256 i);
	error TransferFailed();

	error NotOwner();
	error NotSetter();
	error StillOpen();
	error BadK();
	error BadD();
	error BadTipUnit();
	error PoolNotFunded();
	error BadOrder(address player);
	error NothingHeld();

	// The slot order is pinned: the kit's state overrides write slots 3, 4 and 5.
	address public owner;
	address public setter;
	/// Counts from 1; 0 before the first `openRound`.
	uint256 public round;
	bytes32 public challengeHash;
	uint256 public challengeBlock;
	bool public open;
	/// Answers per claim.
	uint8 public k;
	/// Zero bits each answer's hash starts with.
	uint8 public d;
	/// The next position `settle` pays.
	uint16 public settledCount;
	/// The max tip: a claim tips `tipUnit * tipBps / 10_000`.
	uint256 public tipUnit;
	uint256 public pool;
	/// The sum of `rewards`, which `withdraw` leaves in place.
	uint256 public heldRewards;
	mapping(address => bool) public allowedCoinbase;
	mapping(uint256 => mapping(address => Claim)) public claims;
	mapping(address => uint256) public rewards;

	struct Claim {
		bool done;
		bool paid;
		uint128 tip;
	}

	/// Enough for a smart-wallet receiver, too little to burn the owner's `settle`.
	uint256 constant PAYOUT_GAS = 50_000;
	uint256 public constant WINNERS = 20;
	uint256 constant PREIMAGE_BYTES = 1824;

	modifier onlyOwner() {
		if (msg.sender != owner) revert NotOwner();
		_;
	}

	constructor(address owner_, address setter_, address[] memory coinbases) {
		owner = owner_;
		setter = setter_;
		for (uint256 i; i < coinbases.length; i++) allowedCoinbase[coinbases[i]] = true;
	}

	/// Proves that `nonces[0..k)` solve this block's challenge for `player`, and tips the coinbase.
	/// The arguments are exactly what the solver's `solve` returns.
	function claim(address player, uint16 tipBps, uint32[64] calldata nonces) external {
		if (!open) revert NotOpen();
		if (challengeBlock != block.number) revert StaleChallenge();
		if (!allowedCoinbase[block.coinbase]) revert NotCoinbase();
		Claim storage entry = claims[round][player];
		if (entry.done) revert AlreadyClaimed();
		if (tipBps == 0 || tipBps > 10_000) revert BadTip();
		verify(player, nonces);
		uint256 tip = (tipUnit * tipBps) / 10_000;
		if (tip == 0) revert BadTip();
		entry.done = true;
		entry.tip = uint128(tip);
		(bool ok,) = block.coinbase.call{value: tip}("");
		if (!ok) revert TransferFailed();
		emit Claimed(round, player, tip, block.number);
	}

	/// For every i < k, the top d bits of keccak256(preimage) are zero.
	function verify(address player, uint32[64] calldata nonces) internal view {
		// challenge 0..32 | round 32..64 | player 64..84 | i 84..88 | nonce 88..92 | zeros to 1824
		bytes memory buf = abi.encodePacked(challengeHash, round, player, uint64(0), new bytes(PREIMAGE_BYTES - 92));
		uint256 count = k;
		uint256 shift = 256 - d;
		for (uint256 i; i < count; i++) {
			uint256 n = nonces[i];
			uint256 h;
			assembly ("memory-safe") {
				// byte 84 is at buf + 32 + 84: one store writes i and nonce, the rest lands on zero padding
				mstore(add(buf, 116), or(shl(224, i), shl(192, n)))
				h := keccak256(add(buf, 32), PREIMAGE_BYTES)
			}
			if (h >> shift != 0) revert BadNonce(i);
		}
	}

	/// The challenge is this block's iff `open && challengeBlock == block.number`.
	function challenge() external view returns (bytes32, uint256, uint256, bool) {
		return (challengeHash, challengeBlock, round, open);
	}

	function difficulty() external view returns (uint8, uint8) {
		return (k, d);
	}

	/// The 20 shares in basis points of the pool: place p gets 3000 * 0.7^(p - 1), truncated.
	function tierBps() public pure returns (uint16[] memory bps) {
		bps = new uint16[](WINNERS);
		uint256 w = 3000e18;
		for (uint256 i; i < WINNERS; i++) {
			bps[i] = uint16(w / 1e18);
			w = (w * 7) / 10;
		}
	}

	/// Writes this block's challenge. Does nothing while no round is open.
	function setChallenge(bytes32 c) external {
		if (msg.sender != setter) revert NotSetter();
		if (!open) return;
		challengeHash = c;
		challengeBlock = block.number;
		emit ChallengeSet(round, c, block.number);
	}

	/// A top-up. It funds tips and held rewards, never `pool`.
	receive() external payable {}

	/// Opens the next round. `msg.value` above `pool_` is the tip reserve.
	/// Settle the previous round first: this does not check.
	function openRound(uint8 k_, uint8 d_, uint128 tipUnit_, uint256 pool_) external payable onlyOwner {
		if (open) revert StillOpen();
		if (k_ == 0 || k_ > 64) revert BadK();
		// nonces are uint32: past d = 20 an index may have no answer
		if (d_ == 0 || d_ > 20) revert BadD();
		if (tipUnit_ == 0) revert BadTipUnit();
		if (msg.value < pool_) revert PoolNotFunded();
		round += 1;
		open = true;
		k = k_;
		d = d_;
		settledCount = 0;
		tipUnit = uint256(tipUnit_);
		pool = pool_;
		challengeBlock = 0;
		emit RoundOpened(round, pool_, k_, d_, tipUnit_);
	}

	function close() external onlyOwner {
		if (!open) revert NotOpen();
		open = false;
		emit RoundClosed(round);
	}

	/// Pays each player its place's share minus its tip, from `settledCount` on. The owner passes the
	/// `Claimed` log order (block, then log index); anyone can check it and the payments on chain.
	function settle(address[] calldata players) external onlyOwner {
		if (open) revert StillOpen();
		uint16[] memory bps = tierBps();
		for (uint256 i; i < players.length; i++) {
			uint256 position = settledCount; // read per entry: a reentrant `settle` moves it
			address player = players[i];
			Claim storage entry = claims[round][player];
			if (!entry.done || entry.paid) revert BadOrder(player);
			// effects before the transfer, so no position pays twice
			entry.paid = true;
			settledCount = uint16(position + 1);
			uint256 share = position < WINNERS ? (pool * bps[position]) / 10_000 : 0;
			uint256 reward = share > entry.tip ? share - entry.tip : 0;
			emit Settled(round, position, player, reward);
			if (reward == 0) continue;
			(bool ok,) = player.call{value: reward, gas: PAYOUT_GAS}("");
			if (!ok) {
				rewards[player] += reward;
				heldRewards += reward;
			}
		}
	}

	/// Pulls a reward that `settle` could not send. If tips drained the balance, the owner tops it up.
	function withdrawReward() external {
		uint256 r = rewards[msg.sender];
		if (r == 0) revert NothingHeld();
		rewards[msg.sender] = 0;
		heldRewards -= r;
		(bool ok,) = msg.sender.call{value: r}("");
		if (!ok) revert TransferFailed();
	}

	/// Sends the balance minus held rewards. Settle first: unpaid winners are owed from it.
	function withdraw(address to) external onlyOwner {
		if (open) revert StillOpen();
		uint256 held = heldRewards;
		uint256 amount = address(this).balance > held ? address(this).balance - held : 0;
		(bool ok,) = to.call{value: amount}("");
		if (!ok) revert TransferFailed();
	}

	function setSetter(address s) external onlyOwner {
		setter = s;
	}

	function setCoinbase(address a, bool allowed) external onlyOwner {
		allowedCoinbase[a] = allowed;
	}

	function transferOwnership(address newOwner) external onlyOwner {
		owner = newOwner;
	}
}
