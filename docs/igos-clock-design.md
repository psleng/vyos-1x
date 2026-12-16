# igOS system clock without NTP

Units may have no NTP (no Internet, UDP 123 blocked, never onboarded) and
their RTC only lasts about a day on its supercap. The clock is still needed:
certificate and revocation-list checks, schedules, logs, and temporary
accounts (`system login user <name> valid-until`). igOS keeps the clock
sensible in layers and always reports where the time came from.

## Sources, best first

| Source | How | Trusted |
|---|---|---|
| NTP | chrony: configured servers, plus servers learned by DHCP (option 42) and DHCPv6 (`/run/chrony-dhcp`) | yes |
| GNSS | **none yet.** The clock service no longer reads modems; only the wwan manager knows where they are. Planned: gpsd feeding a chrony reference clock (`igos-wwan-gps-design.md` §7) | n/a |
| Cellular network (NITZ) | wwan manager only (`interfaces wwan <if> network-time`, on by default, `disable` to turn off). The clock service does not read modems, so without a wwan interface there is no cellular time | yes |
| HTTPS | `Date` of PerleCLOUD (when `service cloud` is set), the update-check server, and `system clock fallback https-server`; the certificate chain and host name are verified, not its dates | yes |
| Browser | GUI banner "Use this computer's time" (administrator, only while untrusted; audited) | yes |
| Manual | op `set date` | yes |
| RTC | the kernel set the clock from a RTC that kept time | yes |
| Saved time / build time | boot floor (below) | no: an estimate |

## Pieces

- `vyos-clock-floor.service` (sysinit): if the clock is before the last saved
  time (`/var/lib/vyos/clock-saved`, written hourly and at shutdown) or the
  image build time (`/usr/share/vyos/version.json`), move it forward and mark
  it estimated. The RV-3028 driver refuses a RTC that lost power, so the
  kernel would otherwise leave the clock at systemd's built-in date.
- `vyos-clock.timer` (1, 2, 3 min after boot, then every 5 min): saves the
  time hourly; while NTP is not synchronised, asks chrony to resolve its
  servers again (`chronyc refresh`: on a cellular-only unit chrony starts
  before DNS works and backs off) and takes the time from an HTTPS server.
  The HTTPS source is re-read hourly while NTP stays unavailable. Modems are
  not read here (cellular network time is the wwan manager's).
- `vyos-clock.py status` / `show system clock`: source, trusted, fallback
  sources. The GUI shows a banner while the clock is not trusted.
- `system clock fallback disable` turns off the HTTPS source;
  `system clock fallback https-server <host>` adds servers. Cellular network
  time is controlled by `interfaces wwan <if> network-time`.
- The source of the last setting is in `/run/vyos-clock/source.json`
  (tmpfs); NTP is read live from chrony.

## Cellular time and the modem's clock

Measured on 10.10.50.165 with a Telit Cinterion FN920C04-WW on Rogers, 2026-12-16.

- The modem is set to accept network time (`AT+CTZU?` is 1, `AT#NITZ?` is
  7,0). The carrier sends the time **when the modem attaches**, not to a modem
  that stays registered.
- A Linux reboot does not restart the modem (it keeps its own power and its
  clock ran straight through reboots), so a reboot gives it no new attach.
- A modem restart can leave it on 1980, or on an **old time it restored**
  (after a power cycle the clock read the previous evening, 16 hours behind),
  and a fresh attach after power-up did not correct it.
- A detach followed by a register (`AT+COPS=2`, wait 6 s, `AT+COPS=0`) made
  the network send the time, within 5 s, on each of four tries. The
  ModemManager calls `Modem.Enable(false)` then `Enable(true)` did not, and
  `Modem.SetPowerState` is refused while the modem is connected.

The wwan manager (`interfaces_wwan_state_machine.py`) therefore does this when
it reads a modem time that is before the image build or before the saved clock
(and NTP is not synchronised): it sends the detach and register through
`Modem.Command` on D-Bus and uses the modem's time only if the network
**changed** the modem's clock (the reading jumps by more than 5 s from what the
old clock would have shown). A time that did not change is not used. It does
this once when the manager starts and then at most every 6 hours, never while
the firmware update holds `/run/lock/igos-wwan-firmware.lock`, and only while
the modem is registered. The link is down for about 15 s. A unit whose RTC is
valid does not need the modem's time; this path is for a flat supercap or a
unit without an RTC.

When it does set the clock it first checks NTP again (chrony may have
synchronised while the modem was read), does not step a clock that is within
5 s of the modem's time (the network time is only good to about a second), and
records the source as `cellular` in `/run/vyos-clock/source.json` so that
`show system clock` reports it.

**The clock service no longer reads modems (2026-12-16).** Only the wwan
manager knows where the modems are (several can exist; it tracks the SIM mux,
firmware updates and resets). `clock.py` used `mmcli -m any` for GNSS and
cellular time, which could pick the wrong modem and accepted any time after the
image build, including a restored old one. That code, its parsers and the
`cellular` argument are removed; the clock service takes the time from HTTPS
only. A GNSS time source needs an owner that knows the modem (gpsd, see the
sources table).

Not covered: PTP or GNSS reference clocks in chrony, LAN peers,
Roughtime.
