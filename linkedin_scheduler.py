"""Dynamic local LinkedIn post scheduler for Build Real Code content-pack.

Zero AI tokens during execution. Reads day-*/post.md and card.png directly,
tracks scheduled state in state.json so re-runs never duplicate posts, and
supports wave/sequential ordering for any day range or number of days.

Examples:
  # Preview next 30 days (starting after last scheduled slot in state.json):
  uv run --with playwright python linkedin_scheduler.py --from-day 12 --to-day 26 --days 30 --dry-run

  # Schedule first 5 posts (e.g. safe test batch):
  uv run --with playwright python linkedin_scheduler.py --from-day 12 --to-day 26 --limit 5

  # Later, schedule 10 more days from Day 27 onward (auto-continues dates):
  uv run --with playwright python linkedin_scheduler.py --from-day 27 --days 10
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PACK_DIR = SCRIPT_DIR.parent
STATE_PATH = SCRIPT_DIR / "state.json"
PROFILE_DIR = SCRIPT_DIR / ".chrome-profile"
EXPORT_CSV = SCRIPT_DIR / "scheduled-log.csv"

DAY_DIR_RE = re.compile(r"^day-(\d+)-")
LINKEDIN_SECTION_RE = re.compile(r"(?ms)^## LinkedIn.*?(?=^## |\Z)")
TEXT_BLOCK_RE = re.compile(r"(?ms)```text\r?\n(.*?)\r?\n```")


@dataclass
class PostItem:
    key: str
    day_num: int
    label: str
    folder: Path
    card_path: Path
    text: str


def extract_linkedin_text(post_md: Path) -> str | None:
    if not post_md.exists():
        return None
    raw = post_md.read_text(encoding="utf-8")
    sec = LINKEDIN_SECTION_RE.search(raw)
    if not sec:
        return None
    block = TEXT_BLOCK_RE.search(sec.group(0))
    if not block:
        return None
    return block.group(1).strip()


def discover_posts(
    pack_dir: Path,
    from_day: int,
    to_day: int | None,
    order: str,
) -> list[PostItem]:
    day_dirs: list[tuple[int, Path]] = []
    for entry in pack_dir.iterdir():
        if not entry.is_dir():
            continue
        m = DAY_DIR_RE.match(entry.name)
        if not m:
            continue
        num = int(m.group(1))
        if num < from_day:
            continue
        if to_day is not None and num > to_day:
            continue
        day_dirs.append((num, entry))
    day_dirs.sort(key=lambda x: x[0])

    def make_item(folder: Path, day_num: int, label: str, key: str) -> PostItem | None:
        text = extract_linkedin_text(folder / "post.md")
        card = folder / "card.png"
        if not text or not card.exists():
            return None
        return PostItem(
            key=key,
            day_num=day_num,
            label=label,
            folder=folder,
            card_path=card,
            text=text,
        )

    items: list[PostItem] = []
    if order == "sequential":
        for num, d in day_dirs:
            main_item = make_item(d, num, f"{d.name} (main)", d.name)
            if main_item:
                items.append(main_item)
            dd = d / "deep-dive"
            if dd.is_dir():
                for p in sorted(dd.glob("part-*")):
                    if p.is_dir():
                        part_item = make_item(
                            p, num, f"{d.name} / {p.name}", f"{d.name}/{p.name}"
                        )
                        if part_item:
                            items.append(part_item)
        return items

    # Wave order: all main posts first, then part-01 across all days, part-02, part-03, ...
    max_parts = 0
    per_day_parts: dict[Path, list[Path]] = {}
    for num, d in day_dirs:
        main_item = make_item(d, num, f"{d.name} (main)", d.name)
        if main_item:
            items.append(main_item)
        dd = d / "deep-dive"
        parts = sorted(p for p in dd.glob("part-*") if p.is_dir()) if dd.is_dir() else []
        per_day_parts[d] = parts
        max_parts = max(max_parts, len(parts))

    for part_idx in range(max_parts):
        for num, d in day_dirs:
            parts = per_day_parts[d]
            if part_idx < len(parts):
                p = parts[part_idx]
                part_item = make_item(
                    p, num, f"{d.name} / {p.name}", f"{d.name}/{p.name}"
                )
                if part_item:
                    items.append(part_item)

    return items


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"scheduled": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    # Also write human-friendly CSV log
    rows = []
    for key, info in state.get("scheduled", {}).items():
        rows.append(
            {
                "key": key,
                "date": info.get("date", ""),
                "time": info.get("time", ""),
                "label": info.get("label", ""),
                "scheduled_at": info.get("scheduled_at", ""),
            }
        )
    rows.sort(key=lambda r: (r["date"], r["time"], r["key"]))
    with EXPORT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["key", "date", "time", "label", "scheduled_at"]
        )
        writer.writeheader()
        writer.writerows(rows)


def next_available_slot_start(
    state: dict,
    explicit_start: str | None,
    times: list[str],
) -> tuple[datetime, int]:
    """Return (start_date, time_index) so future runs auto-continue seamlessly."""
    if explicit_start:
        return datetime.strptime(explicit_start, "%Y-%m-%d"), 0

    scheduled = state.get("scheduled", {})
    if not scheduled:
        tomorrow = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        return tomorrow, 0

    # Find latest (date, time_idx) in state
    latest_dt = None
    latest_idx = -1
    for info in scheduled.values():
        d_str = info.get("date")
        t_str = info.get("time")
        if not d_str or not t_str:
            continue
        d_val = datetime.strptime(d_str, "%Y-%m-%d")
        t_idx = times.index(t_str) if t_str in times else len(times) - 1
        if latest_dt is None or (d_val, t_idx) > (latest_dt, latest_idx):
            latest_dt = d_val
            latest_idx = t_idx

    if latest_dt is None:
        tomorrow = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        return tomorrow, 0

    next_idx = latest_idx + 1
    if next_idx >= len(times):
        return latest_dt + timedelta(days=1), 0
    return latest_dt, next_idx


def assign_slots(
    items: list[PostItem],
    start_date: datetime,
    start_time_idx: int,
    times: list[str],
) -> list[tuple[PostItem, str, str]]:
    assigned: list[tuple[PostItem, str, str]] = []
    cur_date = start_date
    cur_idx = start_time_idx
    for item in items:
        assigned.append((item, cur_date.strftime("%Y-%m-%d"), times[cur_idx]))
        cur_idx += 1
        if cur_idx >= len(times):
            cur_idx = 0
            cur_date += timedelta(days=1)
    return assigned


def find_browser_exe(browser: str) -> tuple[str, Path]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    chrome_candidates = [
        Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
        Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
        local_app / "Google/Chrome/Application/chrome.exe",
    ]
    edge_candidates = [
        Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
        Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe"),
    ]
    groups = (
        [("chrome", chrome_candidates), ("msedge", edge_candidates)]
        if browser in ("chrome", "auto")
        else [("msedge", edge_candidates), ("chrome", chrome_candidates)]
    )
    for name, paths in groups:
        for p in paths:
            if p.is_file():
                return name, p
    raise RuntimeError("Could not find Chrome or Edge executable.")


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def launch_browser(playwright, headless: bool, browser: str = "chrome"):
    """Launch real Chrome/Edge without automation flags so Google OAuth works."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    name, exe = find_browser_exe(browser)
    port = pick_free_port()
    cmd = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1280,900",
    ]
    if headless:
        cmd.append("--headless=new")
    cmd.append("https://www.linkedin.com/feed/")

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cdp_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{cdp_url}/json/version", timeout=1.0) as r:
                if r.status == 200:
                    break
        except Exception:
            time.sleep(0.25)
    else:
        proc.terminate()
        raise RuntimeError(f"{name} did not open CDP port {port} in time. Close any existing script browser window and retry.")

    cdp_browser = playwright.chromium.connect_over_cdp(cdp_url)
    ctx = cdp_browser.contexts[0]
    print(f"Launched real {name} (CDP port {port})", flush=True)
    return ctx, proc, cdp_browser


