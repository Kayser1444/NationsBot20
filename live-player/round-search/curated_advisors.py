"""Public, single-action advisor adjustments in the experimental policy's logit units."""
from collections import defaultdict
from inspect import getdoc
from itertools import combinations

from colony_valuation import ColonyValues, position_value
from era_iv_bonuses import action_previews, book_ranks, observe_action_payouts, worker_points
from era_one_wonders import relative_projection, round_projection, war_defeat
from future_yields import estimate
from later_wonders import hire_capacity, price, rival_war_risk
from removal_forecast import PreviewUnavailable, clone_public_action, purchase_preview


ADVISORS = frozenset((
    'Acm Agt Bdc Bdh CrGr Hnb Hss Hpt QSH StAg SnTz '
    'AbBk Ahz AnKn EnAq GgKn HrHd MsMs McPl SjGr TmAq ZhXi '
    'CrLn Elz GlGl Isb MtLt Mtz NcMc PtGr Pch Slm Tkg '
    'AhLc AfNb BjDr FrNg FdCp FdGr LnZx MrAn MrCr SkZl SmBl'
).split())
COLONY_TRIGGERS = {'CrGr': 3, 'EnAq': 5, 'BjDr': 8}
REMOVAL = frozenset(('Bdc', 'Hpt', 'QSH', 'HrHd'))
SETTLEMENT = frozenset(('GgKn', 'Elz', 'MtLt', 'FrNg', 'MrAn'))
SPECIALS = frozenset(('Ahz', 'GlGl', 'McPl', 'Slm', 'AhLc', 'SmBl'))
HOOKS = {
    'spent last gold': {'MsMs'}, 'buying card': {'AbBk', 'Mtz', 'SjGr', 'SkZl'},
    'wonder ready': {'Hss'}, 'bought golden age point': {'CrLn'},
}
BOOK_VALUE = .1
RESOURCE_VALUE = .1
BUDDHA_SKIP = .9
SHAKA_COLONY_WEIGHT = -.2
VICTORIA_FALLS_DRAW = 20
PREVIEW_BUDGET = 24
PASSIVE_ACTIONS = frozenset(('BUY', 'DEPLOY', 'UNDEPLOY', 'TURMOIL', 'HIRE', 'SPECIAL', 'EXPLORE'))
# These advisor values only depend on the round, their printed/conditional
# yields, and the Food and Books valuations shared by all advisors.
YIELD_ONLY_ADVISORS = frozenset('Agt Bdh Elz HrHd Isb LnZx MrAn MtLt NcMc QSH SkZl SnTz StAg TmAq'.split())
WORKER_INDEPENDENT_ADVISORS = frozenset(('Bdh', 'SkZl', 'SnTz'))
RANK_UPDATE_HOOKS = ('updating most least stability military', 'least stability', 'least military')


def advisors(player):
    return {c.abbr: c for c in player.completed_cards() if c.abbr in ADVISORS}


def kind(action):
    return getattr(getattr(action, 'action_type', None), 'name', '')


def ranks_current(match):
    from nations.resources import Resource as R

    # Worker moves and building purchases refresh these flags, even when
    # their raw ranks have not changed.
    for resource, most_flag, least_flag in (
            (R.STABILITY, 'most_stability', 'least_stability'),
            (R.MILITARY, 'most_military', 'least_military')):
        most, least = match.most_least_of_resource(resource)
        if any(getattr(p, most_flag) != (p in most) or getattr(p, least_flag) != (p in least)
               for p in match.players):
            return False
    return True


def can_skip_advisor_preview(match, actor, action, active):
    """Prove that a plain purchase or worker move cannot change advisor terms."""
    from nations.cards import Card
    from nations.progress_cards import Building, Military, ProgressCard
    from nations.resources import Resource as R

    action_kind = kind(action)
    if action_kind not in ('BUY', 'DEPLOY', 'UNDEPLOY'):
        return False
    card = action.card
    if not card.is_building_military() or active & {'FrNg', 'Hpt', 'GgKn'}:
        return False
    if any(match.events.events[name].registered_events for name in RANK_UPDATE_HOOKS):
        return False

    worker_independent = active <= WORKER_INDEPENDENT_ADVISORS
    if action_kind == 'BUY':
        if (action.player is not None or active - YIELD_ONLY_ADVISORS
                or type(card).buy is not ProgressCard.buy or type(card).placed is not Card.placed
                or type(card).assign_owner is not Card.assign_owner or card.production_value.immediate()):
            return False
        targets = (c for c in actor.buildings_military if c is not None and c.is_building_military())
        if any(c.covered_by is not None or c.registered_events or c.production_value.immediate()
               or type(c).produce not in (Building.produce, Military.produce)
               or (c.deployed_workers and not worker_independent and bool(c.production_per_worker))
               for c in targets):
            return False
        hooks = ('buying card', 'buy card for gold', 'spent last gold', 'discard immediately',
                 'make extra payment', 'coverable cards', 'cover card', 'replaced card',
                 'when removed', 'remove with', 'bought card', 'after bought card', 'additional production')
        return (type(card).produce in (Building.produce, Military.produce)
                and not any(match.events.events[name].registered_events for name in hooks)
                and (worker_independent or ranks_current(match)))

    implementation = Military if card.is_military() else Building
    operation = action_kind.lower()
    if (getattr(type(card), operation) is not getattr(implementation, operation)
            or type(card).produce is not implementation.produce
            or any(match.events.events[name].registered_events for name in ('deployed', 'deploy discount'))):
        return False
    if worker_independent:
        return True
    if any(c.abbr == 'I_Vrn' for c in actor.completed_cards()):  # Varanasi pays for idle workers.
        return False
    output = card.production_per_worker
    if output.immediate() or output[R.FOOD] or output[R.BOOKS]:
        return False
    if match.events.events['additional production'].registered_events:
        return False
    # Only these additional advisors are insensitive to changes in spare
    # workers, Stone, and Golden Age resources on this class of worker move.
    allowed = YIELD_ONLY_ADVISORS | {'BjDr', 'FdCp', 'SjGr', 'Tkg', 'ZhXi'}
    if not card.is_military():
        allowed |= {'AbBk', 'AnKn', 'Hnb', 'Mtz'}
    return not active - allowed and ranks_current(match)


