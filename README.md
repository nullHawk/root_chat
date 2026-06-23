# lanchat

A techy, zero-config CLI chat for your local network. No server, no accounts, no
setup — everyone on the same LAN who runs it can talk. Messages and presence
("who's online") travel over UDP broadcast, and your chat is saved locally to a
SQLite database.

```
 LANCHAT                                        3 online   14:02:51
[14:01] * 2 earlier messages restored ---
[14:01] <alice> anyone around?
[14:02] <bob> yep, deploying now
[14:02] * bob waves
─────────────────────────────────────────────────────────────────
> _
```

## Requirements

- Python 3 (uses only the standard library — `curses` and `sqlite3` are built in)
- **Windows only:** `pip install windows-curses`

## Install

Clone or copy this folder, then run the installer to add a `root-chat` command to
your shell:

```sh
./install.sh
source ~/.zshrc      # or ~/.bashrc — install.sh tells you which
```

`install.sh` detects your shell (zsh or bash), writes an alias into the matching
rc file, and makes the script executable. It's safe to re-run — it replaces its
own entry instead of stacking duplicates.

Now launch from anywhere:

```sh
root-chat            # join as "anon"
root-chat alice      # join with a nickname
```

### Run without installing

```sh
python3 root_chat.py [nickname]
```

## Commands

Type these into the input bar:

| Command          | What it does                          |
| ---------------- | ------------------------------------- |
| `/help`          | show the command list                 |
| `/who`           | list who's online                     |
| `/nick <name>`   | change your nickname                  |
| `/me <action>`   | send an action, e.g. `/me waves`      |
| `/clear`         | clear your screen (keeps the log)     |
| `/bell`          | toggle the sound on incoming messages |
| `/quit`          | leave                                 |

## Keys

- **PageUp / PageDown** — scroll through chat history
- **Up / Down** — recall what you typed before
- **Tab** — complete the `@name` you're typing from who's online
- **Esc** — clear the current input line

## Mentions

Tag someone by writing `@name` in a message:

- The `@name` is highlighted for everyone, so it stands out in the log.
- When **you** are named, the mention is shown in reverse highlight and your
  terminal **flashes and beeps** — even if you turned the bell off with `/bell`.
- While typing a mention, press **Tab** to complete the name from the people
  currently online (yourself included). If several match, Tab fills in as far as
  the shared prefix; type another letter and Tab again.

Matching is case-insensitive, and a nick is letters, digits, `_`, `.` or `-`.

## Local chat log

All chat (regular messages and `/me` actions) is written to **`lanchat.db`**, a
SQLite file kept next to the script. On startup the most recent messages are
restored into the window, so you pick up where you left off.

- `/clear` only wipes the screen — the stored log is left intact.
- Transient system notices (joins, leaves, the welcome line) are *not* stored.
- Up to the last **200** messages are restored on launch (tunable via
  `HISTORY_LIMIT` in `root_chat.py`).

Inspect the log directly with any SQLite tool:

```sh
sqlite3 lanchat.db "SELECT ts, nick, text FROM messages ORDER BY id;"
```

Schema:

| column     | meaning                                  |
| ---------- | ---------------------------------------- |
| `id`       | row id                                   |
| `ts`       | `HH:MM` as shown in the UI               |
| `saved_at` | epoch seconds (keeps the full date)      |
| `kind`     | `msg` or `action`                        |
| `nick`     | sender's nickname                        |
| `text`     | message body                             |

To start fresh, just delete the file: `rm lanchat.db`.

## How it works

- A single UDP socket bound to port **50000** broadcasts to `255.255.255.255`.
- The same socket carries chat messages *and* presence pings (a heartbeat every
  3 seconds; peers are dropped after 10 seconds of silence).
- There is no central server — every instance is a peer that hears every other
  instance on the LAN.

## Troubleshooting

- **No one shows up?** A firewall may be blocking UDP port 50000, or your network
  may not forward broadcast traffic (common on guest / isolated Wi-Fi). Everyone
  must be on the same subnet.
- **`root-chat: command not found`** — open a new terminal, or `source` your rc
  file as shown above.
- **Garbled display** — make your terminal window a bit larger; the UI needs at
  least a few rows and ~20 columns.
