#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow", "tkinterdnd2"]
# ///
"""ClioPlay studio: place pictures on the car's screens and install them.

Put next to preview.py in src/tools/ and run:   uv run src/tools/studio.py
"""
import argparse
import getpass
import hashlib
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import preview

try:
    from PIL import Image, ImageOps
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    sys.exit('Start it like this, so the needed packages are installed:\n  uv run src/tools/studio.py')

ROOT, WORK = preview.ROOT, preview.WORK
SRC = ROOT / 'clio843/src'
HEADER = SRC / 'studio_stickers.h'
STORE = ROOT / 'studio'
W, H, SIZE = 480, 272, 480 * 272 * 3
PPM = b'P6 480 272 255\n'
PLACES = {'Startup screen': 1, 'Car screen': 2, 'Both': 3}


# ---------- code generation ----------
OVERRIDES = STORE / 'overrides.json'
EFFECTS = {'None': 0, 'Wipe down': 1, 'Wipe right': 2, 'Dissolve': 3}
# name: (label, file, pattern around the number, lowest, highest)
TIMINGS = {
    'sweep': ('Startup sweep (ms)', SRC / 'boot_art.h', r'(SPL_SWEEP_MS=)(\d+)', 200, 1500),
    'step': ('Startup frame time (ms, lower = smoother)', SRC / 'boot_art.h', r'(SPL_STEP_MS=)(\d+)', 20, 100),
    'fade': ('Fade from startup to map (ms)', SRC / 'boot_transition.h', r'(BOOT_FADE_MS=)(\d+)', 0, 1000),
    'notice': ('Pop-up message stays (ms)', SRC / 'clio040.c', r'(#define NOTICE_MS )(\d+)', 500, 6000),
    'track': ('New song message stays (ms)', SRC / 'clio040.c', r'(BT_TRACK_MS=)(\d+)', 1000, 10000),
    'road': ('Road name stays (ms)', SRC / 'hud.h', r'(HUD_ROAD_NAME_MS=)(\d+)', 1000, 10000),
}
TITLE = r'(const char\*title=")((?:[^"\\]|\\.)*)(",\*p=title;)'
# name: (label, grid size)
ICONS = {'car': ('Car pointer on the map', 28), 'logo': ('Startup logo symbol', 52),
         'fuel': ('Fuel station icon', 16), 'parking': ('Parking icon', 16), 'hospital': ('Hospital icon', 16)}
HOOKED = ('build_translations', 'build_vehicle_icon', 'build_splash_icon', 'build_poi_icons')
HOOK_LINE = 'import studio_hook; studio_hook.apply(globals())  # added by ClioPlay studio\n'

HOOK = r"""# Made by studio.py: applies your changes when the project generates its files.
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
"""


def install_hooks():
    tools = ROOT / 'tools'
    (tools / 'studio_hook.py').write_text(HOOK)
    for name in HOOKED:
        path = tools / f'{name}.py'
        text = path.read_text()
        if 'studio_hook.apply' not in text:
            marker = "if __name__=='__main__':" if "if __name__=='__main__':" in text else "if __name__ == '__main__':"
            if marker not in text:
                raise ValueError(f'{name}.py has changed, so the studio cannot hook into it.')
            path.write_text(text.replace(marker, HOOK_LINE + marker, 1))


def default_grid(name):
    """The project's own shape, sampled once per grid cell."""
    sys.path.insert(0, str(ROOT / 'tools'))
    import importlib

    import build_poi_icons
    import build_splash_icon
    import build_vehicle_icon
    saved = OVERRIDES.read_text() if OVERRIDES.exists() else None
    OVERRIDES.write_text('{}')
    try:
        size = ICONS[name][1]
        if name == 'car':
            cell = lambda x, y: build_vehicle_icon.arrow(x - 13.5, y - 13.5)
        elif name == 'logo':
            mark = build_splash_icon.masks()[1]
            cell = lambda x, y: mark[y * 52 + x] >= 32
        else:
            kind = ('fuel', 'parking', 'hospital').index(name)
            cell = lambda x, y: build_poi_icons.symbol(kind, x + .5, y + .5)
        return [''.join('1' if cell(x, y) else '0' for x in range(size)) for y in range(size)]
    finally:
        if saved is None:
            OVERRIDES.unlink()
        else:
            OVERRIDES.write_text(saved)


def grid_from_image(path, size):
    image = ImageOps.exif_transpose(Image.open(path)).convert('RGBA')
    image = ImageOps.pad(image, (size, size), Image.LANCZOS, color=(0, 0, 0, 0))
    alpha = image.getchannel('A')
    if alpha.getextrema()[0] < 128:          # transparent picture: use its outline
        inside = lambda x, y: alpha.getpixel((x, y)) >= 128
    else:                                    # solid picture: use what differs from the corner
        grey = image.convert('L')
        corner = grey.getpixel((0, 0))
        inside = lambda x, y: abs(grey.getpixel((x, y)) - corner) > 60
    return [''.join('1' if inside(x, y) else '0' for x in range(size)) for y in range(size)]


