"""Expose cheap next-round dynasty comparisons at the Turmoil choice and root."""
from contested_moves import policy_logits
from future_yields import estimate
from removal_forecast import clone_public_action


TURMOIL_MENU = 'Which benefit?'
TURMOIL = 'Turmoil'
WEIGHT = {'Food': .1, 'Stone': .1, 'Gold': .1, 'Books': .1, 'VP': 1.}


def menu_scores(match, state, encoder, model, table, covered):
    raw = policy_logits(encoder, model, state)
    actor = match.current_player
    next_round = match.round_number + 1

    def value(code):
        record = estimate(table, code, next_round)
        if record is not None:
            return sum(weight * record['yield'][unit] for unit, weight in WEIGHT.items())
        # Structural effects are still represented by the policy logits.
        return None if code in covered else 0.

    scores = dict(raw)
    if next_round <= 8:
        outgoing = next((c.abbr for c in actor.completed_cards() if c.is_dynasty()),
                        actor.nation.abbr + '_S')
        old = value(outgoing)
        if old is not None:
            for card in actor.dynasty_cards():
                move = f'Play "{card}"'
                new = value(card.abbr)
                if move in scores and new is not None and (card.abbr in covered or outgoing in covered):
                    scores[move] += new - old
    return raw, scores


class TurmoilChoices(Exception):
    pass


def expanded_turmoil(match, state, options, root, encoder, model, table, covered):
    order = sorted(root, key=root.__getitem__, reverse=True)
    if TURMOIL not in order[:3] or not match.current_player.dynasty_cards():
        return {}
    action = next((a for a in options if str(a) == TURMOIL), None)
    if action is None:
        return {}
    branch, move = clone_public_action(match, action)

    def intercept(prompt, choices, _undo):
        raise TurmoilChoices(prompt, tuple(map(str, choices)))

    branch.move_getter = intercept
    try:
        branch.current_player.take_action(move)
    except TurmoilChoices as caught:
        if caught.args[0] != TURMOIL_MENU:
            return {}
        menu = branch.get_state() | {key: state[key] for key in ('growth_allowances', 'weighted_card_draw') if key in state}
        menu['next_move_options'] = caught.args[1]
        if encoder.supports(menu):
            raw, revised = menu_scores(branch, menu, encoder, model, table, covered)
            if raw:
                anchor = root[TURMOIL] - max(raw.values())
                return {choice: anchor + score for choice, score in revised.items()}
    return {}
