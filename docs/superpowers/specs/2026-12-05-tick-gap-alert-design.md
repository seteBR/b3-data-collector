# Tick gap alert — design (short)

**Status:** P2 of the source list Felipe approved on 2026-12-05. Alert channel chosen by Felipe: **Telegram, using
the existing bot, plus a mesh operator message.**

## Why
- Tick-by-tick (RV/DERIV) is the only intraday source.
- B3 serves a tick day for exactly 28 calendar days (probed 2026-12-03). After that the day is lost for good.
- The 21-day look-back retries a missing day twice a day. A day still missing after a week of retries needs a
  human, while there is time left. Logging is not enough: someone has to be told.

## What counts as a gap
- A weekday `d` with `today-27 ≤ d ≤ today-7`. That means at least ~12 automatic retries have already happened and
  at least one day is left before B3 drops it.
- `d` is a gap when **B3 had a trading session that day** and the archive is missing either tick file:
  `b3/tick_by_tick/rv/ticks/year=YYYY/d.parquet` or `.../deriv/ticks/...`.
- **How "trading session" is known:** the TradeInformationConsolidated (P1) file for `d` exists in the archive. B3
  publishes it for every session, and answers 400 for holidays and weekends.
  - No holiday calendar is needed, and holidays never alert.
  - **Accepted blind spot (Codex note 2):** if P1 is also missing for `d` (both feeds failed), `d` is not flagged.
    P1's look-back only refills days up to 21 days old, so a double outage longer than that can miss an alert for good.
    P1's own failures still fail its unit (exit 1), and a run with `--since` refills P1 from B3's ~360-day window.
    A double outage of that length is accepted as rare. There is no extra machinery for it.

## Design
- **`tick_by_tick/gap_check.py`:**
  - `find_tick_gaps(today) -> list[(date, missing_feeds)]`. It uses only `s3_object_exists` on the archive (cheap,
    no B3 calls).
  - `main()`:
    - same `archive_reachable()` guard; archive down means exit 1 plus an alert "archive unreachable";
    - the scan itself is wrapped too: any exception while checking keys (e.g. a later NFS error) sends one alert
      "archive check failed: <error>" and exits 1 (Codex note 1);
    - gaps found means one alert listing each date, its missing feeds and **days left** (`d + 28 - today`), then exit 1;
    - no gaps means exit 0, no message.
  - The alert repeats daily while a gap persists, as a reminder with a countdown.
- **Delivery (`common.send_alert(text)`), best-effort.** Each channel is independent, and a failing channel is logged,
  never raised:
  1. **Telegram:** POST `https://api.telegram.org/bot<TOKEN>/sendMessage` with `chat_id` and `text`, 10 s timeout.
     Token and chat id come from `.env` (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`), the same bot as the laptop's
     `notify-remote`. They are copied without printing into b3collect's 0600 `.env`. Unset means the channel is
     skipped.
  2. **Mesh operator message:** sent once the Dell7K is enrolled in the session mesh, a separate step that needs
     Felipe's word for the hub. Until then the channel is skipped. Its config keys are added with the enrollment,
     not now.
- **Deploy:** `b3-collector-gapcheck.service` + `.timer`, daily at **20:00** America/Sao_Paulo (after the 18:00
  runs), `Persistent=true`, user `b3collect`. Same unit shape as the others.

## Approaches considered
1. **Separate daily check using P1 as the trading calendar (chosen):** cheap, and no holiday list to maintain.
2. Alert from inside the ticks runner when a date fails: rejected. It fires on every transient failure, which is
   noise; the look-back usually heals those.
3. A holiday calendar (python `holidays` / B3 list): rejected. Another dependency that can go stale; P1 already
   knows.

## Anti-goals
- Never alert on holidays, and never before seven calendar days have elapsed (Codex note 3).
- Never let an alert failure break the check.
- Never print or log the bot token.

## Left to the builder
Message wording; whether the RV and DERIV lines are grouped per date.
