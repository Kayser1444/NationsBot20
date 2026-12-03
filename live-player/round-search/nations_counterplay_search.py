"""Compare complete lines against multiple plausible opponent replies."""

from collections import Counter, defaultdict
from heapq import heappop, heappush
from itertools import count
import json
from time import perf_counter

from nations_lookahead import SearchBoundary, SearchBudget
from nations_microsearch import ADMIN, ranked_choices


def settled_position_key(settled):
    position = {key: value for key, value in settled.items()
                if key not in ('rollout_moves', 'opponent_reply', 'sampled_draw', 'handoff_steps')}
    return json.dumps(position, sort_keys=True, separators=(',', ':'), allow_nan=False)


def search_counterplay(match, state, options, predict, direct, *, value_score, observe, rollout,
                   max_lines=8, max_attempts=12, seconds=.45, hard_seconds=.45,
                   on_choice=None, deduplicate=False, on_settled=None, revisit_duplicate_reply=False):
    started = perf_counter()
    deadline = started + min(seconds, hard_seconds)
    legal = [str(option) for option in options if str(option) not in ADMIN]
    roots = ranked_choices(state['next_move_choice'], legal, direct, all_moves=True)
    stats = Counter()
    if len(roots) < 2:
        return next(iter(roots), None), stats, 0.

    stats['searched'] = 1
    owner = state['next_move_player']
    queues = defaultdict(list)
    results = defaultdict(list)
    known, queued = set(), set()
    order = count()
    attempts = 0
    best = None
    reply_choices = {}
    plan_results = defaultdict(dict)
    settled_values = {}
    duplicate_replies = set()
    main_action_branches = set()

    def follow(path, loss):
        nonlocal attempts, best
        if attempts >= max_attempts or stats['new_settled_lines'] >= max_lines or perf_counter() >= deadline:
            return
        attempts += 1
        stats['attempted_lines'] += 1

        def branch(prefix, choices, prediction, *, current_turn=False, main_action=False):
            preference = {row['move']: row.get('policy_gap', i) for i, row in enumerate(prediction['moves'])}
            top = preference.get(choices[0], 0.)
            for rank, move in enumerate(choices[1:], 1):
                candidate = prefix + (move,)
                if revisit_duplicate_reply and main_action:
                    main_action_branches.add(candidate)
                if candidate in queued:
                    continue
                queued.add(candidate)
                gap = max(0., preference.get(move, top + rank) - top)
                heappush(queues[path[0]], (not current_turn, loss + gap, len(candidate), next(order), candidate))

        known.add(path)
        try:
            settled = rollout(match.get_replay(), state, path, predict, branch, deadline, observe=observe)
        except SearchBoundary as error:
            stats[f'blocked: {error}'] += 1
            return
        moves = settled['rollout_moves']
        known.update(moves[:i] for i in range(len(path), len(moves) + 1))
        key = settled_position_key(settled) if deduplicate and not settled['sampled_draw'] else None
        duplicate = key is not None and key in settled_values
        if duplicate:
            value = settled_values[key]
            stats['duplicate_settlements'] += 1
        else:
            value = value_score(settled, owner)
            if key is not None:
                settled_values[key] = value
            stats['new_settled_lines'] += 1
            stats['settled_lines'] += 1
        if on_settled is not None:
            on_settled(settled, value, duplicate)
        results[path[0]].append(value)
        stats['sampled_draw_lines'] += settled['sampled_draw']
        if best is None or value > best[0]:
            best = (value, path[0], settled['sampled_draw'])
        reply = settled.get('opponent_reply')
        if reply is None:
            plan, action = moves, None
        else:
            index, ranked = reply
            plan, action = moves[:index], moves[index]
            reply_choices[plan] = ranked[:3]
            if duplicate:
                duplicate_replies.add((plan, action))
        scores = plan_results[plan]
        if action not in scores or value > scores[action][0]:
            scores[action] = (value, moves, settled['sampled_draw'])
        return plan

    def check_reply(plan, rank):
        ranked = reply_choices.get(plan, ())
        if rank < len(ranked):
            move = ranked[rank]
            if move not in plan_results[plan]:
                follow(plan + (move,), 0.)

    def covered_plans():
        for plan, scores in plan_results.items():
            first_two = reply_choices.get(plan, ())[:2]
            if plan not in reply_choices or (len(first_two) == 2 and all(move in scores for move in first_two)):
                yield plan, min(scores.values(), key=lambda line: line[0])

    def revisit_reply():
        for plan, (_, moves, sampled) in sorted(covered_plans(), key=lambda row: row[1][0], reverse=True):
            if sampled or plan not in reply_choices or (plan, moves[len(plan)]) not in duplicate_replies:
                continue
            candidates = [entry for entry in queues[plan[0]]
                          if len(entry[-1]) > len(plan) + 1 and entry[-1] in main_action_branches
                          and entry[-1] not in known and entry[-1][:-1] == moves[:len(entry[-1]) - 1]]
            if not candidates:
                continue
            _, loss, _, _, path = min(candidates, key=lambda entry: (len(entry[-1]), entry[1], entry[3]))
            before = len(results[plan[0]])
            follow(path, loss)
            stats['duplicate_reply_revisits'] += len(results[plan[0]]) > before
            return

    def expand(root, *, current_only):
        queue = queues[root]
        while queue and attempts < max_attempts and stats['new_settled_lines'] < max_lines and perf_counter() < deadline:
            later, loss, _, _, path = queue[0]
            if later and current_only:
                break
            heappop(queue)
            if path in known:
                continue
            before = len(results[root])
            plan = follow(path, loss)
            check_reply(plan, 1)
            check_reply(plan, 2)
            if len(results[root]) > before:
                stats['later_turn_expansions' if later else 'current_turn_expansions'] += 1
                return True
        return False

    try:
        opening_plans = [follow((root,), 0.) for root in roots[:3]]
        stats['breadth_lines'] = stats['settled_lines']
        for rank in (1, 2):
            for plan in opening_plans:
                check_reply(plan, rank)
        if revisit_duplicate_reply and stats['duplicate_settlements']:
            revisit_reply()
        for root in roots[:3]:
            if results[root]:
                expand(root, current_only=True)
        stats['second_pass_lines'] = stats['settled_lines'] - stats['breadth_lines']

        next_root = 3
        while attempts < max_attempts and stats['settled_lines'] < max_lines and perf_counter() < deadline:
            values = defaultdict(list)
            for _, (value, moves, _) in covered_plans():
                values[moves[0]].append(value)
            competing = sorted((root for root in roots[:next_root] if values[root]),
                               key=lambda root: max(values[root]), reverse=True)
            leaders = sorted(competing[:2], key=lambda root: len(results[root]))
            if any(expand(root, current_only=True) for root in leaders):
                continue
            if next_root < len(roots):
                root = roots[next_root]
                next_root += 1
                plan = follow((root,), 0.)
                check_reply(plan, 1)
                check_reply(plan, 2)
                # Once three roots have settlements, give a late-turn continuation a chance
                # after each new root if no more present-turn alternatives are available.
                if len(competing) >= 3:
                    any(expand(root, current_only=False) for root in leaders)
            elif not any(expand(root, current_only=False) for root in leaders):
                break
    except SearchBudget:
        stats['hard_budget'] += 1

    root_count = sum(bool(values) for values in results.values())
    stats['scored_roots'] = root_count
    stats['three_or_more_roots'] = int(root_count >= 3)
    stats['compared'] = int(root_count >= 2)
    covered = [line for _, line in covered_plans()]
    stats['counterplay_searches'] = 1
    stats['counterplay_plans'] = len(reply_choices)
    stats['counterplay_plans_two'] = sum(sum(move in plan_results[plan] for move in ranked) >= 2
                                        for plan, ranked in reply_choices.items())
    stats['counterplay_plans_three'] = sum(sum(move in plan_results[plan] for move in ranked) >= 3
                                          for plan, ranked in reply_choices.items())
    stats['counterplay_plans_three_eligible'] = sum(len(ranked) >= 3 for ranked in reply_choices.values())
    for plan, ranked in reply_choices.items():
        if not ranked:
            continue
        scores = plan_results[plan]
        first = scores.get(ranked[0])
        if first is None or first[2]:
            continue
        compared, any_worse = False, False
        for rank, move in enumerate(ranked[1:], 2):
            alternate = scores.get(move)
            if alternate is None or alternate[2]:
                continue
            compared = True
            worse = alternate[0] < first[0]
            stats[f'counterplay_rank_{rank}_compared'] += 1
            stats[f'counterplay_rank_{rank}_worse'] += worse
            any_worse |= worse
        if compared:
            stats['counterplay_threat_plans_compared'] += 1
            stats['counterplay_threat_plans_worse'] += any_worse
    stats['counterplay_searches_with_compared_reply'] = int(stats['counterplay_threat_plans_compared'] > 0)
    stats['counterplay_searches_with_worse_reply'] = int(stats['counterplay_threat_plans_worse'] > 0)
    stats['counterplay_two_root_comparisons'] = int(len({line[1][0] for line in covered}) >= 2)
    if stats['counterplay_two_root_comparisons']:
        value, moves, sampled = max(covered, key=lambda line: line[0])
        best = (value, moves[0], sampled)
        if not sampled and on_choice is not None:
            on_choice(moves)
    else:
        stats['compared'] = 0
    if stats['compared'] and best[2]:
        stats['victoria_falls_fallback'] += 1
    selected = best[1] if stats['compared'] and not best[2] else roots[0]
    stats['changed_move'] = int(selected != roots[0])
    return selected, stats, (perf_counter() - started) * 1000
