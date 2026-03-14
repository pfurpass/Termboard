#!/usr/bin/env python3
"""
termboard — local Kanban board in the terminal
No cloud, no accounts, everything in JSON.
"""

import json
import os
import sys
import time
import subprocess
import argparse
import shutil
from datetime import datetime, date, timedelta
from pathlib import Path

# ── ANSI Colors ────────────────────────────────────────────────────────────────
R  = "\033[0m"       # reset
B  = "\033[1m"       # bold
DIM= "\033[2m"       # dim
IT = "\033[3m"       # italic

# Foreground
FG_WHITE   = "\033[97m"
FG_BLACK   = "\033[30m"
FG_RED     = "\033[91m"
FG_GREEN   = "\033[92m"
FG_YELLOW  = "\033[93m"
FG_BLUE    = "\033[94m"
FG_MAGENTA = "\033[95m"
FG_CYAN    = "\033[96m"
FG_GRAY    = "\033[90m"

# Background
BG_DARK    = "\033[48;5;236m"
BG_COL1    = "\033[48;5;235m"
BG_COL2    = "\033[48;5;235m"
BG_COL3    = "\033[48;5;235m"
BG_RED     = "\033[41m"
BG_GREEN   = "\033[42m"
BG_YELLOW  = "\033[43m"

CLEAR      = "\033[2J\033[H"
HIDE_CURSOR= "\033[?25l"
SHOW_CURSOR= "\033[?25h"

# ── Priority colors ────────────────────────────────────────────────────────────
PRIO_COLOR = {
    1: FG_RED    + B,   # !1 critical
    2: FG_YELLOW + B,   # !2 high
    3: FG_CYAN,         # !3 normal (default)
    0: FG_GRAY,         # no prio
}
PRIO_LABEL = {1: "🔴", 2: "🟡", 3: "🔵", 0: "  "}
PRIO_NAME  = {1: "critical", 2: "high", 3: "normal", 0: "—"}

# ── Columns ────────────────────────────────────────────────────────────────────
COLS       = ["todo", "doing", "done"]
COL_ALIAS  = {
    "todo": "todo", "backlog": "todo", "t": "todo",
    "doing": "doing", "in-progress": "doing", "wip": "doing", "d": "doing",
    "done": "done", "finished": "done", "complete": "done", "x": "done",
}
COL_HEADER = {"todo": "TODO", "doing": "IN PROGRESS", "done": "DONE"}
COL_COLOR  = {"todo": FG_BLUE, "doing": FG_YELLOW, "done": FG_GREEN}
COL_ICON   = {"todo": "○", "doing": "◐", "done": "●"}

# ── Data layer ─────────────────────────────────────────────────────────────────

def find_git_root() -> Path | None:
    """Walk up from CWD looking for a .git directory."""
    p = Path.cwd()
    while p != p.parent:
        if (p / ".git").exists():
            return p
        p = p.parent
    return None


def board_path() -> Path:
    """
    If inside a git repo → .termboard.json in repo root.
    Otherwise          → ~/.termboard/<cwd-name>.json
    """
    git_root = find_git_root()
    if git_root:
        return git_root / ".termboard.json"
    home_dir = Path.home() / ".termboard"
    home_dir.mkdir(exist_ok=True)
    name = Path.cwd().name.replace(" ", "_") or "default"
    return home_dir / f"{name}.json"


def board_name() -> str:
    p = board_path()
    git_root = find_git_root()
    if git_root:
        return git_root.name
    return p.stem


def load_board() -> dict:
    p = board_path()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    return {"cards": [], "next_id": 1}


def save_board(data: dict):
    board_path().write_text(json.dumps(data, indent=2, ensure_ascii=False))


def next_id(data: dict) -> int:
    n = data.get("next_id", 1)
    data["next_id"] = n + 1
    return n


# ── Card helpers ───────────────────────────────────────────────────────────────

