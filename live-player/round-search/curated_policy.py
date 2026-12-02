"""Frozen runtime scorers from the benchmarked distilled policy."""

from collections import Counter
from time import perf_counter
from colony_valuation import ColonyValues
from contested_moves import contested_move_bonuses, early_policy_bonuses, policy_logits
from curated_advisors import HOOKS, CuratedAdvisors, advisors, kind
from dynasty_turmoil import TURMOIL, TURMOIL_MENU, expanded_turmoil, menu_scores
from encoding import policy_prompt
from era_iv_bonuses import action_preview_menu
from era_one_wonders import PETRA_CHOICE, UNSURVIVABLE_LIBRARY, era_one_bonuses
from later_wonders import GROWTH, MAIN, PIAZZA_CHOICE, LaterWonders
from natural_wonder_tempo import exploration_windows, purchase_penalties
from round_eight_wonder_gate import blocked_wonder_purchases
from removal_forecast import purchase_preview_menu
from special_card_policy import ASSASSIN_CHOICE, BENEFIT, GOLDEN_AGES, SpecialCards
from wonder_purchase_reset import purchase_cards, reset_purchase_logits
from dynasty_turmoil import WEIGHT
from era_one_wonders import fraction_completed
from era_iv_bonuses import era_iv_bonuses
from future_yields import estimate

CARDS = frozenset({'SwOs', 'GBR', 'SpIl'})


def shared_bonuses(match, state, options, encoder, model, *, wonder_terms=None, opponent_cache=None,
                   contested_terms=None, include_chopin=True):
    if match.round_number < 7 or policy_prompt(state['next_move_choice']) != 'Which action?':
        return {}
    bonuses = early_policy_bonuses(match, state, options, encoder, model, cache=opponent_cache)
    if contested_terms is not None:
        contested_terms.update(bonuses)
    for move, (card, amount) in era_iv_bonuses(match, options, include_chopin=include_chopin).items():
        bonuses[move] = bonuses.get(move, 0.) + amount
        if wonder_terms is not None and card in ('Ttv', 'NwPs'):
            wonder_terms[move] = amount
    return bonuses


def adjustment(features, weights, *, original=False):
    if weights is None:
        return sum(features.values())
    scale = weights['policy_scale']
    default = 1. if original else scale
    return sum(amount if amount == UNSURVIVABLE_LIBRARY else amount * weights['cards'].get(card, default) / scale
               for card, amount in features.items())


