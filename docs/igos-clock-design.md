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
| GNSS | modem NMEA RMC, only if GNSS is already enabled (never switched on by igOS) | yes |
| Cellular network (NITZ) | wwan manager (`interfaces wwan <if> network-time`, on by default, `disable` to turn off); without a wwan interface, the clock fallback reads a registered modem's time | yes |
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
  before DNS works and backs off) and takes the time from GNSS, cellular or
  HTTPS. Automatic sources are re-read hourly while NTP stays unavailable.
- `vyos-clock.py status` / `show system clock`: source, trusted, fallback
  sources. The GUI shows a banner while the clock is not trusted.
- `system clock fallback disable` turns off GNSS, cellular (fallback) and
  HTTPS; `system clock fallback https-server <host>` adds servers.
- The source of the last setting is in `/run/vyos-clock/source.json`
  (tmpfs); NTP is read live from chrony.

Not covered: PTP or GNSS reference clocks in chrony, LAN peers,
Roughtime.
