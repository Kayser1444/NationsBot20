"""Guaranteed card losses from completing one offered engine action."""
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from types import FunctionType, MethodType


_SHARED_TYPES = (type(None), str, bytes, int, float, bool, type, FunctionType)
_STATE_MODULES = frozenset(('actions', 'cards', 'dynasty_cards', 'event_cards', 'events',
                            'match', 'nations', 'player', 'progress_cards', 'resources'))


@lru_cache(maxsize=512)
def _plain_engine_state(cls):
    package, _, module = cls.__module__.partition('.')
    return (package == 'nations' and module in _STATE_MODULES and cls.__new__ is object.__new__
            and all(not {'__slots__', '__deepcopy__', '__getstate__', '__setstate__',
                         '__reduce__', '__reduce_ex__'}.intersection(base.__dict__)
                    for base in cls.__mro__ if base is not object))


def _copy_preview_state(value, memo):
    """Copy plain engine state while preserving aliases and rebinding event methods."""
    cls = type(value)
    if cls in _SHARED_TYPES:
        return value
    identity = id(value)
    if identity in memo:
        return memo[identity]
    if cls is list:
        result = []
        memo[identity] = result
        result.extend(_copy_preview_state(item, memo) for item in value)
    elif cls is dict:
        result = {}
        memo[identity] = result
        for key, item in value.items():
            result[_copy_preview_state(key, memo)] = _copy_preview_state(item, memo)
    elif cls is tuple:
        copied = tuple(_copy_preview_state(item, memo) for item in value)
        if identity in memo:  # A child may have reached this tuple through a cycle.
            return memo[identity]
        result = value if all(a is b for a, b in zip(value, copied)) else copied
    elif cls is MethodType:
        result = MethodType(value.__func__, _copy_preview_state(value.__self__, memo))
    elif _plain_engine_state(cls):
        # Card definitions are class attributes. Only instance fields, such
        # as owner, markers and workers, belong to a preview branch.
        result = object.__new__(cls)
        memo[identity] = result
        result.__dict__ = _copy_preview_state(value.__dict__, memo)
    else:
        return deepcopy(value, memo)
    memo[identity] = result
    return result


CARDS = ('Bdc', 'Hpt', 'HrHd', 'GrLr', 'QSH')
LOSS_CARDS = frozenset(CARDS)
PREVIEW_LIMIT = 16
GROWTH_PROMPT = 'Take what for growth?'


class BranchRequired(Exception):
    pass


class PreviewUnavailable(Exception):
    pass


def candidate(action, active):
    kind = action.action_type.name
    card = getattr(action, 'card', None)
    if kind == 'BUY' and card.abbr in LOSS_CARDS and card.is_advisor():
        return True
    if kind == 'HIRE' and card.abbr == 'GrLr':
        return True
    if not active:
        return False
    if kind in ('DEPLOY', 'UNDEPLOY'):
        # Direct deployments only change Military, Stability, and Worker coverage.
        from nations.resources import Resource
        immediate = card.production_per_worker.immediate()
        return (bool(active & {'Hpt', 'GrLr', 'QSH'}) and bool(immediate[Resource.STABILITY])
                or 'HrHd' in active and bool(immediate[Resource.MILITARY])
                or 'Bdc' in active and card.is_military())
    return kind in ('BUY', 'HIRE', 'SPECIAL', 'EXPLORE', 'TURMOIL')


def clone_public_action(match, action):
    from nations_lookahead import HiddenInformation
    from nations.stats import NoStats

    # Decks and earlier logs are unnecessary for a single public action.
    memo = {id(match.log_lines): [[]], id(match.replay_lines): [], id(match.move_list): [],
            id(match.stats): NoStats()}
    for name in ('initial_progress_card_order', 'initial_event_card_order', 'progress_cards',
                 'event_cards', 'separated_decks', 'initial_nation_order', 'available_nations', 'nations', 'random', 'seed'):
        if hasattr(match, name):
            value = getattr(match, name)
            if isinstance(value, HiddenInformation):
                memo[id(value)] = value
            elif name not in ('random', 'seed'):
                memo[id(value)] = type(value)()
    clone, move = _copy_preview_state((match, action), memo)
    clone.logger = None

    def refuse_draw(*_args, **_kwargs):
        raise PreviewUnavailable('Hidden draw')

    clone.draw_cards = refuse_draw
    return clone, move


