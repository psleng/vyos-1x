#!/usr/bin/env python3
# Copyright (C) 2024-2026 Perle Systems Limited
# SPDX-License-Identifier: GPL-2.0-or-later
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License version 2 or later as
# published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

from __future__ import annotations

import argparse
import asyncio
import fcntl
import ipaddress
import json
import logging
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Sequence

logger = logging.getLogger(__name__)

RUN_DIR = Path('/run/wwan')
UNIT_TEMPLATE = 'igos-wwan-lan-radvd@{wwan}.service'
PROC_IF_INET6 = Path('/proc/net/if_inet6')

# RFC 4861 Router Advertisement timers.  These seed the radvd.conf and are
# operator-tunable via `interfaces wwan <if> ipv6-bridging router-advert ...`.
# The defaults are kept short so SLAAC clients renumber quickly on a carrier
# prefix change; the values below are used when the operator leaves a knob
# unset (and as the fallback when the carrier lifetimes are not surfaced).
DEFAULT_PREFERRED_LIFETIME = 1800   # AdvPreferredLifetime — 30 min
DEFAULT_VALID_LIFETIME = 3600       # AdvValidLifetime — 60 min
DEPRECATE_VALID_LIFETIME = 30       # valid_lft used when deprecating the old prefix
DEFAULT_MIN_RTR_ADV_INTERVAL = 3    # MinRtrAdvInterval — seconds
DEFAULT_MAX_RTR_ADV_INTERVAL = 10   # MaxRtrAdvInterval — seconds

# ULA prefixes configured on the LAN (e.g. `fd08::1/64` on eth0) are
# advertised whenever ipv6-bridging is configured, bearer or not, so SLAAC
# hosts keep a stable address for reaching the router.  They are stable, so
# their lifetimes are long (RFC 7084 CE router practice).
ULA_PREFERRED_LIFETIME = 14400
ULA_VALID_LIFETIME = 86400
ULA_NETWORK = ipaddress.IPv6Network('fc00::/7')

# Seconds to let radvd emit at least one RA after a HUP before the caller
# rewrites the conf (MinDelayBetweenRAs is ~3 s, but radvd usually sends
# within ~1 s of a reload).
DEPRECATE_SETTLE_S = 1.5

DEFAULT_STATE = {
    'lan': '',
    'min_interval': DEFAULT_MIN_RTR_ADV_INTERVAL,
    'max_interval': DEFAULT_MAX_RTR_ADV_INTERVAL,
    'preferred_lifetime': DEFAULT_PREFERRED_LIFETIME,
    'valid_lifetime': DEFAULT_VALID_LIFETIME,
    # {'prefix', 'plen', 'dns', 'preferred', 'valid', 'router_lifetime'}
    # while the bearer holds a carrier prefix, else None.
    'carrier': None,
}


# ── paths ──────────────────────────────────────────────────────────────

def conf_path(wwan: str) -> Path:
    return RUN_DIR / f'bridging-radvd-{wwan}.conf'


def pid_path(wwan: str) -> Path:
    return RUN_DIR / f'bridging-radvd-{wwan}.pid'


def state_path(wwan: str) -> Path:
    return RUN_DIR / f'bridging-lan-{wwan}.json'


def _lock_path(wwan: str) -> Path:
    return RUN_DIR / f'bridging-lan-{wwan}.lock'


def unit_name(wwan: str) -> str:
    return UNIT_TEMPLATE.format(wwan=wwan)


@contextmanager
def _locked(wwan: str):
    """Serialize the conf script, the FSM and the manager's ExecStopPost."""
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    with open(_lock_path(wwan), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


# ── state ──────────────────────────────────────────────────────────────

def _load_state(wwan: str) -> Optional[dict]:
    try:
        raw = json.loads(state_path(wwan).read_text())
    except (FileNotFoundError, ValueError):
        return None
    state = dict(DEFAULT_STATE)
    state.update({k: v for k, v in raw.items() if k in DEFAULT_STATE})
    return state


def _save_state(wwan: str, state: dict) -> None:
    tmp = state_path(wwan).with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2) + '\n')
    tmp.replace(state_path(wwan))


# ── LAN ULA discovery ──────────────────────────────────────────────────

def lan_ula_prefixes(lan: str, if_inet6: Path = PROC_IF_INET6) -> list[str]:
    """ULA /64 prefixes configured on *lan*, read from the kernel.

    Each /proc/net/if_inet6 line is: address (32 hex digits), ifindex,
    prefix length (hex), scope, flags, interface name.
    """
    prefixes = set()
    try:
        lines = if_inet6.read_text().splitlines()
    except OSError:
        return []
    for line in lines:
        fields = line.split()
        if len(fields) != 6 or fields[5] != lan:
            continue
        try:
            plen = int(fields[2], 16)
            addr = ipaddress.IPv6Address(int(fields[0], 16))
        except ValueError:
            continue
        if plen != 64 or addr not in ULA_NETWORK:
            continue
        prefixes.add(str(ipaddress.IPv6Network(f'{addr}/64', strict=False)))
    return sorted(prefixes)


