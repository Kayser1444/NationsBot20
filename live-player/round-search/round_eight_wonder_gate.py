"""An optimistic upper bound on architects for a new round-eight project."""


EVENT_FREE_HIRES = {'An_GE': 2, 'ME_PI': 1}


def architect_supply(match, actor):
    owned = {card.abbr: card for card in actor.completed_cards()}
    visible = [card for row in match.progress_board for card in row if card is not None]
    supply = match.architects + sum(card.private_architects_available for card in owned.values())
    # Advisors can be acquired alongside the project. Starting another wonder replaces it.
    supply += sum(card.private_architects for card in visible if card.is_advisor())
    supply += 3 * sum(card.abbr == 'LeVt' for card in visible)
    supply += EVENT_FREE_HIRES.get(match.event.abbr, 0)

    if {'K_S', 'K_S_Nerf'} & owned.keys():
        supply += (1 if match.korea_nerf else 2) * sum(card.is_golden_age() for card in visible)
    qin = owned.get('C_QD')
    if qin is not None:
        supply += max(0, 3 - qin.markers)
    elif match.turmoil and any(card.abbr == 'C_QD' for card in actor.dynasty_cards()):
        supply += 3
    return supply


def blocked_wonder_purchases(match, options):
    if match.round_number != 8:
        return set()
    purchases = [action for action in options if getattr(getattr(action, 'action_type', None), 'name', None) == 'BUY'
                 and action.card.is_wonder()]
    if not purchases:
        return set()
    supply = architect_supply(match, match.current_player)
    return {str(action) for action in purchases if len(action.card.stage_costs) > supply}