def parse_title(raw: str) -> tuple[str, list[str], int]:
    """
    Extract tags (#tag), priority (!1/!2/!3) from raw title string.
    Returns (clean_title, tags, priority).
    """
    words = raw.split()
    tags, prio = [], 0
    clean = []
    for w in words:
        if w.startswith("#"):
            tags.append(w[1:].lower())
        elif w in ("!1", "!2", "!3"):
            prio = int(w[1])
        else:
            clean.append(w)
    return " ".join(clean), tags, prio


def find_card(data: dict, ref: str) -> dict | None:
    """Find by numeric ID (plain or #N) or by partial title match (case-insensitive)."""
    ref = ref.strip().lstrip("#")
    # Try numeric ID
    if ref.isdigit():
        cid = int(ref)
        for c in data["cards"]:
            if c["id"] == cid:
                return c
    # Partial title
    ref_lo = ref.lower()
    matches = [c for c in data["cards"] if ref_lo in c["title"].lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(f"{FG_YELLOW}⚠  Ambiguous — use the ID instead:{R}")
        for c in matches:
            print(f"   [{c['id']}] {c['title']}")
        return None
    return None


def due_status(due_str: str | None) -> tuple[str, str]:
    """Returns (label, color) for a due date string 'YYYY-MM-DD'."""
    if not due_str:
        return "", FG_GRAY
    try:
        d = date.fromisoformat(due_str)
    except ValueError:
        return f"⚠ {due_str}", FG_RED
    today = date.today()
    delta = (d - today).days
    if delta < 0:
        return f"🚨 {due_str} ({abs(delta)}d overdue)", FG_RED + B
    elif delta == 0:
        return f"⏰ today", FG_RED
    elif delta == 1:
        return f"⏰ tomorrow", FG_YELLOW
    elif delta <= 3:
        return f"📅 {due_str} ({delta}d)", FG_YELLOW
    else:
        return f"📅 {due_str}", FG_GRAY


# ── Rendering ──────────────────────────────────────────────────────────────────

def term_width() -> int:
    return shutil.get_terminal_size((100, 40)).columns


def truncate(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def render_board(data: dict, filter_tag: str = "", compact: bool = False):
    cards = data["cards"]
    if filter_tag:
        cards = [c for c in cards if filter_tag.lower() in [t.lower() for t in c.get("tags", [])]]

    tw = term_width()
    col_w = max(24, (tw - 6) // 3)

    cols_data = {col: [c for c in cards if c["col"] == col] for col in COLS}

    # ── Header ────────────────────────────────────────────────────────────────
    name = board_name()
    ts   = datetime.now().strftime("%H:%M:%S")
    tag_hint = f"  {FG_CYAN}#{filter_tag}{R}" if filter_tag else ""
    title_line = f" 📋  {B}{FG_WHITE}Termboard{R}  {FG_GRAY}{DIM}{name}{R}{tag_hint}"
    time_str   = f"{FG_GRAY}{DIM}{ts}{R} "

    top = "╭" + "─" * (tw - 2) + "╮"
    bot = "╰" + "─" * (tw - 2) + "╯"
    sep = "│" + " " * (tw - 2) + "│"

    print(f"\n{FG_GRAY}{top}{R}")
    padding = tw - 2 - visible_len(title_line) - visible_len(time_str) - 2
    print(f"{FG_GRAY}│{R}{title_line}{' ' * max(0, padding)}{time_str}{FG_GRAY}│{R}")
    print(f"{FG_GRAY}│{R}{' ' * (tw - 2)}{FG_GRAY}│{R}")

    # ── Column headers ────────────────────────────────────────────────────────
    row = "│ "
    for col in COLS:
        cnt   = len(cols_data[col])
        color = COL_COLOR[col]
        icon  = COL_ICON[col]
        hdr   = f"{color}{B}{icon} {COL_HEADER[col]}{R} {FG_GRAY}({cnt}){R}"
        row  += pad_to(hdr, col_w + 2)
    row += " │"
    print(f"{FG_GRAY}{row}{R}")

    # Column separator lines
    row = "│ "
    for col in COLS:
        color = COL_COLOR[col]
        row  += f"{color}{'─' * (col_w)}{R}  "
    row += "│"
    print(f"{FG_GRAY}{row}{R}")

    # ── Cards ─────────────────────────────────────────────────────────────────
    max_rows = max((len(v) for v in cols_data.values()), default=0)
    if max_rows == 0:
        empty = "│" + " " * (tw - 2) + "│"
        print(f"{FG_GRAY}{empty}{R}")
        hint = f"   {FG_GRAY}{IT}No cards yet. Try: termboard add \"describe your task\"{R}"
        pad  = tw - 2 - visible_len(hint)
        print(f"{FG_GRAY}│{R}{hint}{' ' * max(0, pad)}{FG_GRAY}│{R}")
        print(f"{FG_GRAY}{empty}{R}")
    else:
        for i in range(max_rows):
            row = "│ "
            for col in COLS:
                cell_cards = cols_data[col]
                if i < len(cell_cards):
                    row += render_card_cell(cell_cards[i], col, col_w)
                else:
                    row += " " * (col_w + 2)
            row += "│"
            print(f"{FG_GRAY}{row}{R}")

            # Due-date sub-line (skip in compact mode)
            if not compact:
                has_due = any(
                    cols_data[col][i].get("due") if i < len(cols_data[col]) else None
                    for col in COLS
                )
                if has_due:
                    row2 = "│ "
                    for col in COLS:
                        cell_cards = cols_data[col]
                        if i < len(cell_cards) and cell_cards[i].get("due"):
                            due_lbl, due_col = due_status(cell_cards[i]["due"])
                            cell = f"  {due_col}{DIM}{due_lbl}{R}"
                            row2 += pad_to(cell, col_w + 2)
                        else:
                            row2 += " " * (col_w + 2)
                    row2 += "│"
                    print(f"{FG_GRAY}{row2}{R}")

    print(f"{FG_GRAY}{sep}{R}")
    # ── Footer ────────────────────────────────────────────────────────────────
    total = len(data["cards"])
    done  = len([c for c in data["cards"] if c["col"] == "done"])
    overdue = len([c for c in data["cards"] if c.get("due") and
                   date.fromisoformat(c["due"]) < date.today() and c["col"] != "done"])
    foot = f" {FG_GRAY}{DIM}{total} cards · {done} done"
    if overdue:
        foot += f" · {FG_RED}{B}{overdue} overdue{R}{FG_GRAY}{DIM}"
    foot += f"  ·  {board_path()}{R}"
    pad  = tw - 2 - visible_len(foot)
    print(f"{FG_GRAY}│{R}{foot}{' ' * max(0, pad)}{FG_GRAY}│{R}")
    print(f"{FG_GRAY}{bot}{R}\n")


def render_card_cell(card: dict, col: str, col_w: int) -> str:
    prio  = card.get("priority", 0)
    tags  = card.get("tags", [])
    title = card["title"]
    cid   = card["id"]

    icon  = PRIO_LABEL.get(prio, "  ")
    pc    = PRIO_COLOR.get(prio, R)

    done_mark = f"{FG_GREEN}✓{R} " if col == "done" else "  "
    id_str    = f"{FG_GRAY}{DIM}#{cid}{R}"

    tag_str = ""
    if tags:
        tag_str = " " + " ".join(f"{FG_CYAN}{DIM}#{t}{R}" for t in tags[:2])
        if len(tags) > 2:
            tag_str += f"{FG_GRAY}+{len(tags)-2}{R}"

    title_max = col_w - 8 - len("".join(tags[:2])) - 4
    short     = truncate(title, max(8, title_max))
    cell      = f"{done_mark}{icon} {pc}{short}{R}{tag_str} {id_str}"
    return pad_to(cell, col_w + 2)


def pad_to(s: str, width: int) -> str:
    """Pad string to visible width, accounting for ANSI escape codes."""
    vl = visible_len(s)
    return s + " " * max(0, width - vl)


def visible_len(s: str) -> int:
    """Length of string without ANSI escape sequences."""
    import re
    return len(re.sub(r'\033\[[^m]*m', '', s))


# ── Commands ───────────────────────────────────────────────────────────────────

def cmd_add(args):
    data = load_board()
    title, tags, prio = parse_title(args.title)
    if not title.strip():
        print(f"{FG_RED}✗  Title cannot be empty.{R}")
        sys.exit(1)

    # Extra tags from --tag flag
    if args.tag:
        tags += [t.lstrip("#").lower() for t in args.tag]

    # Priority override
    if args.priority:
        prio = args.priority

    # Due date
    due = None
    if args.due:
        try:
            due = date.fromisoformat(args.due).isoformat()
        except ValueError:
            # Try relative: "3d", "1w"
            if args.due.endswith("d") and args.due[:-1].isdigit():
                due = (date.today() + timedelta(days=int(args.due[:-1]))).isoformat()
            elif args.due.endswith("w") and args.due[:-1].isdigit():
                due = (date.today() + timedelta(weeks=int(args.due[:-1]))).isoformat()
            else:
                print(f"{FG_RED}✗  Invalid date '{args.due}'. Use: YYYY-MM-DD, 3d, 2w{R}")
                sys.exit(1)

    col_target = COL_ALIAS.get(args.col or "todo", "todo")

    card = {
        "id":       next_id(data),
        "title":    title,
        "col":      col_target,
        "priority": prio,
        "tags":     tags,
        "due":      due,
        "created":  date.today().isoformat(),
        "notes":    "",
    }
    data["cards"].append(card)
    save_board(data)

    picon  = PRIO_LABEL.get(prio, "  ")
    pcol   = PRIO_COLOR.get(prio, R)
    tag_s  = ("  " + " ".join(f"{FG_CYAN}#{t}{R}" for t in tags)) if tags else ""
    due_s  = ""
    if due:
        dl, dc = due_status(due)
        due_s = f"  {dc}{dl}{R}"
    print(f"\n  {FG_GREEN}+{R}  {picon} {pcol}{B}{title}{R}{tag_s}{due_s}  {FG_GRAY}#{card['id']} → {col_target}{R}\n")


def cmd_move(args):
    data  = load_board()
    card  = find_card(data, args.ref)
    if not card:
        print(f"{FG_RED}✗  Card not found: {args.ref}{R}")
        sys.exit(1)
    col = COL_ALIAS.get(args.col.lower(), None)
    if not col:
        print(f"{FG_RED}✗  Unknown column '{args.col}'. Valid: todo, doing, done{R}")
        sys.exit(1)
    old = card["col"]
    card["col"] = col
    if col == "done" and not card.get("done_at"):
        card["done_at"] = date.today().isoformat()
    save_board(data)
    arrow = f"{COL_COLOR[old]}{COL_HEADER[old]}{R} → {COL_COLOR[col]}{COL_HEADER[col]}{R}"
    print(f"\n  {FG_CYAN}→{R}  {B}{card['title']}{R}  {arrow}\n")


def cmd_done(args):
    """Shortcut: move card to done."""
    data = load_board()
    card = find_card(data, args.ref)
    if not card:
        print(f"{FG_RED}✗  Card not found: {args.ref}{R}")
        sys.exit(1)
    card["col"]     = "done"
    card["done_at"] = date.today().isoformat()
    save_board(data)
    print(f"\n  {FG_GREEN}✓{R}  {B}{card['title']}{R}  {FG_GRAY}→ done{R}\n")


def cmd_remove(args):
    data  = load_board()
    card  = find_card(data, args.ref)
    if not card:
        print(f"{FG_RED}✗  Card not found: {args.ref}{R}")
        sys.exit(1)
    data["cards"].remove(card)
    save_board(data)
    print(f"\n  {FG_RED}✗{R}  {DIM}{card['title']}{R}  {FG_GRAY}removed{R}\n")


def cmd_list(args):
    data = load_board()
    render_board(data, filter_tag=args.tag or "")


def cmd_watch(args):
    print(HIDE_CURSOR, end="", flush=True)
    try:
        while True:
            data = load_board()
            print(CLEAR, end="", flush=True)
            render_board(data, filter_tag=args.tag or "")
            hint = f"  {FG_GRAY}{DIM}Refreshing every {args.interval}s  ·  Ctrl+C to quit{R}\n"
            print(hint)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        print(SHOW_CURSOR, end="", flush=True)
        print()


def cmd_stats(args):
    data   = load_board()
    cards  = data["cards"]
    today  = date.today()
    week_ago = today - timedelta(days=7)

    total      = len(cards)
    in_todo    = len([c for c in cards if c["col"] == "todo"])
    in_doing   = len([c for c in cards if c["col"] == "doing"])
    in_done    = len([c for c in cards if c["col"] == "done"])

    done_week  = [c for c in cards if c["col"] == "done" and
                  c.get("done_at") and date.fromisoformat(c["done_at"]) >= week_ago]
    added_week = [c for c in cards if
                  c.get("created") and date.fromisoformat(c["created"]) >= week_ago]

    overdue    = [c for c in cards if c.get("due") and c["col"] != "done" and
                  date.fromisoformat(c["due"]) < today]

    # Collect all tags
    tag_counts: dict[str, int] = {}
    for c in cards:
        for t in c.get("tags", []):
            tag_counts[t] = tag_counts.get(t, 0) + 1

    # ── Output ────────────────────────────────────────────────────────────────
    tw = min(term_width(), 70)
    bar_w = 30

    def pbar(n, total, color):
        if total == 0:
            filled = 0
        else:
            filled = int(bar_w * n / total)
        return f"{color}{'█' * filled}{FG_GRAY}{'░' * (bar_w - filled)}{R}"

    done_pct = int(100 * in_done / total) if total else 0

    print(f"\n  {B}{FG_WHITE}📊  Termboard Stats{R}  {FG_GRAY}{DIM}{board_name()}{R}\n")
    print(f"  {FG_GRAY}{'─' * (tw - 4)}{R}\n")

    print(f"  {B}Progress{R}")
    print(f"  {pbar(in_done, total, FG_GREEN)}  {FG_GREEN}{B}{done_pct}%{R} complete\n")

    print(f"  {FG_BLUE}○{R}  Todo         {B}{in_todo:>3}{R}")
    print(f"  {FG_YELLOW}◐{R}  In Progress  {B}{in_doing:>3}{R}")
    print(f"  {FG_GREEN}●{R}  Done         {B}{in_done:>3}{R}")
    print(f"  {FG_GRAY}{'─' * 24}{R}")
    print(f"     Total        {B}{total:>3}{R}\n")

    print(f"  {FG_GRAY}{'─' * (tw - 4)}{R}\n")
    print(f"  {B}This week{R}")
    print(f"  {FG_GREEN}✓{R}  Completed      {B}{FG_GREEN}{len(done_week)}{R}")
    print(f"  {FG_CYAN}+{R}  Added          {B}{FG_CYAN}{len(added_week)}{R}")

    velocity = len(done_week) - len(added_week)
    vcolor   = FG_GREEN if velocity >= 0 else FG_RED
    vsign    = "+" if velocity >= 0 else ""
    print(f"  {'↑' if velocity >= 0 else '↓'}  Balance        {B}{vcolor}{vsign}{velocity}{R}\n")

    if overdue:
        print(f"  {FG_GRAY}{'─' * (tw - 4)}{R}\n")
        print(f"  {FG_RED}{B}⚠  Overdue ({len(overdue)}){R}")
        for c in overdue[:5]:
            dl, dc = due_status(c["due"])
            print(f"  {FG_GRAY}·{R}  {c['title']}  {dc}{dl}{R}  {FG_GRAY}#{c['id']}{R}")
        if len(overdue) > 5:
            print(f"  {FG_GRAY}  ... and {len(overdue) - 5} more{R}")
        print()

    if tag_counts:
        print(f"  {FG_GRAY}{'─' * (tw - 4)}{R}\n")
        print(f"  {B}Top Tags{R}")
        for tag, cnt in sorted(tag_counts.items(), key=lambda x: -x[1])[:6]:
            bar = f"{FG_CYAN}{'▪' * cnt}{R}"
            print(f"  {FG_CYAN}#{tag:<16}{R} {bar}  {FG_GRAY}{cnt}{R}")
        print()

    if done_week:
        print(f"  {FG_GRAY}{'─' * (tw - 4)}{R}\n")
        print(f"  {B}Recently completed{R}")
        for c in sorted(done_week, key=lambda x: x.get("done_at", ""), reverse=True)[:4]:
            print(f"  {FG_GREEN}✓{R}  {c['title']}  {FG_GRAY}{c.get('done_at','')}{R}")
        print()

    print()


def cmd_edit(args):
    """Edit card title, tags, priority, due-date."""
    data = load_board()
    card = find_card(data, args.ref)
    if not card:
        print(f"{FG_RED}✗  Card not found: {args.ref}{R}")
        sys.exit(1)

    if args.title:
        title, tags, prio = parse_title(args.title)
        card["title"] = title or card["title"]
        if tags: card["tags"] = tags
        if prio: card["priority"] = prio
    if args.tag:
        card["tags"] = [t.lstrip("#").lower() for t in args.tag]
    if args.priority is not None:
        card["priority"] = args.priority
    if args.due:
        try:
            card["due"] = date.fromisoformat(args.due).isoformat()
        except ValueError:
            if args.due in ("none", "clear", "-"):
                card["due"] = None
            else:
                print(f"{FG_RED}✗  Invalid date{R}")
                sys.exit(1)
    if args.notes is not None:
        card["notes"] = args.notes

    save_board(data)
    print(f"\n  {FG_CYAN}✎{R}  {B}{card['title']}{R}  {FG_GRAY}updated{R}\n")


def cmd_boards(args):
    """List all known boards."""
    home_dir = Path.home() / ".termboard"
    paths = []

    git_root = find_git_root()
    if git_root:
        p = git_root / ".termboard.json"
        if p.exists():
            paths.append(("git", p))

    if home_dir.exists():
        for f in sorted(home_dir.glob("*.json")):
            paths.append(("~", f))

    print(f"\n  {B}Known Boards{R}\n")
    if not paths:
        print(f"  {FG_GRAY}No boards found.{R}\n")
        return

    current = board_path()
    for kind, p in paths:
        mark = f"  {FG_GREEN}▶{R} " if p == current else "    "
        d    = json.loads(p.read_text()) if p.exists() else {"cards": []}
        cnt  = len(d.get("cards", []))
        done = len([c for c in d.get("cards", []) if c["col"] == "done"])
        print(f"{mark}{FG_GRAY}[{kind}]{R}  {B}{p.stem}{R}  {FG_GRAY}{cnt} cards · {done} ✓  {DIM}{p}{R}")
    print()


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    # ── Pre-process argv ──────────────────────────────────────────────────────
    # 1. `termboard doing #3`  →  `termboard move #3 doing`
    # 2. `termboard todo #3`   →  `termboard move #3 todo`
    # (aliases like wip, backlog, in-progress also work)
    REAL_CMDS = {"add", "move", "mv", "done", "remove", "rm", "del",
                 "list", "ls", "board", "watch", "stats", "edit", "boards"}
    argv = sys.argv[1:]
    if argv and argv[0] not in REAL_CMDS and argv[0] in COL_ALIAS:
        col_arg = argv[0]
        rest    = argv[1:]
        sys.argv = [sys.argv[0], "move"] + rest + [col_arg]
    ap = argparse.ArgumentParser(
        prog="termboard",
        description="📋  Local Kanban board in the terminal",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  termboard add "Fix login bug !2 #backend" --due 3d
  termboard add "Dark mode #frontend" --col todo
  termboard move "login bug" doing
  termboard done 1
  termboard list
  termboard list --tag backend
  termboard watch
  termboard stats
  termboard boards
  termboard edit 1 --priority 1 --due 2025-12-31
  termboard remove 3
        """,
    )
    sub = ap.add_subparsers(dest="cmd")

    # add
    p_add = sub.add_parser("add", help="Add a new card")
    p_add.add_argument("title", help='Title (inline tags with #tag, priority with !1/!2/!3)')
    p_add.add_argument("--col", "-c", default="todo", help="Target column (todo/doing/done)")
    p_add.add_argument("--tag", "-t", nargs="+", help="Tags")
    p_add.add_argument("--priority", "-p", type=int, choices=[1, 2, 3], help="Priority (1=critical)")
    p_add.add_argument("--due", "-d", help="Due date (YYYY-MM-DD, 3d, 2w)")

    # move
    p_move = sub.add_parser("move", aliases=["mv"], help="Move a card to another column")
    p_move.add_argument("ref", help="Card name or ID")
    p_move.add_argument("col", help="Target column (todo/doing/done/wip/…)")

    # done
    p_done = sub.add_parser("done", help="Mark a card as done")
    p_done.add_argument("ref", help="Card name or ID")

    # remove
    p_rm = sub.add_parser("remove", aliases=["rm", "del"], help="Delete a card")
    p_rm.add_argument("ref", help="Card name or ID")

    # list
    p_list = sub.add_parser("list", aliases=["ls", "board"], help="Show the board")
    p_list.add_argument("--tag", "-t", help="Filter by tag")

    # watch
    p_watch = sub.add_parser("watch", help="Live view (like htop)")
    p_watch.add_argument("--tag", "-t", help="Filter by tag")
    p_watch.add_argument("--interval", "-i", type=float, default=2.0, help="Refresh interval in seconds")

    # stats
    sub.add_parser("stats", help="Productivity statistics")

    # edit
    p_edit = sub.add_parser("edit", help="Edit a card")
    p_edit.add_argument("ref", help="Card name or ID")
    p_edit.add_argument("--title", help="New title")
    p_edit.add_argument("--tag", nargs="+", help="Replace tags")
    p_edit.add_argument("--priority", type=int, choices=[0, 1, 2, 3])
    p_edit.add_argument("--due", help="Due date (YYYY-MM-DD or 'none')")
    p_edit.add_argument("--notes", help="Notes")

    # boards
    sub.add_parser("boards", help="List all known boards")

    # ── Default: list if no command ───────────────────────────────────────────
    args = ap.parse_args()
    if args.cmd is None:
        data = load_board()
        render_board(data)
        return

    dispatch = {
        "add":    cmd_add,
        "move":   cmd_move,   "mv":     cmd_move,
        "done":   cmd_done,
        "remove": cmd_remove, "rm":     cmd_remove, "del": cmd_remove,
        "list":   cmd_list,   "ls":     cmd_list,   "board": cmd_list,
        "watch":  cmd_watch,
        "stats":  cmd_stats,
        "edit":   cmd_edit,
        "boards": cmd_boards,
    }
    fn = dispatch.get(args.cmd)
    if fn:
        fn(args)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
