"""Score a public action prompt using the frozen 100K policy and round scorer."""
import json
from math import erf, sqrt
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np

from equivalent_purchases import equivalent_purchase_aliases
from mixed_encoding import MixedSettingsEncoder
from nations_action_prompt import is_main_action
from nations_counterplay_search import search_counterplay
from nations_public_round import PublicTurns, public_rollout
from nations_round_search import search_round
from nations_public_round import PublicPositionUnavailable, restore_round, finish_turn
from nations_microsearch import ADMIN, ranked_choices
from nations_move_safety import with_move_options
from nations_lookahead import SearchBoundary
from wonder_encoding import PLACEMENTS, preserve_varanasi


ROOT = Path(__file__).resolve().parent
CONFIRMATIONS = ('Confirm', 'Confirm and complete the turn now')


def observation(match):
    return {**match.get_state(), 'weighted_card_draw': match.weighted_card_draw,
            'resource_tiebreak': match.resource_remainder_tiebreaker,
            'growth_allowances': {p.name: p.growth_resources for p in match.players}}


class RoundEncoder(MixedSettingsEncoder):
    def settled(self, state, owner):
        normalized, _, _ = self.observation({**state, 'next_move_player': owner, 'next_move_choice': '',
                                             'next_move_options': ()})
        rival = next(name for name in state['players'] if name != owner)
        features = [state['round'] / 8, float(state['player_order'][0] == owner),
                    float(state['resource_tiebreak']), float(state['weighted_card_draw'])]
        for name in (owner, rival):
            player = normalized['players'][name]
            features.extend(self.player_numbers({**player, 'passed': 0}))
            features.extend((state['growth_allowances'][name] / 4, player['resource_remainder'] / 10,
                             sum(bool(card) for card in player['dynasties']) / 4))
            features.extend(self.player_profile(player))
            features.extend(self.player_abilities(player))
        return np.asarray(features, dtype=np.float32)


def gelu(vector):
    return vector * np.array([.5 * (1 + erf(float(x) / sqrt(2))) for x in vector], dtype=np.float32)