def read_value(path, pattern):
    match = re.search(pattern, path.read_text())
    return match.group(2) if match else None


def write_value(path, pattern, value):
    text = path.read_text()
    new = re.sub(pattern, lambda m: m.group(1) + str(value) + (m.group(3) if m.lastindex > 2 else ''), text, count=1)
    if new != text:
        path.write_text(new)


def device_pixels(image):
    """Return (image as the 16-bit screen shows it, list of RGB565 values)."""
    shown, values = [], []
    for r, g, b, a in image.getdata():
        if a < 128:
            shown.append((0, 0, 0, 0))
            values.append(1)          # 1 means see-through
            continue
        v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
        v = 0 if v == 1 else v
        values.append(v)
        shown.append(((v >> 11) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31, 255))
    out = Image.new('RGBA', image.size)
    out.putdata(shown)
    return out, values


def scaled(sticker):
    image = ImageOps.exif_transpose(Image.open(STORE / sticker['file'])).convert('RGBA')
    image = ImageOps.contain(image, (sticker['size'], sticker['size']), Image.LANCZOS)
    return device_pixels(image)


def write_header(stickers, cache):
    text = '/* Made by tools/studio.py. */\n#ifndef STUDIO_STICKERS_H\n#define STUDIO_STICKERS_H\n'
    calls = ''
    for i, s in enumerate(stickers):
        image, values = cache[i]
        w, h = image.size
        text += f'static const u16 studio_p{i}[]={{{",".join(map(str, values))}}};\n'
        calls += f' studio_blit(where&{s["where"]},{s["x"]},{s["y"]},{w},{h},studio_p{i},{s.get("effect",0)},q);\n'
    text += '''static inline void studio_blit(int on,int left,int top,int w,int h,const u16*p,int effect,int q){
 if(!on)return;
 for(int y=0;y<h;y++)for(int x=0;x<w;x++){
  if(effect==1&&y*256>=h*q)continue;
  if(effect==2&&x*256>=w*q)continue;
  if(effect==3&&((x*97+y*57)&255)>=q)continue;
  if(p[y*w+x]!=1)px(left+x,top+y,p[y*w+x]);
 }
}
static inline void studio_draw(int where,int q){
#ifdef HOST_TEST
 (void)where;(void)q;   /* the studio draws these itself, so you can drag them */
#else
''' + calls + ''' (void)where;(void)q;
#endif
}
#endif
'''
    if not HEADER.exists() or HEADER.read_text() != text:
        HEADER.write_text(text)


def patched_boot_art(text):
    # Remove the picture code from the earlier scripts.
    text = re.sub(r' for\(int y=0;y<SPL_PHOTO;y\+\+\).*?\n \}\n', '', text, flags=re.S)
    text = text.replace('#include "splash_photo.h"\n', '')
    if 'studio_stickers.h' in text:
        return text.replace('studio_draw(1);', 'studio_draw(1,q);')
    head = 'static void spl_indicator(int id,int night,int q){'
    after = 'static void spl_background(int night){'
    if head not in text or after not in text or '#include "splash_icon.h"\n' not in text:
        raise ValueError('boot_art.h has changed, so the studio cannot add its code.')
    text = text.replace('#include "splash_icon.h"\n', '#include "splash_icon.h"\n#include "studio_stickers.h"\n', 1)
    text = text.replace(head, 'static void spl_indicator_art(int id,int night,int q){', 1)
    wrapper = 'static void spl_indicator(int id,int night,int q){\n spl_indicator_art(id,night,q);\n studio_draw(1,q);\n}\n'
    return text.replace(after, wrapper + after, 1)


def patched_renderer(text):
    if 'studio_draw(2' in text:
        return text.replace('studio_draw(2);', 'studio_draw(2,256);')
    head = 'static int frame_fb_present(int full,const u8*rows,int camera){\n'
    if head not in text:
        raise ValueError('frame_renderer.h has changed, so the studio cannot add its code.')
    return text.replace(head, head + ' studio_draw(2,256);\n', 1)


def patch_code():
    changes = [(SRC / 'boot_art.h', patched_boot_art), (SRC / 'frame_renderer.h', patched_renderer)]
    new = [(path, change(path.read_text())) for path, change in changes]  # check both first
    for path, text in new:
        if path.read_text() != text:
            path.write_text(text)


