"""Discount natural-wonder purchases that expose valuable market alternatives."""

from contested_moves import available_rivals, rival_ranking


def exploration_windows(actor, options):
    return {str(action): replies for action in options
            if getattr(getattr(action, 'action_type', None), 'name', None) == 'BUY'
            and action.card.is_natural_wonder()
            and (replies := action.card.exploration_turns + 2 - actor.remaining_main_actions) > 0}


def purchase_penalties(match, state, options, encoder, model, windows, scores, contested, cache):
    alternatives = {str(action): scores[str(action)] - contested.get(str(action), 0.)
                    for action in options if str(action) in scores
                    and getattr(getattr(action, 'action_type', None), 'name', None) != 'UNDEPLOY'
                    and not (getattr(getattr(action, 'action_type', None), 'name', None) == 'BUY'
                             and action.card.is_natural_wonder())}
    orders = []
    for rival in available_rivals(match):
        buys = rival.buy_actions()
        shared = {str(action) for action in buys if action.player is None} & alternatives.keys()
        if not shared:
            continue
        order, _ = rival_ranking(rival, state, encoder, model, buys, rival.hire_actions(), rival.turmoil_actions(), cache)
        orders.append((order[:order.index('Pass')] if 'Pass' in order else order, shared))

    penalties = {}
    for purchase, replies in windows.items():
        threats = {}
        for order, shared in orders:
            exposed = [move for move in order if move != purchase][:replies]
            for rank, move in enumerate(exposed, 1):
                if move in shared:
                    threats[move] = min(rank, threats.get(move, rank))
        if not threats or not (safe := alternatives.keys() - threats.keys()):
            continue
        fallback = max(alternatives[move] for move in safe)
        penalty = max((max(0., alternatives[move] - fallback) / rank
                       for move, rank in threats.items() if contested.get(move, 0.) <= 0.), default=0.)
        if penalty:
            penalties[purchase] = penalty
    return penalties