_PURCHASE_MENU = ContextVar('purchase_preview_menu', default=None)
_BUY_HOOKS = (
    'may not buy card', 'extra card cost', 'card discount', 'extra payment', 'make extra payment',
    'buying card', 'buy card for gold', 'spent last gold', 'discard immediately', 'bought card',
    'after bought card',
)
_PLACEMENT_HOOKS = (
    'advisors on wonder spaces', 'coverable cards', 'cover card', 'replaced card', 'remove with',
    'when removed', 'updating most least stability military', 'least stability', 'least military',
    'force least stability', 'no military upkeep',
)


@dataclass
class PurchaseMenu:
    match: object
    actions: dict
    branch: object = None
    moves: dict = field(default_factory=dict)
    borrowed: bool = False


def simple_purchase(match, action):
    from nations.actions import BuyAction
    from nations.cards import Card
    from nations.progress_cards import Building, Hawaii, Military, NaturalWonder, NorthwestPassage, ProgressCard, Siberia

    if type(action) is not BuyAction or action.player is not None:
        return False
    card, actor = action.card, match.current_player
    hooks = match.events.events
    if (type(card).buy is not ProgressCard.buy or type(card).assign_owner is not Card.assign_owner
            or any(hooks[name].registered_events for name in _BUY_HOOKS)):
        return False
    if card.is_wonder_natural_wonder():
        return (not card.is_natural_wonder()
                or (type(card).buying in (NaturalWonder.buying, Hawaii.buying, NorthwestPassage.buying)
                    and all(type(source) is Siberia
                            and condition == source.is_self and effect == source.one
                            for source, condition, effect in hooks['extra wonder space'].registered_events)))
    if not (card.is_advisor() or card.is_building_military()) or type(card).placed is not Card.placed:
        return False
    if any(hooks[name].registered_events for name in _PLACEMENT_HOOKS):
        return False
    targets = actor.advisors if card.is_advisor() else actor.buildings_military
    return all(old is None or (
        old.covered_by is None and not old.registered_events
        and (not old.is_building_military() or type(old).undeploy in (Building.undeploy, Military.undeploy))
    ) for old in targets)


@contextmanager
def purchase_preview_menu(match, options):
    """One scratch board for simple buys scored during this menu."""
    candidates = {id(a): a for a in options if simple_purchase(match, a)}
    scratch = PurchaseMenu(match, candidates)
    token = _PURCHASE_MENU.set(scratch)
    try:
        yield
    finally:
        _PURCHASE_MENU.reset(token)


@contextmanager
def purchase_preview(match, action):
    """Borrow a purchase branch until the surrounding scorer consumes it."""
    context = _PURCHASE_MENU.get()
    if context is None or context.match is not match or context.borrowed or id(action) not in context.actions:
        yield None
        return
    if context.branch is None:
        context.branch, moves = clone_public_action(match, tuple(context.actions.values()))
        context.moves.update(zip(context.actions, moves))
    branch, move = context.branch, context.moves[id(action)]
    player = branch.current_player
    card = move.card
    row = branch.progress_board[move.row]
    slots = player.wonders_under_construction if card.is_wonder_natural_wonder() else (
        player.advisors if card.is_advisor() else player.buildings_military)
    saved_slots = slots[:]
    cards = [c for c in saved_slots if c is not None]
    # The guards exclude custom purchase effects and event handlers on the
    # affected write path. Keep player flags, UI cursors and the branch log too.
    card_state = card.__dict__.copy()
    old_effects = [(c, c.global_effect, getattr(c, 'deployed_workers', None)) for c in cards]
    player_fields = ('most_stability', 'least_stability', 'most_military', 'least_military',
                     'need_confirmation', 'workers', 'remaining_main_actions')
    saved_players = [{name: getattr(p, name) for name in player_fields if hasattr(p, name)}
                     for p in branch.players]
    fields = ('cards_bought', 'current_player', 'previous_player', 'move_number', 'next_move_player',
              'next_move_choice', 'next_move_options', 'undo_allowed', 'undo_disallowed_reason',
              'replaying_invalid_or_undo', 'invalid_move', 'move_getter')
    saved_branch = {name: getattr(branch, name) for name in fields}
    resources = player.resources.resources.copy()
    log_count, log_offset = len(branch.log_lines), len(branch.log_lines[-1])
    replay_count = len(branch.replay_lines)
    context.borrowed = True
    try:
        yield branch, move
    finally:
        row[move.col] = card
        slots[:] = saved_slots
        card.__dict__.clear()
        card.__dict__.update(card_state)
        for old, global_effect, workers in old_effects:
            old.global_effect = global_effect
            if workers is not None:
                old.deployed_workers = workers
        player.resources.resources.clear()
        player.resources.resources.update(resources)
        for p, state in zip(branch.players, saved_players):
            vars(p).update(state)
        vars(branch).update(saved_branch)
        del branch.log_lines[log_count:]
        del branch.log_lines[-1][log_offset:]
        del branch.replay_lines[replay_count:]
        context.borrowed = False


