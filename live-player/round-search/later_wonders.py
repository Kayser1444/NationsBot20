"""Move adjustments for the reviewed Era II–IV wonders."""
from collections import defaultdict
from itertools import islice

from colony_valuation import position_value
from contested_moves import available_rivals
from encoding import policy_prompt
from era_iv_bonuses import book_ranks, northwest_passage_values, preview_positions
from era_one_wonders import book_gain, fraction_completed, printed_wonder_vp, relative_projection, round_projection
from removal_forecast import PreviewUnavailable, clone_public_action


II = 'Ahb AkWt CcIz GrWl KrCv MoSt NtDm PSM PcTw SkUn SwPg ArBr GrBk Hwi Shr Sbr'
III = 'FbPl HmCs McPc OsDs PtPl RdFt RySc StCp TjMh Unb Vrs CGH GrCy GBR GrPl SpIl'
IV = 'BgBn BbGt BtMs DwVy FMC MIT SPE StLb SzCn Ttn WcTw NwPs Ttv Ulr VtFl'
CARDS = frozenset(f'{II} {III} {IV}'.split())
MAIN = 'Which action?'
PIAZZA_CHOICE = 'Pay 2 [Gold] to get which resources?'
GROWTH = 'Take what for growth?'
WORKER_DYNASTIES = {'Mg_YD': 3, 'I_My': 2}
FIXED_PAYOUT = {'MoSt': (1.5, 'STONE', 12), 'SkUn': (1., 'BOOKS', 8), 'ArBr': (.2, 'GOLD', 2),
                'TjMh': (2., 'BOOKS', 15), 'DwVy': (1.5, 'GOLD', 15), 'SPE': (-.5, 'FOOD', -5)}
PRIORS = {'CcIz': .5, 'HmCs': 1., 'RdFt': 1.5, 'RySc': 1., 'Ahb': .5, 'StCp': .7, 'OsDs': 2.}
PIAZZA_GOLD_BUFFER = 3
PIAZZA_GOLD_WEIGHT = .1
STONE_WEIGHT = .1


def active_cards(player):
    return {card.abbr: card for card in player.completed_cards()}


def price(match, player, card, row):
    events = match.events
    base = row + events.happen('extra card cost', player, card=card, check=True)
    return (events.happen('card discount', player, card=card, row=row, cost=base, check=True)
            + events.happen('extra payment', player, card=card, check=True))


def worker_sources(match, player):
    owned = active_cards(player)
    count = int('AhLc' in owned and not match.lincoln_nerf) + int('Slm' in owned and player.most_military)
    count += (2 if 'AhLc' in owned and match.lincoln_nerf else 0) + int('Ar_S' in owned)
    count += sum(WORKER_DYNASTIES.get(d.abbr, 0) for d in player.dynasty_cards())
    return sum(player.may_take_workers(i) for i in range(1, count + 1))


def worker_rank(match, player, forecast=False):
    strengths = {p.name: p.grown_workers for p in match.players}
    current = player in match.most_least(strengths)[0]
    if not forecast:
        return 2. * current
    available = {p.name: strengths[p.name] + worker_sources(match, p) for p in match.players}
    return float(current) + float(player in match.most_least(available)[0])


def hire_capacity(match, player, project, *, buying, private_extra=0):
    from nations.resources import Resource

    future = 8 - match.round_number
    private = sum(card.private_architects_available for card in player.completed_cards()) + private_extra
    current_public = match.architects
    future_supply = future * (1 + sum(card.private_architects for card in player.completed_cards()) + private_extra)
    supply = max(0, private + current_public + future_supply)
    stone = player.resources[Resource.STONE] + future * max(0, player.production(projected=True)[Resource.STONE])
    start = 0 if buying else project.completed_stages
    costs = (match.events.happen('hire discount', player, cost=-cost, check=True) for cost in project.stage_costs[start:])
    count = 0
    for cost in islice(costs, supply):
        stone -= cost
        if stone < 0:
            break
        count += 1
    return count


def rival_war_risk(match, actor, military):
    from nations.resources import Resource

    bonus = match.events.happen('extra war military', actor)
    if match.war is not None:
        return military + bonus < match.war_value and not any(match.events.happen('no defeated effect', actor))
    for rival in match.players:
        if rival is actor or rival.passed:
            continue
        if not any(action.card.is_war() for action in rival.buy_actions()):
            continue
        strength = rival.resources[Resource.MILITARY]
        if strength <= military + bonus:
            strength += max((a.card.production_per_worker[Resource.MILITARY] for a in rival.deploy_actions()), default=0)
        if min(40, strength) > military + bonus:
            return True
    return False


