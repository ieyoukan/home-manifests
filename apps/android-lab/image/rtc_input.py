"""Apply input from the active WebRTC DataChannel to Docker-Android's X display."""

import ctypes as c
import json
import os
import subprocess
import sys


KEYS = {
    'Backspace': 'BackSpace', 'Enter': 'Return', 'Tab': 'Tab', 'Delete': 'Delete',
    'ArrowLeft': 'Left', 'ArrowRight': 'Right', 'ArrowUp': 'Up', 'ArrowDown': 'Down',
    'Home': 'Home', 'End': 'End', 'PageUp': 'Page_Up', 'PageDown': 'Page_Down',
    'Shift': 'Shift_L', 'Control': 'Control_L', 'Alt': 'Alt_L', 'Meta': 'Super_L',
}
NAVIGATION = {'back': 'KEYCODE_BACK', 'home': 'KEYCODE_HOME'}

x11 = c.CDLL('libX11.so.6')
xtest = c.CDLL('libXtst.so.6')
x11.XOpenDisplay.argtypes = [c.c_char_p]
x11.XOpenDisplay.restype = c.c_void_p
x11.XCloseDisplay.argtypes = [c.c_void_p]
x11.XFlush.argtypes = [c.c_void_p]
x11.XStringToKeysym.argtypes = [c.c_char_p]
x11.XStringToKeysym.restype = c.c_ulong
x11.XKeysymToKeycode.argtypes = [c.c_void_p, c.c_ulong]
x11.XKeysymToKeycode.restype = c.c_ubyte
xtest.XTestFakeMotionEvent.argtypes = [c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_ulong]
xtest.XTestFakeButtonEvent.argtypes = xtest.XTestFakeKeyEvent.argtypes = [
    c.c_void_p, c.c_uint, c.c_int, c.c_ulong,
]


class Input:
    def __init__(self, display):
        self.display = display
        self.width = int(os.environ['SCREEN_WIDTH'])
        self.height = int(os.environ['SCREEN_HEIGHT'])
        self.buttons = set()
        self.keys = {}

    def apply(self, event):
        kind = event.get('type')
        if kind in ('move', 'button', 'wheel'):
            x, y = event.get('x'), event.get('y')
            if type(x) is not int or type(y) is not int or not (0 <= x < self.width and 0 <= y < self.height):
                return
            xtest.XTestFakeMotionEvent(self.display, 0, x, y, 0)
            button, down = event.get('button'), event.get('down')
            if kind == 'button' and type(button) is int and 1 <= button <= 3 and type(down) is bool:
                self.button(button, down)
            if kind == 'wheel' and type(button) is int and 4 <= button <= 7:
                self.button(button, True)
                self.button(button, False)
        elif kind == 'key':
            key, identifier, down = event.get('key'), event.get('code'), event.get('down')
            if isinstance(key, str) and isinstance(identifier, str) and type(down) is bool:
                self.key(key, identifier, down)
        elif kind == 'release':
            self.release()
        elif kind == 'navigate' and isinstance(event.get('key'), str) and event['key'] in NAVIGATION:
            try:
                subprocess.run(['adb', '-s', 'emulator-5554', 'shell', 'input', 'keyevent', NAVIGATION[event['key']]],
                               timeout=2, check=False, stdout=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                pass
        x11.XFlush(self.display)

    def button(self, button, down):
        xtest.XTestFakeButtonEvent(self.display, button, down, 0)
        if down:
            self.buttons.add(button)
        else:
            self.buttons.discard(button)

    def key(self, key, identifier, down):
        if not down:
            code = self.keys.pop(identifier, None)
        elif identifier in self.keys:
            code = self.keys[identifier]
        else:
            if len(key) == 1 and 32 <= ord(key) <= 126:
                symbol = ord(key)
            elif key in KEYS:
                symbol = x11.XStringToKeysym(KEYS[key].encode())
            else:
                return
            code = x11.XKeysymToKeycode(self.display, symbol)
            if code:
                self.keys[identifier] = code
        if code:
            xtest.XTestFakeKeyEvent(self.display, code, down, 0)

    def release(self):
        for button in list(self.buttons):
            self.button(button, False)
        for code in self.keys.values():
            xtest.XTestFakeKeyEvent(self.display, code, False, 0)
        self.keys.clear()
        x11.XFlush(self.display)


def main():
    display = x11.XOpenDisplay(None)
    if not display:
        raise RuntimeError('Cannot open Android X display')
    remote_input = Input(display)
    try:
        for line in sys.stdin:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                remote_input.apply(event)
    finally:
        remote_input.release()
        x11.XCloseDisplay(display)


if __name__ == '__main__':
    main()
