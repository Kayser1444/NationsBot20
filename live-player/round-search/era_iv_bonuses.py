"""Estimate the immediate Era IV move bonuses in VP units."""
from contextlib import contextmanager
from contextvars import ContextVar

from removal_forecast import BranchRequired, PreviewUnavailable, clone_public_action, purchase_preview


CHOPIN = 'FdCp'
MIT = 'MIT'
TITUSVILLE = 'Ttv'
NORTHWEST_PASSAGE = 'NwPs'
BOOK_WEIGHT = .1
RESOURCE_WEIGHT = .1
WORKER_RETURN_VALUE = .3
DEFAULT_MIT_WEIGHT = 1.


class BooksScored(Exception):
    pass


_ACTION_PREVIEWS = ContextVar('wonder_advisor_action_previews', default=None)


@contextmanager
def action_preview_menu(match, *, enabled, payout_hooks=()):
    """Keep completed action branches for other scorers on this menu."""
    token = _ACTION_PREVIEWS.set((match, {}, payout_hooks) if enabled else None)
    try:
        yield
    finally:
        _ACTION_PREVIEWS.reset(token)


def action_previews(match, action):
    menu = _ACTION_PREVIEWS.get()
    if menu is not None and menu[0] is match:
        return menu[1].get(id(action))
    return None


@contextmanager
def observe_action_payouts(match, hooks):
    from nations.resources import Resource

    effects, wrapped = [], {}

    def track(card, effect):
        def observed(recipient, **kwargs):
            before = {r: recipient.resources[r] for r in Resource.production()}
            points = recipient.points
            result = effect(recipient, **kwargs)
            effects.append((card.abbr, recipient.name, recipient.points - points,
                            {r: recipient.resources[r] - v for r, v in before.items()}))
            return result
        wrapped[observed] = effect
        return observed

    for name, codes in hooks:
        event = match.events.events[name]
        if any(card.abbr in codes for card, *_ in event.registered_events):
            event.registered_events = [(card, check, track(card, effect) if card.abbr in codes else effect)
                                       for card, check, effect in event.registered_events]
    try:
        yield effects
    finally:
        if wrapped:
            for name, _ in hooks:
                event = match.events.events[name]
                event.registered_events = [(card, check, wrapped.get(effect, effect))
                                           for card, check, effect in event.registered_events]


@contextmanager
def preview_positions(match, action):
    """Consume ephemeral wonder purchases without retaining a reused board."""
    from nations.exceptions import InvalidMove

    card = getattr(action, 'card', None)
    if action.action_type.name == 'BUY' and card.is_wonder_natural_wonder():
        with purchase_preview(match, action) as borrowed:
            if borrowed is not None:
                branch, move = borrowed
                owner = branch.current_player

                def refuse_choice(*_args):
                    raise PreviewUnavailable('Unexpected choice during simple wonder purchase')

                branch.move_getter = refuse_choice
                try:
                    owner.take_action(move)
                except (InvalidMove, PreviewUnavailable):
                    pass
                else:
                    owner.remaining_main_actions = max(0, owner.remaining_main_actions - 1)
                    yield ((branch, owner),)
                    return
    yield afterstates(match, action)


def afterstates(match, action, *, allow_partial=False):
    """Resolve an action and its legal placement choices without hidden draws."""
    from nations.exceptions import InvalidMove

    menu = _ACTION_PREVIEWS.get()
    cache = menu[1] if menu is not None and menu[0] is match and not allow_partial else None
    hooks = menu[2] if cache is not None else ()
    if cache is not None and (saved := action_previews(match, action)) is not None:
        return saved[0]
    pending = [()]
    outcomes = []
    paths = []
    advisor_compatible = True
    for _ in range(64 if allow_partial else 16):
        if not pending:
            break
        path = pending.pop()
        clone, move = clone_public_action(match, action)
        actor = clone.current_player
        cursor = 0
        choices = []

        def choose(prompt, options, _undo):
            nonlocal cursor, advisor_compatible
            legal = [option for option in options if str(option) not in ('UNDO', 'Resign')]
            if len(legal) == 1:
                advisor_compatible &= clone.current_player is actor
                return legal[0]
            if not legal:
                raise PreviewUnavailable('No legal choice')
            if clone.current_player is not actor:
                raise PreviewUnavailable('Opponent choice')
            if cursor == len(path):
                raise BranchRequired(len(legal))
            option = legal[path[cursor]]
            cursor += 1
            if cache is not None:
                choices.append((prompt, str(option), tuple(map(str, options))))
            return option

        clone.move_getter = choose
        try:
            with observe_action_payouts(clone, hooks) as effects:
                actor.take_action(move)
        except BranchRequired as branch:
            pending.extend(path + (index,) for index in reversed(range(branch.args[0])))
        except (InvalidMove, PreviewUnavailable):
            continue
        else:
            clone.current_player = actor
            actions_left = actor.remaining_main_actions
            actor.remaining_main_actions = max(0, actor.remaining_main_actions - 1)
            outcomes.append((clone, actor))
            if cache is not None:
                paths.append((actions_left, choices, effects))
    if cache is not None and not pending:
        cache[id(action)] = outcomes, paths, advisor_compatible
    return outcomes if allow_partial or not pending else []


