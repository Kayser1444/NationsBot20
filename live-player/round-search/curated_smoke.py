"""Verify opponent reply coverage and same-turn handoff on an archived public position."""

import gzip
import json

from runtime import ROOT, Runtime


def main():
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
    finally:
        engine.fallback.stdin.close()
        engine.fallback.wait(timeout=5)


if __name__ == '__main__':
    main()
