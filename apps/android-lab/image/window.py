"""Locate the unskinned Android client window in the shared X11 desktop."""

import ctypes as c
import json


def geometry():
    x = c.CDLL('libX11.so.6')
    x.XOpenDisplay.restype = c.c_void_p
    x.XDefaultRootWindow.restype = c.c_ulong
    display = c.c_void_p(x.XOpenDisplay(None))
    if not display:
        return None

    def search(window, left, top):
        root, parent = c.c_ulong(), c.c_ulong()
        children, count = c.POINTER(c.c_ulong)(), c.c_uint()
        if not x.XQueryTree(display, window, c.byref(root), c.byref(parent), c.byref(children), c.byref(count)):
            return None
        try:
            for i in range(count.value):
                child = c.c_ulong(children[i])
                values = [c.c_int() for _ in range(6)]
                if not x.XGetGeometry(display, child, c.byref(root), *(c.byref(v) for v in values)):
                    continue
                dx, dy, width, height, border, _ = [v.value for v in values]
                if min(width, height) < 150:
                    continue
                px, py = left + dx + border, top + dy + border
                name = c.c_char_p()
                if x.XFetchName(display, child, c.byref(name)):
                    match = (name.value or b'').startswith(b'Android Emulator - ')
                    x.XFree(name)
                    if match:
                        return dict(x=px, y=py, width=width, height=height)
                found = search(child, px, py)
                if found:
                    return found
        finally:
            if children:
                x.XFree(children)

    try:
        return search(c.c_ulong(x.XDefaultRootWindow(display)), 0, 0)
    finally:
        x.XCloseDisplay(display)


if __name__ == '__main__':
    print(json.dumps(geometry()))