def book_projection(match):
    from nations.resources import Resource

    production = {player.name: player.production(projected=True)[Resource.BOOKS] for player in match.players}
    total = {player.name: max(0, player.resources[Resource.BOOKS] + production[player.name])
             for player in match.players}
    return production, book_ranks(total)


def book_ranks(totals):
    """Tabony gives one Books VP per player with strictly fewer Books."""
    return {name: sum(value < books for value in totals.values()) for name, books in totals.items()}


def settled_book_ranks(match):
    """Score Books after revealed effects when only a deterministic pass remains."""
    from nations.actions import PassAction
    from nations.exceptions import InvalidMove
    from nations.resources import Resource

    actor = match.current_player
    if match.round_number % 2 or any(not player.passed for player in match.players if player is not actor):
        return None
    clone, action = clone_public_action(match, PassAction())

    def choose(_prompt, options, _undo):
        legal = [option for option in options if str(option) not in ('UNDO', 'Resign')]
        if len(legal) != 1:
            raise PreviewUnavailable('Unresolved choice before Books scoring')
        return legal[0]

    def score():
        totals = {player.name: player.resources[Resource.BOOKS] for player in clone.players}
        raise BooksScored(book_ranks(totals))

    clone.move_getter = choose
    clone.score_books = score
    try:
        clone.current_player.take_action(action)
        clone.resolution_phase()
    except BooksScored as result:
        return result.args[0]
    except (InvalidMove, PreviewUnavailable):
        return None
    return None


def chopin_bonus(before, after, actor):
    base_books, base_ranks = before
    books, ranks = after
    rivals = [name for name in books if name != actor]
    own_books = books[actor] - base_books[actor]
    rival_books_lost = sum(max(0, base_books[name] - books[name]) for name in rivals)
    own_vp = max(0, ranks[actor] - base_ranks[actor])
    rival_vp_lost = sum(max(0, base_ranks[name] - ranks[name]) for name in rivals)
    return (BOOK_WEIGHT * (own_books + rival_books_lost / len(rivals))
            + own_vp + rival_vp_lost / len(rivals))


def public_hires_to_reserve(match, actor, handoffs):
    """Upper bound on public hires before the builder's next turn."""
    wardenclyffe_visible = any(card is not None and card.abbr == 'WcTw'
                              for row in match.progress_board for card in row)
    reserve = 0
    for rival in match.players:
        if rival is actor or rival.passed:
            continue
        first = rival.turn_number == 0 and handoffs == 0
        cards = {card.abbr: card for card in rival.completed_cards()}
        project = rival.wonders_under_construction[0]
        actions = 1 + int(first and 'SnTz' in cards)
        if wardenclyffe_visible or (project is not None and project.abbr == 'WcTw'):
            actions += 3
        if first and getattr(cards.get('Pl_JD'), 'paid', False):
            actions += 1
        if handoffs == 0 and project is None and 'R_RR' not in cards:
            actions -= 1  # A rival has to buy a project before hiring.
        reserve += actions
    return reserve


def mit_value(match, actor, weight, handoffs=0):
    """Find a completion using affordable hires and uncontested supply."""
    if any(card.abbr == MIT for card in actor.completed_cards()):
        if not actor.grown_workers:
            return 0.
        costs = [-action.card.deployment_cost for action in actor.buy_actions() if action.card.is_building()]
        return weight * .1 * max(costs, default=0)
    project = actor.wonders_under_construction[0]
    if project is None or project.abbr != MIT:
        return 0.
    if actor.remaining_main_actions == 0:
        match.architects = max(0, match.architects - public_hires_to_reserve(match, actor, handoffs))
        actor.remaining_main_actions = 1
        handoffs += 1
    hires = [hire for hire in actor.hire_actions() if hire.card is project]
    hires.extend(action for action in actor.special_actions() if action.card.abbr == 'C_QD')
    if all(player.passed for player in match.players if player is not actor):
        if any(card.abbr in ('K_S', 'K_S_Nerf') for card in actor.completed_cards()):
            hires.extend(action for action in actor.buy_actions() if action.card.is_golden_age())
    return max((mit_value(after, owner, weight, handoffs)
                for hire in hires for after, owner in afterstates(match, hire)
                if any(card.abbr == MIT for card in owner.completed_cards())
                or (owner.wonders_under_construction[0] is not None
                    and owner.wonders_under_construction[0].completed_stages > project.completed_stages)), default=0.)