def wardenclyffe_opening(match, actor):
    from nations.resources import Resource

    cost = match.events.happen('hire discount', actor, cost=1, check=True)
    stone = actor.resources[Resource.STONE] + actor.production(projected=True)[Resource.STONE]
    if stone < cost or not actor.replaceable_wonder_spaces():
        return False
    if any(c.abbr == 'Bdh' for c in actor.completed_cards()):
        return False
    if any(c.private_architects for c in actor.completed_cards()):
        return True
    earlier = match.players[:match.players.index(actor)]
    rivals_with_project = sum(p.wonders_under_construction[0] is not None and
                              p.wonders_under_construction[0].is_wonder() for p in earlier)
    opening_pool = 1 if len(match.players) == 2 else 2 if len(match.players) < 5 else 3
    return opening_pool > rivals_with_project


class PreviewOption(Exception):
    pass


def buy_placements(match, action):
    """Follow the same public placement branch as the move was scored with."""
    from nations.exceptions import InvalidMove

    def play(slot=None):
        branch, move = clone_public_action(match, action)
        player = branch.current_player

        def choose(prompt, options, _undo):
            legal = tuple(str(o) for o in options if str(o) not in ('UNDO', 'Resign'))
            if prompt == 'Place card where?':
                if slot is None:
                    raise PreviewOption(legal)
                return next(option for option in options if str(option) == slot)
            if len(legal) == 1:
                return next(option for option in options if str(option) == legal[0])
            raise PreviewUnavailable(prompt)

        branch.move_getter = choose
        player.take_action(move)
        return branch, player

    try:
        try:
            branch, player = play()
            return [(None, (), branch, player)]
        except PreviewOption as choice:
            return [(slot, choice.args[0], *play(slot)) for slot in choice.args[0]]
    except (InvalidMove, PreviewUnavailable, StopIteration, ValueError):
        return []


