#!/usr/bin/env python3
"""
lanchat - a techy CLI chat for your local network.

No server, no config. Everyone on the same LAN who runs this can talk.
Uses UDP broadcast for both messages and presence (who's online).

Run:
    python3 lanchat.py [nickname]

Commands (type in the input bar):
    /help            show commands
    /who             list who's online
    /nick <name>     change your nickname
    /me <action>     send an action  (e.g. /me waves)
    /clear           clear your screen
    /bell            toggle sound on incoming messages
    /quit            leave

Tag people with @name - it lights up, and you get a flash+beep when named (even
with the bell off). Press Tab while typing @ to complete from who's online.

Scroll history with PageUp / PageDown. Up/Down arrows recall what you typed.
Windows users: pip install windows-curses

All chat (messages and /me actions) is saved locally to lanchat.db, a SQLite
file kept next to this script. On startup the most recent messages are restored
into the window. /clear only wipes the screen; the stored log is untouched.
"""

import os
import re
import sys
import json
import time
import zlib
import curses
import socket
import sqlite3
import threading
import textwrap

PORT = 50000
BROADCAST = "255.255.255.255"
MY_ID = os.urandom(4).hex()
HEARTBEAT = 3.0      # seconds between presence pings
TIMEOUT = 10.0       # drop a peer after this many seconds of silence

# local chat log lives next to this script
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lanchat.db")
HISTORY_LIMIT = 200  # how many past messages to restore on startup

# an @mention is '@' followed by a nick-shaped token (letters, digits, _ . -)
MENTION_RE = re.compile(r"@[A-Za-z0-9][\w.-]*")

# ---- shared state (guarded by lock) ----
lock = threading.Lock()
messages = []          # list of {t, kind, nick, text}
peers = {}             # id -> {nick, last}
scroll = 0             # lines scrolled up from the bottom
bell_on = True
running = True
pending_bell = False
pending_mention = False  # someone @-mentioned me; alert even if bell is off
my_nick = "anon"

NICK_COLORS = []       # filled in after curses starts

# ---- local persistence (guarded by db_lock) ----
db_lock = threading.Lock()
db_conn = None         # sqlite3 connection, opened in init_db()


def now():
    return time.strftime("%H:%M")


# ---------------- @mentions ----------------
def mentions_me(text):
    """True if `text` @-mentions my current nick (case-insensitive)."""
    me = my_nick.lower()
    return any(m.group(0)[1:].lower() == me for m in MENTION_RE.finditer(text or ""))


def complete_mention(buf):
    """Tab-complete the @name being typed at the end of `buf` from who's online."""
    at = buf.rfind("@")
    if at == -1 or " " in buf[at + 1:]:   # no active @token to complete
        return buf
    partial = buf[at + 1:].lower()
    with lock:
        names = [my_nick] + [p["nick"] for p in peers.values()]
    cands = []
    for n in names:                       # unique, case-insensitive prefix match
        if n.lower().startswith(partial) and n not in cands:
            cands.append(n)
    if not cands:
        return buf
    if len(cands) == 1:
        return buf[:at] + "@" + cands[0] + " "
    prefix = cands[0]                      # several match: extend to common prefix
    for n in cands[1:]:
        while not n.lower().startswith(prefix.lower()):
            prefix = prefix[:-1]
    return buf[:at] + "@" + prefix


