// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Riddle} from "../src/Riddle.sol";

interface Vm {
	function envAddress(string calldata) external view returns (address);
	function envAddress(string calldata, string calldata) external view returns (address[] memory);
	function startBroadcast() external;
	function stopBroadcast() external;
}

/// RIDDLE_OWNER=0x.. RIDDLE_SETTER=0x.. RIDDLE_COINBASES=0x..,0x.. \
///   forge script script/Deploy.s.sol --rpc-url $RPC --private-key $KEY --broadcast
contract Deploy {
	Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
	bool public constant IS_SCRIPT = true;

	function run() external {
		vm.startBroadcast();
		new Riddle(
			vm.envAddress("RIDDLE_OWNER"),
			vm.envAddress("RIDDLE_SETTER"),
			vm.envAddress("RIDDLE_COINBASES", ",")
		);
		vm.stopBroadcast();
	}
}
