"""Policy logit bonuses for denying an opponent their top shared move."""
from collections import Counter


from encoding import policy_prompt


MAIN = 'Which action?'


def policy_logits(encoder, model, state, options=None, actor=None):
    if options is not None:
        state = state | {'next_move_player': actor, 'next_move_choice': MAIN,
                         'next_move_options': tuple(options)}
    encoded, moves = encoder.encode(state)
    return dict(zip(moves, model.logits(encoded).tolist(), strict=True))


def contested_action(match, action, use_pools):
    kind = getattr(getattr(action, 'action_type', None), 'name', None)
    return ((kind == 'BUY' and action.player is None)
            or (use_pools and kind == 'TURMOIL' and match.turmoil == 1)
            or (use_pools and kind == 'HIRE' and action.private is None and match.architects == 1))


def available_rivals(match):
    for rival in match.players:
        if rival is match.current_player or rival.passed or rival.explore_actions():
            continue
        if rival.turn_number == 0 and any(card.abbr == 'Bdh' for card in rival.completed_cards()):
            continue
        yield rival


def rival_ranking(rival, state, encoder, model, buys, hires, turmoil, cache=None):
    if cache is not None and rival.name in cache:
        return cache[rival.name]
    actions = [*buys, *rival.deploy_actions(), *rival.undeploy_actions(),
               *hires, *turmoil, *rival.special_actions()]
    ranked = policy_logits(encoder, model, state, [*map(str, actions), 'Pass'], rival.name)
    result = sorted(ranked, key=ranked.__getitem__, reverse=True), ranked
    if cache is not None:
        cache[rival.name] = result
    return result


def contested_move_bonuses(match, state, options, encoder, model, *, use_pools=True, cap=None, cache=None):
    actor = match.current_player
    opponents = len(match.players) - 1
    if opponents < 1 or actor.remaining_main_actions > 1:
        return {}
    own = {str(action) for action in options if contested_action(match, action, use_pools)}
    if not own:
        return {}
    bonuses = Counter()
    for rival in available_rivals(match):
        buys, hires, turmoil = rival.buy_actions(), rival.hire_actions(), rival.turmoil_actions()
        shared = own & {str(action) for action in (*buys, *hires, *turmoil)
                        if contested_action(match, action, use_pools)}
        if not shared:
            continue
        order, ranked = rival_ranking(rival, state, encoder, model, buys, hires, turmoil, cache)
        if len(order) >= 2 and order[0] in shared:
            lead = ranked[order[0]] - ranked[order[1]]
            bonuses[order[0]] += (lead if cap is None else min(cap, lead)) / opponents
    return dict(bonuses)


def early_policy_bonuses(match, state, options, encoder, model, *, cache=None):
    """Use the feature within the early Era IV scope of the strength benchmark."""
    if (state['round'] in (7, 8) and policy_prompt(state['next_move_choice']) == MAIN
            and match.current_player.action_number <= 2):
        return contested_move_bonuses(match, state, options, encoder, model, cache=cache)
    return {}