# ── conf rendering ─────────────────────────────────────────────────────

def _prefix_block(prefix: str, preferred: int, valid: int) -> str:
    preferred = min(int(preferred), int(valid))
    return (
        f'    prefix {prefix}\n'
        '    {\n'
        '        AdvOnLink on;\n'
        '        AdvAutonomous on;\n'
        '        AdvRouterAddr on;\n'
        f'        AdvPreferredLifetime {preferred};\n'
        f'        AdvValidLifetime {valid};\n'
        '    };\n'
    )


def render(wwan: str, state: dict, ula_prefixes: Sequence[str]) -> Optional[str]:
    """Render radvd.conf for one bridged LAN; None when nothing to advertise.

    With a carrier prefix the router is the LAN's default router.  Without
    one only the ULA prefixes are advertised, with router lifetime 0, so
    hosts keep on-link reachability to the router but get no dead default
    route.
    """
    lan = state.get('lan')
    carrier = state.get('carrier')
    if not lan or not (carrier or ula_prefixes):
        return None

    # Defensive clamp so a value reaching us straight from the JSON config
    # (bypassing conf_mode verify) can never make radvd refuse to start:
    #   MaxRtrAdvInterval : 4..1800
    #   MinRtrAdvInterval : 3..0.75*MaxRtrAdvInterval
    max_interval = min(1800, max(4, int(state.get('max_interval') or DEFAULT_MAX_RTR_ADV_INTERVAL)))
    min_interval = max(3, min(int(state.get('min_interval') or DEFAULT_MIN_RTR_ADV_INTERVAL),
                              int(0.75 * max_interval)))

    if carrier:
        # AdvDefaultLifetime (router lifetime) MUST be 0 or between
        # MaxRtrAdvInterval and 9000 (RFC 4861).  Follow radvd's 3*max default
        # but never drop below the historical 60 s floor.
        default_lifetime = carrier.get('router_lifetime')
        if default_lifetime is None:
            default_lifetime = min(9000, max(60, 3 * max_interval))
    else:
        default_lifetime = 0

    blocks = []
    carrier_prefix = None
    if carrier:
        carrier_prefix = str(ipaddress.IPv6Network(
            f"{carrier['prefix']}/{carrier['plen']}", strict=False))
        blocks.append(_prefix_block(carrier_prefix,
                                    carrier.get('preferred', DEFAULT_PREFERRED_LIFETIME),
                                    carrier.get('valid', DEFAULT_VALID_LIFETIME)))
    for ula in ula_prefixes:
        if ula != carrier_prefix:
            blocks.append(_prefix_block(ula, ULA_PREFERRED_LIFETIME, ULA_VALID_LIFETIME))

    rdnss_block = ''
    dns_servers = (carrier or {}).get('dns') or []
    if dns_servers:
        rdnss_block = (
            '    RDNSS ' + ' '.join(dns_servers) + ' {\n'
            f"        AdvRDNSSLifetime {carrier.get('valid', DEFAULT_VALID_LIFETIME)};\n"
            '    };\n'
        )

    return (
        '# FSM-managed — do not edit; rewritten on every change.\n'
        f'# Generated for {wwan} → {lan}\n'
        f'interface {lan}\n'
        '{\n'
        '    AdvSendAdvert on;\n'
        '    IgnoreIfMissing on;\n'
        f'    MinRtrAdvInterval {min_interval};\n'
        f'    MaxRtrAdvInterval {max_interval};\n'
        '    AdvManagedFlag off;\n'
        '    AdvOtherConfigFlag off;\n'
        f'    AdvDefaultLifetime {default_lifetime};\n'
        + ''.join(blocks)
        + rdnss_block
        + '};\n'
    )


# ── unit control ───────────────────────────────────────────────────────

# Set by manager_stopped(): from the manager's ExecStopPost, job commands are
# queued (--no-block) so they never wait on a job that conflicts with a
# shutdown transaction.
_NO_BLOCK = False


