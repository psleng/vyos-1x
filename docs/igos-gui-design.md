# igOS GUI backend (flask-react-web): memory, start-up time and gaps

Status: **Draft (2026-12-16)** — the numbers are measured; the plans are not
started. Sections 1-6 are the memory budget, section 7 the start-up time and
section 8 the missing features, still to be discussed.

Scope: the web GUI backend (`flask.service`, gunicorn with one gevent worker,
from the `flask-react-dev` repository): how much RAM it uses and what the
small igOS designs can give it, why it takes about 40 s to start, and what
it does not do yet. The React front end is static files served by nginx and
is not part of this. Related: `igos-feature-requests.md` F3 (web CLI) and F10
(clock steps), `igos-gui-security-findings.md`.

---

## 1. Budget

From the hardware owner (2026-12-16):

| Item | Value |
|---|---|
| RAM of the smallest design | 1 GB |
| Used by the processor itself | about 100 MB |
| **RAM available to igOS** | **about 900 MB** |
| Memory the GUI (`flask.service`: gunicorn master and worker) can have | **100 MB** |
| `ttyd` web shells | Not counted in the 100 MB |
| Is the GUI required? | Yes, always |

The 1.8 GB test unit (10.10.50.165) has twice the RAM, so it hides problems
that the small designs will have.

## 2. What it uses today

Measured on 10.10.50.165, image 999.202612152107, Python 3.11, 2026-12-15.
RSS is resident memory as `ps` reports it; it counts pages shared between
the gunicorn master and its worker in both.

| Process | RSS |
|---|---|
| flask worker (gunicorn, gevent), 15 s after start | 99 MB |
| flask worker, 45 s after start and from then on | **154 MB** |
| gunicorn master | 26-31 MB |
| Flask service total (master + worker, upper bound) | **about 185 MB** |

Three separate starts under gunicorn (after a reboot, by hand, and under
systemd) all reached 154 MB and stayed there. With the GUI idle the worker
does not grow.

For scale, other igOS services on the same unit (RSS): `vyos-http-api-server`
94 MB, `vyos-configd` 95 MB, `interfaces_wwan_main` 73 MB, `igos-cloud-proxy`
63 MB. The unit used about 720-870 MB of its 1.8 GB with the GUI healthy.

**Over budget.** 154 MB for the worker is 54 MB above the 100 MB budget
before counting the master (the true cost of the master is less than its RSS,
see section 6).

### 2.1 What is not the problem

- **Not 620 MB.** An earlier note in `igos-feature-requests.md` said a normal
  start peaks at about 620 MB. That figure came from a one-off
  `python -c "import wsgi"` outside gunicorn (no gevent patching), which also
  runs the start-up fetch jobs in real threads. It is not what the service
  does. Under gunicorn the peak is the 154 MB above.
- **Not the 1 GB runaway.** The worker growing past 1 GB on 2026-12-15 was a
  clock step: the modem set the clock to 1980 and NTP stepped it forward, and
  APScheduler built a list of every missed job run (feature request F10, fixed
  in `flask-jf`, to be tested). That is a defect to remove, not a footprint to
  budget for.

## 3. Where the 154 MB goes

Measured on a development PC (Python 3.12, aarch64) by importing the application
in a fresh interpreter. The absolute numbers differ from the unit, but the
shares do not; the import alone (119 MB) is close to the unit's steady 154 MB,
so the footprint is code and objects, not runtime data.

| Item | Size | Note |
|---|---|---|
| bare interpreter | 10 MB | |
| whole application imported | **119 MB** | `import app`, 1 s |
| Python objects alive after import | 79 MB | by `tracemalloc` |
| of which code objects loaded by the importer | 46 MB | every `.pyc` loaded |
| of which SQLAlchemy | 19 MB | 56 app files use it (local sqlite) |
| of which pydantic | 4 MB | plus the Rust core, outside `tracemalloc` |
| of which the application itself | 1.6 MB | |
| all 536 pydantic models built | **+38 MB** | 482 of them are deferred at start |
| `flask_socketio` (with flask, engineio) | +32 MB | measured alone |
| `sqlalchemy` | +26 MB | measured alone |
| `apscheduler` | +14 MB | measured alone |
| `requests` | +17 MB | measured alone |

