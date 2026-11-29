// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Base} from "./Base.sol";
import {Riddle} from "../src/Riddle.sol";

/// Whole rounds, every wei accounted for.
contract RoundTest is Base {
	uint256 constant SENT = POOL + 0.2 ether; // the pool and a tip reserve

	function setUp() public {
		deployRiddle();
	}

	function open(uint256 value) internal {
		vm.deal(OWNER, value);
		vm.prank(OWNER);
		riddle.openRound{value: value}(K, D, TIP_UNIT, POOL);
		setChallenge(C);
	}

	function share(uint256 position) internal view returns (uint256) {
		return (POOL * riddle.tierBps()[position]) / 10_000;
	}

	/// Each execute is `claim.selector || abi.encode(player, tipBps, nonces)`, the shape of a
	/// compute's return. A repeat and a claim one block late both fail.
	function test_round() public {
		open(POOL);
		bytes memory r1 = abi.encode(player(1), uint16(5_000), answer(1));
		bytes memory r2 = abi.encode(player(2), uint16(7_000), answer(2));
		bytes memory r3 = abi.encode(player(3), uint16(10_000), answer(3));
		require(execute(r1) && execute(r2) && execute(r3), "three claims");
		uint256 tip1 = TIP_UNIT / 2;
		uint256 tip2 = (TIP_UNIT * 7) / 10;
		require(COINBASE.balance == tip1 + tip2 + TIP_UNIT, "tips paid at claim");
		require(!execute(r1), "a repeat fails");
		vm.roll(101);
		require(!execute(abi.encode(player(4), uint16(5_000), answer(4))), "the challenge is stale");

		closeAndSettle(players(1, 3));
		require(player(1).balance == share(0) - tip1, "place 1");
		require(player(2).balance == share(1) - tip2, "place 2");
		require(player(3).balance == share(2) - TIP_UNIT, "place 3");
		uint256 left = POOL - share(0) - share(1) - share(2);
		require(address(riddle).balance == left, "the pool keeps the unclaimed shares");
		vm.prank(OWNER);
		riddle.withdraw(OWNER);
		require(OWNER.balance == left && address(riddle).balance == 0, "withdrawn");
	}

	/// 20 places pay. Place 19's tip is above its share and the 21st has no share:
	/// both settle at 0, and `settle` does not call them.
	function test_21_claimants_settle_and_withdraw() public {
		open(SENT);
		for (uint256 p = 1; p <= 21; p++) claim(player(p), p == 19 ? 10_000 : TIP_BPS, answer(p));
		require(share(18) == 0.0004 ether, "place 19's share is below its 0.01 ether tip");
		vm.expectCall(player(19), "", 0);
		vm.expectCall(player(21), "", 0);
		closeAndSettle(players(1, 21));
		uint256 paid;
		for (uint256 i; i < 20; i++) {
			uint256 tip = i == 18 ? TIP_UNIT : TIP_UNIT / 2;
			uint256 reward = share(i) > tip ? share(i) - tip : 0;
			require(player(i + 1).balance == reward, "reward");
			paid += reward;
		}
		require(player(19).balance == 0 && player(21).balance == 0, "zero rewards");
		require(riddle.settledCount() == 21 && riddle.heldRewards() == 0, "cursor 21, nothing held");
		require(COINBASE.balance == 20 * (TIP_UNIT / 2) + TIP_UNIT, "tips");
		require(paid + COINBASE.balance + address(riddle).balance == SENT, "every wei");
		uint256 left = address(riddle).balance;
		vm.prank(OWNER);
		riddle.withdraw(OWNER);
		require(OWNER.balance == left && address(riddle).balance == 0, "withdrawn");
	}

	/// Tips with no reserve leave the balance short at `settle`: the shortfall is held, `withdraw`
	/// sends 0, and after a top-up the held player pulls its reward.
	function test_underfunded_round_holds_rewards() public {
		open(POOL);
		for (uint256 p = 1; p <= 20; p++) claim(player(p), 10_000, answer(p));
		closeAndSettle(players(1, 20));
		require(riddle.heldRewards() > address(riddle).balance, "held exceeds the balance");
		vm.prank(OWNER);
		riddle.withdraw(OWNER);
		require(OWNER.balance == 0, "withdraw sends 0");

		address who = player(1);
		for (uint256 p = 2; riddle.rewards(who) == 0; p++) who = player(p);
		uint256 held = riddle.rewards(who);
		(bool ok,) = address(riddle).call{value: 1 ether}("");
		require(ok, "top-up");
		vm.prank(who);
		riddle.withdrawReward();
		require(who.balance == held && riddle.rewards(who) == 0, "pulled");
	}

	function test_settle_in_chunks_then_reopen() public {
		open(SENT);
		for (uint256 p = 1; p <= 21; p++) claim(player(p), TIP_BPS, answer(p));
		closeAndSettle(players(1, 20));
		require(riddle.settledCount() == 20, "20 settled");
		vm.expectEmit(false, false, false, true);
		emit Riddle.Settled(1, 20, player(21), 0);
		vm.prank(OWNER);
		riddle.settle(players(21, 21));
		require(riddle.settledCount() == 21, "21 settled");
		openRound(K, D);
		require(riddle.round() == 2 && riddle.settledCount() == 0, "round 2");
	}
}
