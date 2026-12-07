#!/usr/bin/env python3
"""Standardized alert history/catalog/status API for CLI, GUI and cloud."""

# ruff: noqa: UP045 - opmode/GraphQL inspect typing.Optional at runtime
import json
import sys
import typing
from datetime import UTC, datetime

import vyos.opmode
from vyos.alerts.catalog import load_catalog
from vyos.alerts.record import ROOT, History, history_lock, read_history



def _latest_deliveries(records):
    """Keep the latest recorded result for each channel and recipient."""
    latest = {}
    for record in sorted(records, key=lambda r: r['sequence']):
        channel, _, name = record.get('channel', '').partition(':')
        recipient = record.get('recipient') or {}
        latest[(channel, recipient.get('name', name))] = record
    return list(latest.values())


def _group_alerts(page, records, newest_first=False):
    """Present each alert with the latest delivery results."""
    alerts = {r['id']: r for r in records if r.get('kind', 'alert') == 'alert'}
    outcomes = {}
    for record in records:
        if record.get('kind') == 'delivery':
            outcomes.setdefault(record['alert_id'], []).append(record)
    selected = dict.fromkeys(
        r['alert_id'] if r.get('kind') == 'delivery' else r['id'] for r in page
    )
    result = []
    selected = sorted(
        (identifier for identifier in selected if identifier in alerts),
        key=lambda identifier: alerts[identifier]['sequence'],
        reverse=newest_first,
    )
    for identifier in selected:
        source = alerts[identifier]
        # Keep id for stable GUI updates; everything else matches the CLI display.
        alert = {key: source[key] for key in (
            'id', 'timestamp', 'severity', 'message', 'suppressed',
        ) if key in source}
        alert['alert_name'] = source.get('rule')
        alert['alert_type'] = source.get('type')
        alert['alert_category'] = source.get('category')
        alert['deliveries'] = []
        for update in _latest_deliveries(outcomes.get(identifier, [])):
            channel, _, name = update.get('channel', '').partition(':')
            recipient = update.get('recipient') or {}
            alert['deliveries'].append({
                'channel': channel,
                'recipient': recipient.get('name', name),
                'result': update['result'],
                'error': update.get('error'),
            })
        result.append(alert)
    return result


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
                    {
                        'id': key,
                        **{
                            field: value[field]
                            for field in (
                                'description', 'category', 'severity',
                                'deprecated', 'high_volume',
                            )
                            if field in value
                        },
                        'parameters': {
                            name: {'required': bool(spec.get('required', False))}
                            for name, spec in value.get('parameters', {}).items()
                        },
                    }
                    for key, value in catalog['types'].items()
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
        names = {
            'window': 'rate_limit_window_started_at',
            'sent': 'sent_in_current_window',
            'limited': 'rate_limited_attempts_total',
            'depth': 'pending_deliveries',
            'dropped': 'dropped_deliveries_total',
            'expired': 'expired_deliveries_total',
            'last_result': 'last_delivery_result',
        }
        result = {
            channel: {
                names.get(key, key): (
                    datetime.fromtimestamp(value, UTC).isoformat()
                    if key == 'window' else value
                )
                for key, value in values.items()
            }
            for channel, values in result.items()
        }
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
            dict(r, deliveries=_latest_deliveries(outcomes.get(r['id'], [])))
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
            **({'records': result} if deliveries else {
                'alerts': _group_alerts(result, all_records, newest_first=since is None),
            }),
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
    History(ROOT).clear()
    return 'Alert history cleared'


if __name__ == '__main__':
    try:
        result = vyos.opmode.run(sys.modules[__name__])
        if result:
            print(result)
    except (ValueError, vyos.opmode.Error) as exc:
        print(exc)
        sys.exit(1)