Libraries measured alone share dependencies, so they do not add up.

Pydantic models are built on first use (`app/dto.py`, commit `9f2a02ea`).
Opening every GUI page builds them all: at most +38 MB, which is how the 99
MB at 15 s becomes 154 MB, together with the start-up fetch jobs.

Unused weight: `netmiko`, `ntc_templates` and `pyvyos` are in
`requirements.txt` but nothing imports them. They cost image size, not RAM.

## 4. Options

Saving is for the worker. "Measured" means measured on the development PC.

| # | Option | Saving | Evidence | Effort / risk |
|---|---|---|---|---|
| 1 | Import `paramiko` only when MFA login runs (`app/auth/routes.py`) | about 4 MB | measured | Low |
| 2 | `PYTHONOPTIMIZE=2` (no docstrings or asserts) | about 3 MB | measured | Not worth it: about 1,000 lines in the app use `assert` and would stop checking |
| 3 | Remove the gunicorn master (run the gevent server directly, or let systemd supervise the worker) | up to the master's unshared part, 10-30 MB | not measured (needs PSS) | Medium: signals, reload, the 2 s stop timeout |
| 4 | `MALLOC_ARENA_MAX=2` and trimming in `flask.service` | 10-30 MB typical for a threaded program | not measured | Low; measure first |
| 5 | Swap or zram for the GUI cgroup, so idle import-time pages are compressed | the idle part of the 154 MB, perhaps 40-60 MB | not measured; is there swap on the unit? | Low if zram exists, otherwise a kernel change |
| 6 | Load the models and routes of rarely used pages on first visit | up to +38 MB models and part of the 46 MB code | partly measured | High: many modules; the pages must still work |
| 7 | Fewer threads: one `ThreadPoolExecutor` per job today (`JOB_EXECUTORS`) | a few MB and fewer arenas | not measured | Low |
| 8 | Replace SQLAlchemy's ORM for the GUI's small local database | up to 20-25 MB | measured (SQLAlchemy objects) | High: 56 files |
| 9 | A lighter backend (not Flask, SQLAlchemy and pydantic) | most of it | estimate | Very high; a rewrite |

None of 1, 2 or 7 alone changes the class. Reaching 100 MB needs a
combination of 3, 4, 5 and 6, and possibly 8, and the measurements in section 6
decide which.

## 5. Plan

1. **Measure on a unit** (section 6) to replace the "not measured" entries.
   Most important: PSS (shared pages counted once) of master and worker, and
   whether the unit has swap or zram.
2. **Safety net first:** `MemoryHigh` and `MemoryMax` on `flask.service` and
   `Restart=on-failure`, so a runaway is throttled and restarted instead of
   starving the unit. The limit must be above the real steady state, so it
   is set after step 3, and a first value of about 250 MB for the whole
   service leaves room above the 185 MB measured today.
3. **Quick wins:** options 1, 4 and 7, then re-measure.
4. **Structural:** options 3 and 5; then 6 if still over.
5. **Hold the line:** a test that fails the build when `import app` grows past
   a threshold, and a smoketest that reads the worker's PSS after the pages
   have been opened.

## 6. Measurements to take on a unit

```
# PSS and RSS of the master and the worker
for p in $(pgrep -f 'bin/gunicorn'); do
  sudo grep -E '^(Rss|Pss|Private_Dirty|Swap):' /proc/$p/smaps_rollup | tr '\n' ' '; echo " pid $p"
done

# swap and zram
free -m; swapon --show; zramctl 2>/dev/null

# worker memory by phase: right after start, after opening every GUI page
ps -o rss= -p <worker pid>

# threads and malloc arenas of the worker
ls /proc/<worker pid>/task | wc -l
```

Repeat with `MALLOC_ARENA_MAX=2` (`systemctl edit flask`) and compare. Do the
page walk as an administrator so every model is built.

## 7. Start-up time

A user cannot log in to the GUI until about **3 minutes after power-on**. The
wait has three parts, one after the other.

### 7.1 Timeline

From the journal of 10.10.50.165, boot of 2026-12-15 17:23:41 (the times are
after power-on):