def relative(values, owner):
    return values[owner] - sum(v for name, v in values.items() if name != owner) / max(1, len(values) - 1)


def book_delta(match, player, amount, *, included=False):
    from nations.resources import Resource as R

    if not amount:
        return 0.
    totals = {p.name: p.resources[R.BOOKS] + p.production(projected=True)[R.BOOKS] for p in match.players}
    before = dict(totals)
    if included:
        before[player.name] -= amount
    else:
        totals[player.name] += amount
    ranks = book_ranks({n: max(0, v) for n, v in totals.items()})
    base = book_ranks({n: max(0, v) for n, v in before.items()})
    # Future changes are less certain away from the end-of-age Books scoring round.
    rank_weight = 1. if match.round_number == 8 else .55 if match.round_number % 2 == 0 else .25
    return BOOK_VALUE * amount + rank_weight * relative({n: ranks[n] - base[n] for n in totals}, player.name)


def chopin_passive(match, player):
    from nations.resources import Resource as R

    production = player.production(projected=True)[R.BOOKS]
    doubled = production - min(0, player.resources[R.STABILITY]) - min(0, player.resources[R.MILITARY])
    return book_delta(match, player, doubled / 2, included=True)


def resource_delta(match, player, resource, amount, *, included=False):
    from nations.resources import Resource as R

    if resource is R.BOOKS:
        return book_delta(match, player, amount, included=included)
    relief = 0
    if resource is R.FOOD and amount:
        food = player.resources[R.FOOD] + player.production(projected=True)[R.FOOD]
        food += match.event.famine if match.event else 0
        before = food - amount if included else food
        relief = max(0, -before) - max(0, -before - amount)
    return RESOURCE_VALUE * amount + .15 * relief


def expected_rounds(match, card, priors):
    """Discount projected production by observed retention, with a conservative fallback."""
    survival = priors.get('retention', {}).get(card.abbr, .62 if card.age <= 2 else .76)
    return sum(survival ** lag for lag in range(1, 9 - match.round_number))


def opening_needs(match, player):
    from nations.resources import Resource as R

    deploy = min((-c.deployment_cost for c in player.building_military_cards()
                  if player.workers and (not c.max_workers or c.deployed_workers < len(c.worker_points))), default=0)
    project = player.wonders_under_construction[0]
    hire = -project.stage_costs[project.completed_stages] if project and project.is_wonder() else 0
    return {R.FOOD: max(1, 1 - player.production(projected=True)[R.FOOD]), R.STONE: max(deploy, hire)}


def shaka_colony_exposure(match, buyer, *, include_next_round=True):
    """Expected colony opportunities per rival this round and per player next round."""
    from collections import Counter
    from nations.progress_cards import ProgressCardType as CardType

    rivals = [p for p in match.players if p is not buyer and not p.passed]
    colonies = [(row, c) for row, cards in enumerate(match.progress_board, 1)
                for c in cards if c is not None and c.is_colony()]
    reachable = sum(any(p.can_buy_card(c, row) for p in rivals) for row, c in colonies)
    current = .5 * (len(colonies) + reachable) if rivals else 0.
    victoria_visible = bool(rivals) and (
        any(c is not None and c.abbr == 'VtFl' for row in match.progress_board for c in row)
        or any(c is not None and c.abbr == 'VtFl' for p in match.players if not p.passed
               for c in p.wonders_under_construction)
    )
    next_round = 0.
    forecast_next = include_next_round and match.round_number == 7
    if forecast_next or victoria_visible:
        # Deck composition is public from the catalogue and revealed cards. Use
        # counts only, without inspecting the next card or sampling any draw.
        if match.weighted_card_draw:
            pools = match.separated_decks[4]
            supply = Counter({kind: len(cards) for kind, cards in pools.items()})
            natural_wonders = pools[CardType.NATURAL_WONDER]
        else:
            deck = match.progress_cards[4]
            supply = Counter(c.progress_card_type for c in deck)
            natural_wonders = (c for c in deck if c.is_natural_wonder())
        size, colony_count = sum(supply.values()), supply[CardType.COLONY]
        if size and victoria_visible:
            current += .5 * min(VICTORIA_FALLS_DRAW, size) * colony_count / size
        if size and forecast_next:
            carryover = sum(c is not None for c in match.progress_board[2])
            draws = min(size, 3 * (len(match.players) + 2) - carryover)
            victoria_in_deck = any(c.abbr == 'VtFl' for c in natural_wonders)
            if match.weighted_card_draw:
                weights = match.card_draw_weights[4]
                ticket_count = sum(min(supply[k], tickets) for k, tickets in weights.items())
                draws = min(draws, ticket_count)
                expected_colonies = draws * min(colony_count, weights[CardType.COLONY]) / max(1, ticket_count)
                expected_natural = draws * min(supply[CardType.NATURAL_WONDER],
                                               weights[CardType.NATURAL_WONDER]) / max(1, ticket_count)
                victoria_chance = expected_natural / max(1, supply[CardType.NATURAL_WONDER])
                colonies_after_victoria_appears = colony_count - expected_colonies
            else:
                expected_colonies = draws * colony_count / size
                victoria_chance = draws / size
                # Conditional on Victoria taking one of the normal draw slots.
                colonies_after_victoria_appears = colony_count * (size - draws) / max(1, size - 1)
            extra = min(VICTORIA_FALLS_DRAW, size - draws) * colonies_after_victoria_appears / max(1, size - draws)
            next_round = (expected_colonies + victoria_in_deck * victoria_chance * extra) / len(match.players)
    return current / max(1, len(match.players) - 1) + next_round


