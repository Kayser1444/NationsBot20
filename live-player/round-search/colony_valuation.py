"""Public afterstates for the incremental value of a Colony placement."""
from dataclasses import dataclass

from removal_forecast import PreviewUnavailable, clone_public_action


RESOURCE_VALUE = .1


class ChoosePlacement(Exception):
    pass


@dataclass(frozen=True)
class ColonyValue:
    gross: float
    incremental: float
    slot: str | None
    slots: tuple[str, ...] = ()

    @property
    def adjustment(self):
        return self.incremental - self.gross


def position_value(match, player):
    """Keep exact printed and conditional VP, with a continuous resource estimate."""
    from nations.resources import Resource

    extra_stone = match.events.happen('extra scoring stone', player, projected=True)
    stock = player.resources.total() + extra_stone
    points = player.score(projected=True) - stock // 10
    output = player.production(projected=True)
    production = output.total()
    if extra_stone or any(card.abbr == 'Ttv' for card in player.completed_cards()):
        production += output[Resource.STONE]
    if (match.war is not None and player.resources[Resource.MILITARY]
            + match.events.happen('extra war military', player) < match.war_value
            and not any(match.events.happen('no defeated effect', player))
            and not any(match.events.happen('spared war point loss', player))):
        points -= 1.
    return points + RESOURCE_VALUE * (stock + (9 - match.round_number) * production)


class ColonyValues:
    def __init__(self, match):
        self.match = match
        self.actor = match.current_player
        self.cache = {}
        self.before = None

    def preview(self, card, slot=None, *, spare=False):
        """Let the engine choose which placements are legal, including special slots."""
        branch, colony = clone_public_action(self.match, card)
        owner = branch.current_player
        colony.assign_owner(owner)
        if spare:
            owner.colonies.append(None)
            slot = f'C{len(owner.colonies)}'

        def choose(prompt, options, _undo):
            if prompt != 'Place card where?':
                if len(options) == 1:
                    return options[0]
                raise PreviewUnavailable(prompt)
            if slot is None:
                raise ChoosePlacement(tuple(map(str, options)))
            return next(option for option in options if str(option) == slot)

        branch.move_getter = choose
        owner.place_card(colony)
        return position_value(branch, owner)

    def value(self, card):
        from nations.exceptions import InvalidMove

        if card in self.cache:
            return self.cache[card]
        if self.before is None:
            baseline, _ = clone_public_action(self.match, None)
            self.before = position_value(baseline, baseline.current_player)
        try:
            slots = ()
            try:
                outcomes = [(self.preview(card), None)]
            except ChoosePlacement as choice:
                slots = choice.args[0]
                outcomes = [(self.preview(card, slot), slot) for slot in slots]
            best, slot = max(outcomes, key=lambda item: item[0])
            gross = self.preview(card, spare=True)
            result = ColonyValue(gross - self.before, best - self.before, slot, slots)
        except (InvalidMove, PreviewUnavailable, StopIteration, ValueError):
            result = None
        self.cache[card] = result
        return result

    def buys(self, options):
        """Add only the replacement delta to the frozen score, which already sees the incoming card."""
        empty = any(card is None for card in self.actor.colonies)
        special = any(self.match.events.happen('colonies on wonder spaces', self.actor))
        values = {}
        for option in options:
            kind = getattr(getattr(option, 'action_type', None), 'name', None)
            if kind != 'BUY' or not option.card.is_colony():
                continue
            if empty and not special and not self.match.events.happen('coverable cards', self.actor, card=option.card):
                continue  # Normal colony placement uses the first empty space.
            value = self.value(option.card)
            if value is not None:
                values[str(option)] = value
        return values

    def unlocked(self, military, *, additional_discount=0):
        """Preserve the old unlock bonus's scale, weighted by the best net upgrade."""
        from nations.resources import Resource

        actor = self.actor
        events = self.match.events
        current = actor.resources[Resource.MILITARY]
        bonuses = []
        for row, cards in enumerate(self.match.progress_board, 1):
            for card in cards:
                if card is None or not card.is_colony():
                    continue
                requirement = events.happen('colony discount', actor, check=True, cost=card.military_requirement
                                            + events.happen('extra colony military requirement', actor, check=True))
                if requirement <= current or max(0, requirement - additional_discount) > military:
                    continue
                price = events.happen('card discount', actor, card=card, row=row, check=True,
                                      cost=row + events.happen('extra card cost', actor, card=card, check=True))
                price += events.happen('extra payment', actor, card=card, check=True)
                if (price > actor.resources[Resource.GOLD]
                        or any(events.happen('may not buy card', actor, card=card, check=True))):
                    continue
                value = self.value(card)
                if value is None:
                    continue
                gross = value.gross - RESOURCE_VALUE * price
                net = value.incremental - RESOURCE_VALUE * price
                if net > 1e-9:
                    proportion = min(1., net / gross) if gross > 0. else 1.
                    bonuses.append((net, (.2 + .1 * card.points) * proportion))
        return max(bonuses, default=(0., 0.))[1]
