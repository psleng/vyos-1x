#!/usr/bin/env python3
"""Standardized alert history/catalog/status API for CLI, GUI and cloud."""

# ruff: noqa: UP045 - opmode/GraphQL inspect typing.Optional at runtime
import json
import sys
import typing

import vyos.opmode
from vyos.alerts.catalog import load_catalog
from vyos.alerts.record import ROOT, History, history_lock, read_history, write_history


def show(
    raw: bool,
    types: typing.Optional[bool] = None,
    status: typing.Optional[bool] = None,
    count: typing.Optional[int] = None,
    severity: typing.Optional[str] = None,
    after: typing.Optional[int] = None,
    boot_id: typing.Optional[str] = None,
    completion: typing.Optional[bool] = None,
    since: typing.Optional[int] = None,
    deliveries: typing.Optional[bool] = None,
):
    if types or completion:
        catalog = load_catalog()
        if completion:
            return ' '.join(catalog['types'])
        if raw:
            return {
                'version': catalog['version'],
                'types': [
                    dict(id=key, **value) for key, value in catalog['types'].items()
                ],
            }
        return '\n'.join(
            f'{key}: {value["description"]}' for key, value in catalog['types'].items()
        )
    if status:
        try:
            result = json.loads((ROOT / 'status.json').read_text())
        except FileNotFoundError:
            result = {}
        return result if raw else json.dumps(result, indent=2)
    if count is not None and not 1 <= count <= 100000:
        raise ValueError('count must be between 1 and 100000')
    if severity and severity not in ('critical', 'warning', 'info'):
        raise ValueError('Unknown severity')
    with history_lock(ROOT):
        result = read_history(ROOT)
        try:
            cursor = json.loads((ROOT / 'state.json').read_text())
        except FileNotFoundError:
            cursor = {}
    first_sequence = result[0]['sequence'] if result else None
    all_records = result
    alert_severities = {
        r['id']: r.get('severity') for r in result if r.get('kind', 'alert') == 'alert'
    }
    if after is not None:
        since = after
    if since is not None:
        if since < 0:
            raise ValueError('since must be non-negative')
        result = [r for r in result if r['sequence'] > since]
    if deliveries:
        result = [r for r in result if r.get('kind') == 'delivery']
    elif not raw:
        outcomes = {}
        for record in all_records:
            if record.get('kind') == 'delivery':
                outcomes.setdefault(record['alert_id'], []).append(record)
        result = [
            dict(r, deliveries=outcomes.get(r['id'], []))
            for r in result
            if r.get('kind', 'alert') == 'alert'
        ]
    if severity:
        result = [
            r
            for r in result
            if (r.get('severity') or alert_severities.get(r.get('alert_id')))
            == severity
        ]
    # Cursor reads drain oldest-first so a limited page cannot skip a burst.
    result = sorted(result, key=lambda r: r['sequence'], reverse=since is None)
    has_more = len(result) > (count or 1000)
    result = result[: count or 1000]
    if raw:
        return {
            'history_id': cursor.get('history_id'),
            'first_sequence': first_sequence,
            'records': result,
            'next_since': max((r['sequence'] for r in result), default=since),
            'has_more': has_more,
            'gap': since is not None
            and first_sequence is not None
            and since < first_sequence - 1,
        }
    if deliveries:
        return '\n'.join(f'{r["at"]} {r["channel"]}: {r["result"]}' for r in result)
    return '\n'.join(
        f'{r["timestamp"]} {r["severity"].upper():8} {r["rule"]}: {r["message"]} (suppressed={r["suppressed"]})'
        + ''.join(
            f'\n  {d["channel"]}: {d["result"]}'
            + (f' ({d["error"]})' if d.get('error') else '')
            for d in r['deliveries']
        )
        for r in result
    )


def clear():
    History(ROOT)
    with history_lock(ROOT):
        write_history(ROOT, [])
    return 'Alert history cleared'


if __name__ == '__main__':
    try:
        result = vyos.opmode.run(sys.modules[__name__])
        if result:
            print(result)
    except (ValueError, vyos.opmode.Error) as exc:
        print(exc)
        sys.exit(1)