class Board:
    """Memoize options and marginal Colony value within one public afterstate."""

    def __init__(self, match, priors):
        self.match = match
        self.priors = priors
        self.market = [(row, c) for row, cards in enumerate(match.progress_board, 1) for c in cards if c is not None]
        self.colonies = ColonyValues(match)
        self.cache = {}

    def legal(self, player, card, row, *, gold=None, military=None):
        from nations.resources import Resource as R

        # Current resources or a read-only projected budget/strength for a threshold.
        g, m = player.resources[R.GOLD], player.resources[R.MILITARY]
        try:
            if gold is not None:
                player.resources[R.GOLD] = gold
            if military is not None:
                player.resources[R.MILITARY] = military
            return player.can_buy_card(card, row)
        finally:
            if gold is not None:
                player.resources[R.GOLD] = g
            if military is not None:
                player.resources[R.MILITARY] = m

    def colony_value(self, player, card):
        # The most important distinction is replacement vs a free slot. The engine
        # evaluates the owner's legal placements, including extra/special slots.
        if player is not self.colonies.actor:
            if any(c is None for c in player.colonies):
                return card.points + .3
            return max((card.points - c.points + .2
                        for c in player.colony_cards()), default=0.)
        value = self.colonies.value(card)
        return value.incremental if value else 0.

    def colony_options(self, player, *, carry=False, military=None):
        from nations.resources import Resource as R

        key = player.name, carry, military
        if key not in self.cache:
            gold = None
            if carry:
                gold = max(0, player.resources[R.GOLD] + player.production(projected=True)[R.GOLD])
            self.cache[key] = [
                (c, self.colony_value(player, c) - RESOURCE_VALUE * price(self.match, player, c, 1 if carry else row))
                for row, c in self.market if c.is_colony() and (not carry or row == 3)
                and self.legal(player, c, 1 if carry else row, gold=gold, military=military)
            ]
        return [(c, value) for c, value in self.cache[key] if value > 0.]

    def current_opportunities(self, player, predicate):
        if player.passed:
            return []
        return [(row, c) for row, c in self.market if predicate(c) and self.legal(player, c, row)]

    def best_project(self, player, private, *, future=False):
        project = player.wonders_under_construction[0]
        choices = [(project, False)] if project and project.is_wonder() else []
        if not project:
            choices = [(c, True) for row, c in self.current_opportunities(player, lambda c: c.is_wonder())
                       if self.match.round_number < 8 or not c.stage_costs or player.replaceable_wonder_spaces()]
        from nations.resources import Resource as R

        extra = max(0, player.production(projected=True)[R.STONE]) if future else 0
        stone = player.resources[R.STONE] + extra
        result = 0.
        for card, buying in choices:
            left = card.stage_costs[0 if buying else card.completed_stages:]
            if self.match.round_number == 8 and len(left) > self.match.architects + private:
                continue
            for index, cost in enumerate(left[:private]):
                stone_cost = self.match.events.happen('hire discount', player, cost=-cost, check=True)
                if sum(-v for v in left[:index]) + stone_cost > stone:
                    break
                result = max(result, sum(.26 / (i + 1) for i in range(index + 1)) * (.75 if buying else 1.))
        return result

    def get(self, card, player):
        from nations.resources import Resource as R

        match, code = self.match, card.abbr
        if code == 'FdCp':
            return chopin_passive(match, player)
        future = expected_rounds(match, card, self.priors)
        sampled = estimate(self.priors.get('future_yield_table', {}), code, match.round_number + 1)
        if code == 'Hpt':
            stability = player.resources[R.STABILITY] + 2 * player.turmoil
            if stability > 2:
                future = 0.
            elif stability == 2 and any(a.card.production_per_worker[R.STABILITY] > 0
                                        for a in player.deploy_actions()):
                future *= .35
        printed = card.production_value.production()
        output = card.produce(projected=True)
        value = sum(resource_delta(match, player, r, output[r], included=True) for r in R.production())
        value += future * RESOURCE_VALUE * printed.total()
        yield_future = 0. if sampled is not None else future
        if code in ('Agt', 'StAg', 'TmAq', 'LnZx'):
            fallback = ((2. if code != 'TmAq' else 4.) if code != 'LnZx' else -8.)
            if code == 'Agt':
                fallback = 2. * (.65 if player.most_military else .25)
            elif code == 'LnZx':
                fallback *= .65 if player.least_military else .25
            elif code == 'TmAq':
                fallback = self.priors.get('thomas_qualifies', .45) * (
                    4. + 5. * self.priors.get('thomas_book_rank_gain', 0.))
            else:
                fallback *= .65 if player.most_stability else .25
            value += yield_future * RESOURCE_VALUE * fallback
        if code in ('Isb', 'Tkg', 'AfNb', 'Hpt'):
            yield_value = output.total() - printed.total()
            if code == 'Tkg' and match.round_number % 2 == 0:
                yield_value *= .35
            if code == 'Hpt':
                yield_value += 1
            value += yield_future * RESOURCE_VALUE * yield_value
        if code in COLONY_TRIGGERS:
            amount = COLONY_TRIGGERS[code]
            resource = R.FOOD if code == 'BjDr' else R.GOLD
            payout = resource_delta(match, player, resource, amount)
            current = self.colony_options(player) if not player.bought_colony_this_round else []
            if not player.bought_colony_this_round:
                value += .40 * payout * bool(current)
            if yield_future:
                likely_purchase = max(current, key=lambda x: x[1], default=(None, 0.))[0]
                value += .40 * payout * any(c is not likely_purchase for c, _ in self.colony_options(player, carry=True))
        if code in ('Acm', 'MrCr'):
            value += self.best_project(player, card.private_architects_available)
            value += future * .6 * self.best_project(player, card.private_architects, future=True)
        if code == 'Bdh' and (match.round_number < 8 or player.turn_number == 0):
            value -= BUDDHA_SKIP
        if code == 'SnTz':
            value += .45 * (future + (player.turn_number == 0))
        if code == 'Hnb':
            value += self.hannibal(player)
        if code == 'Hss':
            value += self.wonder_completion_value(player, yield_future)
        if code == 'Bdc':
            value += .15 * (not player.military_cards())
            value -= .4 * self.boudica_risk(player)
        if code in ('AbBk', 'Mtz', 'SjGr', 'CrLn', 'MsMs'):
            value += self.purchase_trigger(code, player, yield_future)
        if code == 'AnKn':
            savings = -sum(c.deployed_workers * c.production_per_worker.negative().total()
                           for c in player.military_cards())
            value += RESOURCE_VALUE * savings * (1 + future)
        if code == 'McPl':
            value += .10 * self.marco_ready(player)
            if match.round_number < 8:
                if sampled is None:
                    value += .18 * self.marco_reserve(player) + .10 * future
        if code == 'GgKn' and match.round_number < 8 and player.resources[R.STABILITY] >= 0:
            value += .45 * sum(p.resources[R.STABILITY] < 0 and not any(
                b.production_per_worker[R.STABILITY] > 0 for b in p.building_cards())
                for p in match.players if p is not player) / max(1, len(match.players) - 1)
        if code == 'ZhXi' and card.covered_by is None:
            value += .35 * min(1., bool(self.current_opportunities(player, lambda c: c.is_advisor())) + future)
        if code == 'Ahz' and card.markers < 1:
            value += .50 * self.swap(player)[0]
        if code == 'GlGl' and card.markers < 1:
            value += .50 * max((self.free_target(player, c, row) for row, c in self.market
                                if c.is_golden_age_wonder_natural_wonder() and player.can_buy_card(c, row, free=True)),
                               default=0.)
        if code in ('Ahz', 'GlGl'):
            value += future * (.10 if code == 'Ahz' else .25)
        if code == 'Elz':
            value += .12 * future
        if code == 'NcMc':
            value += .33 * future
        if code == 'PtGr':
            military = min(40, player.resources[R.MILITARY])
            if match.war is not None and military > match.war_value:
                value += max(book_delta(match, player, 5), .5)
            elif match.war is None and any(
                    not rival.passed and rival is not player and military > rival.resources[R.MILITARY]
                    and self.current_opportunities(rival, lambda c: c.is_war()) for rival in match.players):
                value += .15
            value += .12 * yield_future
        if code == 'Pch':
            value += self.pocahontas(player)
        if code in ('Slm', 'AhLc') and (code != 'Slm' or player.most_military):
            count = 2 if code == 'AhLc' and match.lincoln_nerf else 1
            value += .45 * self.new_worker_value(player, sum(player.may_take_workers(i) for i in range(1, count + 1)))
        if code == 'AfNb' and match.war is None:
            value -= .30 * any(c.is_war() and price(match, player, c, row) <= player.resources[R.GOLD]
                               and player.resources[R.MILITARY] >= 1 for row, c in self.market)
        if code == 'FdGr':
            value += .14 * min(2, sum(self.discount_useful(player, c) for c in player.military_cards()))
        if code == 'SmBl':
            value += .45 * max(0., max((self.bolivar(c, player) for c in player.colony_cards()), default=0.))
        return value

    def marco_ready(self, player):
        from nations.resources import Resource as R

        if player.passed or advisors(player)['McPl'].markers:
            return False
        food = player.production(projected=True)[R.FOOD] + getattr(self.match.event, 'famine', 0)
        return (player.resources[R.FOOD] >= 2 and player.resources[R.FOOD] + food >= 2
                or player.resources[R.STONE] >= 2 and player.resources[R.STONE] >= opening_needs(self.match, player)[R.STONE] + 2)

    def wonder_completion_value(self, player, future):
        from nations.resources import Resource as R

        match = self.match
        if player.passed:
            return 0.
        project = player.wonders_under_construction[0]
        projects = [(project, False)] if project and project.is_wonder() else []
        if project is None:
            projects = [(c, True) for _, c in self.current_opportunities(player, lambda c: c.is_wonder())]
        if not projects or not player.replaceable_wonder_spaces():
            return 0.
        private = sum(c.private_architects_available for c in player.completed_cards())
        public = match.architects
        if private == 0 and any(p.hire_actions() for p in match.players if p is not player and not p.passed):
            public = max(0, public - 1)
        can_finish, later_progress = 0., 0.
        for card, buying in projects:
            left = card.stage_costs[0 if buying else card.completed_stages:]
            cost = sum(match.events.happen('hire discount', player, cost=-stage, check=True) for stage in left)
            if len(left) <= public + private and cost <= player.resources[R.STONE]:
                can_finish = max(can_finish, .40 if buying else .65)
            elif future and hire_capacity(match, player, card, buying=buying) >= len(left):
                later_progress = max(later_progress, .08 if buying else .18)
        return can_finish * book_delta(match, player, 3) + min(1., future) * later_progress

    def marco_reserve(self, player):
        needs = opening_needs(self.match, player)
        output = player.production(projected=True)
        return any(player.resources[r] + output[r] + (getattr(self.match.event, 'famine', 0) if r.name == 'FOOD' else 0) >= needed + 2
                   for r, needed in needs.items())

    def boudica_risk(self, player):
        from nations.resources import Resource as R

        military = player.resources[R.MILITARY]
        increments = [a.card.production_per_worker[R.MILITARY] - 1 for a in player.deploy_actions()
                      if a.card.is_military()]
        increment = max(increments, default=0)
        if increment <= 0:
            return False
        if rival_war_risk(self.match, player, military) and not rival_war_risk(self.match, player, military + increment):
            return True
        rivals = [p.resources[R.MILITARY] for p in self.match.players if p is not player]
        event = type(self.match.event)
        military_event = 'military' in (getdoc(event) or '').lower()
        return (military_event and any(military <= rival < military + increment for rival in rivals)
                or bool({c for c, _ in self.colony_options(player, military=military + increment)}
                        - {c for c, _ in self.colony_options(player)}))

    def hannibal(self, player):
        from nations.resources import Resource as R

        raids = len(self.current_opportunities(player, lambda c: c.is_battle()))
        blocked = sum(any(c.is_battle() and rival.raid_value()
                          and price(self.match, rival, c, row) == rival.resources[R.GOLD] + 1
                          for row, c in self.market)
                      for rival in self.match.players if rival is not player and not rival.passed)
        return .08 * min(2, raids) + .18 * blocked / max(1, len(self.match.players) - 1) - .15 * (not player.raid_value())

    def purchase_trigger(self, code, player, future):
        from nations.resources import Resource as R

        if code == 'MsMs':
            options = self.current_opportunities(player, lambda c: True)
            return .18 * any(price(self.match, player, c, row) == player.resources[R.GOLD] > 0
                             for row, c in options) + .12 * future
        if code in ('AbBk', 'Mtz'):
            options = self.current_opportunities(player, lambda c: c.is_battle() or code == 'Mtz' and c.is_war())
            books = 2 if code == 'AbBk' else 3
            return .4 * min(2, len(options)) * book_delta(self.match, player, books) + .1 * future
        options = self.current_opportunities(player, lambda c: c.is_golden_age())
        if code == 'CrLn':
            return .35 * min(2, sum(max(0, c.age - player.golden_age_bonus())
                                    <= player.resources.production().total() - price(self.match, player, c, row)
                                    for row, c in options)) + .25 * future
        return .10 * min(2, len(options)) + .2 * future * self.priors.get('golden_ages_per_player_round', .45)

    def pocahontas(self, player):
        from nations.resources import Resource as R

        def blocked(p):
            if p.passed:
                return 0.
            strength = p.resources[R.MILITARY]
            old = {c for c, _ in self.colony_options(p)}
            return max((.25 * min(2., v) for c, v in self.colony_options(p, military=strength + 4)
                        if c not in old), default=0.)

        return -relative({p.name: blocked(p) for p in self.match.players}, player.name)

    def discount_useful(self, player, card):
        from nations.resources import Resource as R

        return (player.workers and card.deployment_cost < -1 and player.can_deploy_to_card(card)
                and player.resources[R.STONE] < -card.deployment_cost + 2)

    def new_worker_value(self, player, count):
        if not count:
            return 0.
        before = worker_points(player)
        player.workers += count
        try:
            deployed = worker_points(player) - before
        finally:
            player.workers -= count
        return max(deployed, .8 * count if self.match.round_number < 8 else .15 * count)

    def bolivar(self, card, player):
        production = card.produce(projected=True).total()
        return .8 - card.points - RESOURCE_VALUE * (9 - self.match.round_number) * production

    def free_target(self, player, card, row):
        if card.is_golden_age():
            return .45 + .1 * row
        if card.is_wonder():
            if self.match.round_number == 8 and hire_capacity(self.match, player, card, buying=True) < len(card.stage_costs):
                return 0.
            return .30 + .1 * row + .12 * card.points
        return max(0., .1 * row + .16 * card.points - .2 * card.exploration_turns)

    def swap(self, player):
        if player.name in self.cache:
            return self.cache[player.name]
        entries = [(row, f'P{row}{col}', c) for row, cards in enumerate(self.match.progress_board, 1)
                   for col, c in enumerate(cards, 1) if c is not None]
        rivals = [p for p in self.match.players if p is not player and not p.passed]

        def change(p, card, old, new):
            can_old, can_new = self.legal(p, card, old), self.legal(p, card, new)
            if not (can_old or can_new):
                return 0.
            if can_old and can_new:
                return .06 * (price(self.match, p, card, old) - price(self.match, p, card, new))
            return (.22 + .10 * min(3, getattr(card, 'points', 0))) * (1 if can_new else -1)

        best = (0., ())
        rows = {row for row, _, _ in entries}
        if len(rows) > 1:
            changes = {(p.name, c, old, new): change(p, c, old, new) for p in (player, *rivals)
                       for old, _, c in entries for new in rows if old != new}
            for (r, first, c), (s, second, d) in combinations(entries, 2):
                if r == s:
                    continue
                own = max(0., changes[player.name, c, r, s], changes[player.name, d, s, r])
                denial = -sum(changes[p.name, c, r, s] + changes[p.name, d, s, r] for p in rivals)
                value = .7 * own + .6 * denial / max(1, len(self.match.players) - 1)
                if value > best[0]:
                    best = (value, (first, second))
        self.cache[player.name] = best
        return best


