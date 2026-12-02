"""Manual policy logit adjustments for Era I and starting wonders."""
from collections import defaultdict

from encoding import policy_prompt
from era_iv_bonuses import preview_positions, book_projection, book_ranks, worker_points
from removal_forecast import PreviewUnavailable, clone_public_action


WONDERS = frozenset('Cls GrLr GrLh HgGd Ptr Prm SmTp Spx Sth TcAm Orc MtAr MtKl SwOs PlHc Vsv'.split())
RESOURCE_VALUE = .1
ACTION_VALUE = .1
REPLACE_STONEHENGE = .1
VESUVIUS_FUTURE_WORKER = 1.
PETRA_RESERVE = .2
UNSURVIVABLE_LIBRARY = -100.
PETRA_CHOICE = 'Pay 1 [Food] to get which resources?'


def fraction_completed(card, buying):
    if card.is_natural_wonder():
        remaining, done = card.exploration_turns, card.turns_explored
    else:
        remaining, done = len(card.stage_costs), card.completed_stages
    return (1 + (0 if buying else done + 1)) / (1 + remaining)


def printed_wonder_vp(card, fraction, fractional_vp):
    if card.is_wonder() and (fractional_vp is True or card.abbr in fractional_vp):
        return card.points * fraction
    return card.points


def war_defeat(match, player, military=None):
    from nations.resources import Resource

    if match.war is None:
        return False
    strength = player.resources[Resource.MILITARY] if military is None else military
    return (strength + match.events.happen('extra war military', player) < match.war_value
            and not any(match.events.happen('no defeated effect', player)))


def round_projection(match, changes=()):
    """One public settlement on a clone. Decline optional event purchases."""
    from nations.actions import PassAction
    from nations.exceptions import InvalidMove
    from nations.resources import Resource

    branch, _ = clone_public_action(match, PassAction())
    players = {player.name: player for player in branch.players}
    for name, resource, value in changes:
        players[name].resources[resource] += value
    branch.update_most_least_stability_military()

    def choose(_prompt, options, _undo):
        legal = [option for option in options if str(option) not in ('UNDO', 'Resign')]
        if not legal:
            raise PreviewUnavailable('No public settlement option')
        return next((option for option in legal if str(option) == 'No'), legal[0])

    branch.move_getter = choose
    try:
        branch.production_phase()
        branch.player_order_phase()
        branch.war_phase()
        branch.events_phase()
        branch.famine_phase()
        if branch.round_number % 2 == 0:
            branch.score_books()
    except (InvalidMove, PreviewUnavailable):
        return None
    return {name: (player.points, sum(player.resources[r] for r in Resource.production()),
                   player.resources[Resource.FOOD], player.resources[Resource.GOLD])
            for name, player in players.items()}


def relative_projection(before, after, actor, *, resources=False):
    if before is None or after is None:
        return 0.

    def delta(name):
        value = after[name][0] - before[name][0]
        if resources:
            value += RESOURCE_VALUE * (after[name][1] - before[name][1])
        return value

    return delta(actor) - sum(delta(name) for name in before if name != actor) / (len(before) - 1)


def opened_colonies(match, actor, military):
    from nations.resources import Resource

    current = actor.resources[Resource.MILITARY]
    events = match.events
    values = []
    for row, cards in enumerate(match.progress_board, 1):
        for card in cards:
            if card is None or not card.is_colony():
                continue
            cost = events.happen('card discount', actor, card=card, row=row,
                                 cost=row + events.happen('extra card cost', actor, card=card, check=True), check=True)
            requirement = events.happen('colony discount', actor, check=True, cost=card.military_requirement
                                        + events.happen('extra colony military requirement', actor, check=True))
            if current < requirement <= military and actor.resources[Resource.GOLD] >= cost:
                values.append(.2 + .1 * card.points)
    return max(values, default=0.)


def book_gain(match, actor, books):
    _, ranks = book_projection(match)
    from nations.resources import Resource

    totals = {p.name: max(0, p.resources[Resource.BOOKS] + p.production(projected=True)[Resource.BOOKS])
              for p in match.players}
    totals[actor.name] += books
    after = book_ranks(totals)
    rank_gain = after[actor.name] - ranks[actor.name]
    rival_loss = sum(ranks[p.name] - after[p.name] for p in match.players if p is not actor) / (len(match.players) - 1)
    return RESOURCE_VALUE * books + rank_gain + rival_loss


def temple_value(match, actor, rates, *, current_only=False):
    if current_only:
        return float(match.round_number % 2 == 0 and not war_defeat(match, actor))
    first = match.round_number + match.round_number % 2
    ceiling = 1.
    value = 0.
    for lag, _end in enumerate(range(first, 9, 2)):
        ceiling = min(ceiling, rates.get(f'Temple{lag}', .5 ** lag))
        value += ceiling
    return 0. if war_defeat(match, actor) else value