def stamp():
    digest = hashlib.sha256()
    for folder in ('clio843/src', 'locales', 'tools', 'prototype'):
        for path in sorted((ROOT / folder).rglob('*')):
            if (path.suffix in ('.c', '.cc', '.h', '.py', '.json') and 'vendor' not in path.parts
                    and path != HEADER and path.name not in ('studio.py', 'studio_hook.py')):
                content = path.read_bytes()
                if not (path.suffix == '.h' and b'enerated' in content[:200]):   # build output
                    digest.update(content)
    if OVERRIDES.exists():
        digest.update(OVERRIDES.read_bytes())
    return digest.hexdigest()


def find_card():
    for ttn in Path('/run/media', getpass.getuser()).glob('*/ttn'):
        return ttn.parent


# ---------- the window ----------
class Studio:
    KEYS = [('◀ Widget', 1, 'q'), ('Widget ▶', 14, 'e'), ('MENU', 68, 'm'), ('BACK', 13, 'Escape'),
            ('MAP', 67, 'n'), ('←', 105, 'Left'), ('↑', 103, 'Up'), ('↓', 108, 'Down'), ('→', 106, 'Right'),
            ('OK', 28, 'Return'), ('Day/Night', 300, 'x'), ('Drive', 301, 'd'), ('Call', 308, 'c'),
            ('Source', 310, 'a'), ('Weather', 309, 'w')]

    def __init__(self, fresh):
        self.fresh, self.proc, self.seen, self.building = fresh, None, None, False
        self.messages = queue.Queue()
        self.latest = None                    # newest frame from the car program
        self.splash, self.started = [], 0.0
        self.selected, self.grab, self.dirty = None, None, True
        self.history, self.future, self.shown_at = [], [], 0
        STORE.mkdir(exist_ok=True)
        config = STORE / 'stickers.json'
        self.stickers = json.loads(config.read_text()) if config.exists() else []
        self.cache = [scaled(s) for s in self.stickers]
        write_header(self.stickers, self.cache)
        patch_code()
        install_hooks()
        saved = json.loads(OVERRIDES.read_text()) if OVERRIDES.exists() else {}
        self.data = {'text': saved.get('text', {}), 'icons': saved.get('icons', {}),
                     'title': saved.get('title') or read_value(SRC / 'boot_art.h', TITLE),
                     'timing': saved.get('timing', {}), 'defaults': saved.get('defaults') or
                     {**{k: int(read_value(t[1], t[2])) for k, t in TIMINGS.items() if read_value(t[1], t[2])},
                      'title': read_value(SRC / 'boot_art.h', TITLE)}}
        self.languages = json.loads((ROOT / 'locales/ui.json').read_text(encoding='utf-8'))
        self.write_data()

        self.win = TkinterDnD.Tk()
        self.win.title('ClioPlay studio')
        top = tk.Frame(self.win)
        top.pack(fill='x')
        self.mode = tk.IntVar(value=1)
        for text, value in (('Startup screen', 1), ('Car screen', 2)):
            tk.Radiobutton(top, text=text, value=value, variable=self.mode, indicatoron=False, padx=14, pady=4,
                           command=self.change_mode).pack(side='left', padx=2)
        tk.Button(top, text='▶ Play startup', command=self.play).pack(side='left', padx=10)
        tk.Button(top, text='INSTALL ON CAR', bg='#1b7f3a', fg='white', command=self.install).pack(side='right', padx=4)

        body = tk.Frame(self.win)
        body.pack(fill='both')
        left = tk.Frame(body)
        left.pack(side='left', anchor='n')
        self.zoom = 2 if self.win.winfo_screenwidth() >= 1450 else 1
        self.canvas = tk.Canvas(left, width=W * self.zoom, height=H * self.zoom, bg='black', highlightthickness=0)
        self.canvas.pack()
        self.tabs = ttk.Notebook(body, width=430, height=560)
        self.tabs.pack(side='left', fill='both', padx=6)
        self.picture_item = self.canvas.create_image(0, 0, anchor='nw')
        self.box = self.canvas.create_rectangle(0, 0, 0, 0, outline='#ffcc00', width=2, state='hidden')
        self.canvas.bind('<Button-1>', self.click)
        self.canvas.bind('<B1-Motion>', self.drag)
        self.canvas.bind('<ButtonRelease-1>', self.release)
        self.canvas.bind('<Button-4>', lambda e: self.resize(4))
        self.canvas.bind('<Button-5>', lambda e: self.resize(-4))
        self.canvas.bind('<MouseWheel>', lambda e: self.resize(4 if e.delta > 0 else -4))
        self.canvas.drop_target_register(DND_FILES)
        self.canvas.dnd_bind('<<Drop>>', lambda e: [self.add(p) for p in self.win.tk.splitlist(e.data)])
        self.tabs.drop_target_register(DND_FILES)
        self.tabs.dnd_bind('<<Drop>>', self.drop_on_tabs)

        self.banner = tk.Label(left, fg='white', pady=4, font=('TkDefaultFont', 12, 'bold'))
        self.banner.pack(fill='x')
        self.bar = ttk.Progressbar(left, maximum=100)
        self.bar.pack(fill='x')
        self.pictures_tab()
        self.text_tab()
        self.icons_tab()
        self.animation_tab()
        tk.Button(top, text='↶ Undo', command=self.undo).pack(side='left', padx=2)
        tk.Button(top, text='↷ Redo', command=self.redo).pack(side='left')
        self.win.bind('<Control-z>', lambda e: self.undo())
        self.win.bind('<Control-y>', lambda e: self.redo())
        keys = tk.Frame(left)
        keys.pack()
        for i, (label, code, key) in enumerate(self.KEYS):
            tk.Button(keys, text=f'{label} ({key})', width=13 if self.zoom == 2 else 9,
                      command=lambda c=code: self.press(c)).grid(row=i // 5, column=i % 5)
            self.win.bind(f'<{key}>' if len(key) > 1 else key, lambda e, c=code: self.typing(e) or self.press(c))
        self.win.bind('<Delete>', lambda e: self.typing(e) or self.delete())
        self.errors = tk.Text(self.win, height=8, fg='#a00000', wrap='word')
        self.win.protocol('WM_DELETE_WINDOW', self.close)
        self.tick()
        self.watch()

    def say(self, text, colour):
        self.banner.config(text=text, bg=colour)
        print(text, flush=True)

    def fail(self, error):
        self.say('✘ Failed, see below', '#b00020')
        print(error)
        self.errors.delete('1.0', 'end')
        self.errors.insert('1.0', error)
        self.errors.pack(fill='x')

    # ----- tabs -----
    def pictures_tab(self):
        tab = tk.Frame(self.tabs, padx=8, pady=8)
        self.tabs.add(tab, text='Pictures')
        tk.Label(tab, justify='left', text='Drop a file on the screen, or add one here.\nDrag to move, mouse wheel to resize.').pack(anchor='w')
        tk.Button(tab, text='Add picture...', command=self.choose).pack(fill='x', pady=4)
        row = tk.Frame(tab)
        row.pack(fill='x')
        for text, action in (('Smaller', lambda: self.resize(-4)), ('Bigger', lambda: self.resize(4)),
                             ('Center', self.center), ('To front', self.to_front), ('Delete', self.delete)):
            tk.Button(row, text=text, command=action).pack(side='left', expand=True, fill='x')
        tk.Label(tab, text='Show on').pack(anchor='w', pady=(10, 0))
        self.where = ttk.Combobox(tab, values=list(PLACES), state='readonly')
        self.where.pack(fill='x')
        self.where.bind('<<ComboboxSelected>>', self.set_where)
        tk.Label(tab, text='Appears on startup with').pack(anchor='w', pady=(10, 0))
        self.effect = ttk.Combobox(tab, values=list(EFFECTS), state='readonly')
        self.effect.pack(fill='x')
        self.effect.bind('<<ComboboxSelected>>', self.set_effect)

    def text_tab(self):
        tab = tk.Frame(self.tabs, padx=8, pady=8)
        self.tabs.add(tab, text='Text')
        tk.Label(tab, text='Big name on the startup screen').pack(anchor='w')
        row = tk.Frame(tab)
        row.pack(fill='x')
        self.title = tk.Entry(row)
        self.title.insert(0, self.data['title'])
        self.title.pack(side='left', fill='x', expand=True)
        self.title.bind('<Return>', lambda e: self.set_title())
        tk.Button(row, text='Apply', command=self.set_title).pack(side='left')
        ttk.Separator(tab).pack(fill='x', pady=8)
        self.codes = self.languages['languages']
        self.language = ttk.Combobox(tab, state='readonly', values=[self.languages['language_names'][c] for c in self.codes])
        self.language.current(0)
        self.language.pack(fill='x')
        tk.Label(tab, text='Search all text (pick the language your car uses)').pack(anchor='w')
        self.search = tk.StringVar()
        tk.Entry(tab, textvariable=self.search).pack(fill='x')
        self.tree = ttk.Treeview(tab, columns=('now',), height=12)
        self.tree.heading('#0', text='Original')
        self.tree.heading('now', text='Shown in car')
        self.tree.pack(fill='both', expand=True, pady=4)
        self.value = tk.Entry(tab)
        self.value.pack(fill='x')
        self.value.bind('<Return>', lambda e: self.set_text())
        row = tk.Frame(tab)
        row.pack(fill='x')
        tk.Button(row, text='Change text', command=self.set_text).pack(side='left', expand=True, fill='x')
        tk.Button(row, text='Back to original', command=lambda: self.set_text(reset=True)).pack(side='left', expand=True, fill='x')
        self.tree.bind('<<TreeviewSelect>>', self.pick_text)
        self.language.bind('<<ComboboxSelected>>', lambda e: self.fill_tree())
        self.search.trace_add('write', lambda *a: self.fill_tree())
        self.fill_tree()

    def current_text(self, key):
        code = self.codes[self.language.current()]
        changed = self.data['text'].get(code, {}).get(key)
        if changed is not None or code == 'en':
            return changed if changed is not None else key
        if code in ('fr', 'es'):
            return self.languages['strings'][key][('fr', 'es').index(code)]
        return json.loads((ROOT / f'locales/{code}.json').read_text(encoding='utf-8'))[key]

    def fill_tree(self):
        wanted = self.search.get().lower()
        self.tree.delete(*self.tree.get_children())
        self.keys_shown = []
        for key in self.languages['strings']:
            now = self.current_text(key)
            if wanted in key.lower() or wanted in now.lower():
                self.tree.insert('', 'end', iid=str(len(self.keys_shown)), text=key, values=(now,))
                self.keys_shown.append(key)

    def pick_text(self, _=None):
        chosen = self.tree.selection()
        if chosen:
            self.picked = self.keys_shown[int(chosen[0])]
            self.value.delete(0, 'end')
            self.value.insert(0, self.current_text(self.picked))

    def set_text(self, reset=False):
        key = getattr(self, 'picked', None)
        if key is None:
            return
        new = self.value.get()
        if key.endswith(' ') and not new.endswith(' '):
            new += ' '
        if not reset and (not new.strip() or len(new.encode()) >= 190):
            messagebox.showinfo('Text', 'The text must not be empty or very long.')
            return
        self.remember()
        changes = self.data['text'].setdefault(self.codes[self.language.current()], {})
        if reset:
            changes.pop(key, None)
        else:
            changes[key] = new
        self.write_data()
        self.fill_tree()

    def set_title(self):
        new = self.title.get().strip()
        if not new or len(new) > 18 or '"' in new or '\\' in new:
            messagebox.showinfo('Name', 'Use 1 to 18 characters, without quotes or backslashes.')
            return
        self.remember()
        self.data['title'] = new
        self.write_data()

    def icons_tab(self):
        tab = tk.Frame(self.tabs, padx=8, pady=8)
        self.tabs.add(tab, text='Icons')
        self.icon = ttk.Combobox(tab, state='readonly', values=[v[0] for v in ICONS.values()])
        self.icon.current(0)
        self.icon.pack(fill='x')
        self.icon.bind('<<ComboboxSelected>>', lambda e: self.load_icon())
        tk.Label(tab, text='Left mouse paints, right mouse erases. Colours come from the car theme.',
                 wraplength=400).pack(pady=4)
        self.paint = tk.Canvas(tab, width=416, height=416, bg='#222', highlightthickness=0)
        self.paint.pack()
        for press, move, release, value in (('<Button-1>', '<B1-Motion>', '<ButtonRelease-1>', '1'),
                                            ('<Button-3>', '<B3-Motion>', '<ButtonRelease-3>', '0')):
            self.paint.bind(press, lambda e, v=value: (self.remember(), self.dab(e, v)))
            self.paint.bind(move, lambda e, v=value: self.dab(e, v))
            self.paint.bind(release, lambda e: self.write_data())
        row = tk.Frame(tab)
        row.pack(fill='x', pady=6)
        tk.Button(row, text='Use a picture as shape...', command=self.icon_from_file).pack(side='left', expand=True, fill='x')
        tk.Button(row, text='Original icon', command=self.reset_icon).pack(side='left', expand=True, fill='x')
        self.load_icon()

    def icon_name(self):
        return list(ICONS)[self.icon.current()]

    def load_icon(self):
        name = self.icon_name()
        size = ICONS[name][1]
        rows = self.data['icons'].get(name) or default_grid(name)
        self.grid_rows = [list(r) for r in rows]
        cell = 416 // size
        self.paint.delete('all')
        self.cells = [[self.paint.create_rectangle(x * cell, y * cell, (x + 1) * cell, (y + 1) * cell, outline='#444',
                       fill='#ff9a2e' if self.grid_rows[y][x] == '1' else '#222') for x in range(size)] for y in range(size)]

    def dab(self, event, value):
        size = len(self.grid_rows)
        x, y = event.x // (416 // size), event.y // (416 // size)
        if 0 <= x < size and 0 <= y < size:
            self.grid_rows[y][x] = value
            self.paint.itemconfig(self.cells[y][x], fill='#ff9a2e' if value == '1' else '#222')
            self.data['icons'][self.icon_name()] = [''.join(r) for r in self.grid_rows]

    def icon_from_file(self):
        path = filedialog.askopenfilename(title='Choose a simple picture or a transparent PNG')
        if path:
            self.use_icon_file(path)

    def use_icon_file(self, path):
        try:
            grid = grid_from_image(path, ICONS[self.icon_name()][1])
        except Exception as error:
            self.fail(f'Could not use that file: {error}')
            return
        self.remember()
        self.data['icons'][self.icon_name()] = grid
        self.write_data()
        self.load_icon()

    def reset_icon(self):
        self.remember()
        self.data['icons'].pop(self.icon_name(), None)
        self.write_data()
        self.load_icon()

    def animation_tab(self):
        tab = tk.Frame(self.tabs, padx=8, pady=8)
        self.tabs.add(tab, text='Animation')
        self.sliders = {}
        for name, (label, path, pattern, low, high) in TIMINGS.items():
            if name not in self.data['defaults']:
                continue
            tk.Label(tab, text=label).pack(anchor='w')
            slider = tk.Scale(tab, from_=low, to=high, resolution=10 if high <= 1500 else 100, orient='horizontal')
            slider.set(self.data['timing'].get(name, self.data['defaults'][name]))
            slider.pack(fill='x')
            slider.bind('<ButtonRelease-1>', lambda e, n=name: self.set_timing(n))
            self.sliders[name] = slider
        tk.Button(tab, text='Original timings', command=self.reset_timing).pack(fill='x', pady=8)
        tk.Label(tab, wraplength=400, justify='left',
                 text='Press "Play startup" to watch. The car may cut the startup sweep short if the map is ready.').pack()

    def set_timing(self, name):
        value = self.sliders[name].get()
        if value != self.data['timing'].get(name, self.data['defaults'][name]):
            self.remember()
            self.data['timing'][name] = value
            self.write_data()

    def reset_timing(self):
        self.remember()
        self.data['timing'] = {}
        self.write_data()
        self.refresh_widgets()

    # ----- saving and undo -----
    def write_data(self):
        """Save the project and put the values into the source files."""
        data = self.data
        timing = {k: data['timing'].get(k, v) for k, v in data['defaults'].items() if k in TIMINGS}
        if 'sweep' in timing:   # the sweep must end exactly on a frame
            timing['sweep'] = max(1, round(timing['sweep'] / timing['step'])) * timing['step']
        for name, value in timing.items():
            write_value(TIMINGS[name][1], TIMINGS[name][2], value)
        write_value(SRC / 'boot_art.h', TITLE, data['title'])
        text = json.dumps(data, indent=1, ensure_ascii=False)
        if not OVERRIDES.exists() or OVERRIDES.read_text() != text:
            OVERRIDES.write_text(text)

    def snapshot(self):
        return json.dumps([self.data, self.stickers])

    def remember(self):
        state = self.snapshot()
        if not self.history or self.history[-1] != state:
            self.history = (self.history + [state])[-100:]
        self.future.clear()

    def restore(self, source, target):
        if not source:
            return
        target.append(self.snapshot())
        self.data, self.stickers = json.loads(source.pop())
        self.cache = [scaled(s) for s in self.stickers]
        self.selected = None
        self.save()
        self.write_data()
        self.refresh_widgets()

    def undo(self):
        self.restore(self.history, self.future)

    def redo(self):
        self.restore(self.future, self.history)

    def refresh_widgets(self):
        self.title.delete(0, 'end')
        self.title.insert(0, self.data['title'])
        for name, slider in self.sliders.items():
            slider.set(self.data['timing'].get(name, self.data['defaults'][name]))
        self.fill_tree()
        self.load_icon()

    def typing(self, event):
        return isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox))

    def to_front(self):
        if self.selected is not None:
            self.remember()
            self.stickers.append(self.stickers.pop(self.selected))
            self.cache.append(self.cache.pop(self.selected))
            self.selected = len(self.stickers) - 1
            self.save()

    def set_effect(self, _=None):
        if self.selected is not None:
            self.remember()
            self.stickers[self.selected]['effect'] = EFFECTS[self.effect.get()]
            self.save()
            self.play()

    # ----- pictures -----
    def save(self):
        (STORE / 'stickers.json').write_text(json.dumps(self.stickers, indent=1))
        write_header(self.stickers, self.cache)
        self.dirty = True

    def add(self, path):
        try:
            path = Path(path)
            name = f'{int(time.time() * 1000)}{path.suffix.lower()}'
            shutil.copyfile(path, STORE / name)
            sticker = {'file': name, 'size': 64, 'x': 0, 'y': 0, 'where': self.mode.get()}
            picture = scaled(sticker)
        except Exception as error:
            self.fail(f'Could not use that file: {error}')
            return
        self.remember()
        sticker['x'], sticker['y'] = (W - picture[0].width) // 2, (H - picture[0].height) // 2
        self.stickers.append(sticker)
        self.cache.append(picture)
        self.select(len(self.stickers) - 1)
        self.save()

    def drop_on_tabs(self, event):
        paths = self.win.tk.splitlist(event.data)
        if self.tabs.index('current') == 2:
            self.use_icon_file(paths[0])
        else:
            for path in paths:
                self.add(path)

    def choose(self):
        path = filedialog.askopenfilename(title='Choose a picture')
        if path:
            self.add(path)

    def select(self, index):
        self.selected, self.dirty = index, True
        if index is not None:
            self.where.set(next(k for k, v in PLACES.items() if v == self.stickers[index]['where']))
            self.effect.set(next(k for k, v in EFFECTS.items() if v == self.stickers[index].get('effect', 0)))

    def resize(self, step):
        if self.selected is None:
            return
        s = self.stickers[self.selected]
        self.remember()
        old = self.cache[self.selected][0]
        s['size'] = max(8, min(200, s['size'] + step))
        self.cache[self.selected] = new = scaled(s)
        s['x'] += (old.width - new[0].width) // 2
        s['y'] += (old.height - new[0].height) // 2
        self.save()

    def center(self):
        if self.selected is not None:
            self.remember()
            s, image = self.stickers[self.selected], self.cache[self.selected][0]
            s['x'], s['y'] = (W - image.width) // 2, (H - image.height) // 2
            self.save()

    def set_where(self, _=None):
        if self.selected is not None:
            self.remember()
            self.stickers[self.selected]['where'] = PLACES[self.where.get()]
            self.save()

    def delete(self):
        if self.selected is not None:
            self.remember()
            del self.stickers[self.selected], self.cache[self.selected]
            self.selected = None
            self.save()

    def click(self, event):
        x, y = event.x // self.zoom, event.y // self.zoom
        self.grab = None
        for i in reversed(range(len(self.stickers))):
            s, image = self.stickers[i], self.cache[i][0]
            if s['where'] & self.mode.get() and 0 <= x - s['x'] < image.width and 0 <= y - s['y'] < image.height:
                self.remember()
                self.select(i)
                self.grab = (x - s['x'], y - s['y'])
                return
        self.select(None)

    def drag(self, event):
        if self.grab and self.selected is not None:
            s = self.stickers[self.selected]
            s['x'], s['y'] = event.x // self.zoom - self.grab[0], event.y // self.zoom - self.grab[1]
            self.dirty = True

    def release(self, _):
        if self.grab:
            self.grab = None
            if self.history and self.history[-1] == self.snapshot():
                self.history.pop()   # it was only clicked, not moved
            self.save()

    # ----- the car program -----
    def press(self, code):
        if self.proc and self.mode.get() == 2:
            try:
                self.proc.stdin.write(f'k {code}\n'.encode())
                self.proc.stdin.flush()
            except OSError:
                pass

    def change_mode(self):
        self.select(None)

    def play(self):
        self.mode.set(1)
        self.started, self.shown_at, self.dirty = time.monotonic(), -1, True

    def read_car(self, proc):
        """Runs in the background, so a slow or stuck program cannot freeze the window."""
        try:
            while proc.poll() is None:
                proc.stdin.write(b'f\n')
                proc.stdin.flush()
                proc.stdout.readline()
                pixels = proc.stdout.read(SIZE)
                proc.stdout.readline()
                if len(pixels) != SIZE:
                    break
                self.latest = pixels
                time.sleep(0.05)
        except (OSError, ValueError):
            pass
        if proc is self.proc:
            self.messages.put(('crash', 'The car program stopped. See the terminal.'))

    def stop(self):
        proc, self.proc = self.proc, None
        if proc:
            proc.kill()

    def restart(self):
        self.stop()
        result = subprocess.run([str(WORK / 'splash')], cwd=WORK, capture_output=True, timeout=20)
        step = len(PPM) + SIZE
        self.splash = [result.stdout[i + len(PPM):i + step] for i in range(0, len(result.stdout) - step + 1, step)]
        self.proc = subprocess.Popen([str(WORK / 'ui')] + (['fresh'] if self.fresh else []), cwd=WORK,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.fresh = False
        self.started, self.shown_at, self.dirty = time.monotonic(), -1, True
        threading.Thread(target=self.read_car, args=(self.proc,), daemon=True).start()

    # ----- drawing -----
    def draw(self, pixels, q=256):
        frame = Image.frombytes('RGB', (W, H), pixels)
        for s, (image, _) in zip(self.stickers, self.cache):
            if not s['where'] & self.mode.get():
                continue
            mask, effect = image.getchannel('A'), s.get('effect', 0) if self.mode.get() == 1 else 0
            if effect and q < 256:
                w, h = image.size
                show = {1: lambda x, y: y * 256 < h * q, 2: lambda x, y: x * 256 < w * q,
                        3: lambda x, y: ((x * 97 + y * 57) & 255) < q}[effect]
                mask = mask.copy()
                for y in range(h):
                    for x in range(w):
                        if not show(x, y):
                            mask.putpixel((x, y), 0)
            frame.paste(image, (s['x'], s['y']), mask)
        data = PPM + frame.tobytes()
        self.photo = tk.PhotoImage(data=data, format='PPM').zoom(self.zoom)
        self.canvas.itemconfig(self.picture_item, image=self.photo)
        i = self.selected
        if i is not None and self.stickers[i]['where'] & self.mode.get():
            s, image = self.stickers[i], self.cache[i][0]
            self.canvas.coords(self.box, *(v * self.zoom for v in (s['x'], s['y'], s['x'] + image.width, s['y'] + image.height)))
            self.canvas.itemconfig(self.box, state='normal')
        else:
            self.canvas.itemconfig(self.box, state='hidden')

    def tick(self):
        while not self.messages.empty():
            kind, *value = self.messages.get()
            if kind == 'step':
                self.bar['value'] = value[0]
                self.say(f'Building: {value[1]} ({value[0]}%)', '#8a6d00')
            elif kind == 'built':
                self.building = False
                if value[0]:
                    self.fail(value[0])
                else:
                    self.bar['value'] = 100
                    try:
                        self.restart()
                        self.say('✔ Build worked at ' + time.strftime('%H:%M:%S'), '#1b7f3a')
                    except Exception as error:
                        self.fail(str(error))
            elif kind == 'installed':
                self.building = False
                self.bar.stop()
                self.bar.config(mode='determinate', value=100 if not value[0] else 0)
                if value[0]:
                    self.fail(value[0])
                else:
                    self.say(f'✔ Installed, {value[1]}', '#1b7f3a')
            elif kind == 'crash':
                self.fail(value[0])
        if self.mode.get() == 1 and self.splash:
            last = len(self.splash) - 1
            step = self.data['timing'].get('step', self.data['defaults'].get('step', 40))
            index = min(int((time.monotonic() - self.started) * 1000 / step), last)
            if index != self.shown_at or self.dirty:
                ms = index * step
                sweep = max(1, last * step)
                t = min(256, ms * 256 // sweep)
                q = 256 if index == last else (t * t * (768 - 2 * t) + 32768) >> 16
                self.draw(self.splash[index], q)
                self.shown_at, self.dirty = index, False
        elif self.mode.get() == 2 and self.latest:
            self.draw(self.latest)
        self.win.after(40, self.tick)

    def watch(self):
        if not self.building:
            current = stamp()
            if current != self.seen:
                self.seen = current
                self.rebuild()
        self.win.after(1000, self.watch)

    def rebuild(self):
        self.building = True
        self.errors.pack_forget()
        self.say('Building...', '#8a6d00')

        def work():
            try:
                preview.build(lambda percent, text: self.messages.put(('step', percent, text)))
                self.messages.put(('built', None))
            except Exception as error:
                self.messages.put(('built', str(error)))
        threading.Thread(target=work, daemon=True).start()

    # ----- install -----
    def install(self):
        if self.building:
            messagebox.showinfo('Busy', 'Wait for the build to finish, then try again.')
            return
        card = find_card() or filedialog.askdirectory(title='Select the SD card')
        if not card or not messagebox.askyesno('Install', f'Build and install onto\n{card}?'):
            return
        write_header(self.stickers, self.cache)
        self.building = True
        self.errors.pack_forget()
        self.say('Building for the car and copying. Keep the card in.', '#8a6d00')
        self.bar.config(mode='indeterminate')
        self.bar.start()

        def work():
            log = ''
            try:
                for command, answer in (([sys.executable, 'tools/rebuild_arm.py'], None),
                                        ([sys.executable, str(ROOT.parent / 'install.py'), '--update', str(card)], 'y\n')):
                    result = subprocess.run(command, cwd=ROOT, input=answer, capture_output=True, text=True)
                    log += result.stdout + result.stderr
                    if result.returncode:
                        raise RuntimeError('A step failed.')
                if 'Update complete' not in log:
                    raise RuntimeError('The card was not updated.')
                subprocess.run(['sync'])
                device = subprocess.run(['findmnt', '-no', 'SOURCE', str(card)], capture_output=True, text=True).stdout.strip()
                ejected = device and not subprocess.run(['udisksctl', 'unmount', '-b', device], capture_output=True).returncode
                self.messages.put(('installed', None, 'you can pull the card out' if ejected else 'eject the card first'))
            except Exception as error:
                self.messages.put(('installed', f'{error}\n{log[-4000:]}', ''))
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        self.save()
        self.stop()
        self.win.destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--card', type=Path, help='SD card root: copies your settings and maps')
    print('Opening the studio. The window stays open while this terminal waits.', flush=True)
    Studio(preview.prepare(parser.parse_args().card)).win.mainloop()