class MoreChoices(Exception):
    pass


def can_revert_preview(match, action):
    """Keep the reusable branch to engine actions with a bounded write set."""
    from nations.actions import DeployAction, ExploreAction, HireAction, UndeployAction
    from nations.progress_cards import Building, Military

    def has_hooks(names):
        return any(match.events.events[name].registered_events for name in names)

    card = getattr(action, 'card', None)
    if type(action) is HireAction:
        return (card.completed_stages + 1 < len(card.stage_costs)
                and not has_hooks(('hire discount', 'hire architect')))
    if type(action) is ExploreAction:
        return card.turns_explored + 1 < card.exploration_turns
    if type(action) not in (DeployAction, UndeployAction) or not card.is_building_military():
        return False
    deploying = type(action) is DeployAction
    method = 'deploy' if deploying else 'undeploy'
    implementation = Military if card.is_military() else Building
    hooks = (*RANK_UPDATE_HOOKS, 'force least stability', 'no military upkeep')
    if deploying:
        hooks += ('deploy discount', 'deployed')
    return getattr(type(card), method) is getattr(implementation, method) and not has_hooks(hooks)


class ReversiblePreviews:
    """Reuse one isolated branch for simple actions and restore it after each trial."""

    def __init__(self, match, actions):
        self.moves = {}
        self.shared_actions = {
            id(a): result for a in actions if (result := action_previews(match, a)) is not None and result[2]
        }
        candidates = [a for a in actions if id(a) not in self.shared_actions and can_revert_preview(match, a)]
        if len(candidates) > 1:
            self.branch, moves = clone_public_action(match, tuple(candidates))
            self.moves = dict(zip(map(id, candidates), moves))

            def refuse_prompt(*_args):
                raise PreviewUnavailable('Unexpected choice during reversible preview')

            self.branch.move_getter = refuse_prompt

    def outcomes(self, match, action, *, growth=False):
        from nations.exceptions import InvalidMove

        if (shared := self.shared_actions.get(id(action))) is not None:
            outcomes, paths, _ = shared
            for (branch, player), (actions_left, choices, effects) in zip(outcomes, paths):
                after = player.remaining_main_actions
                try:
                    player.remaining_main_actions = actions_left
                    yield branch, player, choices, effects
                finally:
                    player.remaining_main_actions = after
            return
        move = self.moves.get(id(action))
        if move is None:
            yield from previews(match, action, growth=growth)
            return
        branch = self.branch
        player, card = branch.current_player, move.card
        resources, workers, architects = player.resources.resources.copy(), player.workers, branch.architects
        rank_fields = ('most_stability', 'least_stability', 'most_military', 'least_military')
        ranks = [tuple(getattr(p, field) for field in rank_fields) for p in branch.players]
        counters = [(card, field, getattr(card, field)) for field in ('deployed_workers', 'completed_stages', 'turns_explored')
                    if hasattr(card, field)]
        private = getattr(move, 'private', None)
        if private is not None:
            counters.append((private, 'private_architects_available', private.private_architects_available))
        log, offset = branch.log_lines[-1], len(branch.log_lines[-1])
        try:
            player.take_action(move)
            yield branch, player, [], []
        except InvalidMove:
            return  # Independent previews also discard invalid branches.
        except PreviewUnavailable:
            # A callback outside the guarded write set may already have run.
            self.moves.clear()
        finally:
            player.resources.resources.clear()
            player.resources.resources.update(resources)
            player.workers, branch.architects = workers, architects
            for p, values in zip(branch.players, ranks):
                for field, value in zip(rank_fields, values):
                    setattr(p, field, value)
            for target, field, value in counters:
                setattr(target, field, value)
            del log[offset:]
        if not self.moves:
            yield from previews(match, action, growth=growth)


