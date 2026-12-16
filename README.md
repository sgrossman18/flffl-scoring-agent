# FLFFL Scorer

Automates weekly stat entry on flffl.com's scoring-assignments form: pulls
real NFL play-by-play from [nflverse](https://github.com/nflverse/nflverse-data),
matches players to your assigned teams' rosters, and fills in the form.

Verified end-to-end against the live site (ARI, week 1, 2026) — logged in,
filled every position tab, and confirmed on a fresh reopen that every value
persisted correctly, including Defense's yards-allowed and the computed
point totals matching the published scoring rules exactly.

> **Maintenance rule:** every fix or change is logged as a detailed GitHub
> pull request (what changed and why, how it was verified), and this README is
> updated in the same change: the relevant section, plus a numbered item under
> "Corrections made after going live" for bug fixes.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env   # then edit .env with your own FLFFL username/password
```

`.env` is gitignored and is only ever read locally by `main.py` — it's never
sent anywhere else.

## Usage

Run these from the project folder. macOS has no bare `python` command, and
the dependencies live in `.venv`, so either activate it first
(`source .venv/bin/activate`) or replace `python` below with `.venv/bin/python`.

```bash
python main.py                              # dry run for the CURRENT week (auto-detected), changes nothing
python main.py --live                       # actually fills the form and submits, current week
python main.py --week 1                     # dry run for a specific week
python main.py --week 1 --live --headed     # live, showing the browser so you can watch
python main.py --week 1 --teams ARI,BUF     # only specific teams instead of all assigned ones
```

`--week` defaults to today's date (in Central time, whatever timezone this Mac
is in) mapped onto the season schedule (`flffl_scorer/config.py`'s
`resolve_current_week`). The week rolls over at
**midnight Wednesday**, not Tuesday, so Monday Night Football cleanup runs
on Tuesday still target the week that just played. Update
`SEASON_WEEK1_START` there at the start of each new season.

## Scheduled runs

A launchd job (`com.flffl-scorer.weekly`) fires `run_scheduled.sh` **every
hour, on the hour**, and the script only goes ahead during three windows,
judged in **Central time** (`config.RUN_HOURS`, 32 runs a week), by calling
`main.py --window-check` first; outside a window it exits silently without
logging anything. Inside one it runs `main.py --live --refresh-stats` for the
auto-detected current week.

- **Thursday 10 PM → Friday 6 AM** (Thursday Night Football)
- **Sunday 4 PM → Monday 6 AM** (Sunday games)
- **Monday 11 PM → Tuesday 6 AM** (Monday Night Football)

Both endpoints are inclusive (e.g. the last Friday run is 6:00 AM). The
windows exist to approximate live scoring: FLFFL only enables a team's
"Enter Stats" button once its game is final, so each hourly run picks up
games as they finish. Runs are cheap to repeat: games whose "Enter Stats"
button is still disabled are skipped, and games already filled with
unchanged data are skipped too (see below). (Earlier schedules had
Tuesday/Friday 8 AM safety-net runs. The Tuesday ones never actually worked: the old Tuesday-rollover week logic made them
target the *next* week and exit with "No play-by-play rows found". The last
run in each window is now 6 AM, so a game whose data publishes later than
that waits for the next window.)

Each scheduled run is capped at 20 minutes (`RUN_TIMEOUT_SECS` in
`run_scheduled.sh`, enforced with perl's `alarm` since macOS has no GNU
`timeout`). A run that hits the cap is killed, logs `TIMED OUT`, raises a
macOS notification, and the next hourly run retries.

### Timezone

The windows are defined in Central time, **not** the Mac's timezone. They
used to be baked into the launchd job as local times, so when the Mac moved
to Los Angeles every window silently ran 2 hours late in Central terms (and
the week number, taken from the local date, flipped 2 hours late too). Now the
job just fires hourly in whatever timezone the Mac is in, and the Central-time
check (and the week calculation) happens in the code, including across
daylight-saving changes. To ask "would a run fire at this time?":

```bash
python main.py --window-check                       # now
python main.py --window-check --now 2026-11-01T16:00  # a time (no offset = Central)
```

(exit code 0 = inside a window, 10 = outside). To change the windows, edit
`RUN_HOURS` in `flffl_scorer/config.py`; no launchd change is needed.

The job is installed from a template tracked in this repo, so it can be
reviewed and reproduced:

```bash
./install_schedule.sh          # writes ~/Library/LaunchAgents/com.flffl-scorer.weekly.plist for THIS folder and (re)loads it
./install_schedule.sh --print  # just show the plist it would install
```

### Repeat runs: skip-unchanged and de-duplicated notifications

Because the same finished games are seen hourly, live runs keep a small
record in `logs/run_state.json` (live runs only — dry runs never read or
write it):

- **Skip-unchanged.** A team is skipped when its computed stats and the
  program's own source code are identical to the last time it was filled
  (`flffl_scorer/state.py`). This stops hourly re-submissions and, importantly,
  means anything you hand-enter on the site (e.g. points for a weird play)
  is left alone until that team's data actually changes. A code change
  (e.g. a stat-logic fix) forces everyone to be re-filled once. Pass
  `--force` to re-fill regardless.
- **Roster retry.** If a team was filled while a real player with stats was
  missing from FLFFL's roster (a traded/signed kicker, a new RB - the
  `player_not_on_roster` flag), the team is *not* skipped as "unchanged" next
  time. Every ~2.5 hours (`config.ROSTER_RETRY_MINUTES`) its form is re-opened
  and checked again; the moment the commissioner adds the player, **only that
  player** is filled. Everyone already on the form (and the game score) is left
  completely alone, and a newly listed player whose boxes already hold values
  (someone entered them by hand) is skipped too. You get one "newly rostered
  player(s) filled" notification. A player who is never added (an unowned
  backup) just keeps the flag, re-checked at that slow pace.
- **One alert per event.** Notifications fire only for something new: a team
  newly scored or whose stats changed, a weird play not already alerted, or a
  team newly flagged "data not ready". A routine run with nothing new is
  silent. Every notification is also echoed into `logs/scheduled_runs.log`
  as a `[notification]` line, so the log shows what was alerted. Failures
  still alert every run, since a persistent failure (e.g. the network is
  down overnight) is worth knowing about.
- Dry runs no longer send notifications.

Requirements: the Mac must be powered on and the user logged in (a GUI
LaunchAgent doesn't run at the login window or while fully shut down — if
the Mac was asleep, launchd runs the missed job as soon as it wakes; if it
was off, as soon as it's turned back on).

Every run writes to `logs/scheduled_runs.log` (a running history) in
addition to its own timestamped JSON audit log in `logs/`. A macOS
notification fires for new events and failures (see above;
`main.py`'s `notify_macos`) so you don't have to go check the terminal —
but the log is still the source of truth.

```bash
# Check it's loaded / see next scheduled run info:
launchctl print gui/$(id -u)/com.flffl-scorer.weekly

# Stop it:
launchctl bootout gui/$(id -u)/com.flffl-scorer.weekly

# Re-enable it after stopping:
./install_schedule.sh

# Trigger a run right now (for testing — this is a REAL --live run):
launchctl kickstart -k gui/$(id -u)/com.flffl-scorer.weekly
```

Every run — dry or live — writes a full audit log to `logs/` with exactly
what was computed and (on a live run) entered for every player, tab by tab.

### Manual-edit guard: don't overwrite scores someone changed by hand

FLFFL shows no "last updated" time, so the script compares instead. After each
live fill it records what it wrote for every player (in `logs/run_state.json`).
On the next run, before typing anything, it reads the form's current values and
compares them with that record:

- **matches** (or nothing there yet): untouched, safe to update;
- **differs** (`edited`): someone changed the player by hand, e.g. zeroed him or
  typed a score;
- **no record but values present** (`unrecorded`): entered by hand before we ever
  wrote that player.

A blank and a `0` count as the same. Anything flagged becomes a
`manual_edit_detected` weird play (printed, in the audit log, and notified once).
`--manual-guard` (default `config.MANUAL_EDIT_GUARD`) picks what happens next:

- `report` (**the current default - the dry run**): flag it but still fill as before;
- `enforce`: skip just that player (the rest of the team is still updated) and keep
  the old record, so he stays flagged until someone deals with him;
- `off`: no checking.

To overwrite a flagged player on purpose, run with `--force-player "Last, First"`
(several: separate with `;`). Not covered: a run that dies partway through a
team can leave values with no record, which then show as `unrecorded` (harmless
in `report`; in `enforce` fix it with `--force-player`). The plan is to leave it
on `report` for a week of real forms, check the reports have no false alarms,
then set `MANUAL_EDIT_GUARD = "enforce"`.

## Running in the cloud (GitHub Actions)

`.github/workflows/score.yml` runs the same scorer on GitHub's servers instead of
the Mac, so a sleeping laptop can't cause missed runs. It triggers hourly and uses
the same Central-time windows (`main.py --window-check`); each run is capped at
25 minutes and runs never overlap. Free for a public repo.

- **Credentials** are repository *secrets* (`FLFFL_USERNAME`, `FLFFL_PASSWORD`),
  never in the repo. Set them yourself: `gh secret set FLFFL_USERNAME`, then
  `gh secret set FLFFL_PASSWORD` (each prompts for the value).
- **Run state** (`logs/run_state.json`) is kept in the Actions cache between runs,
  with a 14-day backup copy as a workflow artifact. If it were ever lost, the next
  run re-fills every team once (and, with the manual-edit guard, flags values it
  has no record of).
- **Alerts** replace the macOS notifications: `ci/post_alerts.py` posts new weird
  plays, newly scored teams and failures to a standing issue titled "FLFFL scoring
  alerts" (assigned to the repo owner, so the GitHub mobile app / email notifies).
  The issue is public like the repo; it only contains team names and play text.
- **Safety switch:** scheduled runs do nothing until the repository variable
  `CLOUD_LIVE` is `true`. "Run workflow" by hand is a **dry run** (logs in and reads,
  writes nothing) unless you tick "live".

**Switching over** (do it between weeks, e.g. after Tuesday's last run and before
Thursday 10 PM Central, so the new week has no state to carry across):
1. Set the two secrets (above) and merge.
2. Actions tab → *Score week* → *Run workflow* (leave "live" unticked) and check the
   log shows `Logging in...` and the team list. This proves flffl.com accepts a
   login from GitHub's servers.
3. Turn the Mac's job off so two machines never fill live:
   `launchctl bootout gui/$(id -u)/com.flffl-scorer.weekly`
4. `gh variable set CLOUD_LIVE --body true`

**Going back** to the Mac: `gh variable set CLOUD_LIVE --body false`, then
`./install_schedule.sh`.

Caveats: GitHub's cron can start a run 5-30 minutes late (fine for hourly runs);
GitHub disables scheduled workflows in a public repo after 60 days without repo
activity (re-enable on the Actions tab).

**Known problem (found Nov 15, 2026): flffl.com refuses the login from GitHub's
servers.** The login POST comes back `406 Not Acceptable!` (a web-server firewall
response) from the runner, while the same login from the Mac works. Until that
changes, the cloud job can't log in and must not be switched on (`CLOUD_LIVE`).
The first dry run exposed it as "Teams:" with nothing after it, which looked like
success; the scorer now fails loudly instead (`LoginFailed` / "listed no teams").
To see what the login does on the runner, run the workflow with **debug** ticked
(`ci/debug_login.py`: response codes, redirects, cookie names, outbound IP; no page
text or credentials). Ways forward: ask whoever hosts flffl.com to allow the
runner, or run the job from a machine whose IP the site accepts (an always-on
computer at home, as a self-hosted runner), or keep the Mac awake.

## How it works

1. Downloads `play_by_play_<season>.csv` from nflverse (cached in
   `data_cache/`, refreshed automatically if the requested week isn't in the
   cached copy yet).
2. Computes per-player passing/rushing/receiving/kicking stats (including
   TDs) and per-team defensive stats directly from the raw plays (see
   `flffl_scorer/stats.py` — every formula has a comment explaining where it
   came from, mostly flffl.com's own published scoring rules page).
3. Matches FLFFL's "Last, First" roster names to nflverse's "F.Last" names
   (`flffl_scorer/name_match.py`), scoped per-team so a last-name match is
   almost always unique. A player with no matching plays that week (DNP) is
   left blank rather than filled with zeros. Nicknames the first-initial
   check can't see (FLFFL lists "Drew", nflverse has "A.Ogletree") are handled
   by an explicit `NAME_ALIASES` table in `flffl_scorer/config.py`, and a run
   flags likely candidates as `possible_name_mismatch` weird plays.
4. Logs into flffl.com, opens each assigned team's "enter stats" popup, and
   for each position tab fills in the raw counting stats — including the
   game score box at the top of every tab, which the site requires before it
   will correctly save the Defense section's data (its "Total" points-allowed
   field reads from that, not from anything entered on the Defense tab
   itself). Derived fields the page computes itself (Y/Carry, Y/Rec, FG%,
   Net Pts) are left alone so the site's own JavaScript calculates them.
5. Flags "weird plays" the form has no field for — see below.

## Weird plays

Some scoring plays don't fit FLFFL's per-player form at all: a non-QB throwing a pass (the
RB/WR forms have no Passing section), or any other touchdown that isn't a
normal pass/rush/defensive TD. `flffl_scorer/stats.py`'s
`find_unaccounted_touchdowns` and `find_non_qb_passers` catch these
generically — any touchdown not explained by a normal pass/rush/def/special
TD, or any pass attempt by someone not on the Quarterbacks tab — rather than
trying to enumerate every possible trick play.

**Punt/kickoff return TDs are the exception: they are entered.** The player
forms have no return-TD field (the team Defense tab's Spec TD doesn't credit
the individual returner), so the returner gets the TD in his **Rushing TD**
box with 0 carries and 0 yards (FLFFL's rushing bonus only calculates when
carries > 0, so a 0-carry TD can't trigger it). Which TD box is used doesn't
matter for scoring. The play is still reported as a `return_td` weird play,
saying whether it was entered. If the returner isn't on your roster tabs (or
matched ambiguously) nothing is entered and the report says so. Plays where
the ball changed hands on a fumble are left as flagged weird plays only,
because the returner column can name the fumbler rather than the scorer.

When a run finds one, it prints `⚠️ WEIRD PLAY` prominently to the console
with the player, play type, yardage, and (for touchdowns) the full play
description, and adds it under `"weird_plays"` in that team's audit log
entry. Nothing is auto-filled for these — they're flagged so you can
calculate the right point value and enter it manually / message the
commissioner, same as your normal workflow.

It also reports **players not on FLFFL's roster** (`player_not_on_roster`): anyone
who ran, caught or returned for the team but matched nobody on the team's form,
so their stats went nowhere (usually a trade or signing FLFFL's roster hasn't
caught up with). Nothing is entered for them. Pass-only players are left to the
non-QB-passer flag, and there is no activity threshold (13 players across 30
teams in week 9). **Kickers are checked too** (`find_unrostered_kickers`): a kicker
with an extra-point or field-goal attempt who matches nobody on the team's
Kickers list is reported the same way, since kickers are signed, released and
re-signed all the time and FLFFL's roster is often the wrong one. Week 9 found
two: BAL's J.Moody (1/1 FG, 1/1 XP; FLFFL lists only Tyler Loop) and NO's C.Smyth
(3/4 FG, 2/2 XP; FLFFL lists only Daniel Carlson).

The same `weird_plays` list also catches **ambiguous name matches**: if two
different FLFFL roster entries ever match to the same real player (the
`type` is `"ambiguous_name_match"`), neither gets filled and both are
flagged instead of guessing. This exists because of a real incident — see
below.

## Corrections made after going live (week 1)

Two bugs were found by cross-checking against nfl.com's official box score
after week 1's numbers looked off, both now fixed and covered by the notes
in `stats.py`/`name_match.py`:

1. **Attempts/carries/yards were wrong for nearly every QB.** The code
   excluded QB kneels entirely and didn't exclude sacks from pass attempts.
   nfl.com's official box score does the opposite of both: kneels count as
   rushing attempts (with their usual -1 yard), and sacks don't count
   toward passing attempts. Verified against Lamar Jackson's actual line
   (17/25, 324 yds; 7 car, 40 yds) after the fix.
2. **A worse one**: `name_match.match_player` returned the only same-last-name
   candidate on a team without checking the first name matched at all. This
   wrote a real teammate's entire stat line onto a different (genuinely DNP)
   player's row — confirmed for 3 players in week 1 (Kyle Allen got Josh
   Allen's line, Shedeur Sanders got an unrelated player's stats, Arian
   Smith got Geno Smith's rushing line). The first-initial check now always
   runs, and a second bug in `parse_flffl_name` — it didn't handle FLFFL's
   "Last, Jr., First" comma-separated suffix format, only "Last Jr., First"
   — is fixed too. The `ambiguous_name_match` weird-play check above is the
   general safety net so a future name-format surprise gets flagged instead
   of silently repeating this.
3. **The Monday scheduled run silently missed Monday Night Football.**
   `stats.download_pbp` only re-downloads the play-by-play file if the local
   cache is entirely missing — it never expires. The Monday 11pm run reused
   a copy cached earlier that day, before DEN@KC had finished, and both
   teams got submitted with essentially no data (safe — nobody got wrong
   stats, but 17 real players stayed incorrectly blank until manually
   caught up the next day). Fixed two ways: `run_scheduled.sh` now always
   passes `--refresh-stats` to force a fresh download every scheduled run,
   and `main.py` now separately detects "FLFFL shows this game final but we
   have zero play data for this team" as its own case — skipping that team
   and flagging it (with a notification) for a manual follow-up, instead of
   quietly submitting blanks for a team that obviously played.

4. **Week guard (added week 2, preventive).** FLFFL keeps last week's form
   enabled for a team until its next game is final, so on early-week runs
   (e.g. Friday) 15 teams had enabled week-1 forms while we held week-2
   data. They were only skipped because that data happened to be empty.
   `main.py` now reads the week from the popup header ("Quarterbacks - Week
   N", via `site.get_popup_week`) and refuses to fill any team whose form
   isn't for the week being scored (also refuses if the week can't be read),
   reporting `WEEK MISMATCH`. Side effect: you can't score a past week
   while the site is showing a newer one — that's intentional.

5. **"-Pick/Fum 6" and "-Safety" take counts, not points (fixed week 4).**
   The Defense tab's `-Pick/Fum 6` and `-Safety` boxes are multiplied by 6
   and 2 by the site's own JS (`CalculateOppDefPts`), but the code was
   entering the points (6 per pick/fumble-6, 2 per safety), so those events
   were subtracted from points allowed 6x / 2x too hard. `stats.py` now
   reports `opp_pick_fum6` / `opp_safety` as event counts (1 each). Weeks
   1-3 were deliberately NOT re-entered; the fix applies from week 4 on.

6. **"Fum Rec" now means the opponent's fumbles lost (fixed week 4).** It
   used to count any play where our team "recovered" something, which
   wrongly credited a blocked-field-goal recovery (DEN) and missed
   special-teams fumbles (a punt muff recovered by the kicking team). Per
   FLFFL's scoring, a defense only gets credit for a fumble the opponent
   fumbled and the defense recovered, so `stats.defense_stats` now counts
   each fumble slot where the opponent fumbled and we recovered, on any play
   type. Matches nfl.com's "fumbles lost" and agrees with nflverse's own
   `fumble_lost` flag for every game in weeks 1-4. Weeks 1-3 were not
   re-entered.

7. **Lateral plays gave the first receiver the whole play's yardage (fixed
   week 4).** On a catch followed by a lateral, `yards_gained` is the full
   play, so e.g. Schultz (HOU) was scored 28 receiving yards instead of 9.
   nfl.com credits the first receiver only up to the lateral, and gives the
   lateral recipient the rest as *receiving* yards with 0 receptions (plus the
   TD, if the lateral scored one); the passer keeps the full yards. Receiving
   and rushing yards now use nflverse's per-player columns, and lateral plays
   are flagged as weird plays. Verified against nfl.com for HOU (Schultz,
   Montgomery, Stroud) and SF (Evans, Samuel, Purdy). Past plays that were
   entered wrongly (not re-entered): wk1 BUF Coleman +10 yds / Shakir -10 yds;
   wk3 SF Evans +80 yds and a TD / Samuel -80 yds and a TD; wk4 HOU Schultz +19 yds /
   Montgomery -19 yds is corrected by re-running week 4. A *rushing* lateral
   (none seen yet) is flagged but not credited to the second runner, because
   nfl.com's convention for it hasn't been checked.

8. **Yardage-attribution guard (added week 4, after the week-3 Samuel
   lateral touchdown was mis-scored).** Samuel's 80-yard lateral TD was
   entered as 0 yds / 0 TD while Evans, who made the catch, got 114 yds and 2
   TDs (nfl.com: Samuel 0 rec / 80 yds / 1 TD; Evans 3 rec / 34 yds / 1 TD) —
   the lateral bug in item 7, whose week-3 entry predated the fix. Team-level
   totals can't catch this class of bug (the play's yards still land on
   *someone*, so they balance; a reconciliation of receivers vs passers was
   tried and proved useless for it). `stats.find_yardage_anomalies` checks each
   completed pass / run instead: the credited player's own yards (plus a
   recognized lateral recipient's) must add up to the play's yards, otherwise
   it's flagged as a `yardage_mismatch` weird play. Verified: 0 false alarms
   across weeks 1-4, and it flags all 4 lateral plays when the lateral flag is
   hidden to simulate nflverse missing one. Lateral plays themselves are also
   always flagged. This only catches yardage that doesn't add up; an
   independent cross-check of every player line against nfl.com's box score
   would catch more, but isn't built.
   (The week-3 entries were reconciled by hand on the site.)
   FLFFL's form has no week selector (only Team/position/Opp are submitted;
   it always shows a team's latest game), so a past week can't be re-opened
   and corrected by this tool.

9. **Defensive rushing/passing yards allowed now match the opponent's team
   line on nfl.com (fixed week 7).** `stats.defense_stats` summed yardage over
   every `run`/`pass` play, which (a) included two-point tries, so a 2-yard
   conversion run counted as 2 rushing yards allowed, and (b) left out QB
   kneel-downs, which nfl.com counts in the team rushing total (e.g. GB's three
   kneels lost 12 yards, so TB's week-4 rushing allowed was entered as 98
   instead of 86). Two-point tries are now excluded and kneels included (the
   same conventions the offensive side already used). Verified against nfl.com:
   DAL@PHI wk7 (team rushing 204) and GB@TB wk4 (86). Reconciling every team's
   rushing yards allowed against the opposing players' rushing totals went
   from 90 mismatches in 214 team-games (weeks 1-7) to 0. Rushing/passing
   yards-allowed boxes in weeks 1-6 were not re-entered; week 7 was re-filled
   only for the teams whose numbers actually changed.

10. **Nickname mismatches were silently skipped (fixed week 7).** The
   first-initial safety check (item 2) rightly refuses to match "Ogletree,
   Drew" to nflverse's "A.Ogletree" (Andrew "Drew" Ogletree, IND TE), so his
   catches were never entered (2 rec / 12 yds in week 7, 1 rec / 4 yds in week
   5). Loosening the check would reintroduce item 2, so instead there's an
   explicit `config.NAME_ALIASES` table (an alias overrides matching entirely;
   if the aliased player has no stats it's a DNP). Confirmed against nfl.com's
   box score (A. OGLETREE, 2 rec, 12 yds). Scanning all 28 rosters across weeks
   1-7 found no other case. To catch future ones, a run now reports a
   `possible_name_mismatch` weird play when exactly one unmatched FLFFL name and
   one unmatched player-with-stats share a last name; it only reports (those
   stats are not entered) until someone confirms the pair and adds an alias.
   Weeks 5 and 7 weren't re-entered.

11. **One hung run silently blocked every later scheduled run (fixed week 9).**
   The 2:06 AM Central run on Oct 30 hung (the Mac had gone back to sleep
   mid-run, killing the network connection without raising an error) and never
   exited. launchd doesn't start a new copy of a job that is still running, so
   from then until it was noticed on Nov 8 - the Oct 30 - Nov 1 window, the
   Nov 3 and Nov 5 windows, and the start of Nov 8 - no scheduled run happened
   and `scheduled_runs.log` simply stopped growing. Manual runs kept working,
   which hid it. Fix: `run_scheduled.sh` now kills any run after 20 minutes
   (a normal run is ~5), logs `TIMED OUT`, and sends a notification.

12. **Punt/kickoff return TDs weren't entered at all (fixed week 9).** They were
   flagged as `unaccounted_touchdown` (kickoffs only; punt return TDs weren't
   even flagged) and left for manual entry, so a returner with only a return
   TD showed DNP (e.g. LV's Dylan Laube, 95-yd kickoff return TD, week 8).
   Now the TD is added to the returner's Rushing TD box (0 carries / 0 yds)
   and reported as `return_td`; see "Weird plays". Past weeks weren't
   re-entered. Merging this changes the code fingerprint, so the next run
   re-fills every team once, which overwrites any hand-entered adjustments on
   already-filled teams for the current week.

   The same fix covers the team **Defense "Spec TD"**: it counts every
   punt/kickoff return TD by the team's returner. It was keyed on `defteam`,
   which is right for punts but wrong for kickoffs (nflverse lists the
   *receiving* team as `posteam` on kickoffs), so every kickoff return TD was
   missed on the Defense tab (LV, week 8). Checked across all 272 team-games so
   far this season: only LV week 8 changes.

   And a punt/kickoff return TD scored *against* a team now counts in that
   team's **"-Pick/Fum 6"** box (the punting/kicking team's), so it's backed
   out of points allowed. Punt return TDs were already counted by accident;
   kickoff return TDs against the kicking team were missed (NYJ, week 8).
   Same all-team-games comparison: only NYJ week 8 changes. (This replaces
   the old "Known limitations" entry that said these weren't backed out.)

13. **A player missing from FLFFL's roster was silently dropped (fixed week 9).**
   Audric Estime was traded CLE -> NO. FLFFL still listed him only on CLE (DNP),
   not on NO's form, so his week-9 line (15 car / 72 yds / 1 TD, 1 rec / 5 yds,
   verified against nfl.com) had nowhere to go, and nothing warned about it: the
   nickname check only fires when an unmatched FLFFL name shares a last name with
   an unmatched player. Now every such player is flagged as `player_not_on_roster`
   (the same scan also showed NO's J.Tyson, 4 rec / 30 yds, off the roster). Once
   the commissioner added Estime his line was entered by hand with a one-off script
   (only his fields, leaving the rest of NO's form untouched).

14. **A third fumble on one play was invisible (fixed week 10).** nflverse has
   columns for only TWO fumble/recovery pairs per play. SF at DAL's final
   play was a chain of laterals with three fumbles; the third (DAL's Steele,
   forced by Prysock) was recovered by SF's M.Sigle but exists only in the
   play description, so SF's "Fum Rec" was entered as 0 instead of 1 (worth
   2 points). `stats._extra_fumbles_lost_by_opponent` now reads the
   description for fumbles number 3 and up: the ball-holder is whoever
   recovered the previous fumble, and it counts when our defense recovers a
   fumble the other side was holding. Plays with a replay reversal are skipped
   because their text describes both versions (e.g. PHI/JAX week 5 has three
   "FUMBLES" in its text but they belong to a reversed play). Compared old vs.
   new code on all 300 team-games so far: only SF week 10 changes (Fum Rec 0
   -> 1). SF's week-10 form was corrected by hand with a one-off script
   (only the Fum Rec box).

15. **Fixing FLFFL's roster never made the scorer pick the player up (fixed week
   10).** ATL's Jake Moody and BAL's Riley Patterson were flagged
   `player_not_on_roster` (FLFFL still listed Nick Folk on ATL and Moody on BAL),
   which was correct - there was no box to type into. But once a team's stats are
   filled, later runs skip it as "unchanged", and a roster fix changes no stats,
   so the kickers stayed unscored until entered by hand. Teams with an unresolved
   `player_not_on_roster` flag are now re-checked (see "Roster retry" above),
   filling only newly listed players. Tested with a mocked form: newly listed
   player filled and nothing else touched, hand-entered values left alone, still
   missing -> nothing filled and the flag stays, a 30-minute-old check is
   throttled without even opening the form.

16. **A fumble lost through the end zone wasn't a "Fum Rec" (fixed week 11).**
   BAL's J.Hill fumbled at the CAR 1 and the ball went out of bounds in the end
   zone: a touchback, CAR ball. nflverse marks it `fumble_lost`, but no player
   recovered it, so the recovery columns are empty and CAR's "Fum Rec" was
   entered as 2 instead of 3. `stats._fumble_lost_by_touchback` now credits the
   defense when the opponent's last fumble on a play is lost, has no recovering
   team, and the play text says touchback. Compared old vs. new code on all
   326 team-games so far: two change - CAR week 11 (2 -> 3) and ATL week 8
   (0 -> 1; TB's B.Irving fumbled out of ATL's end zone). CAR's week-11 form
   was corrected by hand (only the Fum Rec box). Week 8 was not re-entered.

17. **A four-lateral play lost three ball carriers and 15 passing yards (fixed
   week 12).** CHI at DET ended on a catch with four laterals (St. Brown +9,
   J.Williams +9, Gibbs -6, Goff +3, Gibbs +11 = 26) and a 0-yard penalty. Two
   bugs: (a) passing yards - the QB's and the defense's "Pass" allowed - were
   summed from `yards_gained`, which said 11 for this play, instead of the
   `passing_yards` column (26), so Goff was entered as 298 (not 313) and CHI's
   defense as 288 (not 303); (b) nflverse has columns for the receiver and only
   ONE lateral recipient, so J.Williams (+9), Gibbs' -6 and Goff's +3 were
   lost (Williams entered 59 not 68, Gibbs 53 not 47). Now passing yards use
   `passing_yards` (sacks, which leave it empty, still count as negative yards
   allowed), and a completion lateraled two or more times is read step by step
   from the play description (`stats._reception_chain`). The chain is trusted
   only if it adds up exactly to the passing yards and has no fumble or replay
   reversal; otherwise the old columns are used and the play is flagged for a
   human (also when the columns happen to add up). The flag lists every step.
   A QB's receiving yards (Goff's 3) have no box on FLFFL's QB form. Compared
   old vs. new on all 330 team-games so far: only CHI/DET week 12 changes, and
   it matches nfl.com. The four boxes were corrected by hand. This supersedes
   item 8's description of the yardage check, which now compares against
   passing yards for catches.

18. **A kickoff fumble returned for a TD by the kicking team was a "Spec TD"
   (fixed week 12).** WAS at ARI: Duvernay fumbled the kickoff return, WAS's
   J.Magee recovered it and ran 24 yards for a touchdown. Every TD on a
   kickoff or punt was treated as a return TD (Spec TD), but a *return* TD is
   scored by the receiving team; here the kicking team's coverage unit scored,
   which is a defensive TD. `stats._is_return_td` now requires the scorer to
   be the receiving team (the offense on kickoffs, the defense on punts in
   nflverse's convention). A kicking-team TD counts as **Def TD**; on punts the
   punting team is `posteam`, so the old `defteam`-only Def TD check would have
   missed it, and it's no longer flagged as an unaccounted touchdown. The
   opposing team's "-Pick/Fum 6" is unchanged (it counted either way). Compared
   old vs. new on all 358 team-games so far: only WAS week 12 changes (Def TD
   0 -> 1, Spec TD 1 -> 0, nothing else). Those two boxes were corrected by
   hand on the live form. Merging this changes the code fingerprint, so the
   next run would re-fill every filled team once for the current week.

If you're ever unsure whether a past week's numbers are trustworthy,
cross-check a player or two against nfl.com's box score (Game Center →
STATS tab) the way this was caught.

## Playoff brackets

`make_brackets.py` builds the five bowls' playoff brackets as one PDF, one
landscape page per bowl, ready to post on League News in place of the
hand-made brackets used through 2025.

```bash
python make_brackets.py                                  # log in, read seeds + playoff scores, write brackets/FLFFL_Brackets_2026.pdf
python make_brackets.py --snapshot brackets/snapshot_2026-12-02.json   # re-render a saved read, no login
python make_brackets.py --results results.json           # take scores from a hand-written file instead
```

(Use `.venv/bin/python` if the venv isn't activated; see "Usage".) The PDF
only changes when you run this: nothing runs it on a schedule. Each run also
copies the PDF to `~/Downloads` (replacing the old copy); pass `--no-copy` to
skip that, or set `BRACKETS_COPY_TO` in `flffl_scorer/config.py`. Runs with
`--out` never copy.

- **Seeds** come from the Rankings (Playoff Seeds) page (`rankings.php`, which
  needs the `.env` login). Each team goes to the bowl in that page's Bowl
  column (16 consecutive ranks per bowl, checked) and is seeded 1-16 within
  it. Team names are printed as the site shows them, in capitals, with the
  seed after the name everywhere, e.g. `TEXAS POKES (1)`.
- **Look:** each page has a header band with the league banner (downloaded
  from flffl.com on every live run and kept at `brackets/banner.jpg`, so
  `--snapshot` runs use it too; without it the band is plain green). Each
  bowl has its own accent color (`BOWL_COLORS` in `flffl_scorer/brackets.py`).
  Winners are shaded in that color, losers greyed, and the champion gets a
  gold box and trophy.
- **Format** is the 2025 one: a fixed bracket with no reseeding, week 12
  pairing 1v16, 8v9, 4v13, 5v12, 3v14, 6v11, 7v10, 2v15 top to bottom.
  Every game's loser drops into the group playing for the places just below,
  so every place from 1st to 16th is decided: first-round losers play for
  9th-16th, second-round losers for 5th-8th, semifinal losers for 3rd, and
  the consolation groups split the same way. Losers meet in bracket order
  (the losers of 1v16 and 8v9 play each other). That is 8 games a week in
  weeks 12-15. The regular season ends with week 11, so the rankings page's
  seeds after week 11 are the final ones. The bowls, their page titles and
  the first playoff week are set in `config.py` (`BOWLS`,
  `PLAYOFF_FIRST_WEEK`).
- **No prizes** are printed, only places.
- **Scores** come from the Match-Ups by Week page (`match_ups.php`), read
  for each playoff week the page offers. The site marks each game's winner
  (blue, and a `*` on a tie's winner), and the bracket advances exactly the
  team the site marked, so ties follow the site's own tie-break rules.
- **Only finished weeks advance teams.** A week counts as finished once the
  next one has started (the week rolls over at midnight Wednesday, Central,
  as in "Usage"). Before that, the week's scores so far are printed but
  nobody moves on, and the page subtitle says "week N in progress". If the
  site's scores for a week come in late, pass `--final-through N` to say
  which week is the last finished one.
- **Pairings are cross-checked.** For every week the site has posted, each
  bracket game is compared with the site's pairing (the site posts each
  week's playoff pairings, by bowl, before it's played). Any difference is
  printed as a WARNING and the script exits with code 3. It would mean the
  site seeds or pairs a round differently from this bracket, so check the
  PDF before posting it.
- **Snapshots:** every live read saves the rankings and the playoff weeks'
  games to `brackets/snapshot_<date>.json`, which `--snapshot` re-renders
  without logging in.
- **Hand-written results** (`--results`) replace the site's scores: a JSON
  file of scores by week and team name
  (`{"scores": {"12": {"TEXAS POKES": 201.5, ...}}}`) in which every week
  counts as finished and the higher score wins. A tied game stops the run
  until its winner is listed under `"tiebreak_winners": {"12": ["TEXAS POKES"]}`.

Output goes to the gitignored `brackets/` folder: the PDF, plus the HTML it
was printed from.

## Known limitations

- **Two-point conversions**: FLFFL credits every offensive player involved
  (passer *and* rusher/receiver). The QB's single "2 Pt" box is filled with
  passing + rushing 2pt conversions combined; RB/WR's with
  rushing + receiving. This matches the rules page's wording ("all
  offensive players involved... receive 2 points") but hasn't been checked
  against a real 2pt play yet.
- **Kicker 2pt / fake-kick pass-run field** ("Pass/Run" under the Kickers
  tab's TD section) isn't automated at all (very rare) — left blank always.
- **Roster staleness**: if FLFFL's listed player for a slot (e.g. a team's
  kicker) doesn't match who actually played, that player correctly shows as
  DNP — this is a roster/depth-chart issue on FLFFL's side, not something
  this tool can fix.

## Files

- `main.py` — CLI entry point
- `flffl_scorer/stats.py` — nflverse data → stat lines, weird-play detection
- `flffl_scorer/name_match.py` — FLFFL name ↔ nflverse name matching
- `flffl_scorer/site.py` — Playwright browser automation
- `flffl_scorer/config.py` — team codes, season schedule / current-week detection, bowls
- `make_brackets.py` and `flffl_scorer/brackets.py` — playoff bracket PDF (see "Playoff brackets")
- `run_scheduled.sh` — wrapper the launchd job runs every hour; it only acts inside the Central-time windows (see "Scheduled runs")
- `launchd/com.flffl-scorer.weekly.plist.template` and `install_schedule.sh` — the launchd job definition and its installer