def goto_feed(page, force: bool = False) -> None:
    if force or "/feed" not in page.url:
        try:
            page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            if "interrupted by another navigation" not in str(exc):
                raise
    page.wait_for_timeout(2000)


def ensure_logged_in(page) -> None:
    goto_feed(page, force=False)
    if "/login" in page.url or "/uas/login" in page.url or "/checkpoint" in page.url:
        print("\n[LOGIN REQUIRED] Please sign in to LinkedIn in the Chrome window.", flush=True)
        sys.stdout.flush()
        input("Once your LinkedIn feed is loaded, press ENTER here to continue...")
        goto_feed(page, force=False)


def schedule_one_post(page, item: PostItem, date_yyyy_mm_dd: str, time_str: str) -> None:
    mm_dd_yyyy = datetime.strptime(date_yyyy_mm_dd, "%Y-%m-%d").strftime("%m/%d/%Y")

    # Always start from a clean feed so LinkedIn's SPA composer never stalls
    goto_feed(page, force=True)
    start_btn = page.get_by_role("button", name=re.compile(r"Start a post", re.I)).first
    start_btn.wait_for(state="visible", timeout=20000)
    start_btn.click()

    # Wait for composer modal & attach Media
    media_btn = page.get_by_role("button", name=re.compile(r"^Media$", re.I)).first
    media_btn.wait_for(state="visible", timeout=15000)
    with page.expect_file_chooser(timeout=15000) as fc_info:
        media_btn.click()
    fc_info.value.set_files(str(item.card_path))

    # Media modal -> click Next (or Done)
    next_btn = page.get_by_role("button", name=re.compile(r"^(Next|Done)$", re.I)).last
    next_btn.wait_for(state="visible", timeout=20000)
    next_btn.click()

    # Wait for composer editor and paste post text
    textbox = page.locator('div[role="textbox"]').first
    textbox.wait_for(state="visible", timeout=20000)
    textbox.click()
    textbox.fill(item.text)
    page.wait_for_timeout(800)

    # Open Schedule dialog (clock icon)
    sched_trigger = page.locator(
        'button[aria-label*="Schedule" i], a[aria-label*="Schedule" i]'
    ).first
    sched_trigger.wait_for(state="visible", timeout=15000)
    sched_trigger.click()

    # Fill Date* (mm/dd/yyyy) and Time* (h:mm AM/PM)
    date_input = page.get_by_label(re.compile(r"^Date", re.I)).first
    date_input.wait_for(state="visible", timeout=15000)
    date_input.click()
    date_input.fill(mm_dd_yyyy)
    date_input.press("Tab")

    time_input = page.get_by_label(re.compile(r"^Time", re.I)).first
    time_input.click()
    opt = page.locator('[data-testid="time-picker-option"]').filter(
        has_text=re.compile(rf"^\s*{re.escape(time_str)}\s*$", re.I)
    ).first
    try:
        opt.wait_for(state="visible", timeout=3000)
        opt.scroll_into_view_if_needed()
        opt.click()
    except Exception:
        time_input.fill(time_str)
        time_input.press("Escape")
    page.wait_for_timeout(500)

    # Click Confirm
    confirm_btn = page.get_by_role("button", name=re.compile(r"^Confirm$", re.I)).first
    confirm_btn.wait_for(state="visible", timeout=10000)
    if confirm_btn.is_disabled():
        raise RuntimeError(f"Confirm button remained disabled for {mm_dd_yyyy} {time_str}")
    confirm_btn.click()

    # Click final Schedule button in composer
    submit_btn = page.get_by_role("button", name=re.compile(r"^Schedule$", re.I)).last
    submit_btn.wait_for(state="visible", timeout=15000)
    submit_btn.click()

    # Wait for confirmation toast or modal dismissal
    toast = page.get_by_text(re.compile(r"Post scheduled", re.I)).first
    toast.wait_for(state="visible", timeout=25000)