def previews(match, action, *, growth=False):
    """Complete one public action, keeping legal choices and logged advisor payouts."""
    from nations.exceptions import InvalidMove
    pending = [()]
    for _ in range(PREVIEW_BUDGET):
        if not pending:
            break
        path = pending.pop()
        with purchase_preview(match, action) as borrowed:
            branch, move = borrowed if borrowed is not None else clone_public_action(match, action)
            try:
                yield advisor_preview_path(branch, move, path, growth=growth, track_payouts=borrowed is None)
            except MoreChoices as more:
                pending.extend(path + (i,) for i in reversed(range(more.args[0])))
            except (InvalidMove, PreviewUnavailable, StopIteration):
                continue


def advisor_preview_path(branch, move, path, *, growth, track_payouts):
    player = branch.current_player
    choices = []
    cursor = 0
    started_growth = False

    def choose(prompt, options, _undo):
        nonlocal cursor, started_growth
        legal = tuple(o for o in options if str(o) not in ('UNDO', 'Resign'))
        if growth and not started_growth and prompt == 'Take what for growth?':
            started_growth = True
            return next(o for o in legal if str(o) == str(move))
        if not legal or branch.current_player is not player:
            raise PreviewUnavailable(prompt)
        if len(legal) == 1:
            return legal[0]
        if cursor == len(path):
            raise MoreChoices(len(legal))
        chosen = legal[path[cursor]]
        cursor += 1
        choices.append((prompt, str(chosen), tuple(map(str, options))))
        return chosen

    branch.move_getter = choose
    with observe_action_payouts(branch, HOOKS.items() if track_payouts else ()) as effects:
        if growth:
            player.growth()
        else:
            player.take_action(move)
    branch.current_player = player
    return branch, player, choices, effects