def library_threat(match, actor):
    from nations.resources import Resource

    own = min(15, actor.resources[Resource.STABILITY])
    for rival in match.players:
        if rival is actor or rival.passed or rival.explore_actions():
            continue
        for action in (*rival.deploy_actions(), *rival.undeploy_actions()):
            delta = action.card.production_per_worker[Resource.STABILITY]
            if action.action_type.name == 'UNDEPLOY':
                delta = -delta
            if delta > 0 and min(15, rival.resources[Resource.STABILITY] + delta) > own:
                return True
    return False


def return_cost(actor):
    from nations.resources import Resource

    if not actor.grown_workers:
        return 0.
    if actor.workers:
        before = worker_points(actor)
        actor.workers -= 1
        try:
            return max(0., before - worker_points(actor) - .3)
        finally:
            actor.workers += 1
    values = []
    for card in actor.building_military_cards():
        if card.deployed_workers:
            index = card.deployed_workers - 1
            vp = card.worker_points[index] if index < len(card.worker_points) else 0
            output = sum(card.production_per_worker[r] for r in Resource)
            values.append(max(0., vp + RESOURCE_VALUE * output - .3))
    return min(values, default=0.)


def era_one_bonuses(match, state, options, rates, *, colony_values=None, fractional_vp=(), future_yields=None):
    from nations.resources import Resource

    actor = match.current_player
    active = {card.abbr: card for card in actor.completed_cards()}
    prompt = policy_prompt(state['next_move_choice'])
    bonuses = defaultdict(dict)

    def add(move, card, value):
        if value:
            bonuses[move][card] = bonuses[move].get(card, 0.) + value

    if prompt.lower().startswith('place ') and 'wonder' in prompt.lower():
        for action in options:
            slot = str(action)
            if not (slot.startswith('W') and slot[1:].isdigit()):
                continue
            card = actor.wonders[int(slot[1:]) - 1]
            if card is not None and card.abbr == 'Sth':
                add(slot, 'Sth', REPLACE_STONEHENGE)
            elif card is not None and card.abbr == 'Vk_OlUp':
                lost = 0.
                if card.markers:
                    changes = ((actor.name, Resource.MILITARY, -3),)
                    lost = relative_projection(round_projection(match), round_projection(match, changes),
                                               actor.name, resources=True)
                add(slot, card.abbr, 2. + lost)
            elif card is not None and card.abbr == 'Eg_Prm':
                add(slot, card.abbr, -3.)  # Printed Gold gain and Food upkeep net to zero.
        return dict(bonuses)
    if prompt == PETRA_CHOICE and 'Ptr' in active:
        for option in options:
            if str(option).endswith('[Books]'):
                add(str(option), 'Ptr', book_gain(match, actor, 3) - .3)
        return dict(bonuses)
    if prompt != 'Which action?' or len(match.players) < 2:
        return {}

    remaining = 9 - match.round_number
    opponents = [player for player in match.players if player is not actor]
    libraries = [p for p in match.players if any(c.abbr == 'GrLr' for c in p.completed_cards())]
    check_food = 'Ptr' in active and remaining > 1
    own_projection = {}

    def projection(changes=()):
        if changes not in own_projection:
            own_projection[changes] = round_projection(match, changes)
        return own_projection[changes]

    def track_value(resource, amount):
        change = ((actor.name, resource, amount),)
        value = relative_projection(projection(), projection(change), actor.name, resources=True)
        if resource is Resource.MILITARY:
            military = actor.resources[resource] + amount
            value += (colony_values.unlocked(military) if colony_values is not None
                      else opened_colonies(match, actor, military))
        return value

    for action in options:
        kind = getattr(getattr(action, 'action_type', None), 'name', None)
        card = getattr(action, 'card', None)
        cid = getattr(card, 'abbr', None)
        move = str(action)
        project = kind in ('BUY', 'HIRE') and card is not None and card.is_wonder_natural_wonder()
        if project and (cid in WONDERS or ('Spx' in active and not card.is_natural_wonder())):
            fraction = fraction_completed(card, kind == 'BUY')
            if cid in WONDERS:
                fixed, payout = printed_wonder_vp(card, fraction, fractional_vp), 0.
                printed = card.production_value
                payout += RESOURCE_VALUE * remaining * sum(printed[r] for r in Resource.production())
                if printed[Resource.MILITARY]:
                    payout += track_value(Resource.MILITARY, printed[Resource.MILITARY])
                if printed[Resource.STABILITY]:
                    payout += track_value(Resource.STABILITY, printed[Resource.STABILITY])
                if cid == 'Sth':
                    payout += book_gain(match, actor, 6) + .4
                    payout += relative_projection(projection(), projection(((actor.name, Resource.FOOD, 4),)), actor.name)
                elif cid == 'Cls':
                    payout -= .2
                    payout += relative_projection(projection(), projection(((actor.name, Resource.FOOD, -2),)), actor.name)
                elif cid == 'GrLr':
                    if actor.least_stability:
                        costs = RESOURCE_VALUE * (sum(-cost for cost in card.stage_costs[card.completed_stages:])
                                                   + (action.row + 1 if kind == 'BUY' and action.player is None else 0))
                        if 'Spx' not in active or .5 <= costs + ACTION_VALUE * (len(card.stage_costs)
                                - card.completed_stages + (kind == 'BUY')):
                            add(move, cid, UNSURVIVABLE_LIBRARY)
                            continue
                        fixed, payout = 0., 0.
                    elif library_threat(match, actor):
                        payout *= .5
                elif cid == 'Ptr':
                    if f'{cid}/{match.round_number + 1}' not in (future_yields or {}):
                        payout += .2 * (remaining - 1)
                    # Food must already be available and the remaining stages affordable.
                    stages = -sum(card.stage_costs[card.completed_stages:])
                    hires = len(card.stage_costs) - card.completed_stages
                    if actor.resources[Resource.FOOD] and actor.resources[Resource.STONE] >= stages and match.architects >= hires:
                        payout += .2
                elif cid == 'Spx':
                    if f'{cid}/{match.round_number + 1}' not in (future_yields or {}):
                        payout += .5 * rates.get('Spx', 0.) * (remaining - 1)
                elif cid == 'GrLh':
                    if f'{cid}/{match.round_number + 1}' not in (future_yields or {}):
                        payout += .1 * rates.get('GrLh', 0.) * (remaining - 1)
                elif cid == 'SwOs':
                    if f'{cid}/{match.round_number + 1}' not in (future_yields or {}):
                        payout += .3 * rates.get('SwOs', 0.) * (remaining - 1)
                    if any(a.card.is_colony() for a in actor.buy_actions()):
                        payout += book_gain(match, actor, 3)
                elif cid == 'SmTp':
                    payout += temple_value(match, actor, rates, current_only=f'{cid}/{match.round_number + 1}' in (future_yields or {}))
                elif cid == 'TcAm':
                    affected = match.least_stability()
                    changes = tuple((p.name, Resource.GOLD, -4) for p in affected)
                    payout += .4 * (sum(p in affected for p in opponents) / len(opponents) - (actor in affected))
                    payout += relative_projection(projection(), projection(changes), actor.name)
                elif cid == 'MtAr':
                    changes = tuple((p.name, Resource.FOOD, -3) for p in opponents)
                    payout += .3 + relative_projection(projection(), projection(changes), actor.name)
                elif cid == 'PlHc':
                    payout += track_value(Resource.MILITARY, 7)
                elif cid == 'Vsv':
                    age_ends = len(range(match.round_number + match.round_number % 2, 9, 2))
                    payout -= return_cost(actor) + VESUVIUS_FUTURE_WORKER * (age_ends - 1)
                add(move, cid, fixed + fraction * payout)
            if 'Spx' in active and not card.is_natural_wonder():
                add(move, 'Spx', .5 * fraction)

        if kind == 'BUY' and 'GrLh' in active and action.player is None:
            row = action.row + 1
            price = match.events.happen('card discount', actor, card=card, row=row,
                                        cost=row + match.events.happen('extra card cost', actor, card=card, check=True), check=True)
            if price + match.events.happen('extra payment', actor, card=card, check=True) == 3:
                add(move, 'GrLh', .1)
        if kind == 'BUY' and 'SwOs' in active and card.is_colony():
            add(move, 'SwOs', book_gain(match, actor, 3))
        if kind == 'SPECIAL' and cid == 'Vk_OlUp':
            add(move, cid, track_value(Resource.MILITARY, 3))
        if kind == 'SPECIAL' and cid == 'Ptr':
            add(move, cid, max(.3, book_gain(match, actor, 3)) - .1 - ACTION_VALUE)

        track_move = kind in ('DEPLOY', 'UNDEPLOY', 'SPECIAL', 'TURMOIL')
        food_check = check_food and (track_move or kind == 'BUY')
        if ((libraries and track_move) or (track_move and ('I_Vrn' in active or 'Vsv' in active))
                or ('SmTp' in active and (track_move or (kind == 'BUY' and card.is_war()))) or food_check):
            with preview_positions(match, action) as outcomes:
                if not outcomes:
                    continue
                after, owner = outcomes[0]
                for p in libraries:
                    other = next(x for x in after.players if x.name == p.name)
                    if not any(c.abbr == 'GrLr' for c in other.completed_cards()):
                        value = -.2 * remaining if p is actor else .2 * remaining / len(opponents)
                        add(move, 'GrLr', value)
                if 'SmTp' in active:
                    current_only = f'SmTp/{match.round_number + 1}' in (future_yields or {})
                    add(move, 'SmTp', temple_value(after, owner, rates, current_only=current_only)
                        - temple_value(match, actor, rates, current_only=current_only))
                if 'Vsv' in active and track_move:
                    add(move, 'Vsv', return_cost(actor) - return_cost(owner))
                if 'I_Vrn' in active and track_move:
                    add(move, 'I_Vrn', .2 * (owner.workers - actor.workers))
                if food_check:
                    before, projected = projection(), round_projection(after)
                    if before is not None and projected is not None:
                        add(move, 'Ptr', PETRA_RESERVE * ((projected[actor.name][2] >= 1) - (before[actor.name][2] >= 1)))
    return dict(bonuses)
