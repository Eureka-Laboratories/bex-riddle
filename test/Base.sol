// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Riddle} from "../src/Riddle.sol";

interface Vm {
	function roll(uint256) external;
	function deal(address, uint256) external;
	function load(address, bytes32) external view returns (bytes32);
	function coinbase(address) external;
	function prank(address) external;
	function startPrank(address) external;
	function stopPrank() external;
	function etch(address, bytes calldata) external;
	function expectRevert(bytes calldata) external;
	function expectEmit(bool, bool, bool, bool) external;
	function expectCall(address, bytes calldata, uint64) external;
	function skip(bool, string calldata) external;
	struct Gas { uint64 gasLimit; uint64 gasTotalUsed; uint64 gasMemoryUsed; int64 gasRefunded; uint64 gasRemaining; }
	function lastFrameGas() external view returns (Gas memory);
}

/// The fixture: a Riddle that pays `COINBASE`, and the fixed answers of players 1..21 for
/// round 1 of challenge `C` at k = `K`, d = `D`.
abstract contract Base {
	Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

	event log_named_uint(string key, uint256 val);

	address constant OWNER = address(0xa11ce);
	address constant SETTER = address(0x5e77e5);
	address constant COINBASE = address(0x09e7a70);
	address constant STRANGER = address(0xbad);
	uint256 constant POOL = 1 ether;
	uint128 constant TIP_UNIT = 0.01 ether;
	uint16 constant TIP_BPS = 5_000;
	bytes32 constant C = keccak256("challenge");
	uint8 constant K = 2;
	uint8 constant D = 8;

	Riddle riddle;

	function deployRiddle() internal {
		address[] memory cb = new address[](1);
		cb[0] = COINBASE;
		riddle = new Riddle(OWNER, SETTER, cb);
		vm.coinbase(COINBASE);
		vm.roll(100);
	}

	function openRound(uint8 k, uint8 d) internal {
		vm.deal(OWNER, POOL);
		vm.prank(OWNER);
		riddle.openRound{value: POOL}(k, d, TIP_UNIT, POOL);
	}

	function setChallenge(bytes32 c) internal {
		vm.prank(SETTER);
		riddle.setChallenge(c);
	}

	function closeAndSettle(address[] memory ordered) internal {
		vm.startPrank(OWNER);
		riddle.close();
		riddle.settle(ordered);
		vm.stopPrank();
	}

	function player(uint256 p) internal pure returns (address) {
		return address(uint160(0x1000 + p));
	}

	/// Players `from..to`, in order.
	function players(uint256 from, uint256 to) internal pure returns (address[] memory list) {
		list = new address[](to - from + 1);
		for (uint256 i; i < list.length; i++) list[i] = player(from + i);
	}

	/// Player p's nonces for the fixture, precomputed off chain.
	function answer(uint256 p) internal pure returns (uint32[64] memory nonces) {
		uint32[2][21] memory v = [
			[uint32(1377), 108], [uint32(356), 247], [uint32(1240), 718], [uint32(53), 153],
			[uint32(48), 130], [uint32(124), 554], [uint32(325), 275], [uint32(45), 17],
			[uint32(486), 32], [uint32(214), 171], [uint32(54), 9], [uint32(658), 141],
			[uint32(82), 237], [uint32(16), 387], [uint32(101), 54], [uint32(144), 345],
			[uint32(120), 76], [uint32(287), 104], [uint32(465), 640], [uint32(339), 212],
			[uint32(314), 217]
		];
		(nonces[0], nonces[1]) = (v[p - 1][0], v[p - 1][1]);
	}

	/// A claim in a block that pays `COINBASE`.
	function claim(address who, uint16 tipBps, uint32[64] memory nonces) internal {
		vm.prank(COINBASE);
		riddle.claim(who, tipBps, nonces);
	}

	/// The puzzle preimage, pinned here independently of the contracts.
	function preimage(bytes32 c, uint256 round, address who, uint32 i, uint32 n) internal pure returns (bytes memory) {
		return abi.encodePacked(c, round, who, i, n, new bytes(1824 - 92));
	}

	/// BEX compute: a static call to the solver.
	function compute(address solver, bytes4 selector, address who, uint16 tipBps)
		internal
		view
		returns (bool ok, bytes memory ret, uint256 gas)
	{
		(ok, ret) = solver.staticcall(abi.encodeWithSelector(selector, who, tipBps));
		gas = vm.lastFrameGas().gasTotalUsed;
	}

	/// BEX execute: `claim.selector || compute return`, from any sender.
	function execute(bytes memory computeReturn) internal returns (bool ok) {
		vm.prank(COINBASE);
		(ok,) = address(riddle).call(abi.encodePacked(Riddle.claim.selector, computeReturn));
	}

	function err(bytes4 selector) internal pure returns (bytes memory) {
		return abi.encodePacked(selector);
	}
}