def card_values(board):
    return {p.name: {code: board.get(c, p) for code, c in advisors(p).items()} for p in board.match.players}


def settlement_value(match):
    """Keep directly known revolt and war thresholds distinct from recurring advisor value."""
    from nations.resources import Resource as R

    extra_food = match.events.happen('extra war food penalty', None) if match.war is not None else 0
    values = {}
    for player in match.players:
        stability = player.resources[R.STABILITY]
        value = -min(1, player.points) if stability < 0 else 0.
        value += .1 * min(0, stability)
        if war_defeat(match, player):
            if not any(match.events.happen('spared war point loss', player)):
                value -= min(1, player.points)
            loss = max(0, -match.war.penalty_amount + extra_food
                       + match.events.happen('extra war penalty', None) - max(0, stability))
            value -= RESOURCE_VALUE * loss
        if 'FrNg' in advisors(player) and match.event is not None:
            # Evaluate deficits using the engine's order of production, war,
            # event and famine with and without the protection.
            branch, _ = clone_public_action(match, None)
            hook = branch.events.events['no resource point loss']
            hook.registered_events = [(c, cond, effect) for c, cond, effect in hook.registered_events
                                      if not (c.abbr == 'FrNg' and c.owner.name == player.name)]
            actual, no_protection = round_projection(match), round_projection(branch)
            if actual and no_protection:
                value += actual[player.name][0] - no_protection[player.name][0]
        values[player.name] = value
    return values


