#!/usr/bin/env python3
import argparse
import hashlib
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'build' / 'preview'
CAR = WORK / 'state' / 'clio843'

UI_C = r'''
#include <unistd.h>
#include "runtime.c"
int main(int argc,char**argv){
 FILE*out=fdopen(dup(1),"wb");dup2(2,1);
 demo_init(argc>1);
 if(lastfix_valid){em_lat=lastfix_lat;em_lon=lastfix_lon;em_course=lastfix_course;em_gps();}
 char line[64];
 while(fgets(line,sizeof(line),stdin)){
  if(line[0]=='k'){demo_key(atoi(line+1));continue;}
  const u16*f=demo_frame();
  fprintf(out,"P6 480 272 255\n");
  for(int i=0;i<480*272;i++){unsigned p=f[i];fputc((p>>11)*255/31,out);fputc(((p>>5)&63)*255/63,out);fputc((p&31)*255/31,out);}
  fprintf(out,"%s\n",demo_status());fflush(out);
 }
 demo_close();return 0;
}
'''

SPLASH_C = r'''
#define HOST_TEST 1
#define CLIO_SPLASH_TEST 1
#define CLIO_HOST_ROOT "state/"
#define main unused_splash_entry
#include "cliospl.c"
#undef main
static void emit(void){
 printf("P6 480 272 255\n");
 for(int i=0;i<480*272;i++){unsigned p=fb[i];putchar((p>>11)*255/31);putchar(((p>>5)&63)*255/63);putchar((p&31)*255/31);}
}
int main(int argc,char**argv){
 spl_load_prefs();
 struct LastFixDisk fix;int pos=lastfix_read(SPLASH_LASTGPS,&fix);
 int night=argc>1?argv[1][0]=='n':clio_boot_night_ex(spl_theme,spl_auto_solar,spl_clock_utc(),spl_offset,spl_day_start,spl_night_start,pos,pos?fix.lat:0,pos?fix.lon:0,spl_saved_theme());
 int id=ap_mode_id(&appearance,night);
 if(id==AP_CUSTOM){spl_render(night);emit();return 0;}
 spl_background(night);spl_cache(1);
 for(int ms=0;ms<=SPL_SWEEP_MS;ms+=SPL_STEP_MS){spl_cache(0);spl_indicator(id,night,spl_progress(ms));emit();}
 return 0;
}
'''

GENERATORS = ['thin_coverage', 'poi_icons', 'weather_icons', 'vehicle_icon', 'roundabout_icon',
              'keyboard_data', 'update_filters', 'speed_defaults', 'translations', 'splash_icon']


def run(*cmd):
    result = subprocess.run([str(c) for c in cmd], cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout)[-6000:])


def build(progress=lambda percent, text: None):
    WORK.mkdir(parents=True, exist_ok=True)
    progress(5, 'Generating icons and text')
    for name in GENERATORS:
        args = '[]' if name == 'keyboard_data' else ''
        run(sys.executable, '-c', f"import sys;sys.path.insert(0,'tools');import build_{name} as b;b.main({args})")
    progress(20, 'Building the text engine (slow the first time)')
    run(sys.executable, '-c', "import sys;sys.path.insert(0,'tools');import text_engine as t;"
        "t.BASE=[f for f in t.BASE if f not in ('-ffreestanding','-fno-builtin')];t.build('host')")
    inc = ['-Iclio843/src', '-Iprototype']
    flags = ['-O2', '-w', '-fno-strict-aliasing', '-fno-pie']
    for percent, name, code in ((55, 'ui', UI_C), (80, 'splash', SPLASH_C)):
        progress(percent, 'Compiling the car screen' if name == 'ui' else 'Compiling the startup screen')
        (WORK / f'{name}.c').write_text(code)
        extra = ['-DCLIO_UNICODE=1'] if name == 'ui' else []
        run('clang', *flags, *extra, *inc, '-c', WORK / f'{name}.c', '-o', WORK / f'{name}.o')
    progress(90, 'Linking')
    run('clang++', '-no-pie', WORK / 'ui.o', 'build/text-host/libtext.a', '-lm', '-o', WORK / 'ui.new')
    run('clang', '-no-pie', WORK / 'splash.o', '-lm', '-o', WORK / 'splash.new')
    for name in ('ui', 'splash'):
        (WORK / f'{name}.new').replace(WORK / name)

