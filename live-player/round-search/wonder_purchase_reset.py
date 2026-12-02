"""Remove direct card identity from curated wonder purchase candidates."""

from encoding import token
from era_one_wonders import WONDERS
from later_wonders import CARDS


CURATED_WONDERS = WONDERS | CARDS


def purchase_cards(state):
    market = state.get('progress_board', {})
    return {move: market[move[4:]] for move in map(str, state.get('next_move_options', ()))
            if move.startswith('Buy P') and market.get(move[4:]) in CURATED_WONDERS}


def reset_purchase_logits(encoder, model, state):
    encoded, moves = encoder.encode(state)
    purchases = purchase_cards(state)
    ability_end = -encoder.extra_mixed_action_size
    ability_start = ability_end - len(encoder.ability_ids)
    for row, move in enumerate(moves):
        card = purchases.get(move)
        if card is None:
            continue
        encoded['an'][row, ability_start:ability_end] = 0
        if encoder.uses_card_identity(card):
            # These are the two card tokens appended by Encoder.action.
            identity = [token(f'card/{card}'), token(f'buy/card/{card}')]
            if encoded['at'][row, 4:6].tolist() != identity:
                raise ValueError('Unexpected purchase action token layout')
            encoded['at'][row, 4:6] = 0
    return dict(zip(moves, model.logits(encoded).tolist(), strict=True))
