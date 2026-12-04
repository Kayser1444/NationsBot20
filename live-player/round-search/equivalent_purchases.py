"""Alias market purchases with the same game effects at a search prompt."""

from nations.progress_cards import Battle, Building, GoldenAge, all_progress_cards


def purchase_effect(card):
    if issubclass(card, Battle):
        base = Battle
        allowed = {'abbr', 'name', 'age'}
        effect = ('battle',)
    elif issubclass(card, GoldenAge) and not card.offers_special_action:
        base = GoldenAge
        allowed = {'abbr', 'name', 'age', 'offers_books', 'offers_stone'}
        effect = ('golden_age', card.age, card.offers_books, card.offers_stone)
    elif issubclass(card, Building):
        base = Building
        allowed = {'abbr', 'name', 'age', 'deployment_cost', 'worker_points',
                   'max_workers', 'production_per_worker'}
        effect = ('building', card.age, card.deployment_cost, card.worker_points, card.max_workers,
                  tuple(sorted(card.production_per_worker.state().items())))
    else:
        return None

    for ancestor in card.__mro__[:card.__mro__.index(base)]:
        if any(not name.startswith('__') and name not in allowed for name in vars(ancestor)):
            return None
    return effect


PURCHASE_EFFECTS = {card.abbr: effect for card in all_progress_cards
                    if (effect := purchase_effect(card)) is not None}


def equivalent_purchase_aliases(state, ranked_moves):
    """Keep the highest-ranked eligible purchase as each group's representative."""
    market = state['progress_board']
    if len(market) < 2:
        return {}
    marked = {card for player in state['players'].values()
              for card in player.get('cards', {}).get('Et_AK', {}).get('marked', ())}
    aliases = {}
    representatives = {}
    for row in ranked_moves:
        move = row['move']
        if not move.startswith('Buy P'):
            continue
        slot = move[4:]
        card = market.get(slot)
        effect = PURCHASE_EFFECTS.get(card)
        if effect is None or card in marked:
            continue
        key = (slot[1], effect)
        representative = representatives.setdefault(key, move)
        if move != representative:
            aliases[move] = representative
    return aliases