def preview(match, action, path, *, growth=False):
    clone, move = clone_public_action(match, action)
    choices_used = 0
    growth_chosen = False
    actor = clone.current_player
    replacements = set()
    original_happen = clone.events.happen
    before = {card: player.name for player in clone.players for card in player.completed_cards()
              if card.abbr in LOSS_CARDS}
    card = getattr(move, 'card', None)
    acquired = None
    kind = 'GROWTH' if growth else move.action_type.name
    if kind == 'BUY' and card.abbr in LOSS_CARDS and card.is_advisor():
        if not any(c.abbr == 'J_Epr' for c in actor.completed_cards()):
            acquired = card
    elif kind == 'HIRE' and card.abbr == 'GrLr':
        acquired = card

    def happen(name, player, **kwargs):
        if name == 'replaced card' and player is actor:
            old = kwargs['old_card']
            while old is not None:
                replacements.add(old)
                old = old.covered_by
        return original_happen(name, player, **kwargs)

    def choose(prompt, options, _undo):
        nonlocal choices_used, growth_chosen
        if growth and not growth_chosen and prompt == GROWTH_PROMPT:
            growth_chosen = True
            chosen = next((option for option in options if str(option) == str(move)), None)
            if chosen is None:
                raise PreviewUnavailable('Growth choice changed')
            return chosen
        if len(options) == 1:
            return options[0]
        if choices_used == len(path):
            raise BranchRequired(len(options))
        choice = options[path[choices_used]]
        if str(choice) == 'UNDO':
            raise PreviewUnavailable('Undo')
        choices_used += 1
        return choice

    clone.events.happen = happen
    clone.move_getter = choose
    if growth:
        actor.growth()
    else:
        actor.take_action(move)
    completed = {owned for player in clone.players for owned in player.completed_cards()}
    if acquired is not None:
        before[acquired] = actor.name
        if kind == 'HIRE' and acquired in actor.wonders_under_construction:
            completed.add(acquired)
    return {(owner, target.abbr) for target, owner in before.items()
            if target not in completed and target not in replacements}


def guaranteed_losses(match, action, *, growth=False):
    from nations.exceptions import InvalidMove

    queue = [()]
    shared = None
    for _ in range(PREVIEW_LIMIT):
        if not queue:
            return shared or set()
        path = queue.pop()
        try:
            losses = preview(match, action, path, growth=growth)
        except BranchRequired as branch:
            queue.extend(path + (index,) for index in reversed(range(branch.args[0])))
        except (InvalidMove, PreviewUnavailable):
            return set()
        else:
            shared = losses if shared is None else shared & losses
            if not shared:
                return set()
    return set() if queue else shared or set()


def removal_forecasts(match, options, *, growth=False):
    active = {card.abbr for player in match.players for card in player.completed_cards() if card.abbr in LOSS_CARDS}
    forecasts = {}
    for action in options:
        if growth:
            if not active or '[Worker]' not in str(action):
                continue
        elif not hasattr(action, 'action_type') or not candidate(action, active):
            continue
        losses = guaranteed_losses(match, action, growth=growth)
        if losses:
            forecasts[str(action)] = losses
    return forecasts