def _systemctl(*args: str) -> int:
    if _NO_BLOCK and args and args[0] in ('start', 'stop', 'reload', 'restart'):
        args = ('--no-block', *args)
    return subprocess.run(['systemctl', *args], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode


def _unit_active(wwan: str) -> bool:
    return _systemctl('is-active', '--quiet', unit_name(wwan)) == 0


def _sync_locked(wwan: str, state: dict, restart: bool = False) -> bool:
    """Write conf from *state* + kernel ULAs and start/reload/stop radvd.

    Returns True when radvd was (re)loaded or stopped, i.e. something the
    LAN will notice changed.
    """
    text = render(wwan, state, lan_ula_prefixes(state.get('lan') or ''))
    if text is None:
        was_active = _unit_active(wwan)
        if was_active:
            _systemctl('stop', unit_name(wwan))
        try:
            conf_path(wwan).unlink()
        except FileNotFoundError:
            pass
        return was_active

    try:
        unchanged = conf_path(wwan).read_text() == text
    except FileNotFoundError:
        unchanged = False
    if not unchanged:
        conf_path(wwan).write_text(text)

    if restart and _unit_active(wwan):
        _systemctl('restart', unit_name(wwan))
        return True
    if not _unit_active(wwan):
        _systemctl('start', unit_name(wwan))
        return True
    if not unchanged:
        _systemctl('reload', unit_name(wwan))
        return True
    return False


def configure(wwan: str, lan: str,
              min_interval: int = DEFAULT_MIN_RTR_ADV_INTERVAL,
              max_interval: int = DEFAULT_MAX_RTR_ADV_INTERVAL,
              preferred_lifetime: int = DEFAULT_PREFERRED_LIFETIME,
              valid_lifetime: int = DEFAULT_VALID_LIFETIME) -> None:
    """Set the bridged LAN and RA timers; keeps a live carrier prefix.

    Called at commit by the conf script (so RAs start even when the wwan
    manager is not running) and periodically by the FSM, which also picks
    up ULA changes on the LAN that way.  Moving to a different LAN drops
    the carrier prefix; the FSM re-applies it on the new LAN.
    """
    with _locked(wwan):
        state = _load_state(wwan) or dict(DEFAULT_STATE)
        lan_changed = bool(state['lan']) and state['lan'] != lan
        if lan_changed:
            state['carrier'] = None
        state.update(lan=lan, min_interval=int(min_interval),
                     max_interval=int(max_interval),
                     preferred_lifetime=int(preferred_lifetime),
                     valid_lifetime=int(valid_lifetime))
        _save_state(wwan, state)
        # radvd's SIGHUP path does not handle interface-name swaps cleanly
        _sync_locked(wwan, state, restart=lan_changed)


def set_carrier(wwan: str, prefix: str, plen: int,
                dns_servers: Sequence[str] = (),
                preferred: Optional[int] = None,
                valid: Optional[int] = None,
                router_lifetime: Optional[int] = None) -> bool:
    """Advertise the carrier prefix (and default route) next to the ULAs."""
    with _locked(wwan):
        state = _load_state(wwan)
        if not state or not state['lan']:
            return False
        state['carrier'] = {
            'prefix': prefix,
            'plen': int(plen),
            'dns': list(dns_servers or []),
            'preferred': int(state['preferred_lifetime'] if preferred is None else preferred),
            'valid': int(state['valid_lifetime'] if valid is None else valid),
            'router_lifetime': router_lifetime,
        }
        _save_state(wwan, state)
        return _sync_locked(wwan, state)


def deprecate_carrier(wwan: str, withdraw_router: bool) -> bool:
    """Advertise the current carrier prefix with preferred lifetime 0.

    SLAAC hosts mark their address in it deprecated on the next RA.  With
    *withdraw_router* the router lifetime drops to 0 too (bearer gone).
    Returns False when there is no carrier prefix to deprecate.
    """
    with _locked(wwan):
        state = _load_state(wwan)
        if not state or not state['carrier']:
            return False
        state['carrier'].update(preferred=0, valid=DEPRECATE_VALID_LIFETIME)
        if withdraw_router:
            state['carrier']['router_lifetime'] = 0
        _save_state(wwan, state)
        return _sync_locked(wwan, state)


def clear_carrier(wwan: str) -> bool:
    """Drop the carrier prefix; keeps advertising the LAN ULAs, if any.

    Returns True when a carrier prefix was being advertised.
    """
    with _locked(wwan):
        state = _load_state(wwan)
        if not state or not state['carrier']:
            return False
        state['carrier'] = None
        _save_state(wwan, state)
        _sync_locked(wwan, state)
        return True


def remove(wwan: str) -> bool:
    """Stop advertising on the LAN and forget all state (feature removed).

    Returns True when there was anything to remove.
    """
    with _locked(wwan):
        existed = (state_path(wwan).exists() or conf_path(wwan).exists()
                   or _unit_active(wwan))
        if not existed:
            return False
        _systemctl('stop', unit_name(wwan))
        for p in (conf_path(wwan), state_path(wwan), pid_path(wwan)):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        return True


def manager_stopped() -> None:
    """ExecStopPost of the wwan manager: no bearer is held any more.

    Deprecates any carrier prefix still advertised, then keeps advertising
    only the LAN ULAs, so a crashed or stopped manager never leaves a dead
    default route on the LAN.
    """
    global _NO_BLOCK
    _NO_BLOCK = True
    pending = []
    for path in sorted(RUN_DIR.glob('bridging-lan-*.json')):
        wwan = path.stem[len('bridging-lan-'):]
        if deprecate_carrier(wwan, withdraw_router=True):
            pending.append(wwan)
    if pending:
        time.sleep(DEPRECATE_SETTLE_S)
    for path in sorted(RUN_DIR.glob('bridging-lan-*.json')):
        clear_carrier(path.stem[len('bridging-lan-'):])


class BridgingRadvdManager:
    """FSM-side handle on the bridged LAN's radvd for one wwan interface.

    radvd itself runs as igos-wwan-lan-radvd@wwanN.service, outside the
    wwan manager, so ULA advertisements survive the manager stopping or
    crashing.  Lifecycle:
        apply(lan, prefix, plen, ...) — advertise the carrier prefix
        deprecate_previous() — preferred_lft=0 burst on the carrier prefix
            before it is replaced
        clear_carrier() — bearer lost: deprecate, then ULAs only
        refresh(lan, ...) — re-read LAN ULAs; idempotent
        stop() — feature removed: stop radvd and forget state
    """

    def __init__(self, interface_number: int):
        self.interface_number = interface_number
        self._wwan = f'wwan{interface_number}'
        self._log_extra = {'interface_number': interface_number}
        RUN_DIR.mkdir(parents=True, exist_ok=True)

    async def apply(self,
                    lan: str,
                    prefix: str,
                    plen: int,
                    dns_servers: Optional[Sequence[str]] = None,
                    preferred_lft: int = DEFAULT_PREFERRED_LIFETIME,
                    valid_lft: int = DEFAULT_VALID_LIFETIME,
                    min_interval: int = DEFAULT_MIN_RTR_ADV_INTERVAL,
                    max_interval: int = DEFAULT_MAX_RTR_ADV_INTERVAL) -> None:
        """Advertise *prefix* on *lan* as the default router.

        min_interval / max_interval map to RFC 4861 MinRtrAdvInterval /
        MaxRtrAdvInterval and control how often the LAN hears the prefix —
        i.e. how quickly SLAAC clients renumber on a carrier prefix change.
        preferred_lft / valid_lft are the advertised prefix lifetimes.
        """
        if not lan or not prefix or not plen:
            return
        await asyncio.to_thread(configure, self._wwan, lan, min_interval,
                                max_interval, preferred_lft, valid_lft)
        if await asyncio.to_thread(set_carrier, self._wwan, prefix, plen,
                                   list(dns_servers or []),
                                   preferred_lft, valid_lft):
            logger.info("bridging-radvd: advertising %s/%s on %s",
                        prefix, plen, lan, extra=self._log_extra)

    async def deprecate_previous(self) -> None:
        """Deprecate the carrier prefix before the caller replaces it."""
        if await asyncio.to_thread(deprecate_carrier, self._wwan, False):
            await asyncio.sleep(DEPRECATE_SETTLE_S)

    async def clear_carrier(self) -> None:
        """Bearer lost: deprecate the carrier prefix, then advertise ULAs only."""
        if await asyncio.to_thread(deprecate_carrier, self._wwan, True):
            await asyncio.sleep(DEPRECATE_SETTLE_S)
        if await asyncio.to_thread(clear_carrier, self._wwan):
            logger.info("bridging-radvd: carrier prefix withdrawn on %s",
                        self._wwan, extra=self._log_extra)

    async def refresh(self, lan: str,
                      min_interval: int = DEFAULT_MIN_RTR_ADV_INTERVAL,
                      max_interval: int = DEFAULT_MAX_RTR_ADV_INTERVAL,
                      preferred_lft: int = DEFAULT_PREFERRED_LIFETIME,
                      valid_lft: int = DEFAULT_VALID_LIFETIME) -> None:
        """Re-sync LAN/timers and the LAN's ULAs; reloads radvd only on change."""
        if not lan:
            return
        await asyncio.to_thread(configure, self._wwan, lan, min_interval,
                                max_interval, preferred_lft, valid_lft)

    async def stop(self) -> None:
        """Stop radvd and remove its state (feature removed or disabled)."""
        if await asyncio.to_thread(remove, self._wwan):
            logger.info("bridging-radvd: stopped on %s", self._wwan,
                        extra=self._log_extra)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description='Bridged-LAN router advertisements for wwan interfaces')
    parser.add_argument('--manager-stopped', action='store_true',
                        help='withdraw carrier prefixes, keep LAN ULAs')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.manager_stopped:
        manager_stopped()
    return 0


if __name__ == '__main__':
    sys.exit(main())
