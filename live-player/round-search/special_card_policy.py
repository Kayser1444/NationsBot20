"""Read-only policy estimates for the five reviewed special progress cards."""
from curated_advisors import book_delta, kind
from era_iv_bonuses import book_ranks
from later_wonders import price


GOLDEN_AGES = frozenset(('ArNt', 'LeVt', 'UTC'))
REVIEWED = GOLDEN_AGES | {'Ass', 'CfHs'}
BENEFIT = 'Take which benefit?'
ASSASSIN_CHOICE = 'Lose 3 [Food] or remove advisors?'


class SpecialCards:
    def __init__(self, match):
        from nations.resources import Resource

        self.match = match
        self.actor = match.current_player
        self.R = Resource
        self.rivals = [p for p in match.players if p is not self.actor]
        self.active = [p for p in self.rivals if not p.passed]
        self.market = [(row, c) for row, cards in enumerate(match.progress_board, 1) for c in cards if c is not None]
        self.rounds = 9 - match.round_number
        self.turn_estimates = {}

    def purchase_price(self, player, card, row):
        return price(self.match, player, card, row)

    def point_value(self, age, gold_paid):
        p, R = self.actor, self.R
        cost = self.match.events.happen('golden age discount', p, check=True,
                                      cost=max(0, age - p.golden_age_bonus()))
        stock = sum(max(0, p.resources[r]) for r in R.production()) - gold_paid
        if stock < cost:
            return None
        bonus = sum(c.abbr == 'CrLn' for c in p.completed_cards())
        return 1. + bonus - .1 * cost

    def turns(self, player):
        # Budget for at most a few more useful actions plus the eventual pass.
        if player not in self.turn_estimates:
            buys = sum(player.can_buy_card(c, row) for row, c in self.market)
            self.turn_estimates[player] = 1 + min(4, buys + len(player.deploy_actions()) + len(player.hire_actions())
                                                  + len(player.special_actions()) + len(player.explore_actions()))
        return self.turn_estimates[player]

    def arabian_books(self, wait=0):
        if not self.active:
            return 0
        turns = max(self.turns(p) for p in self.active)
        # A passed seat is skipped at most once per rotation, not once per rival.
        return 2 * max(0, turns - wait - 1)

    def food_attack(self, p):
        R = self.R
        food = p.resources[R.FOOD]
        buffer = food + p.production(projected=True)[R.FOOD] + getattr(self.match.event, 'famine', 0)
        shortages = max(0, 3 - food)
        return .3 + .12 * (max(0, 3 - buffer) - max(0, -buffer)) + .18 * shortages

    def advisor_loss(self, p):
        R = self.R
        return sum(.25 + .1 * min(3, self.rounds) * max(0, c.produce(projected=True).total())
                   + .15 * sum(abs(c.production_value[r]) for r in R.immediate())
                   for c in p.removable_advisor_cards())

    def assassin_loss(self, rival):
        food = self.food_attack(rival)
        if not rival.removable_advisor_cards():
            return food
        advisor = self.advisor_loss(rival)
        return advisor if rival.resources[self.R.FOOD] < 3 else min(advisor, food)

    def battle_window(self, gold):
        return any(not any(self.match.events.happen('may not buy card', self.actor, card=c, check=True))
                   and self.purchase_price(self.actor, c, row) <= gold
                   for row, c in self.market if c.is_battle())

    def pass_last_window(self):
        limit = 1 if len(self.match.players) < 5 else 2
        if len(self.active) < limit:
            return 1.
        p, R = self.actor, self.R
        # A thin reserve makes outlasting several rivals less plausible.
        reserve = p.resources[R.GOLD] + p.resources[R.STONE] // 2
        return min(.65, max(.15, reserve / (5. * len(self.active))))

    def project_hires(self, project, *, new=False, extra=False, buying_effect=False, without_vite=False):
        p, match, R = self.actor, self.match, self.R
        left = project.stage_costs[0 if new else project.completed_stages:]
        if not left:
            return 0, 0
        private = sum(c.private_architects_available for c in p.completed_cards())
        public = max(0, match.architects + 3 * (extra - without_vite)
                     - sum(any(a.private is None for a in q.hire_actions()) for q in self.active))
        # The estimates compare opportunities inside this round only.
        budget = max(0, min(5, self.turns(p) - int(new) - int(buying_effect)))
        if not p.replaceable_wonder_spaces():
            budget = min(budget, len(left) - 1)
        count, saving, stone = 0, 0, p.resources[R.STONE]
        for cost in left[:min(private + public, budget)]:
            charge = match.events.happen('hire discount', p, cost=-cost, check=True)
            actual = min(-cost, charge + 1) if without_vite else max(0, charge - extra)
            if actual > stone:
                break
            count, saving, stone = count + 1, saving + charge - actual, stone - actual
        return count, saving

    def assassin_purchase(self, card, gold, attack):
        p, R = self.actor, self.R
        if not p.can_deploy_to_card(card):
            return 0.
        existing = p.buildings_military
        replacements = [None] if None in existing else [c for c in existing if c and c.is_building_military()]
        payoffs = []
        for old in replacements:
            displaced = old.deployed_workers if old else 0
            if p.workers + displaced < 1:
                continue
            lost_points = sum(old.worker_points[:displaced]) if old else 0
            lost_output = old.produce(projected=True).total() if old else 0
            net = 2 - lost_points - .1 * min(3, self.rounds) * lost_output
            raid = max((c.raid_value for c in p.military_cards()
                        if c is not old and c.deployed_workers), default=0)
            payoffs.append(.12 * net + .1 * (max(raid, 5) - p.raid_value())
                           + .45 * attack * self.battle_window(gold))
        return max(payoffs, default=0.)

    def vite_value(self, gold_paid, buying):
        p, R = self.actor, self.R
        project = p.wonders_under_construction[0]
        projects = [(project, False)] if project and project.is_wonder() else []
        if project is None:
            projects = [(c, True) for row, c in self.market if c.is_wonder() and p.can_buy_card(c, row)
                        and self.purchase_price(p, c, row) <= p.resources[R.GOLD] - gold_paid]
        values = []
        for card, new in projects:
            before, _ = self.project_hires(card, new=new, buying_effect=buying)
            after, saving = self.project_hires(card, new=new, extra=True, buying_effect=buying)
            left = len(card.stage_costs) - (0 if new else card.completed_stages)
            completion = min(1., .25 * card.points) if before < left <= after else 0.
            values.append((.26 * (after - before) + .1 * saving + completion) * (.7 if new else 1.))
        return max(values, default=0.)

    def cabin_value(self):
        R, match = self.R, self.match
        losses, strengths, stabilities, books_before, books_after = {}, {}, {}, {}, {}
        for p in match.players:
            removed = [c for c in p.building_cards() if c.deployment_cost == -1]
            resources = {r: sum(c.deployed_workers * c.production_per_worker[r] for c in removed) for r in R}
            staffed_points = sum(sum(c.worker_points[:c.deployed_workers]) for c in removed)
            worker_count = sum(c.deployed_workers for c in removed)
            freed = 0
            if not p.passed and worker_count:
                vacancies = sorted((vp for c in p.building_military_cards() if c not in removed and p.can_deploy_to_card(c)
                                    for vp in c.worker_points[c.deployed_workers:]), reverse=True)
                freed = .55 * sum(vacancies[p.workers:p.workers + worker_count])
            loss = staffed_points - freed + .1 * min(self.rounds, 3) * sum(resources[r] for r in R.production())
            stability, military = p.resources[R.STABILITY], p.resources[R.MILITARY]
            stabilities[p.name], strengths[p.name] = stability - resources[R.STABILITY], military - resources[R.MILITARY]
            loss += float(stability >= 0 > stabilities[p.name]) - float(stability < 0 <= stabilities[p.name])
            if match.war is not None and not any(match.events.happen('no defeated effect', p)):
                extra = match.events.happen('extra war military', p)
                loss += (float(strengths[p.name] + extra < match.war_value) - float(military + extra < match.war_value))
            losses[p.name] = loss
            production = p.production(projected=True)[R.BOOKS]
            books_before[p.name] = max(0, p.resources[R.BOOKS] + production)
            books_after[p.name] = max(0, p.resources[R.BOOKS] + production - resources[R.BOOKS]
                                      + min(0, stabilities[p.name]) - min(0, stability)
                                      + min(0, strengths[p.name]) - min(0, military))
        stable = {p.name: (-1 if any(match.events.happen('force least stability', p))
                           else min(15, stabilities[p.name])) for p in match.players}
        most_stable, least_stable = match.most_least(stable)
        most_military, least_military = match.most_least({n: min(40, v) for n, v in strengths.items()})
        for p in match.players:
            cards = {c.abbr for c in p.completed_cards()}
            stable_change = int(p in most_stable) - int(p.most_stability)
            least_change = int(p in least_military) - int(p.least_military)
            books = stable_change * (2 * ('StAg' in cards) + 4 * ('TmAq' in cards))
            books -= 8 * least_change * ('LnZx' in cards)
            books_after[p.name] = max(0, books_after[p.name] + books)
            losses[p.name] -= .1 * (books + 2 * ('Agt' in cards) * (int(p in most_military) - int(p.most_military)))
            if 'QSH' in cards and not p.least_stability and p in least_stable:
                losses[p.name] += .3 * min(self.rounds, 3)
            if 'Hpt' in cards and stabilities[p.name] > 2 >= p.resources[R.STABILITY]:
                losses[p.name] += .2
        before, after = book_ranks(books_before), book_ranks(books_after)
        for p in match.players:
            losses[p.name] += (before[p.name] - after[p.name]) * (1. if self.rounds == 1 else .5)
        return sum(losses[p.name] for p in self.rivals) / max(1, len(self.rivals)) - losses[self.actor.name]

    def golden_value(self, code, paid=0, *, buying=False):
        if code == 'ArNt':
            return book_delta(self.match, self.actor, self.arabian_books(wait=int(buying)))
        if code == 'LeVt':
            return self.vite_value(paid, buying)
        return self.cabin_value()

    def choice(self, prompt, options, golden):
        legal = set(map(str, options))
        if prompt == ASSASSIN_CHOICE and {'-3 [Food]', 'remove advisors'} <= legal:
            return '-3 [Food]' if self.food_attack(self.actor) <= self.advisor_loss(self.actor) else 'remove advisors'
        if prompt == BENEFIT and golden and {'Special Action', 'Buy 1 [Point]'} <= legal:
            code, age = golden
            point = self.point_value(age, 0)
            return 'Special Action' if point is None or self.golden_value(code) > point else 'Buy 1 [Point]'
        return None

    def terms(self, options):
        p, R = self.actor, self.R
        owned = {c.abbr: c for c in p.completed_cards()}
        arabian = any(c.abbr == 'ArNt' for c in p.extra_cards)
        vite = any(c.abbr == 'LeVt' and c.owner is p
                   for c, _, _ in self.match.events.events['hire discount'].registered_events)
        if not (arabian or vite or {'Ass', 'CfHs'} & owned.keys()
                or any(kind(a) == 'BUY' and a.card.abbr in REVIEWED for a in options)):
            return {}
        attack = None
        scores = {}
        for action in options:
            act = kind(action)
            card = getattr(action, 'card', None)
            code = getattr(card, 'abbr', '')
            bonus = 0.
            if act == 'BUY' and code in GOLDEN_AGES:
                paid = self.purchase_price(p, card, action.row + 1)
                point = self.point_value(card.age, paid)
                special = self.golden_value(code, paid, buying=True)
                bonus += .5 * (special if point is None else max(0., special - point))
            if act == 'PASS' and arabian:
                bonus += book_delta(self.match, p, self.arabian_books()) - book_delta(
                    self.match, p, self.arabian_books(wait=1))
            if act == 'BUY' and code == 'CfHs':
                paid = self.purchase_price(p, card, action.row + 1)
                slots = p.buildings_military
                sources = [None] if None in slots else [c for c in slots if c and c.is_building_military()]
                for old in sources:
                    workers = min(len(card.worker_points), p.workers + (old.deployed_workers if old else 0),
                                  p.resources[R.STONE] // 3)
                    if workers:
                        old_points = sum(old.worker_points[:old.deployed_workers]) if old else 0
                        old_yield = old.produce(projected=True).total() if old else 0
                        ordinary = sum(card.worker_points[:workers]) - old_points + .1 * min(self.rounds, 3) * (4 * workers - old_yield)
                        special = book_delta(self.match, p, 2 * workers) * self.pass_last_window()
                        bonus = max(bonus, .15 * (ordinary - .1 * paid - .3 * workers) + .45 * special)
            if 'CfHs' in owned:
                if act in ('DEPLOY', 'UNDEPLOY') and code == 'CfHs':
                    bonus += self.pass_last_window() * book_delta(self.match, p, 2 if act == 'DEPLOY' else -2)
                if act == 'PASS' and len(self.active) < (1 if len(self.match.players) < 5 else 2):
                    bonus += .5 * book_delta(self.match, p, 2 * owned['CfHs'].deployed_workers)
            if code == 'Ass' or act == 'BUY' and card.is_battle() and 'Ass' in owned and owned['Ass'].deployed_workers:
                if attack is None:
                    attack = sum(self.assassin_loss(q) for q in self.rivals) / max(1, len(self.rivals))
                if act == 'BUY' and code == 'Ass':
                    paid = self.purchase_price(p, card, action.row + 1)
                    bonus += self.assassin_purchase(card, p.resources[R.GOLD] - paid, attack)
                elif act == 'BUY':
                    bonus += attack
                elif act in ('DEPLOY', 'UNDEPLOY') and self.battle_window(p.resources[R.GOLD]):
                    bonus += (.65 if act == 'DEPLOY' else -.65) * attack
            if vite:
                if act == 'HIRE':
                    printed = -card.stage_costs[card.completed_stages]
                    bonus += .1 * (printed > 0)
                elif act == 'BUY' and card.is_wonder():
                    count, _ = self.project_hires(card, new=True)
                    before, _ = self.project_hires(card, new=True, without_vite=True)
                    bonus += .12 * max(0, count - before)
            if bonus or act == 'BUY' and code in GOLDEN_AGES:
                scores[str(action)] = bonus
        return scores
