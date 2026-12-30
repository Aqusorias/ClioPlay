# Made by studio.py: applies your changes when the project generates its files.
import json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

def data():
    path = ROOT / 'studio/overrides.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

def apply(g):
    name = Path(g['__file__']).stem
    if name == 'build_vehicle_icon':
        original, masks = g['arrow'], g['masks']
        state = {}          # read your shape once: arrow() runs millions of times
        def arrow(x, y, scale=1):
            grid = state.get('grid')
            if not grid:
                return original(x, y, scale)
            col, row = int((x / scale + 14) // 1), int((y / scale + 14) // 1)
            return 0 <= col < 28 and 0 <= row < 28 and grid[row][col] == '1'
        def new_masks():
            state['grid'] = data().get('icons', {}).get('car')
            try:
                return masks()
            finally:
                state.clear()
        g['arrow'], g['masks'] = arrow, new_masks
    elif name == 'build_splash_icon':
        original = g['masks']
        def masks():
            outer, mark = original()
            grid = data().get('icons', {}).get('logo')
            if grid:
                mark = [a if grid[i // 52][i % 52] == '1' else 0 for i, a in enumerate(outer)]
            return outer, mark
        g['masks'] = masks
    elif name == 'build_poi_icons':
        original, main = g['symbol'], g['main']
        state = {}
        def symbol(kind, x, y):
            grid = state.get(('fuel', 'parking', 'hospital')[kind])
            return grid[int(y)][int(x)] == '1' if grid else original(kind, x, y)
        def new_main():
            state.update(data().get('icons', {}))
            try:
                main()
            finally:
                state.clear()
        g['symbol'], g['main'] = symbol, new_main
    elif name == 'build_translations':
        load, main = g['load'], g['main']
        def new_load():
            result = load()
            for code, changes in data().get('text', {}).items():
                if code != 'en' and code in result['languages']:
                    for key, value in changes.items():
                        if key in result['strings']:
                            result['strings'][key][result['languages'].index(code) - 1] = value
            return result
        def new_main():
            main()
            english = data().get('text', {}).get('en', {})
            if not english:
                return
            lit = lambda s: json.dumps(s, ensure_ascii=False)
            extra = ''.join(f' if(streq(s,{lit(k)}))return {lit(v)};' for k, v in english.items())
            path = ROOT / 'clio843/src/ui_translations.h'
            marker = 'if(!s||pref.language<1||'
            path.write_text(path.read_text().replace(marker, 'if(s&&pref.language==0){' + extra + '}' + marker, 1))
        g['load'], g['main'] = new_load, new_main