def worker_points(actor):
    """Estimate staffed VP plus affordable scoring slots on the current board."""
    from nations.resources import Resource

    cards = actor.building_military_cards()
    staffed = sum(sum(card.worker_points[:card.deployed_workers]) for card in cards)
    if not actor.workers:
        return staffed
    stone = actor.resources[Resource.STONE]
    plans = {(0, 0): 0}
    for card in cards:
        slots = card.worker_points[card.deployed_workers:]
        if not slots or not actor.can_deploy_to_card(card):
            continue
        cost = actor.match.events.happen('deploy discount', actor, card=card,
                                        cost=-card.deployment_cost, check=True)
        next_plans = plans.copy()
        gain = 0
        for count, points in enumerate(slots[:actor.workers], 1):
            gain += min(2, points)
            for (workers_used, stone_used), value in plans.items():
                key = workers_used + count, stone_used + count * cost
                if key[0] <= actor.workers and key[1] <= stone:
                    next_plans[key] = max(next_plans.get(key, 0), value + gain)
        plans = next_plans
    return staffed + max(plans.values())


def worker_output(actor):
    """Count deployed workers' production and contributions to the tracks."""
    from nations.resources import Resource

    no_upkeep = any(actor.match.events.happen('no military upkeep', actor))
    total = 0
    for card in actor.building_military_cards():
        if not card.deployed_workers:
            continue
        production = card.produce(projected=True)
        immediate = card.production_per_worker.immediate()
        if no_upkeep and card.is_military():
            immediate = immediate.positive()
        total += sum(production[resource] for resource in Resource.production())
        total += card.deployed_workers * sum(immediate[resource] for resource in Resource.immediate())
    return total


def northwest_passage_values(match, bought):
    project = bought.wonders_under_construction[0]
    if project is None or project.abbr != NORTHWEST_PASSAGE:
        return []
    # Exploration uses the next main actions automatically. Preview only those
    # actions, including the choices of where to return the two workers from.
    states = [(match, bought)]
    for _ in range(project.exploration_turns - project.turns_explored):
        states = [outcome for branch, owner in states for explore in owner.explore_actions()
                  for outcome in afterstates(branch, explore, allow_partial=True)]
    before_points = worker_points(bought)
    before_output = worker_output(bought)
    before_wonders = sum(card.points for card in bought.wonder_natural_wonder_cards())
    values = []
    for _, owner in states:
        returned = bought.grown_workers - owner.grown_workers
        wonder_gain = sum(card.points for card in owner.wonder_natural_wonder_cards()) - before_wonders
        if returned == 2 and any(card.abbr == NORTHWEST_PASSAGE for card in owner.completed_cards()):
            values.append(wonder_gain + WORKER_RETURN_VALUE * returned + worker_points(owner) - before_points
                          + RESOURCE_WEIGHT * (worker_output(owner) - before_output))
    return values


def natural_wonder_value(card_id, outcomes):
    from nations.resources import Resource

    if card_id == TITUSVILLE:
        return RESOURCE_WEIGHT * max((max(0, owner.production(projected=True)[Resource.STONE])
                                      for _, owner in outcomes
                                      if owner.wonders_under_construction[0] is not None
                                      and owner.wonders_under_construction[0].abbr == TITUSVILLE), default=0)
    return max((value for after, owner in outcomes for value in northwest_passage_values(after, owner)), default=0.)


def era_iv_bonuses(match, options, *, mit_weight=DEFAULT_MIT_WEIGHT, include_zero_chopin=False,
                   titusville_weight=1., northwest_passage_weight=1., include_chopin=True):
    scores = {}
    before = None
    settled_before = None
    actor = match.current_player
    natural_wonder_weights = {TITUSVILLE: titusville_weight, NORTHWEST_PASSAGE: northwest_passage_weight}
    for choice in options:
        card = getattr(choice, 'card', None)
        if card is None or card.abbr == CHOPIN and not include_chopin:
            continue
        wonder_weight = natural_wonder_weights.get(card.abbr, 0.)
        if card.abbr not in (CHOPIN, MIT) and (match.round_number != 8 or not wonder_weight):
            continue
        kind = choice.action_type.name
        if kind != 'BUY' and (card.abbr != MIT or kind != 'HIRE'):
            continue
        with preview_positions(match, choice) as outcomes:
            if card.abbr == CHOPIN:
                if before is None:
                    before = book_projection(match)
                    settled_before = settled_book_ranks(match)
                values = []
                for after, owner in outcomes:
                    if not any(owned.abbr == CHOPIN for owned in owner.completed_cards()):
                        continue
                    after_books, after_ranks = book_projection(after)
                    settled_after = settled_book_ranks(after) if settled_before is not None else None
                    if settled_after is not None:
                        value = chopin_bonus((before[0], settled_before), (after_books, settled_after), owner.name)
                    else:
                        value = chopin_bonus(before, (after_books, after_ranks), owner.name)
                    values.append(value)
                bonus = max(values, default=0.)
                if values and include_zero_chopin:
                    scores[str(choice)] = (card.abbr, bonus)
            elif card.abbr == MIT:
                bonus = max((mit_value(after, owner, mit_weight) for after, owner in outcomes), default=0.)
            else:
                bonus = wonder_weight * natural_wonder_value(card.abbr, outcomes)
            if bonus:
                scores[str(choice)] = (card.abbr, bonus)
    return scores