| After power-on | Event |
|---|---|
| 0:00 | kernel starts |
| 1:17 | `vyos-configd` receives `init`: the configuration commit begins |
| 1:19 - 2:42 | the commit runs about 25 conf-mode scripts, 1-5 s each (83 s) |
| 2:23 | the `service_https` script starts nginx; `flask.service` starts with it |
| 2:42 | the commit ends |
| about 3:05 | the worker has finished `create_app()` and the GUI answers (an **estimate**: Flask start plus the 40-45 s measured later on a warm system; the 2026-12-16 measurements below are higher) |

On another boot (the one with the failed container commit) the console shows
NICs settled at 67 s, the configuration mounted at 90 s and the commit
finished at 217 s, so the GUI came later still. The first 77 s before the
commit (kernel, NIC wait, mounting the configuration) is outside this
document.

#### 7.1.1 Measured 2026-12-16 (image 999.202612160307, build with the clock fixes)

Same unit. Times are seconds after the kernel starts, from the journal; the
GUI time of the second boot is from polling `https://<unit>/` from another
machine.

| Event | First boot of the image | Second boot |
|---|---|---|
| configuration mounted | 105 s | 90 s |
| `vyos-configd` `init` (commit starts) | 128 s | not captured |
| nginx and `flask.service` start | 202 s | 173 s |
| last commit script | 203.5 s | 174.6 s |
| nginx answers with the "starting" page (503) | not captured | about 176 s |
| **GUI answers (HTTP 200)** | **about 345-355 s** (the starting marker was gone between 2:17 and 2:32 after Flask started) | **about 258 s** (286 s after the reboot command, which includes about 28 s of shutdown and firmware) |
| Flask start to ready | about 150 s | about 85 s |

The first boot of the image was measured while commands were being run on the
unit and its GUI time was inferred, so this is **not** a clean comparison. The
controlled test below replaces the conclusion drawn from it.

#### 7.1.2 Controlled test: `.pyc` files deleted or present (2026-12-16, same unit)

Four reboots, each measured only by polling `https://<unit>/` from another
machine (nothing run on the unit until 90 s after the GUI answered). Boots A
and C had every `.pyc` deleted under `/opt/flask/flask` and the igOS Python
library (550 files written during the boot); B and D had them present (none
written).

| Boot | `.pyc` | Last commit script | nginx up | GUI answers | Flask start to ready |
|---|---|---|---|---|---|
| A | deleted | 177.8 s | 177 s | 265 s | about 88 s |
| B | present | 175.2 s | 175 s | 253 s | about 78 s |
| C | deleted | 183.6 s | 184 s | 272 s | about 88 s |
| D | present | 174.8 s | 176 s | 254 s | about 78 s |

Compiling the bytecode costs about **15 s** (268 s against 253 s on average,
about 6 %): about 6 s in the commit and about 10 s in the Flask start. A
normal boot takes about **4 min 15 s** to the GUI either way. The earlier
"90 s" was wrong: the first boot of the image was slower by some 75 s that the
`.pyc` files do not explain (the cause is not found: first-run work such as the
GUI database, or the load of the checks I was running, are candidates).

Even a boot with the `.pyc` files present is longer than the 40-45 s a warm
`systemctl start flask` takes, because Flask starts at the end of the commit
and then shares two cores with the rest of the boot (the HTTP API, the cloud
agent, the cellular manager).

### 7.2 What starts Flask

- `flask.service` has `Wants=`, `After=` and `WantedBy=nginx.service`.
- nginx has `After=vyos-router.service` and is started by
  `src/conf_mode/service_https.py`, which is one of the last scripts of the
  commit.
- So the 40-45 s Flask start (section 7.3) begins only after almost the whole
  commit, and the two run together at the end, on two slow cores.
- `flask.service` also has `PartOf=nginx.service`: **any restart of nginx
  restarts Flask**. `service_https` restarts nginx when the HTTPS
  configuration changes, so a certificate or port change takes the GUI down
  for another 40-45 s, with a loss of the page the user is on.

### 7.3 Inside the Flask start (40-45 s)

After `systemctl start flask` on the unit, HTTP answers 503 at 15 s and 30 s
and 200 by 40-45 s, with the worker at 60-95 % of a core. nginx serves the
"starting" page while `/run/flask/starting` exists; `wsgi.py` removes it when
`create_app()` returns. The one-shot fetch jobs (about 30 s of VyOS API
calls) already run in the background after that. An `import wsgi` outside
gunicorn took 61 s on the same unit; on a development PC `import app` takes
about 1 s, so the unit's slow cores matter most.

