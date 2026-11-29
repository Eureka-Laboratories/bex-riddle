// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Base} from "./Base.sol";
import {Solver} from "../template/Solver.sol";

/// A solver's runtime bytes, placed as the builder places `bex.compute.code`, against a Riddle
/// at k = 64, d = 10. `type(..).runtimeCode` does not compile with immutables: the build checks rule 1.
abstract contract SolverCheck is Base {
	address constant PLACEHOLDER = 0x7123581321345589144233377610987159725844;
	address constant SOLVER = address(0x7e3b1a7e);

	function runtimeCode() internal pure virtual returns (bytes memory);

	function setUp() public {
		deployRiddle();
		openRound(64, 10);
		vm.etch(SOLVER, patched(runtimeCode(), address(riddle)));
	}

	/// Writes `to` over every copy of the placeholder, as the kit does.
	function patched(bytes memory code, address to) internal pure returns (bytes memory) {
		bytes20 from = bytes20(PLACEHOLDER);
		uint256 hits;
		for (uint256 i; i + 20 <= code.length; i++) {
			bool hit = true;
			for (uint256 j; j < 20 && hit; j++) hit = code[i + j] == from[j];
			if (!hit) continue;
			for (uint256 j; j < 20; j++) code[i + j] = bytes20(to)[j];
			hits++;
		}
		require(hits > 0, "no placeholder in the runtime bytes");
		return code;
	}

	function test_solve_says_NotYet_before_the_setter_writes() public view {
		(bool ok, bytes memory ret,) = compute(SOLVER, Solver.solve.selector, player(1), TIP_BPS);
		require(!ok && bytes4(ret) == Solver.NotYet.selector, "NotYet");
	}

	function test_solve_and_claim() public {
		setChallenge(C);
		(bool ok, bytes memory ret, uint256 solveGas) = compute(SOLVER, Solver.solve.selector, player(1), TIP_BPS);
		if (!ok && bytes4(ret) == Solver.NotImplemented.selector) vm.skip(true, "write findNonce");
		require(ok, "solve reverted");
		require(solveGas < 200_000_000, "over the 200M compute cap");
		require(execute(ret), "claim rejected the answer");
		uint256 claimGas = vm.lastFrameGas().gasTotalUsed;
		emit log_named_uint("solve gas", solveGas);
		emit log_named_uint("claim gas", claimGas);
		require(claimGas < 150_000, "claim over 150k");
	}
}

contract TemplateTest is SolverCheck {
	function runtimeCode() internal pure override returns (bytes memory) {
		return type(Solver).runtimeCode;
	}
}