def stamp():
    digest = hashlib.sha256()
    for folder in ('clio843/src', 'locales', 'tools', 'prototype'):
        for path in sorted((ROOT / folder).rglob('*')):
            if path.suffix in ('.c', '.cc', '.h', '.py', '.json') and 'vendor' not in path.parts:
                digest.update(path.read_bytes())
    return digest.hexdigest()

def prepare(card):
    CAR.mkdir(parents=True, exist_ok=True)
    state = CAR.parent
    if card:
        source = card / 'clio843'
        if not (source / 'prefs.ini').is_file():
            sys.exit(f'No clio843/prefs.ini found in {card}. Is this the card?')
        renamed = {'theme.dat': 'clio040_theme.dat', 'gpslast.dat': 'clio040_gpslast.dat'}
        for item in source.iterdir():
            if item.suffix in ('.ini', '.dat') and item.name != 'bond.dat' and item.is_file():
                target = state / renamed[item.name] if item.name in renamed else CAR / item.name
                shutil.copyfile(item, target)
        print('Copied your settings from the card.')
        if (source / 'maps').is_dir() and not (CAR / 'maps').exists():
            print('Copying your maps once, this can take a while...')
            shutil.copytree(source / 'maps', CAR / 'maps.part', dirs_exist_ok=True)
            (CAR / 'maps.part').rename(CAR / 'maps')
            print('Maps copied.')
    fresh = not (CAR / 'prefs.ini').exists()
    shutil.copyfile(ROOT / 'clio843/font.bin', CAR / 'font.bin')
    if fresh:
        shutil.copyfile(ROOT / 'card-template/clio843/prefs.ini', CAR / 'prefs.ini')
    return fresh