class Runtime:
    def __init__(self):
        with np.load(ROOT / 'weights.npz', allow_pickle=False) as data:
            self.weights = dict(data)
        self.encoder = RoundEncoder(json.loads((ROOT / 'card-index.json').read_text(encoding='utf-8')))
        self.curated_model = None
        self.fallback = subprocess.Popen(['node', str(ROOT / 'fallback.mjs')], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, encoding='utf-8')

    def dense(self, layer, inputs):
        return inputs @ self.weights[layer + '.weight'].T + self.weights[layer + '.bias']

    def pool(self, name, tokens):
        return self.weights[name + '_embedding.weight'][tokens].sum(axis=-2) / np.sqrt(
            np.count_nonzero(tokens, axis=-1).clip(1).astype(np.float32))[..., None]

    def predict(self, state):
        aliases = preserve_varanasi(state, self.encoder.move_aliases(state))
        options = state['next_move_options']
        confirm = next((move for move in CONFIRMATIONS if move in options), None)
        if confirm or not self.encoder.supports(state):
            menu = {**state, 'next_move_options': [move for move in options if move not in CONFIRMATIONS]}
            self.fallback.stdin.write(json.dumps(menu) + '\n')
            self.fallback.stdin.flush()
            moves = [confirm] if confirm else []
            moves.extend(aliases.get(move, move) for move in json.loads(self.fallback.stdout.readline()))
            return {'moves': [{'move': move} for move in dict.fromkeys(moves)], 'move_aliases': aliases}
        data, moves = self.encoder.encode(state)
        scores = self.logits(data)
        order = [i for i in np.argsort(-scores, kind='stable') if moves[i] not in aliases]
        top = scores[order[0]]
        return {'moves': [{'move': moves[i], 'policy_gap': float(top - scores[i])} for i in order],
                'move_aliases': aliases}

    def logits(self, data):
        context = np.tanh(self.dense('context.0', np.concatenate((data['sn'], self.pool('state', data['st'])))))
        actions = np.tanh(self.dense('action.0', np.concatenate((data['an'], self.pool('action', data['at'])), axis=1)))
        features = np.concatenate((np.broadcast_to(context, (len(actions), len(context))), actions), axis=1)
        return self.dense('policy.2', np.tanh(self.dense('policy.0', features))).ravel()

    def evaluate(self, state, owner):
        if state['round'] == 8:
            rival = next(name for name in state['players'] if name != owner)
            remainder = state['players'][owner]['resource_remainder'] - state['players'][rival]['resource_remainder']
            return state['final_winner'] == owner, state['final_margin'], remainder if state['resource_tiebreak'] else 0
        x = self.dense('round.0', self.encoder.settled(state, owner))
        x = (x - x.mean()) / np.sqrt(x.var() + 1e-5)
        x = gelu(x * self.weights['round.1.weight'] + self.weights['round.1.bias'])
        return float(self.dense('round.6', gelu(self.dense('round.4', x)))[0]),

    def select_curated(self, request):
        from curated_policy import SampledNaturalPolicy, adjustment, prediction, policy_logits

        state = request['state']
        if not self.encoder.supports(state):
            return {'move': None, 'trusted': False}
        if self.curated_model is None:
            with np.load(ROOT / 'curated-policy-distill-v2.npz', allow_pickle=False) as archive:
                model = Runtime.__new__(Runtime)
                model.weights = dict(archive)
            model.encoder, model.fallback = self.encoder, self.fallback
            self.curated_model = model
        model = self.curated_model
        if request.get('direct_only') and state['next_move_choice'] in PLACEMENTS:
            ranked = model.predict(state)['moves']
            return {'move': ranked[0]['move'] if ranked else None, 'trusted': bool(ranked)}
        raw = policy_logits(self.encoder, model, state)
        direct = max(raw, key=raw.get)
        if request.get('direct_only'):
            return {'move': direct, 'trusted': True}
        config = json.loads((ROOT / 'curated-policy-config.json').read_text(encoding='utf-8'))
        rules = {name: True for name, enabled in request['rules'].items() if enabled}
        turns = PublicTurns()
        for entry in (*request['history'], request['root']):
            turns.observe(entry['state'], entry['log'])
        owner = state['next_move_player']
        policy = SampledNaturalPolicy(self.encoder, model, None, config)

        class AtRoot(Exception):
            pass

        ranking = None

        def rank(_prompt, options, _undo):
            nonlocal ranking, direct
            if {str(option) for option in options} - ADMIN != set(state['next_move_options']) - ADMIN:
                raise PublicPositionUnavailable('root legal moves differ')
            local = with_move_options(state, options)

            def select(_direct, scored):
                nonlocal ranking, direct
                if scored is None:
                    scores = raw
                else:
                    _, base, _, terms, _, _, supported = scored
                    if not supported:
                        raise PublicPositionUnavailable('unsupported curated root')
                    scores = {move: value + adjustment(terms.get(move, {}), None) for move, value in base.items()}
                direct = max(scores, key=scores.get)
                ranking = prediction(scores, options)
                return direct

            policy.choose(match, local, options, later=True, select_main=select)
            raise AtRoot

        try:
            match = restore_round(state, turns, rules, rank)
            if any(p.state() != state['players'][p.name] for p in match.players) or match.current_player.explore_actions():
                raise PublicPositionUnavailable('unverified curated root')
            finish_turn(match, match.current_player, owner in turns.paid)
        except AtRoot:
            pass
        except SearchBoundary:
            return {'move': direct, 'trusted': True, 'compared': False}
        if ranking is None:
            return {'move': direct, 'trusted': True, 'compared': False}

        reply_rankings = {}
        plans = {}
        plan = []
        purchase_alias_count = 0

        def group_purchases(position, prediction, legal):
            nonlocal purchase_alias_count
            existing = prediction.get('move_aliases', {})
            moves = [row for row in prediction['moves'] if row['move'] in legal and row['move'] not in existing]
            aliases = equivalent_purchase_aliases(position, moves)
            purchase_alias_count += len(aliases)
            if aliases:
                return {**prediction, 'move_aliases': {**existing, **aliases}}
            return prediction

        def remember_choice(moves):
            nonlocal plan
            plan = plans[moves]

        def rollout(_replay, public, prefix, predict, branch, deadline, *, observe):
            own_states = []
            own_turn = True
            move_index = -1
            reply_index, reply_ranking = None, ()
            main_action = False

            def observe_prompt(actor, prompt, legal):
                nonlocal move_index, reply_index, reply_ranking, main_action
                move_index += 1
                main_action = is_main_action(prompt)
                if reply_index is None and actor != owner and len(legal) > 1 and main_action:
                    reply_index = move_index
                    if reply_index < len(prefix):
                        reply_ranking = reply_rankings.get(prefix[:reply_index], ())

            def predict_reply(position):
                nonlocal reply_ranking
                prediction = predict(position)
                if main_action:
                    prediction = group_purchases(position, prediction, set(position['next_move_options']))
                if move_index == reply_index:
                    legal = [move for move in position['next_move_options'] if move not in ADMIN]
                    order = ranked_choices(position['next_move_choice'], legal, prediction, all_moves=True)
                    gaps = {row['move']: row.get('policy_gap') for row in prediction['moves']}
                    if len(order) >= 3 and gaps.get(order[2]) is not None and gaps[order[2]] > 1.0:
                        order = order[:2]
                    reply_ranking = order[:3]
                return prediction

            def capture(position):
                nonlocal own_turn
                own_turn = own_turn and position['next_move_player'] == owner
                if own_turn:
                    own_states.append({key: position[key] for key in ('players', 'progress_board', 'player_order',
                                                                       'architects', 'turmoil', 'event', 'war', 'war_value',
                                                                       'phase', 'next_move_choice', 'next_move_options')})

            def branch_at_turn(path, choices, prediction):
                branch(path, choices, prediction, current_turn=own_turn, main_action=main_action)

            settled = public_rollout(public, turns, rules, prefix, predict_reply, branch_at_turn, deadline,
                                     observe=observe, on_prompt=observe_prompt, on_state=capture)
            moves = settled['rollout_moves']
            if reply_index is not None:
                reply_rankings[moves[:reply_index]] = reply_ranking
                settled['opponent_reply'] = (reply_index, reply_ranking)
            plans[moves] = [{'move': move, 'position': position} for move, position in zip(moves, own_states)]
            return settled

        excluded = set(ranking['excluded_moves'])
        options = [move for move in state['next_move_options'] if move not in excluded]
        ranking = group_purchases(state, ranking, set(options))
        root_purchase_alias_count = purchase_alias_count
        seconds = .45 if request.get('main_action_refresh') is True else 1
        move, counts, _ = search_counterplay(SimpleNamespace(get_replay=lambda: ''), state, options, self.predict, ranking,
                                            value_score=self.evaluate, observe=observation, rollout=rollout,
                                            max_lines=8, max_attempts=12, seconds=seconds, hard_seconds=seconds,
                                            on_choice=remember_choice, deduplicate=True, revisit_duplicate_reply=True)
        if purchase_alias_count:
            counts['equivalent_purchase_aliases'] = purchase_alias_count
            counts['equivalent_root_purchase_aliases'] = root_purchase_alias_count
        return {'move': move if plan else direct, 'compared': bool(plan), 'trusted': True, 'counts': counts,
                'plan': plan[1:]}

    def select(self, request):
        if request.get('curated'):
            return self.select_curated(request)
        rules = {name: True for name, enabled in request['rules'].items() if enabled}
        state = request['state']
        turns = PublicTurns()
        for entry in (*request['history'], request['root']):
            turns.observe(entry['state'], entry['log'])

        def rollout(_replay, public, prefix, predict, branch, deadline, *, observe):
            return public_rollout(public, turns, rules, prefix, predict, branch, deadline, observe=observe)

        position = SimpleNamespace(get_replay=lambda: '')
        move, counts, _ = search_round(position, state, state['next_move_options'], self.predict,
                                       self.predict(state), value_score=self.evaluate, observe=observation,
                                       rollout=rollout)
        return {'move': move if counts['compared'] else None, 'compared': bool(counts['compared']),
                'trusted': turns.trusted, 'counts': counts, 'actions': turns.remaining.get(turns.actor)}


if __name__ == '__main__':
    runtime = Runtime()
    try:
        for line in sys.stdin:
            try:
                reply = runtime.select(json.loads(line))
            except Exception as error:
                reply = {'move': None, 'error': type(error).__name__}
            print(json.dumps(reply, allow_nan=False), flush=True)
    finally:
        runtime.fallback.stdin.close()
        runtime.fallback.wait(timeout=3)