class Policy:
    def __init__(self, encoder, model, fallback, config):
        self.encoder, self.model, self.fallback, self.config = encoder, model, fallback, config
        self.plans = {}
        self.advisor_plans = {}
        self.advisor_terms = {}
        self.advisor_followups = {}
        self.turmoil_choices = {}
        self.yield_table = config.get('future_yield_table', {})
        self.yield_coverage = {key.rsplit('/', 1)[0] for key in self.yield_table}
        self.golden_ages = {}
        self.mit_redeploy = set()
        self.counts = Counter()

    def reset_purchase(self, state, prompt, later):
        return later and prompt == MAIN and self.config.get('reset_wonder_purchases', False) and bool(purchase_cards(state))

    def special_cards_enabled(self, later):
        return later and self.config.get('curated_special_cards', self.config.get('curated_advisors', False))

    def current(self, match, state, options, *, later=False, apply_tempo=True):
        main = policy_prompt(state['next_move_choice']) == MAIN
        enabled = main and later and self.config.get('curated_advisors') and self.config.get('share_action_previews', True)
        with purchase_preview_menu(match, options if main else ()), action_preview_menu(
                match, enabled=enabled, payout_hooks=HOOKS.items()):
            return self.score_current(match, state, options, later=later, apply_tempo=apply_tempo)

    def score_current(self, match, state, options, *, later, apply_tempo):
        prompt = policy_prompt(state['next_move_choice'])
        if match.phase.name == 'GROWTH':
            if prompt != GROWTH or not later:
                return None
        elif match.phase.name != 'ACTION' or (
            prompt not in (MAIN, PETRA_CHOICE, PIAZZA_CHOICE)
            and not (prompt.lower().startswith('place ') and 'wonder' in prompt.lower())
        ):
            return None
        shared, era1, features, plans, buys = {}, {}, {}, {}, {}
        windows, contested, opponent_cache = {}, {}, {}
        blocked = set()
        self.advisor_terms, self.advisor_followups = {}, {}
        self.turmoil_choices = {}
        yields = self.yield_table if later else {}
        card_yields = yields if self.config.get('sampled_card_future_yields', False) else {}
        tempo_weight = self.config.get('natural_wonder_tempo', 0.) if later and apply_tempo else 0.
        fractional_vp = self.config.get('fractional_wonder_vp', ()) if later else ()
        colonies = ColonyValues(match) if prompt == MAIN or later else None
        if prompt == MAIN:
            if later and self.config.get('round_eight_wonder_gate'):
                blocked = blocked_wonder_purchases(match, options)
            if blocked:
                options = [action for action in options if str(action) not in blocked]
                self.counts['blocked_wonder_purchases'] += len(blocked)
            if tempo_weight:
                windows = exploration_windows(match.current_player, options)
            legacy = {}
            shared = shared_bonuses(match, state, options, self.encoder, self.model,
                                    wonder_terms=legacy if later else None,
                                    opponent_cache=opponent_cache,
                                    contested_terms=contested if windows else None,
                                    include_chopin=not (later and self.config.get('curated_advisors')))
            buys = colonies.buys(options)
            for move, value in buys.items():
                shared[move] = shared.get(move, 0.) + value.adjustment
            if self.special_cards_enabled(later):
                for move, bonus in SpecialCards(match).terms(options).items():
                    shared[move] = shared.get(move, 0.) + bonus
            if later:
                scorer = LaterWonders(match, colonies, self.config['later_rates'], fractional_vp=fractional_vp,
                                      future_yields=card_yields,
                                      fractional_mit_vp=self.config.get('fractional_mit_vp', False),
                                      opponent_ranks=opponent_cache)
                features, plans = scorer.features(state, options, legacy)
        elif later and prompt in (GROWTH, PIAZZA_CHOICE):
            features, plans = LaterWonders(match, colonies, self.config['later_rates']).features(state, options, {})
        if match.phase.name == 'ACTION':
            era_one_vp = self.config.get('fractional_wonder_vp', ()) if self.config.get('fractional_training_base') else fractional_vp
            era1 = era_one_bonuses(match, state, options, self.config['rates'], colony_values=colonies,
                                  fractional_vp=era_one_vp, future_yields=card_yields)
        if later and self.config.get('curated_advisors') and prompt in (MAIN, GROWTH):
            started = perf_counter()
            priors = self.config.get('advisor_priors', {}) | {'future_yield_table': card_yields}
            self.advisor_terms, self.advisor_followups = CuratedAdvisors(match, priors).features(options, growth=prompt == GROWTH)
            if (prompt == MAIN and 'Acm' in advisors(match.current_player) and
                    (match.round_number < 7 or match.current_player.action_number > 2)):
                hires = [a for a in options if kind(a) == 'HIRE' and a.private is None]
                for move, bonus in contested_move_bonuses(match, state, hires, self.encoder, self.model).items():
                    self.advisor_terms.setdefault(move, {})['Acm denial'] = bonus
            if self.advisor_terms:
                self.counts['advisor_timed_menus'] += 1
                self.counts['advisor_scoring_seconds'] += perf_counter() - started
        reset_purchase = self.reset_purchase(state, prompt, later)
        expand = prompt == MAIN and bool(yields) and self.config.get('expand_turmoil', True)
        if not (shared or era1 or features or plans or buys or reset_purchase or blocked or windows or self.advisor_terms or expand):
            return None
        if not self.encoder.supports(state):
            if prompt not in (PETRA_CHOICE, PIAZZA_CHOICE):
                return None
            current = self.fallback.choose(state)
            return current, {str(o): 0. for o in options}, era1, features, plans, buys, False
        scorer = reset_purchase_logits if reset_purchase else policy_logits
        raw = scorer(self.encoder, self.model, state)
        baseline = {move: value + shared.get(move, 0.) + adjustment(era1.get(move, {}), self.config['era_one_weights'], original=True)
                    for move, value in raw.items() if move not in blocked}
        if windows:
            scores = {move: value + adjustment(features.get(move, {}), None) for move, value in baseline.items()}
            penalties = purchase_penalties(match, state, options, self.encoder, self.model, windows, scores,
                                           contested, opponent_cache)
            penalties = {move: tempo_weight * penalty for move, penalty in penalties.items()}
            for move, penalty in penalties.items():
                baseline[move] -= penalty
            if penalties:
                self.counts['natural_tempo_menus'] += 1
                self.counts['natural_tempo_purchases'] += len(penalties)
                self.counts['natural_tempo_top_changed'] += max(scores, key=scores.__getitem__) != max(
                    scores, key=lambda move: scores[move] - penalties.get(move, 0.))
        for move, terms in self.advisor_terms.items():
            if move in baseline:
                baseline[move] += sum(terms.values())
        if expand:
            root = {move: value + adjustment(features.get(move, {}), None) for move, value in baseline.items()}
            self.turmoil_choices = expanded_turmoil(match, state, options, root, self.encoder, self.model,
                                                   yields, self.yield_coverage)
            if self.turmoil_choices:
                self.counts['turmoil_expanded'] += 1
                baseline[TURMOIL] += max(self.turmoil_choices.values()) - root[TURMOIL]
        return max(raw, key=raw.__getitem__), baseline, era1, features, plans, buys, True

    def choose(self, match, state, options, *, later=False, weights=None, observe=None, forced=None, select_main=None):
        name = state['next_move_player']
        prompt = policy_prompt(state['next_move_choice'])
        yields = self.yield_table if later else {}
        if (yields and prompt == TURMOIL_MENU and self.encoder.supports(state)
                and any(str(option).startswith('Play "') for option in options)):
            _, scores = menu_scores(match, state, self.encoder, self.model, yields, self.yield_coverage)
            if scores:
                return max(scores, key=scores.__getitem__)
        if prompt == MAIN:
            self.plans.pop(name, None)
            self.advisor_plans.pop(name, None)
            self.mit_redeploy.discard(name)
            self.golden_ages.pop(name, None)
        elif name in self.plans and prompt == self.plans[name][0]:
            _, slot, slots = self.plans.pop(name)
            if tuple(map(str, options)) == slots:
                return slot
        if self.special_cards_enabled(later) and prompt in (BENEFIT, ASSASSIN_CHOICE):
            choice = SpecialCards(match).choice(prompt, options,
                                                self.golden_ages.pop(name, None) if prompt == BENEFIT else None)
            if choice is not None:
                return choice
        if later and self.config.get('curated_advisors'):
            pending = self.advisor_plans.get(name)
            if pending and prompt == pending[0][0]:
                _, selected, legal = pending.pop(0)
                menu = tuple(map(str, options))
                if selected in menu and (not legal or menu == legal):
                    if self.special_cards_enabled(later) and prompt == 'Buy which card for free?':
                        card = next(a.card for a in options if str(a) == selected)
                        if card.abbr in GOLDEN_AGES:
                            self.golden_ages[name] = card.abbr, card.age
                    return selected
                pending.clear()
            if prompt == 'Which event card?' and 'NcMc' in advisors(match.current_player):
                choice = CuratedAdvisors(match, {}).choose_event(options)
                if choice is not None:
                    return choice
            if prompt == 'Produce which extra resources?' and 'PtGr' in advisors(match.current_player):
                return CuratedAdvisors(match, {}).choose_production(options)
        if later and prompt.startswith('Deploy 1 [Worker] on "') and prompt.endswith(' for free?'):
            actor = match.current_player
            context = LaterWonders(match, ColonyValues(match), self.config['later_rates'])
            if 'MIT' in context.owned:
                card = next((c for c in actor.building_cards() if c.name == prompt.split('"')[1]), None)
                if card is not None and {'Yes', 'No'} <= set(map(str, options)):
                    if context.deployment_gain(card) <= 0.:
                        return 'No'
                    if not actor.workers:
                        self.mit_redeploy.add(name)
                    return 'Yes'
        if later and prompt == 'Undeploy worker from where?' and name in self.mit_redeploy:
            self.mit_redeploy.remove(name)
            from nations.resources import Resource

            def loss(action):
                card = action.card
                index = card.deployed_workers - 1
                points = card.worker_points[index] if index < len(card.worker_points) else 0.
                return points + .1 * (9 - match.round_number) * sum(card.production_per_worker[r] for r in Resource)

            undeploys = [a for a in options if getattr(getattr(a, 'action_type', None), 'name', '') == 'UNDEPLOY']
            if undeploys:
                return str(min(undeploys, key=loss))
        if not later and (observe is not None or forced is not None):
            scored = self.current(match, state, options, later=True, apply_tempo=False)
        else:
            scored = self.current(match, state, options, later=later)
        if scored is None:
            return select_main(forced, None) if select_main is not None and prompt == MAIN else forced
        raw, base, era1, features, plans, buys, supported = scored
        direct = max(base, key=base.__getitem__) if supported else raw
        if observe is not None and features and supported:
            observe(match, name, direct, base, features)
        selected = direct
        if not supported:
            active = era1 if prompt == PETRA_CHOICE else features if later else {}
            coeff = self.config['era_one_weights'] if prompt == PETRA_CHOICE else weights
            if active:
                def secondary_score(move):
                    return adjustment(active[move], coeff, original=prompt == PETRA_CHOICE)

                best = max(active, key=secondary_score)
                if secondary_score(best) > 0.:
                    selected = best
        elif later:
            selected = max(base, key=lambda m: base[m] + adjustment(features.get(m, {}), weights))
        if forced is not None:
            selected = forced
        elif select_main is not None and prompt == MAIN:
            selected = select_main(selected, scored)
        if self.special_cards_enabled(later) and prompt == MAIN:
            for action in options:
                if kind(action) == 'BUY' and action.card.abbr in GOLDEN_AGES and str(action) == selected:
                    self.golden_ages[name] = action.card.abbr, action.card.age
                    break
        if later and features:
            self.counts['scored_menus'] += 1
            if selected != direct:
                self.counts['changed_menus'] += 1
                for card in features.get(selected, {}).keys() | features.get(direct, {}).keys():
                    self.counts[card] += 1
        if (later or forced is not None) and selected in plans:
            self.plans[name] = plans[selected]
        elif later and selected in self.advisor_followups:
            self.advisor_plans[name] = list(self.advisor_followups[selected])
        elif selected in buys and buys[selected].slot is not None:
            value = buys[selected]
            self.plans[name] = 'Place card where?', value.slot, value.slots
        reset_purchase = self.reset_purchase(state, prompt, later)
        if reset_purchase:
            self.counts['reset_purchase_menus'] += 1
        return selected if selected != raw or forced is not None or reset_purchase else None