class App:
    KEYS = [  # label, simulator code, keyboard key
        [('◀ Widget', 1, 'q'), ('Widget ▶', 14, 'e'), ('MENU', 68, 'm'), ('BACK', 13, 'Escape'), ('MAP', 67, 'n')],
        [('←', 105, 'Left'), ('↑', 103, 'Up'), ('↓', 108, 'Down'), ('→', 106, 'Right'), ('OK', 28, 'Return')],
        [('Day/Night', 300, 'x'), ('Drive', 301, 'd'), ('Call', 308, 'c'), ('Source', 310, 'a'), ('Weather', 309, 'w')],
    ]

    def __init__(self, fresh):
        self.fresh, self.proc, self.seen, self.busy = fresh, None, None, False
        self.results = queue.Queue()
        self.frames, self.last = [], None
        self.win = tk.Tk()
        self.win.title('ClioPlay preview')
        self.screen = tk.Label(self.win, bg='black')
        self.draw(b'P6 480 272 255\n' + bytes(480 * 272 * 3))
        self.screen.pack()
        self.banner = tk.Label(self.win, font=('TkDefaultFont', 13, 'bold'), fg='white', pady=4)
        self.banner.pack(fill='x')
        self.bar = ttk.Progressbar(self.win, maximum=100)
        self.bar.pack(fill='x')
        for row in self.KEYS:
            bar = tk.Frame(self.win)
            bar.pack(pady=2)
            for label, code, key in row:
                tk.Button(bar, text=f'{label} ({key})', command=lambda c=code: self.press(c)).pack(side='left', padx=2)
                self.win.bind(f'<{key}>' if len(key) > 1 else key, lambda e, c=code: self.press(c))
        bar = tk.Frame(self.win)
        bar.pack(pady=4)
        for text, args in (('▶ Startup', []), ('▶ Startup (day)', ['day']), ('▶ Startup (night)', ['night'])):
            tk.Button(bar, text=text, command=lambda a=args: self.startup(a)).pack(side='left', padx=2)
        tk.Button(bar, text='Restart car', command=self.restart).pack(side='left', padx=8)
        tk.Button(bar, text='Rebuild', command=self.rebuild).pack(side='left')
        self.errors = tk.Text(self.win, height=10, fg='#a00000', wrap='word')
        self.status = tk.Label(self.win, anchor='w', justify='left', wraplength=940)
        self.status.pack(fill='x')
        self.win.protocol('WM_DELETE_WINDOW', self.close)
        self.started = stamp()
        self.rebuild()
        self.tick()
        self.watch()

    def press(self, code):
        if self.proc and not self.frames:
            self.proc.stdin.write(f'k {code}\n'.encode())
            self.proc.stdin.flush()

    def draw(self, ppm):
        self.image = tk.PhotoImage(data=ppm, format='PPM').zoom(2)
        self.screen.config(image=self.image)

    def startup(self, args=()):
        if not (WORK / 'splash').exists():
            return
        result = subprocess.run([str(WORK / 'splash'), *args], cwd=WORK, capture_output=True)
        size = len(b'P6 480 272 255\n') + 480 * 272 * 3
        data = result.stdout
        if result.returncode or len(data) < size:
            self.fail('The startup screen crashed.\n' + result.stderr.decode(errors='replace'))
            return
        self.frames = [data[i:i + size] for i in range(0, len(data), size)]
        self.hold = 60

    def restart(self):
        if self.busy or not (WORK / 'ui').exists():
            return
        self.stop()
        args = [str(WORK / 'ui')] + (['fresh'] if self.fresh else [])
        self.proc = subprocess.Popen(args, cwd=WORK, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.fresh = False
        self.startup()

    def fail(self, error):
        print(error)
        self.banner.config(text='✘ Build or preview failed', bg='#b00020')
        self.errors.delete('1.0', 'end')
        self.errors.insert('1.0', error)
        self.errors.pack(fill='both', expand=True)

    def stop(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
            self.proc = None

    def rebuild(self):
        if self.busy:
            return
        self.busy = True
        self.errors.pack_forget()
        self.banner.config(text='Building...', bg='#8a6d00')
        self.bar['value'] = 0

        def work():
            try:
                build(lambda percent, text: self.results.put(('step', percent, text)))
                self.results.put(('done', None))
            except Exception as error:
                self.results.put(('done', str(error)))
        threading.Thread(target=work, daemon=True).start()

    def tick(self):
        while not self.results.empty():
            message = self.results.get()
            if message[0] == 'step':
                self.bar['value'] = message[1]
                self.banner.config(text=f'Building: {message[2]} ({message[1]}%)')
                continue
            self.busy, self.seen = False, self.started
            if message[1]:
                self.fail(message[1] + '\n\nThe screen still shows the last working build.')
            else:
                self.bar['value'] = 100
                self.banner.config(text='✔ Build worked at ' + time.strftime('%H:%M:%S'), bg='#1b7f3a')
                self.restart()
        if self.frames:
            if len(self.frames) > 1:
                self.last = self.frames.pop(0)
                self.draw(self.last)
            elif self.hold:
                if self.hold == 30:
                    self.last = self.frames[0]
                    self.draw(self.last)
                self.hold -= 1
            else:
                self.frames = []
        elif self.proc:
            try:
                self.proc.stdin.write(b'f\n')
                self.proc.stdin.flush()
                header = self.proc.stdout.readline()
                pixels = self.proc.stdout.read(480 * 272 * 3)
                status = self.proc.stdout.readline().decode(errors='replace').strip()
                if len(pixels) != 480 * 272 * 3:
                    raise OSError
                self.draw(header + pixels)
                self.status.config(text=status.replace('UK atlas', 'Map loaded'))
            except OSError:
                self.proc = None
                self.fail('The preview crashed. See the terminal, fix the code and save.')
        self.win.after(40, self.tick)

    def watch(self):
        if not self.busy and (current := stamp()) != self.seen:
            self.started = current
            self.rebuild()
        self.win.after(1000, self.watch)

    def close(self):
        self.stop()
        self.win.destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--card', type=Path, help='SD card root: copies your settings and maps')
    App(prepare(parser.parse_args().card)).win.mainloop()