**The image ships no compiled bytecode.** There is no `.pyc` for the Flask
application (one file under `app/`) or the igOS Python library:
`vyos-1x/debian/rules` deletes every `__pycache__` directory before
installing (upstream VyOS does the same), and nothing regenerates them. Python
compiles on first import and keeps the result in the persistent overlay, which
makes later boots slightly faster. The controlled test (section 7.1.2) shows
that this costs about 15 s per boot where the files are missing, not the 90 s
first suggested.

After that, the time goes to (not measured in detail on the unit):

- loading and unmarshalling about 400 modules (`.pyc` files);
- creating the 536 pydantic model classes, even though their schemas are
  deferred (a stack dump of a slow start was inside pydantic class
  creation);
- SQLAlchemy model declarations (56 files);
- `create_app()`: blueprints, scheduler, the database, `celery_init_app`.

### 7.4 Options

| # | Option | Saves | Evidence | Risk |
|---|---|---|---|---|
| S1 | Start Flask early, in parallel with the commit: drop `After=` and `WantedBy=nginx.service`, listen only on 127.0.0.1 as today, and let nginx (still started by the commit) put the GUI in front of it | most of the 85 s that Flask takes after nginx starts (second boot), less if it then slows the commit | the timeline above; not tried | Medium: the fetch jobs run before the API is ready and must retry (the retry jobs exist); Flask and the commit then share two cores |
| S2 | Remove `PartOf=nginx.service` so an HTTPS change does not restart Flask | the 40-45 s outage on every nginx restart | reasoned | Low; check that nothing relies on the restart |
| S3 | Load fewer modules and models at start (memory option 6) | part of the 40-45 s, and RAM | not measured | High: many modules |
| S4 | Compile the bytecode at build time (`python3 -m compileall --invalidation-mode checked-hash`, a hook after the packages are installed, for `/opt/flask/flask` and the igOS Python library), so the first boot compiles nothing | about 15 s on the first boot after an install; nothing on later boots | **measured 2026-12-16** (section 7.1.2): 550 files compiled cost about 15 s of a 4 min 15 s boot | Low. Hash-based files do not depend on file times, which the image build normalises; the `.pyc` files add a few MB to the image. Worth doing, but small |
| S5 | A shorter commit: fewer or faster conf-mode scripts | part of the 83 s | not measured | Outside the GUI |

### 7.5 To measure on a unit

```
systemd-analyze critical-chain flask.service
systemd-analyze blame | head -30
journalctl -b -o short-monotonic | grep -E 'vyos-configd|nginx|flask|vyos-router'
python3 -X importtime -c 'import sys; sys.path.insert(0,"/opt/flask/flask"); import wsgi' 2> /tmp/imports.txt
```

and the time from `Started` of `flask.service` to the first 200 with the
configuration already committed, with and without S4.

## 8. Missing features

To be discussed with the owner. Known so far:

- Web CLI in the GUI at the user's level: `igos-feature-requests.md` F3
  (page built; ttyd and security pieces missing).

Add the rest here, each with who needs it, what exists today and the gap, in
the form used by `igos-feature-requests.md`; promote a large one to its own
design document and leave a pointer here.

## 9. Open questions

- What is the real PSS cost of the master and the worker?
- Does the small design have swap or zram, and may a compressed swap be
  added?
- Which GUI pages are used on the small designs? The models of pages that are
  never opened are never built, so a smaller product feature set may fit.
- What is the target for the time to the login page, and may Flask start
  before the commit ends (S1)?
- Which features are missing (section 8)?

---

## Revision notes

- 2026-12-16: Document created as the GUI memory budget. Budget from the
  hardware owner; footprint measured on 10.10.50.165 (2026-12-15) and on a
  development PC. Corrects the 620 MB start-up figure in
  `igos-feature-requests.md`.
- 2026-12-16: Renamed `igos-gui-memory-design.md` to `igos-gui-design.md` and
  widened to start-up time and missing features. The 100 MB budget excludes
  `ttyd`.