class CuratedAdvisors:
    def __init__(self, match, priors):
        self.match, self.priors = match, priors
        self.player = match.current_player
        self.board = Board(match, priors)

    def choose_production(self, options):
        from nations.resources import Resource as R

        return str(max(options, key=lambda o: sum(resource_delta(self.match, self.player, r, o[r]) for r in R.production())))

    def choose_event(self, options):
        baseline = None
        values = {}
        for option in options:
            branch, event = clone_public_action(self.match, option)
            branch.event = event
            projection = round_projection(branch)
            if projection is not None:
                if baseline is None:
                    baseline = projection
                values[str(option)] = relative_projection(baseline, projection, self.player.name, resources=True)
                from nations.resources import Resource as R
                ready = self.player.wonders_under_construction[0]
                if ready and ready.is_wonder():
                    values[str(option)] += .15 * getattr(option, 'architects', 0)
        return max(values, key=values.__getitem__, default=None)

    def hire_preference(self, options):
        current = advisors(self.player)
        if 'Acm' not in current:
            return {}
        public = next((a for a in options if kind(a) == 'HIRE' and a.private is None), None)
        private = next((a for a in options if kind(a) == 'HIRE' and a.private is current['Acm']), None)
        if public is None or private is None or private.card is not public.card:
            return {}
        replacements = [(c, row) for row, c in self.board.market if c.is_advisor() and c.abbr != 'Acm'
                        and self.board.legal(self.player, c, row)]
        # Replacement is plausible only if Archimedes occupies a replaceable
        # slot and there is neither an empty nor an uncovered Zhu Xi slot.
        full = not any(c is None or c.abbr == 'ZhXi' and c.covered_by is None for c in self.player.advisors)
        replace = full and any(c.age > current['Acm'].age for c, _ in replacements)
        return {str(private if replace else public): .22}

    def features(self, options, *, growth=False):
        from nations.resources import Resource as R

        match, actor = self.match, self.player
        active = {code for p in match.players for code in advisors(p)}
        options = tuple(options)
        relevant = [a for a in options if (growth and '[Worker]' in str(a) and active)
                    or (not growth and kind(a) in PASSIVE_ACTIONS
                        and (active or kind(a) == 'BUY' and a.card.is_advisor())
                        and not can_skip_advisor_preview(match, actor, a, active))]
        if not relevant:
            return {}, {}
        before = card_values(self.board)
        settle = bool(active & SETTLEMENT) or any(kind(a) == 'BUY' and a.card.is_advisor() for a in relevant)
        base_settle = settlement_value(clone_public_action(match, None)[0]) if settle else None
        aggregate, plans = {}, {}
        hire_preference = self.hire_preference(options)
        reusable = ReversiblePreviews(match, () if growth else relevant)
        shaka_purchase = None
        for action in relevant:
            move, action_kind = str(action), kind(action)
            code = getattr(getattr(action, 'card', None), 'abbr', '')
            if action_kind == 'SPECIAL' and code == 'Ahz':
                gain, pair = self.board.swap(actor)
                if pair:
                    aggregate[move] = {code: gain - .10}
                    plans[move] = (('Swap which card?', pair[0], ()), ('With which card?', pair[1], ()))
                else:
                    aggregate[move] = {code: -.35}
                continue
            best = None
            for branch, owner, choices, effects in reusable.outcomes(match, action, growth=growth):
                owned_after = advisors(owner)
                if action_kind == 'BUY' and code in REMOVAL and code not in owned_after:
                    if not any(c.abbr == 'J_Epr' for c in actor.completed_cards()):
                        if best is None:
                            best = -100., {code: -100.}, ()
                        continue
                after_board = Board(branch, self.priors)
                after = card_values(after_board)
                terms = defaultdict(float)
                for p in branch.players:
                    p_before, p_after = before[p.name], after[p.name]
                    sign = 1. if p is owner else -1. / (len(match.players) - 1)
                    for key in p_before.keys() | p_after.keys():
                        old = p_before.get(key, 0.)
                        if key in REMOVAL and key not in p_after and not (
                                p is owner and action_kind == 'BUY' and action.card.is_advisor()):
                            weights = self.priors.get('instant_removal', {}).get(key, {})
                            direction = 'own' if p is owner else 'rival'
                            default = -2. if p is owner else 0. if key == 'QSH' else 2.
                            terms[key] += weights.get(direction, default) / (1 if p is owner else len(match.players) - 1)
                            continue
                        terms[key] += sign * (p_after.get(key, 0.) - old)
                if action_kind == 'BUY' and code == 'QSH' and self.qin_threat(branch, owner):
                    terms['QSH'] -= .75
                if action_kind == 'BUY' and code == 'SkZl' and code in owned_after:
                    if shaka_purchase is None:
                        weight = self.priors.get('shaka_colony_weight', SHAKA_COLONY_WEIGHT)
                        forecast_next = estimate(self.priors.get('future_yield_table', {}),
                                                 code, match.round_number + 1) is None
                        shaka_purchase = weight * shaka_colony_exposure(match, actor, include_next_round=forecast_next)
                    terms[code] += shaka_purchase
                for key, name, points, gains in effects:
                    recipient = next(p for p in branch.players if p.name == name)
                    sign = 1. if recipient is owner else -1. / (len(match.players) - 1)
                    terms[key] += sign * (points + sum(
                        book_delta(branch, recipient, amount, included=True) if r is R.BOOKS
                        else resource_delta(branch, recipient, r, amount, included=True) for r, amount in gains.items() if amount))
                if base_settle is not None and (active & SETTLEMENT or action_kind == 'BUY' and action.card.is_advisor()):
                    after_settle = settlement_value(branch)
                    terms['advisor settlement'] = relative({n: after_settle[n] - v for n, v in base_settle.items()}, owner.name)
                if action_kind == 'BUY' and action.card.is_battle() and 'Hnb' in before[actor.name]:
                    terms['Hnb'] += .1
                if action_kind == 'DEPLOY' and action.card.is_military() and 'FdGr' in before[actor.name]:
                    cost = -action.card.deployment_cost
                    terms['FdGr'] += .1 * min(2, max(0, cost - 1))
                if move in hire_preference:
                    terms['Acm'] += hire_preference[move]
                # Consuming a private architect realizes the option; the
                # otherwise useful option disappearing is not a penalty.
                if action_kind == 'HIRE' and action.private and action.private.abbr in ('Acm', 'MrCr'):
                    terms[action.private.abbr] = max(0., terms[action.private.abbr])
                if action_kind == 'SPECIAL' and code in SPECIALS:
                    terms[code] += self.activation(code, owner, choices)
                score = sum(terms.values())
                follow = choices and (action_kind == 'SPECIAL' and code in SPECIALS or
                          action_kind == 'BUY' and (action.card.is_advisor() or
                          action.card.is_golden_age() and 'CrLn' in before[actor.name]))
                if follow and action_kind == 'BUY' and action.card.is_golden_age():
                    score += position_value(branch, owner)
                if best is None or score > best[0]:
                    best = score, dict(terms), tuple(choices) if follow else ()
            if best:
                _, terms, follow = best
                terms = {c: v for c, v in terms.items() if abs(v) > 1e-8}
                if terms:
                    aggregate[move] = terms
                if follow:
                    plans[move] = follow
        return aggregate, plans

    @staticmethod
    def qin_threat(match, owner):
        from nations.resources import Resource as R

        amounts = {p.name: min(15, p.resources[R.STABILITY]) for p in match.players}
        for rival in match.players:
            if rival is owner or rival.passed or rival.explore_actions():
                continue
            for deploy in rival.deploy_actions():
                gain = deploy.card.production_per_worker[R.STABILITY]
                if gain <= 0:
                    continue
                after = dict(amounts)
                after[rival.name] = min(15, rival.resources[R.STABILITY] + gain)
                if owner in match.most_least(after)[1]:
                    return True
        return False

    def activation(self, code, owner, choices):
        from nations.resources import Resource as R

        actor = self.player
        if code == 'McPl':
            resource = next((r for r in (R.FOOD, R.STONE) if actor.resources[r] - owner.resources[r] == 2), None)
            if resource is None:
                return 0.
            needs = opening_needs(self.match, actor) if self.match.round_number < 8 else dict.fromkeys((R.FOOD, R.STONE), 0)
            output = owner.production(projected=True)[resource]
            famine = getattr(self.match.event, 'famine', 0) if resource is R.FOOD else 0
            after = owner.resources[resource] + min(0, output + famine)
            shortage = max(0, needs[resource] - after) - max(0, needs[resource] - after - 2)
            return .20 + .10 * self.board.marco_ready(actor) - .3 * shortage
        if code in ('Slm', 'AhLc'):
            count = owner.grown_workers - actor.grown_workers
            return max(0., worker_points(owner) - worker_points(actor),
                       self.board.new_worker_value(actor, count)) - .1
        if code == 'SmBl':
            remaining = {c.abbr for c in owner.colony_cards()}
            lost = next((c for c in actor.colony_cards() if c.abbr not in remaining), None)
            return self.board.bolivar(lost, actor) - .1 if lost else 0.
        if code == 'GlGl':
            removed = {(row, c.abbr) for row, c in Board(owner.match, self.priors).market}
            realized = max((self.board.free_target(actor, c, row) for row, c in self.board.market
                            if (row, c.abbr) not in removed), default=0.)
            return realized - .1
        return 0.