class SampledNaturalPolicy(Policy):
    def score_current(self, match, state, options, *, later, apply_tempo):
        result = super().score_current(match, state, options, later=later, apply_tempo=apply_tempo)
        self.sampled_moves = {}
        if result is None or not result[-1] or not later or policy_prompt(state['next_move_choice']) != MAIN:
            return result
        _, base, _, features, _, _, _ = result
        for action in options:
            card = getattr(action, 'card', None)
            move = str(action)
            if card is None or card.abbr not in CARDS or move not in base:
                continue
            kind = action.action_type.name
            if kind not in ('BUY', 'EXPLORE'):
                continue
            # Siwa's existing pursuit score is applied only when buying.
            if kind == 'EXPLORE' and card.abbr == 'SwOs':
                continue
            row = estimate(self.yield_table, card.abbr, match.round_number + 1)
            if row is None:
                continue
            future = sum(row['yield'][unit] * weight for unit, weight in WEIGHT.items())
            term = fraction_completed(card, kind == 'BUY') * future
            features.setdefault(move, {})['sampled next-round yield'] = term
            self.sampled_moves[move] = (card.abbr, term)
        return result


def prediction(scores, options=()):
    top = max(scores.values())
    return {'moves': [{'move': move, 'policy_gap': top - scores[move]}
                      for move in sorted(scores, key=scores.__getitem__, reverse=True)],
            'excluded_moves': [str(option) for option in options if str(option) not in scores]}
