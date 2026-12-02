"""Verify live search and the Synagogue placement on an archived public position."""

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
        assert result['counts']['new_settled_lines'] == 8, result['counts']
        assert result['move'] == 'Buy P12' and result['plan'][0]['move'] == 'BM2', result['move']
        assert not result['counts'].get('reused_settled_lines'), result['counts']
        print('Curated search smoke passed: 8 lines, uncached, Synagogue in BM2')
    finally:
        engine.fallback.stdin.close()
        engine.fallback.wait(timeout=5)


if __name__ == '__main__':
    main()