class LaterWonders:
    def __init__(self, match, colonies, rates, *, fractional_vp=(), fractional_mit_vp=False, opponent_ranks=None,
                 future_yields=None):
        from nations.resources import Resource

        self.match, self.actor, self.colonies, self.rates = match, match.current_player, colonies, rates
        self.future_yields = future_yields or {}
        self.fractional_vp = fractional_vp
        self.fractional_mit_vp = fractional_mit_vp
        self.resource = Resource
        self.owned = active_cards(self.actor)
        self.rivals = [p for p in match.players if p is not self.actor]
        self.future = 8 - match.round_number
        self.production = self.actor.production(projected=True)
        self.projections = {}
        self.plans = {}
        self.moves = defaultdict(dict)
        self.options = ()
        self.project = self.actor.wonders_under_construction[0]
        self.visible_war = match.war is not None or any(
            card is not None and card.is_war() for row in match.progress_board for card in row)
        self.opponent_ranks = opponent_ranks if opponent_ranks is not None else {}
        self.sahara_before = None

    def add(self, move, card, value):
        if abs(value) > 1e-9:
            self.moves[move][card] = self.moves[move].get(card, 0.) + value

    def rate(self, card, fallback=0.):
        return self.rates.get(card, PRIORS.get(card, fallback))

    def future_payout_rounds(self, code):
        return 0 if f'{code}/{self.match.round_number + 1}' in self.future_yields else self.future

    def projection(self, changes=()):
        if changes not in self.projections:
            self.projections[changes] = round_projection(self.match, changes)
        return self.projections[changes]

    def change(self, resource, amount, *, resources=False):
        changes = ((self.actor.name, resource, amount),)
        return relative_projection(self.projection(), self.projection(changes), self.actor.name,
                                   resources=resources)

    def books(self, amount, base=None):
        return book_gain(self.match, self.actor, amount) + (0. if base is None else base - .1 * amount)

    def sahara(self, match, owner, *, owned, military=None):
        """Value the defeat prevention from Sahara against a war available now."""
        r = self.resource
        if any(match.events.happen('no defeated effect', owner)):
            return 0.
        defense = owner.resources[r.MILITARY] if military is None else military
        defense += match.events.happen('extra war military', owner) - 4 * owned
        if match.war is not None:
            return float(defense < match.war_value <= defense + 4)
        wars = [(row, col, c) for row, cards in enumerate(match.progress_board, 1)
                for col, c in enumerate(cards, 1) if c is not None and c.is_war()]
        if not wars:
            return 0.
        best = 0.
        for rival in available_rivals(match):
            threshold = max(0, min(40, rival.resources[r.MILITARY]))
            if not defense < threshold <= defense + 4:
                continue
            ranks, _ = self.opponent_ranks.get(rival.name, ((), {}))
            for row, col, war in wars:
                if not rival.can_buy_card(war, row):
                    continue
                move = f'Buy P{row}{col}'
                prior_row = self.match.progress_board[row - 1] if row <= len(self.match.progress_board) else ()
                prior_card = prior_row[col - 1] if col <= len(prior_row) else None
                if move in ranks and prior_card is not None and prior_card.abbr == war.abbr:
                    rank = ranks.index(move)
                    weight = 1 / (rank + 1)
                    if 'Pass' in ranks and rank > ranks.index('Pass'):
                        weight *= .25
                else:
                    weight = 1.
                best = max(best, weight)
        return best

    def active_sahara_value(self):
        if self.sahara_before is None:
            self.sahara_before = self.sahara(self.match, self.actor, owned=True)
        return self.sahara_before

    @staticmethod
    def piazza_reserve(gold):
        return -PIAZZA_GOLD_WEIGHT * min(PIAZZA_GOLD_BUFFER, max(0, PIAZZA_GOLD_BUFFER - gold))

    def plain_worker_deltas(self, action, kind):
        """Read deterministic worker deltas when no engine hook can change them."""
        from nations.progress_cards import Building, Military

        if kind not in ('DEPLOY', 'UNDEPLOY'):
            return None
        card, r = action.card, self.resource
        implementation = Military if card.is_military() else Building
        method = kind.lower()
        hooks = ('updating most least stability military', 'least stability', 'least military',
                 'most stability', 'most military', 'additional production', 'no military upkeep', 'deployed')
        if (getattr(type(card), method) is not getattr(implementation, method)
                or type(card).produce is not implementation.produce
                or any(self.match.events.events[name].registered_events for name in hooks
                       if name in self.match.events.events)
                or 'I_Vrn' in self.owned):
            return None
        sign = 1 if kind == 'DEPLOY' else -1
        cost = self.match.events.happen('deploy discount', self.actor, card=card, cost=-card.deployment_cost,
                                        check=True) if sign == 1 else 0
        output = card.production_per_worker
        return sign * output[r.MILITARY], sign * output[r.GOLD], -cost, sign * output[r.STONE]

    def early_pass(self):
        return sum(p.passed for p in self.rivals) < (2 if len(self.match.players) >= 5 else 1)

    def wall(self):
        if not self.early_pass() or not self.actor.points:
            return 0.
        own = self.actor.resources[self.resource.MILITARY]
        if not rival_war_risk(self.match, self.actor, own):
            return 0.
        return .5 if all(p.resources[self.resource.MILITARY] <= own for p in self.rivals) else 1.

    def passovers(self):
        # A first estimate by surviving rivals and their spending room.
        return sum(min(3., 1. + max(0, p.resources[self.resource.GOLD]) / 4) for p in self.rivals if not p.passed)

    def best_deploy(self, free):
        if not self.actor.workers:
            return 0.
        return max((self.deployment(a.card, free) for a in self.actor.deploy_actions(free=free)), default=0.)

    def deployment(self, card, free):
        index = card.deployed_workers
        points = card.worker_points[index] if index < len(card.worker_points) else 0
        output = card.production_per_worker
        value = points + .1 * (1 + self.future) * sum(output[r] for r in self.resource.production())
        for resource in self.resource.immediate():
            amount = output[resource]
            if amount:
                value += .1 * amount
        if free:
            value += .1 * self.match.events.happen('deploy discount', self.actor,
                                                   card=card, cost=-card.deployment_cost, check=True)
        return value

    def recipients(self, pid, military=None):
        from nations.resources import Resource

        strengths = {p.name: min(40, p.resources[Resource.MILITARY]) for p in self.match.players}
        if military is not None:
            strengths[self.actor.name] = min(40, military)
        most, least = self.match.most_least(strengths)
        recipients = most if pid == 'BbGt' else least
        own = self.actor in recipients
        relative = own - sum(p in recipients for p in self.rivals) / len(self.rivals)
        if pid == 'BbGt':
            return 1.2 * relative
        totals = {p.name: max(0, p.resources[Resource.BOOKS] + p.production(projected=True)[Resource.BOOKS])
                  for p in self.match.players}
        before = book_ranks(totals)
        after = book_ranks({n: max(0, total - 10 * any(p.name == n for p in recipients)) for n, total in totals.items()})
        swing = after[self.actor.name] - before[self.actor.name]
        swing -= sum(after[p.name] - before[p.name] for p in self.rivals) / len(self.rivals)
        shortages = sum(totals[p.name] < 10 and p.points > 0 for p in recipients if p is not self.actor) / len(self.rivals)
        return -relative + swing + shortages - (own and totals[self.actor.name] < 10 and self.actor.points > 0)

    def titanic(self, player, gold=None):
        from nations.resources import Resource

        gold = player.resources[Resource.GOLD] if gold is None else gold
        advisors = player.removable_advisor_cards()
        advisor_cost = sum(.1 * (self.future + 1) * sum(c.produce(projected=True)[r] for r in Resource.production())
                           + .1 * c.production_value.immediate().total() for c in advisors)
        if any(c.abbr == 'PtPl' for c in player.completed_cards()):
            advisor_cost += len(advisors)
        if not advisors:
            shortage = max(0., 4 - gold)
            books = player.resources[Resource.BOOKS]
            return .4 + (shortage > 0 and player.points > 0) + (shortage > books and player.points > 1)
        return advisor_cost if gold < 4 else min(.4, max(0., advisor_cost))

    def followups(self, action):
        """A short public sequence budget for the three extra main actions."""
        r, actor = self.resource, self.actor
        gold, stone = actor.resources[r.GOLD], actor.resources[r.STONE]
        if action.action_type.name == 'HIRE':
            stone -= max(0, -action.card.stage_costs[action.card.completed_stages])
        buys = [(max(.15, getattr(a.card, 'points', 0) + .1 * a.card.production_value.production().total()),
                 price(self.match, actor, a.card, a.row + 1))
                for a in actor.buy_actions() if a.player is None and not a.card.is_wonder_natural_wonder()]
        deploys = [(self.deployment(a.card, False), max(0, -a.card.deployment_cost)) for a in actor.deploy_actions()]
        candidates = [(value, cost, False) for value, cost in buys] + [(value, cost, True) for value, cost in deploys]
        total, workers, count = 0., actor.workers, 0
        for value, cost, deploy in sorted(candidates, reverse=True):
            if count == 3:
                break
            if (deploy and (not workers or cost > stone)) or (not deploy and cost > gold) or value <= 0:
                continue
            total += min(1., value)
            count += 1
            if deploy:
                workers -= 1
                stone -= cost
            else:
                gold -= cost
        return total

    def slot_purchase(self, action, pid):
        actor = self.actor
        card = action.card
        if pid == 'PcTw':
            slots = actor.advisors
            return .2 if all(c is not None for c in slots) else .1 * self.future
        valuable = actor.buy_actions()
        candidates = [a.card for a in valuable if a.card.is_building_military()]
        if not candidates or actor.workers == 0:
            return 0.
        return max((.1 * (1 + self.future) * c.production_per_worker.production().total()
                    + max(c.worker_points, default=0) * .25 for c in candidates), default=0.)

    def pursuit(self, action, legacy):
        card, actor, match, r = action.card, self.actor, self.match, self.resource
        pid = card.abbr
        future_payout = self.future_payout_rounds(pid)
        buying = action.action_type.name == 'BUY'
        fraction = fraction_completed(card, buying)
        turns = self.future + 1
        fixed = printed_wonder_vp(card, fraction, self.fractional_vp)
        payout = .1 * turns * card.production_value.production().total()
        if pid == 'MIT':
            # The guaranteed-completion deployment bonus is scored separately.
            return fixed if self.fractional_mit_vp else 0.
        for resource in r.immediate():
            amount = card.production_value[resource]
            if amount:
                payout += self.change(resource, amount, resources=True)
                if resource is r.MILITARY:
                    payout += self.colonies.unlocked(actor.resources[resource] + amount)
        if pid in FIXED_PAYOUT:
            base, resource, amount = FIXED_PAYOUT[pid]
            resource = getattr(r, resource)
            payout += self.books(amount, base) if resource is r.BOOKS else base + self.change(resource, amount)
            if amount > 0 and resource in (r.GOLD, r.STONE):
                payout += self.liquidity(resource, amount)
        elif pid == 'Ahb':
            projects = [a.card for a in actor.buy_actions() if a.card.is_wonder() and a.card is not card]
            plausible = any(hire_capacity(match, actor, c, buying=True, private_extra=1) for c in projects)
            prior_slots = sum(c.private_architects for c in actor.completed_cards())
            payout += .3 * plausible + .3 * self.future * self.rate(pid) / (1 + .5 * prior_slots)
        elif pid in ('AkWt', 'NtDm'):
            delta = -4 if pid == 'AkWt' else 3
            trigger = actor.least_military if pid == 'AkWt' else actor.most_stability
            payout += (self.books(delta) if trigger else 0.) + .1 * delta * future_payout * self.rate(pid, .5)
        elif pid == 'CcIz':
            payout += future_payout * self.rate(pid) + bool(any(a.card.is_war() for a in actor.buy_actions()))
        elif pid == 'GrWl':
            payout += self.wall()
        elif pid == 'PSM':
            payout += .3 * future_payout + (max(0., self.piazza()) if actor.resources[r.GOLD] >= 2 else 0.)
        elif pid in ('PcTw', 'GrPl'):
            payout += self.slot_purchase(action, pid)
        elif pid == 'SwPg':
            prior = {2: 3., 3: 2., 4: 1.}.get(len(match.players), 0.)
            observed = self.rate(pid, prior / max(1, self.future) / .2)
            payout += min(prior, .2 * observed * self.future)
            if not any(p.passed for p in match.players):
                payout += max(0., self.change(r.STABILITY, 1, resources=True))
        elif pid == 'Hwi':
            staffing = [c for c in actor.building_cards() if actor.can_deploy_to_card(c)]
            output = max((c.production_per_worker.production().total() for c in staffing), default=0.)
            payout += 2. + .1 * turns * output
        elif pid == 'Shr':
            payout += self.sahara(match, actor, owned=False)
        elif pid == 'Sbr':
            payout -= .25 * 2 + self.slot_loss(2)
        elif pid == 'FbPl':
            payout += float(self.early_pass()) + future_payout * self.rate(pid, (2 if len(match.players) >= 5 else 1) / len(match.players))
        elif pid == 'HmCs':
            payout += .4 * (future_payout * self.rate(pid) + bool(any(a.card.is_building() and any(
                c.age < a.card.age for c in actor.building_cards()) for a in actor.buy_actions())))
        elif pid == 'OsDs':
            payout += .2 * (self.passovers() + future_payout * self.rate(pid))
        elif pid == 'PtPl':
            payout += len(actor.advisor_cards()) + .8 * self.advisor_capacity()
        elif pid == 'RdFt':
            payout += .2 * (future_payout * self.rate(pid) + bool(any(a.player is None and price(
                match, actor, a.card, a.row + 1) == 1 for a in actor.buy_actions())))
        elif pid == 'RySc':
            payout += .4 * self.future * self.rate(pid) + max(0., self.best_deploy(True) - self.best_deploy(False) - .1)
        elif pid == 'StCp':
            slots = min(self.future, actor.replaceable_wonder_spaces())
            payout += .3 * min(slots, future_payout * self.rate(pid))
        elif pid == 'Unb':
            payout += .2 * self.future + .2 * bool(any(a.card.is_golden_age() for a in actor.buy_actions()))
        elif pid == 'Vrs' and not actor.least_stability:
            projected = self.forced_stability()
            payout += min(0., relative_projection(self.projection(), projected, actor.name, resources=True)) if projected else -1.
        elif pid == 'CGH':
            payout += self.colonies.unlocked(actor.resources[r.MILITARY], additional_discount=4) + .1 * self.future
        elif pid == 'GrCy':
            payout += len(actor.natural_wonder_cards()) + .35 * min(self.future, actor.replaceable_wonder_spaces())
        elif pid == 'GBR':
            payout += max(0., self.change(r.FOOD, 5) + .5 - 1.1) + .2 * future_payout * self.rate(pid, .25)
        elif pid == 'SpIl':
            resources = min(1., self.rate(pid, .65) + .12 * worker_sources(match, actor))
            if any(c.abbr == 'I_My' for c in actor.completed_cards()) or any(d.abbr == 'I_My' for d in actor.dynasty_cards()):
                resources = max(0., resources - .2)
            payout += .4 * future_payout * resources
        elif pid == 'BgBn':
            payout += sum(c.age == 4 for c in actor.colony_cards()) + self.industrial_opportunity()
        elif pid in ('BbGt', 'BtMs'):
            payout += self.recipients(pid)
        elif pid == 'StLb':
            payout += worker_rank(match, actor, forecast=True)
        elif pid == 'Ttn':
            payout += sum(self.titanic(p) for p in self.rivals) / len(self.rivals) - self.titanic(actor)
        elif pid == 'WcTw':
            payout += self.followups(action)
            remaining = len(card.stage_costs) if buying else len(card.stage_costs) - card.completed_stages - 1
            if match.round_number == 7 and remaining == 1 and wardenclyffe_opening(match, actor):
                return fixed + 3.
        elif pid == 'NwPs':
            with preview_positions(match, action) as outcomes:
                values = [v for after, owner in outcomes for v in northwest_passage_values(after, owner)]
            if values:
                payout += max(values) - card.points
        elif pid == 'Ttv':
            stone = max(0., actor.resources[r.STONE] + turns * self.production[r.STONE])
            payout += .1 * stone
        elif pid == 'Ulr':
            payout += sum(1. if p.passed else .5 if p.resources[r.GOLD] <= 3 else .2 for p in self.rivals)
        elif pid == 'VtFl':
            from nations.progress_cards import Colony, all_progress_cards

            catalog = [cls for cls in all_progress_cards if cls.age == 4]

            def colony_access(player):
                if player.passed or player.resources[r.GOLD] < 4:
                    return 0.
                eligible = sum(issubclass(cls, Colony) and cls.military_requirement <= player.resources[r.MILITARY]
                               for cls in catalog)
                return 1. - (1. - eligible / len(catalog)) ** 20

            payout += .6 * (colony_access(actor) - sum(colony_access(p) for p in self.rivals) / len(self.rivals))
        return fixed + fraction * payout - legacy.get(str(action), 0.)

    def liquidity(self, resource, amount):
        r = self.resource
        stock = self.actor.resources[resource]
        if resource is r.GOLD:
            open_cost = (price(self.match, self.actor, c, i) for i, row in enumerate(self.match.progress_board, 1)
                         for c in row if c is not None and (not c.is_colony() or c.military_requirement <= self.actor.resources[r.MILITARY]))
        else:
            open_cost = (-c.deployment_cost for c in self.actor.building_military_cards() if self.actor.workers)
        return .2 if any(stock < cost <= stock + amount for cost in open_cost) else 0.

    def piazza(self):
        r = self.resource
        return max(self.books(5), .5 + self.change(r.FOOD, 5), .5 + self.liquidity(r.STONE, 5)) - .3

    def advisor_capacity(self):
        actor = self.actor
        extra = bool(self.match.events.happen('advisors on wonder spaces', actor))
        extra += sum(c.abbr == 'PcTw' and c.covered_by is None for c in actor.completed_cards())
        extra += any(c.abbr == 'ZhXi' and c.covered_by is None for c in actor.completed_cards())
        return min(self.future + 1, sum(c is None for c in actor.advisors) + extra)

    def slot_loss(self, count):
        costs = sorted(0. if c is None else getattr(c, 'points', 0) + .1 * (1 + self.future) * c.produce(projected=True).total()
                       for c in self.actor.wonders if c is None or not c.is_natural_wonder_or_extension())
        return sum(costs[:count])

    def industrial_opportunity(self):
        choices = [self.colonies.value(a.card) for a in self.actor.buy_actions() if a.card.is_colony() and a.card.age == 4]
        return .5 * any(value is not None and value.incremental > 0 for value in choices)

    def forced_stability(self):
        branch, _ = clone_public_action(self.match, None)
        owner = branch.current_player
        from nations.progress_cards import Versailles

        effect = Versailles(branch)
        effect.assign_owner(owner)
        effect.ready()
        return round_projection(branch)

    def deployment_gain(self, card):
        from era_one_wonders import return_cost

        if not self.actor.grown_workers:
            return 0.
        output = .1 * (1 + self.future) * card.production_per_worker.production().total()
        first = card.worker_points[0] if card.worker_points else 0.
        cost = self.match.events.happen('deploy discount', self.actor, card=card, cost=-card.deployment_cost, check=True)
        lost = 0. if self.actor.workers else return_cost(self.actor) + .3
        return max(0., first + output + .1 * cost - lost)

    def track_bonuses(self, move, after, owner, direct=()):
        r, old, match = self.resource, self.actor, self.match
        for card, flag, amount in (('AkWt', 'least_military', -4), ('NtDm', 'most_stability', 3)):
            if card in self.owned and getattr(old, flag) != getattr(owner, flag):
                self.add(move, card, self.books(amount * (int(getattr(owner, flag)) - int(getattr(old, flag)))))
        if 'Shr' in self.owned and 'Shr' not in direct:
            owned_after = any(c.abbr == 'Shr' for c in owner.completed_cards())
            future_value = self.sahara(after, owner, owned=owned_after) if owned_after else 0.
            self.add(move, 'Shr', future_value - self.active_sahara_value())
        if 'StLb' in self.owned:
            self.add(move, 'StLb', worker_rank(after, owner, True) - worker_rank(match, old, True))
        if 'RySc' in self.owned and not self.owned['RySc'].markers and old.workers and not owner.workers:
            self.add(move, 'RySc', -max(0., self.best_deploy(True) - self.best_deploy(False) - .1))
        if 'PSM' in self.owned and 'PSM' not in direct and self.future_payout_rounds('PSM'):
            old_gold = old.resources[r.GOLD] + self.production[r.GOLD]
            new_gold = owner.resources[r.GOLD] + owner.production(projected=True)[r.GOLD]
            self.add(move, 'PSM', self.piazza_reserve(new_gold) - self.piazza_reserve(old_gold))
        if 'Ttv' in self.owned and 'Ttv' not in direct:
            extra = owner.resources[r.STONE] - old.resources[r.STONE]
            output = owner.production(projected=True)[r.STONE] - self.production[r.STONE]
            self.add(move, 'Ttv', STONE_WEIGHT * (extra + (1 + self.future) * output))
        if 'GrCy' in self.owned:
            self.add(move, 'GrCy', len(owner.natural_wonder_cards()) - len(old.natural_wonder_cards()))

    def placement_bonuses(self, action):
        card, actor = action.card, self.actor
        applicable = {'PcTw', 'PtPl'} & self.owned.keys() if card.is_advisor() else set()
        if card.is_building_military():
            applicable = {'GrPl', 'HmCs'} & self.owned.keys()
        if not applicable:
            return False
        outcomes = buy_placements(self.match, action)
        if not outcomes:
            return False
        move = str(action)
        slot, choices, branch, owner = max(outcomes, key=lambda item: position_value(item[2], item[3]))
        if slot is not None:
            self.plans[move] = 'Place card where?', slot, choices
        by_slot = dict(actor.slot_names_cards())
        if 'PtPl' in applicable:
            self.add(move, 'PtPl', len(owner.advisor_cards()) - len(actor.advisor_cards()))
        if 'PcTw' in applicable and slot is not None and by_slot.get(slot) is self.owned['PcTw']:
            ordinary = [position_value(m, p) for target, _, m, p in outcomes if target and target.startswith('A')]
            if ordinary:
                self.add(move, 'PcTw', max(0., position_value(branch, owner) - max(ordinary)))
        if 'GrPl' in applicable and slot is not None and by_slot.get(slot) is self.owned['GrPl']:
            ordinary = [position_value(m, p) for target, _, m, p in outcomes if target and target.startswith('BM')]
            if ordinary:
                value = position_value(branch, owner) - max(ordinary)
                self.add(move, 'GrPl', max(0., value))
        if 'HmCs' in applicable and card.is_building():
            old = by_slot.get(slot) if slot is not None else None
            if old is not None and old.is_building() and old.age < card.age:
                self.add(move, 'HmCs', .4)
        self.track_bonuses(move, branch, owner)
        return True

    def conditional_moves(self, action, kind, card):
        move = str(action)
        actor, match, r = self.actor, self.match, self.resource
        if kind == 'PASS':
            if 'GrWl' in self.owned:
                self.add(move, 'GrWl', self.wall())
            if 'FbPl' in self.owned and self.early_pass():
                self.add(move, 'FbPl', 1.)
            if 'OsDs' in self.owned and any(not p.passed for p in self.rivals):
                self.add(move, 'OsDs', .2)
            return

        if kind == 'BUY' and card is not None:
            if card.is_war() and 'CcIz' in self.owned:
                self.add(move, 'CcIz', 1.)
            if 'RdFt' in self.owned and action.player is None and price(match, actor, card, action.row + 1) == 1:
                self.add(move, 'RdFt', .2 + self.change(r.FOOD, 2))
            if 'MIT' in self.owned and card.is_building():
                self.add(move, 'MIT', self.deployment_gain(card))
            if 'StCp' in self.owned and card.is_wonder():
                self.add(move, 'StCp', self.books(1.5 * hire_capacity(match, actor, card, buying=True)))
            if 'GrCy' in self.owned and card.is_natural_wonder():
                self.add(move, 'GrCy', fraction_completed(card, True))
            if 'Unb' in self.owned and card.is_golden_age():
                if not card.offers_special_action and (card.offers_books or card.offers_stone):
                    self.add(move, 'Unb', self.books(4) - self.books(2) if card.offers_books else .2)
                else:
                    self.add(move, 'Unb', .1 * min(2, card.age))
            if card.is_colony() and 'BgBn' in self.owned and card.age == 4:
                # The Colony correction already removes Big Ben VP when an Era IV Colony is displaced.
                self.add(move, 'BgBn', 1.)
            if self.placement_bonuses(action):
                return
        if kind == 'HIRE' and 'StCp' in self.owned:
            self.add(move, 'StCp', self.books(3))
        if kind == 'HIRE' and 'Ahb' in self.owned and action.private is not None:
            if action.private.abbr == 'Ahb' and match.architects == 0:
                self.add(move, 'Ahb', .3)

        if kind == 'SPECIAL' and card is not None:
            if card.abbr == 'PSM':
                self.add(move, 'PSM', self.piazza())
            elif card.abbr == 'RySc':
                self.add(move, 'RySc', max(0., self.best_deploy(True) - .1))
                legal = actor.deploy_actions(free=True)
                if len(legal) > 1:
                    best = max(legal, key=lambda action: self.deployment(action.card, True))
                    self.plans[move] = 'Deploy to where?', str(best), tuple(map(str, legal))
            elif card.abbr == 'SwPg':
                self.add(move, 'SwPg', self.change(r.STABILITY, 1, resources=True) + .1)
            elif card.abbr == 'GBR':
                self.add(move, 'GBR', self.change(r.FOOD, 5) + .5 - 1.1 + (.1 if any(not p.passed for p in self.rivals) else 0.))

        watched = {'AkWt', 'NtDm', 'Shr', 'StLb', 'RySc', 'PSM', 'Ttv', 'PtPl'} & self.owned.keys()
        if not self.visible_war:
            watched.discard('Shr')
        if not self.future:
            watched.discard('PSM')
        direct = set()
        if watched & {'Shr', 'PSM', 'Ttv'} and (deltas := self.plain_worker_deltas(action, kind)) is not None:
            military, gold, stone, output = deltas
            direct = watched & {'Shr', 'PSM', 'Ttv'}
            if 'Shr' in direct and military:
                new = self.sahara(match, actor, owned=True, military=actor.resources[r.MILITARY] + military)
                self.add(move, 'Shr', new - self.active_sahara_value())
            if 'PSM' in direct and gold:
                old = actor.resources[r.GOLD] + self.production[r.GOLD]
                self.add(move, 'PSM', self.piazza_reserve(old + gold) - self.piazza_reserve(old))
            if 'Ttv' in direct:
                self.add(move, 'Ttv', STONE_WEIGHT * (stone + (1 + self.future) * output))
            watched -= direct
        pending = self.project.abbr if self.project is not None else None
        pending_watch = pending in ('BbGt', 'BtMs', 'Ttn')
        if not (watched or pending_watch) or kind not in ('BUY', 'HIRE', 'DEPLOY', 'UNDEPLOY', 'SPECIAL', 'TURMOIL'):
            return
        if kind == 'HIRE' and not {'Ttv', 'PtPl', 'PSM'} & watched and not (
                'Shr' in watched and card.completed_stages + 1 == len(card.stage_costs)):
            return
        if kind == 'BUY' and (card.is_wonder_natural_wonder() or card.is_war()) and not {'Shr', 'PSM'} & watched:
            return
        if kind in ('DEPLOY', 'UNDEPLOY'):
            quantity = card.production_per_worker
            if not ({'NtDm', 'AkWt', 'Shr'} & watched and quantity.immediate() or {'RySc', 'Ttv', 'PSM'} & watched
                    or pending_watch and quantity[r.MILITARY]):
                return
        with preview_positions(match, action) as outcomes:
            if not outcomes:
                return
            after, owner = outcomes[0]
            self.track_bonuses(move, after, owner, direct)
            if 'PtPl' in self.owned and any(c.abbr == 'PtPl' for c in owner.completed_cards()):
                self.add(move, 'PtPl', len(owner.advisor_cards()) - len(actor.advisor_cards()))
            if pending_watch and owner.wonders_under_construction[0] is not None and owner.wonders_under_construction[0].abbr == pending:
                project = self.project
                fraction = (1 + project.completed_stages) / (1 + len(project.stage_costs))
                if pending in ('BbGt', 'BtMs') and owner.resources[r.MILITARY] != actor.resources[r.MILITARY]:
                    self.add(move, pending, fraction * (self.recipients(pending, owner.resources[r.MILITARY]) - self.recipients(pending)))
                elif pending == 'Ttn':
                    self.add(move, pending, fraction * (self.titanic(actor) - self.titanic(owner)))

    def features(self, state, options, legacy):
        prompt = policy_prompt(state['next_move_choice'])
        self.options = options
        actor, match = self.actor, self.match
        if prompt == GROWTH:
            for option in options:
                text = str(option)
                if 'SpIl' in self.owned and '[Worker]' not in text:
                    self.add(text, 'SpIl', .4 + .1 * worker_sources(match, actor))
                if 'StLb' in self.owned and '[Worker]' in text:
                    counts = {p.name: p.grown_workers + (p is actor) for p in match.players}
                    self.add(text, 'StLb', 2. * (int(actor in match.most_least(counts)[0]) - worker_rank(match, actor) / 2))
        elif prompt == PIAZZA_CHOICE and 'PSM' in self.owned:
            for option in options:
                text = str(option)
                if text.endswith('[Books]'):
                    self.add(text, 'PSM', self.books(5) - .5)
                elif text.endswith('[Food]'):
                    self.add(text, 'PSM', self.change(self.resource.FOOD, 5))
                elif text.endswith('[Stone]'):
                    self.add(text, 'PSM', self.liquidity(self.resource.STONE, 5))
        elif prompt == MAIN:
            for action in options:
                kind = getattr(getattr(action, 'action_type', None), 'name', None)
                card = getattr(action, 'card', None)
                move = str(action)
                if kind in ('BUY', 'HIRE', 'EXPLORE') and card is not None and card.abbr in CARDS:
                    self.add(move, card.abbr, self.pursuit(action, legacy))
                if (self.project is not None and self.project.abbr == 'WcTw' and match.round_number == 7
                        and self.project.completed_stages == 1 and wardenclyffe_opening(match, actor)
                        and kind not in ('HIRE', 'RESIGN') and not (kind == 'BUY' and card.is_wonder_natural_wonder())):
                    self.add(move, 'WcTw', 3.)
                self.conditional_moves(action, kind, card)
        return dict(self.moves), self.plans
