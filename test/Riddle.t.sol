// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

import {Base} from "./Base.sol";
import {Riddle} from "../src/Riddle.sol";

/// A receiver that refuses plain transfers, as an EIP-7702 account's delegate may.
contract Rejects {
	receive() external payable {
		revert("no");
	}
}

/// A receiver that reenters `settle` (it is the owner) to settle `next`.
contract Reenters {
	Riddle immutable riddle;
	address immutable next;

	constructor(Riddle r, address n) {
		riddle = r;
		next = n;
	}

	receive() external payable {
		address[] memory list = new address[](1);
		list[0] = next;
		riddle.settle(list);
	}
}

/// Every claim rule, settle, withdraw and reopen. Round 1 is open at k = K, d = D, with
/// challenge C written in block 100.
contract RiddleTest is Base {
	address p1 = player(1);
	address p2 = player(2);

	function setUp() public {
		deployRiddle();
		openRound(K, D);
		setChallenge(C);
	}

	function share(uint256 position) internal view returns (uint256) {
		return (POOL * riddle.tierBps()[position]) / 10_000;
	}

	function load(uint256 slot) internal view returns (bytes32) {
		return vm.load(address(riddle), bytes32(slot));
	}

	// --- the puzzle

	function test_hash_encoding() public {
		uint32[64] memory n = answer(1);
		bytes memory packed = abi.encodePacked(C, uint256(1), p1, uint32(1), n[1], new bytes(1732));
		require(packed.length == 1824, "1824 bytes");
		require(keccak256(packed) == keccak256(preimage(C, 1, p1, 1, n[1])), "preimage helper");
		require(uint256(keccak256(packed)) >> (256 - D) == 0, "top d bits zero");
		claim(p1, TIP_BPS, n);
	}

	function test_wrong_nonce_reverts() public {
		uint32[64] memory n = answer(1);
		n[1]++;
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadNonce.selector, 1));
		claim(p1, TIP_BPS, n);
	}

	function test_nonces_bound_to_player_and_index() public {
		uint32[64] memory n = answer(1);
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadNonce.selector, 0));
		claim(p2, TIP_BPS, n);
		(n[0], n[1]) = (n[1], n[0]);
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadNonce.selector, 0));
		claim(p1, TIP_BPS, n);
	}

	function test_only_first_k_nonces_checked() public {
		uint32[64] memory n = answer(1);
		(n[K], n[63]) = (0xdead, 0xdead);
		claim(p1, TIP_BPS, n);
	}

	// --- claim rules

	function test_valid_claim_pays_tip_and_emits() public {
		vm.expectEmit(false, false, false, true);
		emit Riddle.Claimed(1, p1, TIP_UNIT / 2, 100);
		claim(p1, TIP_BPS, answer(1));
		require(COINBASE.balance == TIP_UNIT / 2, "tip");
		(bool done, bool paid, uint128 tip) = riddle.claims(1, p1);
		require(done && !paid && tip == TIP_UNIT / 2, "claim slot");
	}

	function test_stale_challenge_reverts() public {
		vm.roll(101);
		vm.expectRevert(err(Riddle.StaleChallenge.selector));
		claim(p1, TIP_BPS, answer(1));
	}

	function test_claim_from_any_sender_lands() public {
		vm.prank(STRANGER);
		riddle.claim(p1, TIP_BPS, answer(1));
		(bool done,,) = riddle.claims(1, p1);
		require(done, "claimed");
	}

	/// A claim replayed in a block that pays another coinbase reverts.
	function test_claim_refuses_an_unlisted_coinbase() public {
		vm.coinbase(address(0xbeef));
		vm.expectRevert(err(Riddle.NotCoinbase.selector));
		claim(p1, TIP_BPS, answer(1));
	}

	/// A repeat reverts. Claims are kept per round and the round is in the hash, so in
	/// round 2 the old answer fails on its nonces, not as a repeat.
	function test_one_claim_per_player_per_round() public {
		claim(p1, TIP_BPS, answer(1));
		vm.expectRevert(err(Riddle.AlreadyClaimed.selector));
		claim(p1, TIP_BPS, answer(1));
		closeAndSettle(players(1, 1));
		openRound(K, D);
		setChallenge(C);
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadNonce.selector, 0));
		claim(p1, TIP_BPS, answer(1));
	}

	/// A tip that rounds to 0 is BadTip: a 1 wei max tip at 0.01%.
	function test_zero_computed_tip_reverts() public {
		deployRiddle();
		vm.deal(OWNER, POOL);
		vm.prank(OWNER);
		riddle.openRound{value: POOL}(K, D, 1, POOL);
		setChallenge(C);
		vm.expectRevert(err(Riddle.BadTip.selector));
		claim(p1, 1, answer(1));
		claim(p1, 10_000, answer(1)); // 1 wei at 100%: the smallest tip that claims
		require(COINBASE.balance == 1, "1 wei tip");
	}

	function test_tipBps_range() public {
		claim(p1, 1, answer(1));
		claim(p2, 10_000, answer(2));
		require(COINBASE.balance == TIP_UNIT / 10_000 + TIP_UNIT, "tips");
		vm.expectRevert(err(Riddle.BadTip.selector));
		claim(player(3), 0, answer(3));
		vm.expectRevert(err(Riddle.BadTip.selector));
		claim(player(3), 10_001, answer(3));
	}

	function test_tip_beyond_balance_reverts_and_leaves_no_claim() public {
		vm.deal(address(riddle), TIP_UNIT - 1);
		vm.expectRevert(err(Riddle.TransferFailed.selector));
		claim(p1, 10_000, answer(1));
		(bool done,,) = riddle.claims(1, p1);
		require(!done, "no claim");
		(bool ok,) = address(riddle).call{value: 1}("");
		require(ok && riddle.pool() == POOL, "a top-up leaves the pool alone");
		claim(p1, 10_000, answer(1));
	}

	function test_closed_round_reverts() public {
		vm.prank(OWNER);
		riddle.close();
		vm.expectRevert(err(Riddle.NotOpen.selector));
		claim(p1, TIP_BPS, answer(1));
	}

	/// The kit's state overrides write slots 3, 4 and 5.
	function test_storage_layout() public {
		claim(p1, TIP_BPS, answer(1));
		require(load(3) == C, "slot 3 challengeHash");
		require(uint256(load(4)) == 100, "slot 4 challengeBlock");
		require(uint256(load(5)) == 1 | (uint256(K) << 8) | (uint256(D) << 16), "slot 5 open, k, d");
		closeAndSettle(players(1, 1));
		require(uint256(load(5)) == (uint256(K) << 8) | (uint256(D) << 16) | (1 << 24), "slot 5 settledCount");
		require(load(6) == bytes32(uint256(TIP_UNIT)), "slot 6 tipUnit");
		require(load(7) == bytes32(POOL), "slot 7 pool");
	}

	// --- setter and owner

	function test_setChallenge_is_setter_only_and_noop_when_closed() public {
		vm.expectRevert(err(Riddle.NotSetter.selector));
		vm.prank(STRANGER);
		riddle.setChallenge(C);
		vm.prank(OWNER);
		riddle.close();
		vm.roll(101);
		setChallenge(C);
		(, uint256 cb,, bool open) = riddle.challenge();
		require(!open && cb == 100, "challenge moved while closed");
	}

	function test_owner_ops_are_owner_only() public {
		address[] memory none;
		vm.startPrank(STRANGER);
		vm.expectRevert(err(Riddle.NotOwner.selector));
		riddle.close();
		vm.expectRevert(err(Riddle.NotOwner.selector));
		riddle.settle(none);
		vm.expectRevert(err(Riddle.NotOwner.selector));
		riddle.withdraw(STRANGER);
		vm.expectRevert(err(Riddle.NotOwner.selector));
		riddle.setCoinbase(STRANGER, true);
		vm.stopPrank();
	}

	function test_openRound_funding() public {
		deployRiddle();
		vm.deal(OWNER, 2 ether);
		vm.startPrank(OWNER);
		vm.expectRevert(err(Riddle.PoolNotFunded.selector));
		riddle.openRound{value: 0.99 ether}(K, D, TIP_UNIT, 1 ether);
		riddle.openRound{value: 1.2 ether}(K, D, TIP_UNIT, 1 ether);
		vm.stopPrank();
		require(riddle.pool() == 1 ether && address(riddle).balance == 1.2 ether, "pool and reserve");
	}

	function test_openRound_tipUnit_bounds() public {
		deployRiddle();
		vm.deal(OWNER, 2 ether);
		vm.startPrank(OWNER);
		vm.expectRevert(err(Riddle.BadTipUnit.selector));
		riddle.openRound{value: 1 ether}(K, D, 0, 1 ether);
		riddle.openRound{value: 1 ether}(K, D, type(uint128).max, 1 ether);
		vm.stopPrank();
		require(riddle.tipUnit() == type(uint128).max, "max opens");
		// 2^128 does not decode as a uint128: the ABI decoder rejects it with no custom error
		deployRiddle();
		vm.prank(OWNER);
		(bool ok, bytes memory ret) = address(riddle).call{value: 1 ether}(
			abi.encodeWithSelector(Riddle.openRound.selector, K, D, uint256(type(uint128).max) + 1, 1 ether)
		);
		require(!ok && ret.length == 0, "2^128 rejected");
	}

	/// Opening does not check that the last round is settled: that is the owner's job.
	function test_openRound_checks_params() public {
		claim(p1, TIP_BPS, answer(1));
		vm.deal(OWNER, 10 ether);
		vm.startPrank(OWNER);
		vm.expectRevert(err(Riddle.StillOpen.selector));
		riddle.openRound{value: 1 ether}(64, 13, TIP_UNIT, 1 ether);
		riddle.close();
		vm.expectRevert(err(Riddle.BadK.selector));
		riddle.openRound{value: 1 ether}(0, 13, TIP_UNIT, 1 ether);
		vm.expectRevert(err(Riddle.BadK.selector));
		riddle.openRound{value: 1 ether}(65, 13, TIP_UNIT, 1 ether);
		vm.expectRevert(err(Riddle.BadD.selector));
		riddle.openRound{value: 1 ether}(64, 0, TIP_UNIT, 1 ether);
		vm.expectRevert(err(Riddle.BadD.selector));
		riddle.openRound{value: 1 ether}(64, 21, TIP_UNIT, 1 ether);
		riddle.openRound{value: 1 ether}(64, 20, TIP_UNIT, 1 ether);
		vm.stopPrank();
		(, uint256 cb, uint256 round, bool open) = riddle.challenge();
		require(open && round == 2 && cb == 0 && riddle.settledCount() == 0, "round 2");
		require(riddle.pool() == 1 ether, "pool is pool_, the round-1 remainder is not folded in");
	}

	// --- shares, settle, withdraw

	function test_tierBps_is_the_20_shares() public view {
		uint16[20] memory want = [uint16(3000), 2100, 1470, 1029, 720, 504, 352, 247, 172, 121, 84, 59, 41, 29, 20, 14, 9, 6, 4, 3];
		uint16[] memory bps = riddle.tierBps();
		require(bps.length == 20, "length");
		for (uint256 i; i < 20; i++) require(bps[i] == want[i], "share");
	}

	function test_settle_pays_shares_in_the_given_order_minus_tips() public {
		claim(p2, 10_000, answer(2)); // first in the log
		claim(p1, TIP_BPS, answer(1));
		address[] memory ordered = new address[](2);
		(ordered[0], ordered[1]) = (p2, p1);
		vm.prank(OWNER);
		riddle.close();
		vm.expectEmit(false, false, false, true);
		emit Riddle.Settled(1, 0, p2, share(0) - TIP_UNIT);
		vm.expectEmit(false, false, false, true);
		emit Riddle.Settled(1, 1, p1, share(1) - TIP_UNIT / 2);
		vm.prank(OWNER);
		riddle.settle(ordered);
		require(p2.balance == share(0) - TIP_UNIT && p1.balance == share(1) - TIP_UNIT / 2, "rewards");
		require(p1.balance + p2.balance + COINBASE.balance + address(riddle).balance == POOL, "every wei");
	}

	function test_settle_rejects_unclaimed_and_repeated() public {
		claim(p1, TIP_BPS, answer(1));
		vm.startPrank(OWNER);
		riddle.close();
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadOrder.selector, p2));
		riddle.settle(players(1, 2));
		riddle.settle(players(1, 1));
		vm.expectRevert(abi.encodeWithSelector(Riddle.BadOrder.selector, p1));
		riddle.settle(players(1, 1));
		vm.stopPrank();
	}

	/// Settle is a cursor: a straggler is paid by a second call, at the next place.
	function test_settle_appends_stragglers() public {
		claim(p2, 10_000, answer(2));
		claim(p1, TIP_BPS, answer(1));
		closeAndSettle(players(2, 2));
		require(riddle.settledCount() == 1 && p2.balance == share(0) - TIP_UNIT, "first");
		vm.expectEmit(false, false, false, true);
		emit Riddle.Settled(1, 1, p1, share(1) - TIP_UNIT / 2);
		vm.prank(OWNER);
		riddle.settle(players(1, 1));
	}

	function test_settle_only_after_close() public {
		address[] memory none;
		vm.startPrank(OWNER);
		vm.expectRevert(err(Riddle.StillOpen.selector));
		riddle.settle(none);
		riddle.close();
		riddle.settle(none);
		vm.stopPrank();
	}

	/// A transfer that fails does not stop `settle`: the reward is held for `withdrawReward`.
	function test_rejecting_player_is_held_and_pulls() public {
		claim(p1, TIP_BPS, answer(1));
		vm.etch(p1, type(Rejects).runtimeCode);
		uint256 reward = share(0) - TIP_UNIT / 2;
		vm.prank(OWNER);
		riddle.close();
		vm.expectEmit(false, false, false, true);
		emit Riddle.Settled(1, 0, p1, reward);
		vm.prank(OWNER);
		riddle.settle(players(1, 1));
		require(p1.balance == 0 && riddle.rewards(p1) == reward && riddle.heldRewards() == reward, "held");
		vm.prank(OWNER);
		riddle.withdraw(OWNER);
		require(address(riddle).balance == reward, "withdraw leaves the held reward");
		vm.prank(p2);
		vm.expectRevert(err(Riddle.NothingHeld.selector));
		riddle.withdrawReward();
		vm.etch(p1, "");
		vm.prank(p1);
		riddle.withdrawReward();
		require(p1.balance == reward && riddle.heldRewards() == 0 && address(riddle).balance == 0, "pulled");
	}

	/// A receiver that reenters `settle` takes the next place: `paid` and the cursor move first.
	function test_settle_reentry_pays_each_place_once() public {
		claim(p1, TIP_BPS, answer(1));
		claim(p2, TIP_BPS, answer(2));
		vm.prank(OWNER);
		riddle.close();
		vm.deal(p2, 1); // a transfer to an empty account costs 25k more than the 50k stipend leaves
		vm.etch(p1, address(new Reenters(riddle, p2)).code);
		vm.prank(OWNER);
		riddle.transferOwnership(p1);
		vm.prank(p1);
		riddle.settle(players(1, 1));
		require(riddle.settledCount() == 2, "cursor 2");
		require(p1.balance == share(0) - TIP_UNIT / 2, "place 1 once");
		require(p2.balance == 1 + share(1) - TIP_UNIT / 2, "place 2, from the reentrant call");
		require(address(riddle).balance == POOL - share(0) - share(1), "nothing paid twice");
	}

	function test_withdraw_needs_a_closed_round() public {
		claim(p1, TIP_BPS, answer(1));
		vm.startPrank(OWNER);
		vm.expectRevert(err(Riddle.StillOpen.selector));
		riddle.withdraw(OWNER);
		riddle.close();
		riddle.settle(players(1, 1));
		riddle.withdraw(OWNER);
		vm.stopPrank();
		require(address(riddle).balance == 0 && OWNER.balance == POOL - share(0), "withdrawn");
	}
}