# ---------------- local sqlite log ----------------
def init_db():
    """Open lanchat.db and make sure the messages table exists."""
    global db_conn
    try:
        # add_msg() runs from the receiver thread too, so allow cross-thread use;
        # every access is already serialized through db_lock.
        db_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        db_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                ts       TEXT NOT NULL,   -- HH:MM as shown in the UI
                saved_at REAL NOT NULL,   -- epoch seconds, full date kept here
                kind     TEXT NOT NULL,   -- 'msg' or 'action'
                nick     TEXT,
                text     TEXT
            )
            """
        )
        db_conn.commit()
    except sqlite3.Error:
        db_conn = None  # keep chatting even if the disk log is unavailable


def save_msg(ts, kind, nick, text):
    """Append one chat line to the local log; never fatal on failure."""
    if db_conn is None:
        return
    with db_lock:
        try:
            db_conn.execute(
                "INSERT INTO messages (ts, saved_at, kind, nick, text) "
                "VALUES (?, ?, ?, ?, ?)",
                (ts, time.time(), kind, nick, text),
            )
            db_conn.commit()
        except sqlite3.Error:
            pass


def load_history(limit=HISTORY_LIMIT):
    """Pull the most recent saved messages back into the on-screen buffer."""
    if db_conn is None:
        return
    with db_lock:
        try:
            rows = db_conn.execute(
                "SELECT ts, kind, nick, text FROM messages "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.Error:
            return
    rows.reverse()  # oldest first, matching display order
    with lock:
        for ts, kind, nick, text in rows:
            messages.append({"t": ts, "kind": kind, "nick": nick, "text": text})
        if rows:
            # this divider is screen-only, so don't route it through add_msg()
            messages.append({"t": now(), "kind": "sys", "nick": None,
                             "text": f"--- {len(rows)} earlier messages restored ---"})


def close_db():
    global db_conn
    with db_lock:
        if db_conn is not None:
            try:
                db_conn.close()
            except sqlite3.Error:
                pass
            db_conn = None


def add_msg(kind, nick, text):
    ts = now()
    with lock:
        messages.append({"t": ts, "kind": kind, "nick": nick, "text": text})
    if kind in ("msg", "action"):   # persist real chat, not transient sys notices
        save_msg(ts, kind, nick, text)


# ---------------- networking ----------------
def make_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("", PORT))
    return s


def send(sock, type_, **fields):
    pkt = {"id": MY_ID, "nick": my_nick, "type": type_}
    pkt.update(fields)
    try:
        sock.sendto(json.dumps(pkt).encode("utf-8"), (BROADCAST, PORT))
    except OSError:
        pass


def receiver(sock):
    global pending_bell, pending_mention
    while running:
        try:
            data, _ = sock.recvfrom(8192)
        except OSError:
            break
        try:
            pkt = json.loads(data.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            continue
        sid = pkt.get("id")
        if not sid or sid == MY_ID:        # ignore our own broadcast echoes
            continue
        nick = pkt.get("nick", "?")
        typ = pkt.get("type")

        with lock:
            first_seen = sid not in peers
            peers[sid] = {"nick": nick, "last": time.time()}

        if typ == "msg":
            add_msg("msg", nick, pkt.get("text", ""))
        elif typ == "action":
            add_msg("action", nick, pkt.get("text", ""))
        elif typ == "join":
            add_msg("sys", None, f"{nick} joined")
        elif typ == "leave":
            with lock:
                peers.pop(sid, None)
            add_msg("sys", None, f"{nick} left")
        elif typ == "nick":
            add_msg("sys", None, f"{pkt.get('old', '?')} is now {nick}")
        elif typ == "ping":
            if first_seen:
                add_msg("sys", None, f"{nick} is here")

        if typ in ("msg", "action"):
            with lock:
                pending_bell = True
                if mentions_me(pkt.get("text", "")):
                    pending_mention = True


def heartbeat(sock):
    while running:
        send(sock, "ping")
        cutoff = time.time() - TIMEOUT
        with lock:
            for sid in [s for s, p in peers.items() if p["last"] < cutoff]:
                peers.pop(sid, None)
        time.sleep(HEARTBEAT)


# ---------------- ui helpers ----------------
def init_colors():
    plain = {"header": curses.A_REVERSE, "sys": curses.A_DIM, "dim": curses.A_DIM,
             "mention": curses.A_BOLD | curses.A_UNDERLINE,
             "mention_me": curses.A_REVERSE | curses.A_BOLD}
    if not curses.has_colors():
        return plain
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    palette = [curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW,
               curses.COLOR_MAGENTA, curses.COLOR_BLUE, curses.COLOR_RED,
               curses.COLOR_WHITE]
    global NICK_COLORS
    NICK_COLORS = []
    for i, c in enumerate(palette, start=1):
        curses.init_pair(i, c, bg)
        NICK_COLORS.append(curses.color_pair(i) | curses.A_BOLD)
    curses.init_pair(20, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(21, curses.COLOR_YELLOW, bg)
    curses.init_pair(22, curses.COLOR_CYAN, bg)              # someone else's @mention
    curses.init_pair(23, curses.COLOR_BLACK, curses.COLOR_YELLOW)  # you got mentioned
    return {
        "header": curses.color_pair(20) | curses.A_BOLD,
        "sys": curses.color_pair(21),
        "dim": curses.A_DIM,
        "mention": curses.color_pair(22) | curses.A_BOLD | curses.A_UNDERLINE,
        "mention_me": curses.color_pair(23) | curses.A_BOLD,
    }


def nick_attr(nick):
    if not NICK_COLORS:
        return curses.A_BOLD
    return NICK_COLORS[zlib.crc32(nick.encode("utf-8")) % len(NICK_COLORS)]


def safe_addnstr(win, y, x, text, n, attr=0):
    if n <= 0:
        return
    try:
        win.addnstr(y, x, text, n, attr)
    except curses.error:
        pass


def split_mentions(text, base_attr, attrs):
    """Break `text` into (text, attr) segments, giving @names a mention attr."""
    segs, pos = [], 0
    for m in MENTION_RE.finditer(text):
        if m.start() > pos:
            segs.append((text[pos:m.start()], base_attr))
        mine = m.group(0)[1:].lower() == my_nick.lower()
        segs.append((m.group(0), attrs["mention_me"] if mine else attrs["mention"]))
        pos = m.end()
    if pos < len(text):
        segs.append((text[pos:], base_attr))
    return segs or [(text, base_attr)]


def build_display_lines(width, attrs):
    out = []
    with lock:
        msgs = list(messages)
    for m in msgs:
        ts = f"[{m['t']}] "
        if m["kind"] == "sys":
            prefix = [(ts, attrs["dim"]), ("* ", attrs["sys"])]
            body_attr = attrs["sys"]
        elif m["kind"] == "action":
            prefix = [(ts, attrs["dim"]), (f"* {m['nick']} ", nick_attr(m["nick"]))]
            body_attr = 0
        else:
            prefix = [(ts, attrs["dim"]), ("<", curses.A_DIM),
                      (m["nick"], nick_attr(m["nick"])), ("> ", curses.A_DIM)]
            body_attr = 0
        plen = sum(len(t) for t, _ in prefix)
        avail = max(1, width - plen)
        chunks = textwrap.wrap(m["text"], avail) or [""]
        out.append(list(prefix) + split_mentions(chunks[0], body_attr, attrs))
        for chunk in chunks[1:]:
            out.append([(" " * plen, 0)] + split_mentions(chunk, body_attr, attrs))
    return out


def draw(stdscr, attrs, input_buf):
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    if h < 4 or w < 20:
        safe_addnstr(stdscr, 0, 0, "terminal too small", w - 1)
        stdscr.refresh()
        return

    with lock:
        online = len(peers) + 1
    left = " LANCHAT "
    right = f" {online} online  {time.strftime('%H:%M:%S')} "
    bar = left + " " * max(0, w - len(left) - len(right)) + right
    safe_addnstr(stdscr, 0, 0, bar, w, attrs["header"])

    pane_h = h - 3
    lines = build_display_lines(w, attrs)
    start = max(0, len(lines) - pane_h - scroll)
    for row, segs in enumerate(lines[start:start + pane_h], start=1):
        col = 0
        for text, attr in segs:
            if col >= w:
                break
            safe_addnstr(stdscr, row, col, text, w - col, attr)
            col += len(text)

    try:
        stdscr.hline(h - 2, 0, curses.ACS_HLINE, w)
    except curses.error:
        pass

    prompt = "> "
    safe_addnstr(stdscr, h - 1, 0, prompt, w, curses.A_BOLD)
    avail = max(1, w - len(prompt) - 1)
    shown = input_buf[-avail:]
    safe_addnstr(stdscr, h - 1, len(prompt), shown, avail)
    try:
        stdscr.move(h - 1, len(prompt) + len(shown))
    except curses.error:
        pass
    stdscr.refresh()


def handle_input(sock, line):
    global bell_on, my_nick, running, scroll
    if line.startswith("/"):
        head, _, arg = line[1:].partition(" ")
        cmd, arg = head.lower(), arg.strip()
        if cmd in ("quit", "exit", "q"):
            running = False
        elif cmd == "help":
            add_msg("sys", None, "commands: /who  /nick <name>  /me <action>  /clear  /bell  /quit")
            add_msg("sys", None, "tag someone with @name (Tab completes from who's online)")
        elif cmd == "who":
            with lock:
                names = [f"{my_nick} (you)"] + [p["nick"] for p in peers.values()]
            add_msg("sys", None, "online: " + ", ".join(names))
        elif cmd == "nick":
            new = arg.split()[0] if arg else ""
            if new:
                old, my_nick = my_nick, new
                send(sock, "nick", old=old)
                add_msg("sys", None, f"you are now {new}")
            else:
                add_msg("sys", None, "usage: /nick <name>")
        elif cmd == "me":
            if arg:
                send(sock, "action", text=arg)
                add_msg("action", my_nick, arg)
            else:
                add_msg("sys", None, "usage: /me <action>")
        elif cmd == "clear":
            with lock:
                messages.clear()
            scroll = 0
        elif cmd == "bell":
            bell_on = not bell_on
            add_msg("sys", None, f"bell {'on' if bell_on else 'off'}")
        else:
            add_msg("sys", None, f"unknown command: /{cmd}")
    else:
        send(sock, "msg", text=line)
        add_msg("msg", my_nick, line)


def ui(stdscr, sock):
    global scroll, pending_bell, pending_mention
    curses.curs_set(1)
    stdscr.keypad(True)
    stdscr.timeout(120)
    attrs = init_colors()
    input_buf = ""
    history, hist_idx = [], None

    add_msg("sys", None, f"welcome {my_nick} - type /help for commands")
    send(sock, "join")

    while running:
        if pending_mention:        # being named is loud: flash + beep even if bell is off
            curses.flash()
            curses.beep()
        elif pending_bell and bell_on:
            curses.beep()
        with lock:
            pending_bell = pending_mention = False
        draw(stdscr, attrs, input_buf)

        try:
            ch = stdscr.get_wch()
        except curses.error:
            continue
        except KeyboardInterrupt:
            break

        if isinstance(ch, str):
            if ch in ("\n", "\r"):
                line, input_buf = input_buf.strip(), ""
                if line:
                    history.append(line)
                    hist_idx = None
                    handle_input(sock, line)
            elif ch in ("\x7f", "\b"):
                input_buf = input_buf[:-1]
            elif ch == "\t":
                input_buf = complete_mention(input_buf)
            elif ch == "\x1b":
                input_buf = ""
            elif ch.isprintable():
                input_buf += ch
        else:
            if ch == curses.KEY_BACKSPACE:
                input_buf = input_buf[:-1]
            elif ch == curses.KEY_PPAGE:
                scroll += 5
            elif ch == curses.KEY_NPAGE:
                scroll = max(0, scroll - 5)
            elif ch == curses.KEY_UP and history:
                hist_idx = len(history) - 1 if hist_idx is None else max(0, hist_idx - 1)
                input_buf = history[hist_idx]
            elif ch == curses.KEY_DOWN and history and hist_idx is not None:
                hist_idx += 1
                if hist_idx >= len(history):
                    hist_idx, input_buf = None, ""
                else:
                    input_buf = history[hist_idx]


def main():
    global my_nick, running
    if len(sys.argv) > 1 and sys.argv[1].strip():
        my_nick = sys.argv[1].strip()
    init_db()
    load_history()
    sock = make_socket()
    threading.Thread(target=receiver, args=(sock,), daemon=True).start()
    threading.Thread(target=heartbeat, args=(sock,), daemon=True).start()
    try:
        curses.wrapper(ui, sock)
    finally:
        running = False
        send(sock, "leave")
        time.sleep(0.1)
        sock.close()
        close_db()


if __name__ == "__main__":
    main()
