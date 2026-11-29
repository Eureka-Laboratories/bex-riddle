// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

// Your solver. Fill in `findNonce`; the rest is given.
// The builder calls `solve` read-only after this block's challenge is set.
// Keep `RIDDLE`, the `solve` signature and the `NotYet` check.
// Use no constructor, immutables or storage: the builder installs only the runtime bytes.

interface IRiddleView {
	function challenge() external view returns (bytes32 c, uint256 challengeBlock, uint256 round, bool open);
	function difficulty() external view returns (uint8 k, uint8 d);
}

contract Solver {
	IRiddleView constant RIDDLE = IRiddleView(0x7123581321345589144233377610987159725844);
	uint256 constant PREIMAGE_BYTES = 1824;

	error NotYet();
	error NotImplemented();

	/// `player` is the address that claims and is paid.
	function solve(address player, uint16 tipBps) external view returns (address, uint16, uint32[64] memory nonces) {
		(bytes32 c, uint256 round, uint8 k, uint8 d) = current();
		nonces = search(c, round, player, k, d);
		return (player, tipBps, nonces);
	}

	function current() internal view returns (bytes32 c, uint256 round, uint8 k, uint8 d) {
		uint256 challengeBlock;
		bool open;
		(c, challengeBlock, round, open) = RIDDLE.challenge();
		if (!open || challengeBlock != block.number) revert NotYet();
		(k, d) = RIDDLE.difficulty();
	}

	function search(bytes32 c, uint256 round, address player, uint8 k, uint8 d)
		internal
		pure
		returns (uint32[64] memory nonces)
	{
		// challenge 0..32 | round 32..64 | player 64..84 | i 84..88 | nonce 88..92 | zeros to 1824
		bytes memory buf = abi.encodePacked(c, round, player, uint64(0), new bytes(PREIMAGE_BYTES - 92));
		uint256 shift = 256 - d;
		for (uint32 i; i < k; i++) {
			bytes4 ib = bytes4(i);
			(buf[84], buf[85], buf[86], buf[87]) = (ib[0], ib[1], ib[2], ib[3]);
			nonces[i] = findNonce(buf, shift);
		}
	}

	/// Writes `nonce` at bytes 88..92 of `buf` in one store.
	function setNonce(bytes memory buf, uint32 nonce) internal pure {
		assembly ("memory-safe") {
			// byte 88 is at buf + 32 + 88; the store's other 28 bytes land on zero padding
			mstore(add(buf, 120), shl(224, nonce))
		}
	}

	/// TODO: try nonces from 0. Per try, `setNonce(buf, nonce)`, then return the first nonce
	/// with `uint256(keccak256(buf)) >> shift == 0`.
	function findNonce(bytes memory /* buf */, uint256 /* shift */) internal pure returns (uint32) {
		revert NotImplemented();
	}
}