def main() -> int:
    parser = argparse.ArgumentParser(description="Schedule content-pack posts on LinkedIn.")
    parser.add_argument("--pack-dir", type=Path, default=DEFAULT_PACK_DIR)
    parser.add_argument("--from-day", type=int, default=12)
    parser.add_argument("--to-day", type=int, default=None)
    parser.add_argument("--days", type=int, default=None, help="Number of calendar days to schedule (uses --times slots/day).")
    parser.add_argument("--limit", type=int, default=None, help="Max posts to schedule in this run.")
    parser.add_argument("--start-date", type=str, default=None, help="YYYY-MM-DD (default: auto-continue after last scheduled slot).")
    parser.add_argument("--until", type=str, default=None, help="Stop before exceeding YYYY-MM-DD.")
    parser.add_argument("--max-ahead-days", type=int, default=None, help="Cap slots to N days ahead from today (LinkedIn allows ~89).")
    parser.add_argument("--export-plan", type=Path, default=None, help="Write planned schedule rows to a CSV file.")
    parser.add_argument("--times", type=str, default="11:00 AM,6:00 PM", help="Comma-separated times per day.")
    parser.add_argument("--order", choices=("wave", "sequential"), default="wave")
    parser.add_argument("--delay-min", type=float, default=8.0)
    parser.add_argument("--delay-max", type=float, default=15.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="Include posts already marked scheduled in state.json.")
    parser.add_argument("--browser", choices=("chrome", "msedge", "auto"), default="chrome")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()

    times = [t.strip() for t in args.times.split(",") if t.strip()]
    if not times:
        print("Error: --times cannot be empty.", file=sys.stderr)
        return 1

    state = load_state(STATE_PATH)
    all_items = discover_posts(args.pack_dir, args.from_day, args.to_day, args.order)
    pending = [
        it for it in all_items
        if args.force or it.key not in state.get("scheduled", {})
    ]

    if args.days is not None:
        max_for_days = args.days * len(times)
        pending = pending[:max_for_days]
    if args.limit is not None:
        pending = pending[:args.limit]

    if not pending:
        print("Nothing pending to schedule for the requested filter.")
        return 0

    start_date, start_idx = next_available_slot_start(state, args.start_date, times)
    plan = assign_slots(pending, start_date, start_idx, times)

    cutoff_date: str | None = args.until
    if args.max_ahead_days is not None:
        max_dt = (datetime.now() + timedelta(days=args.max_ahead_days)).strftime("%Y-%m-%d")
        cutoff_date = min(cutoff_date, max_dt) if cutoff_date else max_dt
    if cutoff_date:
        before_count = len(plan)
        plan = [row for row in plan if row[1] <= cutoff_date]
        deferred = before_count - len(plan)
        if deferred:
            print(f"Capped at {cutoff_date}: {len(plan)} posts in window, {deferred} deferred for later.")

    if not plan:
        print("No posts fall within the requested date window.")
        return 0

    if args.export_plan:
        args.export_plan.parent.mkdir(parents=True, exist_ok=True)
        with args.export_plan.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["slot", "date", "time", "day_num", "key", "label", "text_chars", "card_path"],
            )
            writer.writeheader()
            for idx, (item, d_str, t_str) in enumerate(plan, 1):
                writer.writerow({
                    "slot": idx,
                    "date": d_str,
                    "time": t_str,
                    "day_num": item.day_num,
                    "key": item.key,
                    "label": item.label,
                    "text_chars": len(item.text),
                    "card_path": str(item.card_path),
                })
        print(f"Exported plan ({len(plan)} rows) -> {args.export_plan}")

    print(f"Planned {len(plan)} posts (order={args.order}, start={start_date.strftime('%Y-%m-%d')} {times[start_idx]}):")
    for idx, (item, d_str, t_str) in enumerate(plan, 1):
        print(f"  {idx:02d}. {d_str} {t_str:<8} | {item.label} ({len(item.text)} chars)")

    if args.dry_run:
        print("\n[DRY RUN] No posts were scheduled.")
        return 0

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx, proc, cdp_browser = launch_browser(p, headless=args.headless, browser=args.browser)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page)

            for idx, (item, d_str, t_str) in enumerate(plan, 1):
                print(f"\n[{idx}/{len(plan)}] Scheduling {item.label} -> {d_str} {t_str} ...", flush=True)
                schedule_one_post(page, item, d_str, t_str)
                state.setdefault("scheduled", {})[item.key] = {
                    "date": d_str,
                    "time": t_str,
                    "label": item.label,
                    "scheduled_at": datetime.now().isoformat(timespec="seconds"),
                }
                save_state(STATE_PATH, state)
                print(f"  OK -> saved to {STATE_PATH.name}", flush=True)

                if idx < len(plan):
                    wait_s = random.uniform(args.delay_min, args.delay_max)
                    print(f"  Waiting {wait_s:.1f}s before next post...", flush=True)
                    time.sleep(wait_s)
        finally:
            try:
                cdp_browser.close()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass

    print(f"\nDone! Total scheduled in {STATE_PATH.name}: {len(state.get('scheduled', {}))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
