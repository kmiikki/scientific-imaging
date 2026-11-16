from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass


ESC = "\x1b"


def clear_screen() -> None:
    sys.stdout.write(f"{ESC}[2J{ESC}[H")
    sys.stdout.flush()


def move_cursor(row: int, col: int) -> None:
    sys.stdout.write(f"{ESC}[{row};{col}H")


def hide_cursor() -> None:
    sys.stdout.write(f"{ESC}[?25l")
    sys.stdout.flush()


def show_cursor() -> None:
    sys.stdout.write(f"{ESC}[?25h")
    sys.stdout.flush()


def reverse(text: str) -> str:
    return f"{ESC}[7m{text}{ESC}[0m"


def bold(text: str) -> str:
    return f"{ESC}[1m{text}{ESC}[0m"


def terminal_size() -> tuple[int, int]:
    size = shutil.get_terminal_size((100, 30))
    return size.columns, size.lines


def enter_screen() -> None:
    sys.stdout.write(f"{ESC}[?1049h{ESC}[H{ESC}[?25l")
    sys.stdout.flush()


def leave_screen() -> None:
    sys.stdout.write(f"{ESC}[?25h{ESC}[?1049l")
    sys.stdout.flush()


def render_frame(text: str) -> None:
    # Draw the complete frame in one buffered write. Erase the remainder of
    # every line so shorter redraws cannot leave stale characters on screen.
    lines = text.split("\n")
    frame = f"{ESC}[H" + (f"{ESC}[K\n".join(lines)) + f"{ESC}[K{ESC}[J"
    sys.stdout.write(frame)
    sys.stdout.flush()


@dataclass(frozen=True)
class Key:
    name: str
    text: str = ""


if os.name == "nt":
    import ctypes
    import msvcrt

    _WIN_SPECIAL = {
        "H": "UP",
        "P": "DOWN",
        "K": "LEFT",
        "M": "RIGHT",
        "G": "HOME",
        "O": "END",
        "I": "PAGEUP",
        "Q": "PAGEDOWN",
        "<": "F2",
    }

    VK_CONTROL = 0x11

    def _ctrl_down() -> bool:
        try:
            return bool(ctypes.windll.user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
        except Exception:
            return False

    def read_key() -> Key:
        ch = msvcrt.getwch()

        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            return Key(_WIN_SPECIAL.get(code, "UNKNOWN"))

        if ch == "\r":
            return Key("ENTER")
        if ch == "\x1b":
            return Key("ESC")
        if ch == "\t":
            return Key("TAB")
        if ch == "\x08":
            return Key("BACKSPACE")
        if ch == "\x13":
            return Key("CTRL_S")
        if ch == "\x0e":
            return Key("CTRL_N")
        if ch == "\x05":
            return Key("CTRL_E")
        if ch == "\x04":
            return Key("CTRL_D")
        if ch == "\x03":
            return Key("CTRL_C")

        return Key("CHAR", ch)

else:
    import termios
    import tty

    _POSIX_ESCAPES = {
        "[A": "UP",
        "[B": "DOWN",
        "[C": "RIGHT",
        "[D": "LEFT",
        "[H": "HOME",
        "[F": "END",
        "[5~": "PAGEUP",
        "[6~": "PAGEDOWN",
        "OH": "HOME",
        "OF": "END",
        "OQ": "F2",
        "[12~": "F2",
    }

    def _read_exact(fd: int, count: int) -> str:
        out = ""
        for _ in range(count):
            out += os.read(fd, 1).decode(errors="ignore")
        return out

    def read_key() -> Key:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = os.read(fd, 1).decode(errors="ignore")

            if ch == "\r" or ch == "\n":
                return Key("ENTER")
            if ch == "\t":
                return Key("TAB")
            if ch == "\x7f":
                return Key("BACKSPACE")
            if ch == "\x13":
                return Key("CTRL_S")
            if ch == "\x0e":
                return Key("CTRL_N")
            if ch == "\x05":
                return Key("CTRL_E")
            if ch == "\x04":
                return Key("CTRL_D")
            if ch == "\x03":
                return Key("CTRL_C")
            if ch == "\x1b":
                # Read a short ANSI escape sequence without importing curses.
                seq = ""
                for _ in range(8):
                    import select
                    ready, _, _ = select.select([fd], [], [], 0.01)
                    if not ready:
                        break
                    seq += os.read(fd, 1).decode(errors="ignore")
                    if seq in _POSIX_ESCAPES:
                        return Key(_POSIX_ESCAPES[seq])
                    if seq.endswith("~"):
                        break
                if not seq:
                    return Key("ESC")
                return Key(_POSIX_ESCAPES.get(seq, "UNKNOWN"))

            return Key("CHAR", ch)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
