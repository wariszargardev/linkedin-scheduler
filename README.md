# Dynamic LinkedIn Scheduler (0 AI Tokens)

Reads `day-*/post.md` (LinkedIn section) and `card.png` from `D:\Social Media\content-pack` and schedules them directly using LinkedIn's native scheduler at `11:00 AM` and `6:00 PM` (system local time, PKT).

- **Zero AI tokens** when running.
- **Persistent login:** Signs into LinkedIn once in `.chrome-profile/` (uses Google Chrome by default; pass `--browser msedge` for Edge).
- **Auto-resume & no duplicates:** Saves every scheduled post to `state.json` and `scheduled-log.csv`. Future runs automatically continue on the next open slot after your last scheduled post.

## Quick Commands (run from this folder)

### 1. Preview the remaining Days 12–26 schedule (`--dry-run`)
```powershell
.\run.ps1 --from-day 12 --to-day 26 --dry-run
```

### 2. Test with 3 posts first
```powershell
.\run.ps1 --from-day 12 --to-day 26 --limit 3
```

### 3. Schedule the rest of Days 12–26 (finishes 30 days)
```powershell
.\run.ps1 --from-day 12 --to-day 26
```

### 4. Future scheduling (Day 27 onward / up to Day 200)
LinkedIn's native scheduler accepts dates up to ~89 days ahead from today. Use `--max-ahead-days 88` so the script schedules everything currently allowed and stops safely before disabled dates:

```powershell
# Export the full remaining plan to CSV without posting:
.\run.ps1 --from-day 27 --to-day 200 --dry-run --export-plan full-plan.csv

# Schedule everything within LinkedIn's ~88-day window (run again next month for the next batch):
.\run.ps1 --from-day 27 --to-day 200 --max-ahead-days 88

# Or schedule a fixed number of days (e.g., 10 or 15 days):
.\run.ps1 --from-day 27 --days 10
.\run.ps1 --from-day 27 --days 15
```

## Useful Flags
- `--from-day N` / `--to-day M`: Day folder range to include (default `--from-day 12`).
- `--days K`: Cap by number of calendar days (`K * 2` posts).
- `--max-ahead-days N` / `--until YYYY-MM-DD`: Cap slots within LinkedIn's ~89-day calendar window.
- `--export-plan FILE`: Save the generated plan to a CSV file.
- `--limit N`: Cap total posts in this run (good for batching 10–15 at a time).
- `--times "11:00 AM,6:00 PM"`: Custom daily slots.
- `--order wave|sequential`: `wave` (default) posts all main tips first, then `part-01`, `part-02`, `part-03`.
- `--dry-run`: Print the planned schedule without opening the browser.
