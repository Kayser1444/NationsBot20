"""Verify opponent reply coverage and same-turn handoff on an archived public position."""

import gzip
import json

from runtime import ROOT, Runtime
from wonder_encoding import preserve_varanasi


def main():
    position = {'next_move_player': 'India', 'next_move_choice': 'Place natural wonder where?',
                'next_move_options': ('W1', 'W2', 'W3'), 'players': {'India': {'slots': {'W1': 'I_Vrn'}}}}
    assert preserve_varanasi(position, {'W3': 'W2'}) == {'W1': 'W2', 'W3': 'W2'}
    assert preserve_varanasi({**position, 'next_move_choice': 'Place wonder where?'}, {}) == {'W1': 'W2'}
    assert preserve_varanasi({**position, 'next_move_options': ('W1',)}, {}) == {}
    uppsala = {**position, 'players': {'India': {'slots': {'W1': 'Vk_OlUp'}}}}
    assert preserve_varanasi(uppsala, {'W3': 'W2'}) == {'W3': 'W2'}
    with gzip.open(ROOT / 'curated-smoke.json.gz', 'rt', encoding='utf-8') as stream:
        request = json.load(stream)
    engine = Runtime()
    try:
        result = engine.select(request)
        assert result.get('trusted') and result.get('compared'), result
        counts = result['counts']
        assert counts['new_settled_lines'] == 8 and counts['counterplay_plans_two'] >= 3, counts
        assert counts['counterplay_plans_three'] >= 1, counts
        assert not counts.get('reused_settled_lines'), counts
        assert result['move'] == 'Turmoil', result
        assert [step['move'] for step in result['plan']] == ['Play "New Kingdom"', 'Confirm'], result
        print('Fixed counterplay smoke passed: eight lines, multiple opponent replies, full handoff')
        with gzip.open(ROOT / 'pillar-smoke.json.gz', 'rt', encoding='utf-8') as stream:
            pillar = json.load(stream)
        result = engine.select(pillar)
        counts = result['counts']
        assert result.get('trusted') and result.get('compared') and result['move'] == 'Buy P21', result
        assert [step['move'] for step in result['plan']] == ['3 [Stone]', 'Confirm'], result
        assert counts['duplicate_settlements'] >= 1 and counts['duplicate_reply_revisits'] == 1, counts
        assert counts['settled_lines'] <= 8 and counts['attempted_lines'] <= 12, counts
        print('Pillar replay smoke passed: Thermopylae, Varanasi protected, duplicate reply revisited')
    finally:
        engine.fallback.stdin.close()
        engine.fallback.wait(timeout=5)


if __name__ == '__main__':
    main()
