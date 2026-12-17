# igOS Alerts — Configuration and Operational Command Reference

This reference documents the current VyOS alerting implementation: configured
rules, SMS/email/script recipients, produced alert history, delivery results,
and raw JSON output. Alerts are processed by `vyos-event-handler` independently
of the web application.

For architecture and implementation decisions, see
[igos-alerting-design.md](igos-alerting-design.md). For modem operations and SMS
inbox commands, see [vyos-wwan-operational-commands.md](vyos-wwan-operational-commands.md).
For inbound commands sent **to** the router by SMS, see
[igos-sms-commands.md](igos-sms-commands.md). Inbound SMS commands are a separate
feature; this document focuses on alerts sent **from** the router.

Examples use `wwan0`, `eth0`, `<recipient-name>` for the primary SMS/email
contact, `backup` for an additional contact, and example contact details.
Replace `<recipient-name>` with an actual name (for example, `alex`); do not type
the angle brackets. Replace these with your actual configured interfaces, numbers,
SMTP settings, and addresses. All output examples are illustrative.

---

## Command Tree

```text
Operational mode ($)
  show event-handler
    ├── alert-types                       # installed standard alert catalog
    ├── alerts                            # produced alert history
    │   ├── count <1-100000>               # text: alerts; raw: records before grouping
    │   ├── severity <info|warning|critical>
    │   └── since <sequence>              # updates after a history sequence
    ├── deliveries                        # individual delivery result history
    └── status                            # queue depths and last channel result
  clear event-handler alerts              # clear history and reset its cursor

Configuration mode (#)
  system sms
    ├── interface <wwanN>                 # modem used for alert SMS
    └── recipient <name>
        ├── number <phone>
        └── enable                        # allow outbound alerts to this contact
  system email
    ├── active-profile <name>
    ├── profile <name> ...                # SMTP connection settings
    └── recipient <name>
        ├── email <address>
        ├── subject <prefix>
        └── enable
  service event-handler
    ├── alert <name>                      # standard alert instance
    │   ├── type <catalog-type>
    │   ├── interface <interface>         # when supported by that type
    │   ├── service <unit.service>        # when supported by that type
    │   ├── group <vrrp-group>            # when supported by that type
    │   ├── severity <info|warning|critical>
    │   ├── notify email|sms|script <target>
    │   └── disable
    ├── event <name>                      # custom full-message regex rule
    │   ├── filter pattern <regex>
    │   ├── filter syslog-identifier <id>
    │   ├── script path|arguments|environment ...
    │   ├── severity <info|warning|critical>
    │   ├── notify email|sms|script <target>
    │   ├── monitor-only
    │   └── disable
    ├── history size <1-10000>
    ├── hold-down <0-86400>
    └── rate-limit sms|email <1-10000>
```

The operational CLI branches are separate: use the underlying script when
combining `count`, `severity`, and `since` in one request.

---

## 1. Configuration Mode and Saving Changes

Enter configuration mode before running `set`, `delete`, or configuration-tree
`show` commands:

```bash
configure
# set/delete/show commands here
commit
save
exit
```

`commit` applies the proposed changes. `save` writes the committed configuration
to the boot configuration. Configuration-tree `show` can display uncommitted
changes in your current session; it does not show produced alert history.

Creating a contact does not subscribe it to alerts. A rule must explicitly
reference that contact through `notify`.

## 2. SMS Contacts and Modem Selection

### Configure an outbound SMS recipient

```bash
configure
set system sms interface wwan0
set system sms recipient <recipient-name> number '+15199917438'
set system sms recipient <recipient-name> enable
commit
save
exit
```

- `interface wwan0` selects the global modem for alert SMS; it must be configured.
- `number` is the recipient's destination number, not the router SIM number.
- `enable` permits outbound alert delivery to this recipient.
- The modem needs SMS service; an active cellular data bearer is not required.

Alert SMS text uses `[hostname] SEVERITY message`, for example:

```text
[igos] CRITICAL Interface eth0 is down
```

The hostname, severity, and message together are limited to one GSM SMS segment
(160 septets). Square brackets use two septets each. Unsupported characters are
replaced with `?`, and long text is truncated to fit the complete segment.

There is no per-recipient modem selector or automatic first-connected-modem
selection in the current alert configuration.

### Add another contact

```bash
configure
set system sms recipient backup number '+15555551234'
set system sms recipient backup enable
commit
save
exit
```

Use one `set` for each contact. The router rejects duplicate SMS destination
numbers, including duplicates on disabled contacts.

### Mute or re-enable SMS alerts for a contact

```bash
configure
delete system sms recipient <recipient-name> enable
commit
save
exit
```

Re-enable using `set system sms recipient <recipient-name> enable`. Muted deliveries are
recorded as `muted` and removed from the queue without sending. This flag does
not revoke inbound SMS command authorization or prevent command replies; those
use `interfaces wwan <wwanN> sms-command allow-recipient`.

## 3. Email Profile and Recipients

### Configure an SMTP profile and first recipient

```bash
configure
set system email profile alerts smtp-host 'smtp.example.com'
set system email profile alerts port 587
set system email profile alerts authentication password
set system email profile alerts username 'router@example.com'
set system email profile alerts password 'REPLACE_WITH_SMTP_PASSWORD'
set system email profile alerts security starttls
set system email profile alerts from-email 'router@example.com'
set system email active-profile alerts
set system email recipient <recipient-name> email 'recipient@example.com'
set system email recipient <recipient-name> subject 'igOS Alert'
set system email recipient <recipient-name> enable
commit
save
exit
```

Replace the example SMTP server and credentials. Alerts use the system's active
profile; there is no per-alert SMTP-profile selector. `subject` is a prefix;
alert email adds the router hostname, severity, and event message. Email is
unavailable when the system's FIPS policy rejects `system email`.

### Add, mute, or enable another email recipient

```bash
configure
set system email recipient backup email 'backup@example.com'
set system email recipient backup subject 'igOS Alert'
set system email recipient backup enable
commit
save
exit
```

Use `delete system email recipient backup enable` to mute, or `set ... enable`
to re-enable. SMS and email enablement are independent, even if both contacts
use the same name. Duplicate email destinations are rejected.

## 4. A Complete Alert Test

Configure the contacts above first. Then create a custom rule that notifies
the selected recipient by both SMS and email:

```bash
configure
set service event-handler event alert-test filter syslog-identifier 'igos-alert-test'
set service event-handler event alert-test filter pattern 'Alert delivery test'
set service event-handler event alert-test severity warning
set service event-handler event alert-test notify sms <recipient-name>
set service event-handler event alert-test notify email <recipient-name>
commit
save
exit
```

Trigger the rule from the router shell:

```bash
logger -t igos-alert-test 'Alert delivery test'
```

Inspect results:

```bash
show event-handler alerts count 10
show event-handler status
show event-handler deliveries
```

This tests matching, history, queueing, and actual outbound notifications. Repeat
matches within the default 60-second hold-down are suppressed. If testing only
one channel, omit the other `notify` command.

Remove the test rule when finished:

```bash
configure
delete service event-handler event alert-test
commit
save
exit
```

Deleting or disabling a rule stops future matches. It does not cancel already
queued deliveries. Saved history remains until cleared or pruned.

## 5. Standard Alert Rules

### Configure a standard alert and multiple recipients

```bash
configure
set service event-handler alert wan-down type interface-down
set service event-handler alert wan-down interface eth0
set service event-handler alert wan-down notify sms <recipient-name>
set service event-handler alert wan-down notify sms backup
set service event-handler alert wan-down notify email <recipient-name>
set service event-handler alert wan-down notify email backup
commit
save
exit
```

`wan-down` is the operator-chosen **alert name**. `interface-down` is the
catalog **alert type**. The rule records events for `eth0`; each `notify` adds
a destination. Multiple recipients require repeated `set` commands.

A standard alert without `notify` still records history. Severity uses the
catalog default unless overridden. A WWAN type can use its source event's
severity when no override is configured.

### Catalog and example configuration for every standard type

The following examples are alternatives, not a recommendation to enable every
type. Run selected `set` commands in configuration mode and then `commit` and
`save`. Each example initially records history only; add `notify sms <name>`,
`notify email <name>`, or `notify script <path>` to that rule as needed.

| Alert type | Category | Default severity | Selector |
|---|---|---|---|
| `interface-up` | interface | info | interface (required) |
| `interface-down` | interface | critical | interface (required) |
| `service-start` | service | info | service (required) |
| `service-stop` | service | warning | service (required) |
| `service-failed` | service | critical | service (required) |
| `login-success` | login | info | None |
| `login-success-console` | login | info | None |
| `login-failed` | login | warning | None |
| `vrrp-state` | vrrp | warning | group (optional) |
| `dhcp-server-lease` | dhcp | info | None |
| `dhcp-server-release` | dhcp | info | None |
| `dhcp-client-bound` | dhcp | info | interface (required) |
| `dhcp-client-release` | dhcp | info | interface (required) |
| `wwan-bearer-down` | wwan | critical | interface (optional) |
| `wwan-bearer-up` | wwan | info | interface (optional) |
| `wwan-sim-failover` | wwan | warning | interface (optional) |
| `wwan-sim-switch` | wwan | info | interface (optional) |
| `wwan-sim-removed` | wwan | critical | interface (optional) |
| `wwan-sim-inserted` | wwan | info | interface (optional) |
| `wwan-fsm-failed` | wwan | critical | interface (optional) |
| `wwan-reconnect-attempt` | wwan | info | interface (optional) |
| `wwan-usage-warning` | wwan | warning | interface (optional) |
| `wwan-usage-limit` | wwan | critical | interface (optional) |

### `interface-up`

Records an observed interface transition to UP. Repeated UP observations are suppressed by edge tracking.

```bash
set service event-handler alert interface-up type interface-up
set service event-handler alert interface-up interface eth0
```

### `interface-down`

Records an observed interface transition to DOWN. The interface selector matches the exact interface name.

```bash
set service event-handler alert interface-down type interface-down
set service event-handler alert interface-down interface eth0
```

### `service-start`

Records systemd start-completion events for the named unit. Matches are suppressed while a configuration commit is in progress.

```bash
set service event-handler alert service-start type service-start
set service event-handler alert service-start service ssh.service
```

### `service-stop`

Records systemd stop-completion events. A normal stop is different from a service failure; commit-time matches are suppressed.

```bash
set service event-handler alert service-stop type service-stop
set service event-handler alert service-stop service ssh.service
```

### `service-failed`

Records a systemd unit failure, including failures during a commit. Use a full systemd unit name.

```bash
set service event-handler alert service-failed type service-failed
set service event-handler alert service-failed service ssh.service
```

### `login-success`

Records successful SSH logins. Routine sudo commands are not SSH-login events.

```bash
set service event-handler alert login-success type login-success
```

### `login-success-console`

Records console-login sessions matching the installed catalog.

```bash
set service event-handler alert login-success-console type login-success-console
```

### `login-failed`

Records matching SSH authentication failures. Repeated matches use hold-down, not a configurable attempt threshold.

```bash
set service event-handler alert login-failed type login-failed
```

### `vrrp-state`

Records VRRP state changes for group WAN. Omit group to match all groups.

```bash
set service event-handler alert vrrp-state type vrrp-state
set service event-handler alert vrrp-state group WAN
```

### `dhcp-server-lease`

Records matching DHCP-server lease allocations. This is a high-volume type; SMS selection produces a warning.

```bash
set service event-handler alert dhcp-server-lease type dhcp-server-lease
```

### `dhcp-server-release`

Records matching DHCP-server lease releases. This is a high-volume type; SMS selection produces a warning.

```bash
set service event-handler alert dhcp-server-release type dhcp-server-release
```

### `dhcp-client-bound`

Records matching dhclient lease-bound messages for eth0, selected using the journal unit.

```bash
set service event-handler alert dhcp-client-bound type dhcp-client-bound
set service event-handler alert dhcp-client-bound interface eth0
```

### `dhcp-client-release`

Records matching dhclient lease-release messages for eth0.

```bash
set service event-handler alert dhcp-client-release type dhcp-client-release
set service event-handler alert dhcp-client-release interface eth0
```

### `wwan-bearer-down`

Records WWAN bearer-disconnected events from the WWAN journal bridge.

```bash
set service event-handler alert wwan-bearer-down type wwan-bearer-down
set service event-handler alert wwan-bearer-down interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-bearer-up`

Records WWAN bearer-connected events from the WWAN journal bridge.

```bash
set service event-handler alert wwan-bearer-up type wwan-bearer-up
set service event-handler alert wwan-bearer-up interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-sim-failover`

Records automatic SIM failover events.

```bash
set service event-handler alert wwan-sim-failover type wwan-sim-failover
set service event-handler alert wwan-sim-failover interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-sim-switch`

Records SIM-switch events.

```bash
set service event-handler alert wwan-sim-switch type wwan-sim-switch
set service event-handler alert wwan-sim-switch interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-sim-removed`

Records SIM removal events.

```bash
set service event-handler alert wwan-sim-removed type wwan-sim-removed
set service event-handler alert wwan-sim-removed interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-sim-inserted`

Records SIM insertion events.

```bash
set service event-handler alert wwan-sim-inserted type wwan-sim-inserted
set service event-handler alert wwan-sim-inserted interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-fsm-failed`

Records the WWAN state machine entering FAILED.

```bash
set service event-handler alert wwan-fsm-failed type wwan-fsm-failed
set service event-handler alert wwan-fsm-failed interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-reconnect-attempt`

Records WWAN reconnection attempts. This is a high-volume type; SMS selection produces a warning.

```bash
set service event-handler alert wwan-reconnect-attempt type wwan-reconnect-attempt
set service event-handler alert wwan-reconnect-attempt interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-usage-warning`

Records usage-warning events already emitted by WWAN usage monitoring; this rule does not configure the threshold.

```bash
set service event-handler alert wwan-usage-warning type wwan-usage-warning
set service event-handler alert wwan-usage-warning interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### `wwan-usage-limit`

Records usage-limit events already emitted by WWAN usage monitoring; this rule does not configure the limit.

```bash
set service event-handler alert wwan-usage-limit type wwan-usage-limit
set service event-handler alert wwan-usage-limit interface wwan0
```

The `interface wwan0` selector is optional. Omit it to match all WWAN interfaces.

### Override severity, disable, enable, or remove a rule

```bash
configure
set service event-handler alert wan-down severity critical
set service event-handler alert wan-down disable
commit
save
exit
```

`disable` keeps the rule configuration but stops new matching. To enable it:

```bash
configure
delete service event-handler alert wan-down disable
commit
save
exit
```

Delete `severity` to restore the default. Delete `notify sms backup` or
`notify email backup` to unsubscribe one recipient. Delete the whole
`service event-handler alert wan-down` node to remove the rule.

Referenced contacts and required modems cannot be deleted while rules still
reference them, including disabled rules. Remove the references first.

## 6. Custom Events and Scripts

### A custom full-message regex

```bash
configure
set service event-handler event application-error filter syslog-identifier 'my-app'
set service event-handler event application-error filter pattern '.*ERROR.*'
set service event-handler event application-error severity warning
set service event-handler event application-error notify email <recipient-name>
commit
save
exit
```

Both source identifier and message pattern must match. Patterns use Python
`re.fullmatch`: `ERROR` matches only the complete message `ERROR`; `.*ERROR.*`
also matches a larger message containing ERROR. Invalid regexes fail commit.
The identifier filter is optional.

### History-only custom event

```bash
configure
set service event-handler event application-observe filter pattern '.*application notice.*'
set service event-handler event application-observe monitor-only
commit
save
exit
```

`monitor-only` permits a custom rule with no delivery targets or script.
It does not override configured `notify` or `script` settings; remove those
settings if the rule should only record history.

### Notify an executable script

Alert scripts can use any absolute path, including existing paths outside
`/config/scripts/`. Symlinks are resolved and the worker checks that the target
exists and is executable before each attempt. `/config/scripts/` is recommended
for customer scripts because it is included when configuration is copied during
an image upgrade. Scripts elsewhere must be available in the target image.
Scripts run with the service's privileges; this is not a sandbox for their
commands or legacy shell arguments.

Create the script before committing a rule that references it:

```bash
sudo install -d -m 0755 /config/scripts
sudo tee /config/scripts/alert-log.sh >/dev/null <<'SH'
#!/bin/sh
printf '%s\t%s\t%s\n' "$ALERT_TYPE" "$ALERT_SEVERITY" "$ALERT_MESSAGE" >> /config/alert-script.log
SH
sudo chmod 0755 /config/scripts/alert-log.sh
```

Reference the script from a standard alert:

```bash
configure
set service event-handler alert wan-down notify script /config/scripts/alert-log.sh
commit
save
exit
```

Or use the legacy custom-event script interface with arguments and environment:

```bash
configure
set service event-handler event application-error script path /config/scripts/alert-log.sh
set service event-handler event application-error script arguments '--label application'
set service event-handler event application-error script environment SITE value 'lab'
commit
save
exit
```

Scripts receive `message` (original source message), configured environment
variables, and `ALERT_ID`, `ALERT_TYPE`, `ALERT_SEVERITY`, `ALERT_OBJECT`,
`ALERT_STATE`, and `ALERT_MESSAGE`. The environment name `message` is reserved.
Scripts run in a separate worker with a 30-second timeout and a fresh environment
per attempt. Legacy arguments use shell syntax. Failed scripts are retried, so
scripts should tolerate repeated execution.

## 7. Global Limits and Retention

```bash
configure
set service event-handler history size 1000
set service event-handler hold-down 60
set service event-handler rate-limit sms 20
set service event-handler rate-limit email 60
commit
save
exit
```

| Setting | Default | Units / behavior |
|---|---:|---|
| `history size` | 1000 | Range 1–10,000 retained alerts; delivery records are pruned with their alert. An additional cap bounds delivery-audit records. |
| `hold-down` | 60 | Seconds per rule and object; `0` disables time-window suppression. Edge tracking still applies. |
| `rate-limit sms` | 20 | Successful SMS deliveries per hourly channel window, across all rules and recipients. |
| `rate-limit email` | 60 | Successful email deliveries per hourly channel window, across all rules and recipients. |

One alert sent to three recipients consumes three successful delivery slots.
SMS beyond the cap is dropped and counted for a summary to the first suppressed
destination in the next window. Email beyond the cap waits for the next window.
The window duration is fixed at one hour; only the number of successful sends
allowed within it is configurable. These are worker windows, not calendar-hour
boundaries. For example, a window beginning at 15:20 UTC becomes eligible to
restart at 16:20 UTC. The worker resets its successful-send count when it advances
the window. Rate-limit state is persisted across service restarts.

To allow more deliveries per hour:

```bash
configure
set service event-handler rate-limit sms 50
set service event-handler rate-limit email 100
commit
save
exit
```

This example permits 50 SMS and 100 email submissions per hourly channel window.
It does not change the window duration. Scripts have no equivalent hourly
rate-limit setting.

Failures retry with exponential backoff from 2 seconds to a 5-minute maximum.
Queued items expire after 24 hours. Permanent configuration errors are also
retried in the current implementation. Delivery is at least once: an ambiguous
send failure or crash can cause duplicate notifications on retry.

## 8. Inspect Configured Rules and Contacts

In configuration mode:

```bash
configure
show service event-handler
show service event-handler alert
show service event-handler event
show service event-handler alert wan-down
show system sms recipient
show system sms interface
show system email recipient
exit
```

These display configuration, not produced alerts. Each rule's `notify` nodes
show recipient names; look up their number/address under `system sms recipient`
or `system email recipient`. There is no dedicated operational command that
combines all configured rules with resolved contacts.

From operational mode, inspect set-style configuration:

```bash
show configuration commands | match '^set service event-handler (alert|event)'
show configuration commands | match '^set system sms'
show configuration commands | match '^set system email recipient'
```

## 9. Operational Show Commands

### `show event-handler alert-types`

```bash
show event-handler alert-types
```

**Script:** `event_handler.py show --types`

Lists installed standard types and descriptions. This is the authoritative list
for the installed image; rule names are chosen separately by the operator.

### `show event-handler alerts`

```bash
show event-handler alerts
show event-handler alerts count 2
show event-handler alerts count 50
show event-handler alerts severity critical
show event-handler alerts since 150
```

**Script:** `event_handler.py show`

Shows retained event history and the latest delivery result per channel and
recipient. It is not a list of currently unresolved conditions.

```text
2026-12-04T15:37:00+00:00 INFO     ssh-login: SSH login by igos from 10.10.200.61 (suppressed=0)
  sms:<recipient-name>: sent
  email:<recipient-name>: sent
```

Without `since`, formatted alerts are ordered newest first by alert sequence.
`count` limits formatted alert rows. `since` selects sequence numbers strictly
greater than the supplied value and orders those selected rows oldest first.
For incremental delivery updates to existing alerts, use raw output.

### `show event-handler deliveries`

```bash
show event-handler deliveries
```

**Script:** `event_handler.py show --deliveries`

Shows separate delivery results with their attempt timestamps, including every
retained retry. Unlike the alert summary, this does not collapse old attempts.
Use raw output to see error types, alert links, and destination snapshots.

### `show event-handler status`

```bash
show event-handler status
```

**Script:** `event_handler.py show --status`

Shows per-channel queue depth, dropped/expired counts, and the latest channel
result. These totals describe the delivery workers, not how many alert rules
are configured or which alarm conditions remain active.

Both the formatted command and raw JSON use these descriptive status fields:

| Field | Meaning |
|---|---|
| `rate_limit_window_started_at` | Start of the current one-hour worker window, as an ISO-8601 UTC timestamp. |
| `sent_in_current_window` | Successful sends counted in that window; reset when the window advances. |
| `rate_limited_attempts_total` | Cumulative attempts deferred or dropped by rate limiting; not reset hourly. A deferred email can be counted again in a later window. |
| `pending_deliveries` | Queued delivery jobs, including retries. One alert targeting three recipients creates three jobs. |
| `dropped_deliveries_total` | Cumulative jobs dropped by queue overflow, including any suppression-summary overflow. Rate-limit drops are tracked by `rate_limited_attempts_total`. |
| `expired_deliveries_total` | Cumulative jobs that expired before delivery. |
| `last_delivery_result` | Most recent attempt: `id` is the parent alert UUID, `time` is a Unix timestamp, and `result` is an outcome or exception type. Null before any attempt. |

Example raw status for the SMS channel (other channels are sibling objects):

```json
{
  "sms": {
    "rate_limit_window_started_at": "2026-12-07T15:20:00+00:00",
    "sent_in_current_window": 0,
    "rate_limited_attempts_total": 0,
    "pending_deliveries": 19,
    "dropped_deliveries_total": 0,
    "expired_deliveries_total": 2,
    "last_delivery_result": {
      "time": 1796656800,
      "id": "example-alert-uuid",
      "result": "WWANError"
    }
  }
}
```

Here 19 SMS jobs are queued; it does not mean 19 configured alert rules.
The script channel also exposes worker-window bookkeeping, but script sends
are not subject to an hourly cap. Raw status no longer exposes the old top-level
channel field names `window`, `sent`, `limited`, `depth`, `dropped`, `expired`,
and `last_result`; the on-disk status file still uses those internal names.

## 10. Raw JSON and Combined Filters

The underlying script supports structured output directly. Append
`| python3 -m json.tool` to any JSON command for indentation; `jq` is optional.

### Standard alert catalog

```bash
sudo /usr/libexec/vyos/op_mode/event_handler.py show --types --raw
```

Returns `version` and a `types` array. Each entry contains `id`, description,
category, severity, parameter names/required flags, and optional deprecation or
high-volume flags. Internal regexes, templates, and edge metadata are omitted.

### Alert history

```bash
sudo /usr/libexec/vyos/op_mode/event_handler.py show --raw
sudo /usr/libexec/vyos/op_mode/event_handler.py show --count 10 --raw
sudo /usr/libexec/vyos/op_mode/event_handler.py show --severity critical --count 10 --raw
sudo /usr/libexec/vyos/op_mode/event_handler.py show --since 150 --count 10 --raw
```

Example response:

```json
{
  "history_id": "example-history-uuid",
  "first_sequence": 1,
  "alerts": [
    {
      "id": "example-alert-uuid",
      "timestamp": "2026-12-04T15:37:00+00:00",
      "severity": "info",
      "alert_name": "ssh-login",
      "alert_type": "login-success",
      "alert_category": "login",
      "message": "SSH login by igos from 10.10.200.61",
      "suppressed": 0,
      "deliveries": [
        {"channel": "sms", "recipient": "<recipient-name>", "result": "sent", "error": null},
        {"channel": "email", "recipient": "<recipient-name>", "result": "sent", "error": null}
      ]
    }
  ],
  "next_since": 150,
  "has_more": false,
  "gap": false
}
```

`alert_name` is the configured rule name. `alert_type` is the catalog ID or
`custom`; `alert_category` is the event group. Type/category can be null on
legacy records that did not store them. `id` identifies the event and lets API
clients update a previously displayed alert when a later delivery arrives.

The recipient is the configured **name**, not a number/address. `suppressed`
counts repeat matches folded into this event during hold-down; it is not a
sequence number or delivery retry count. Default raw history has no duplicate
`records` array; deliveries are nested under each alert.

### Pagination and ordering: current behavior

| Field / option | Meaning |
|---|---|
| `history_id` | Identity of this history; clients should reload if it changes. |
| `first_sequence` | Oldest retained history record sequence, or null when empty. |
| `next_since` | Highest sequence returned, not a page number or result count. |
| `has_more` | More matching underlying records exist beyond this response's limit. |
| `gap` | A requested `since` cursor is older than the retained range. |
| `--since N` | Select sequences greater than N; it is not an offset and does not fetch older pages. |
| `--count N` | In raw mode, limit underlying alert/delivery records before grouping. |

Without `since`, raw mode selects newest history records first, then orders the
selected alerts newest-first by their original alert sequence. A late delivery
updates the older alert's results without moving it above a newer selected alert.
Raw `count 10` can still return fewer than 10 alerts because the limit applies
before grouping. Page/page-size and
`before`/older-history cursors are not implemented.

For exactly two recent **alert events** in formatted output:

```bash
show event-handler alerts count 2
```

For up to two entries from the grouped raw response:

```bash
sudo /usr/libexec/vyos/op_mode/event_handler.py show --raw \
  | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["alerts"][:2], indent=2))'
```

This filters the returned list locally; it does not change server pagination.
Only alerts represented in the selected underlying records are returned.

For incremental updates, begin from `--since 0` and request the returned cursor:

```bash
sudo /usr/libexec/vyos/op_mode/event_handler.py show --since 0 --count 50 --raw
# If next_since is 150 and has_more is true:
sudo /usr/libexec/vyos/op_mode/event_handler.py show --since 150 --count 50 --raw
```

With `since`, records are selected oldest-first so a limited batch does not skip
newer updates. Replace alerts by `id` instead of appending duplicate rows. When
`has_more` is false, wait before polling again. When `gap` is true, reload retained
history; omitted records have been pruned, not moved to an archive.

Do not use a default newest-first response's `next_since` to fetch older pages:
if it returns sequences 141–150, `--since 150` asks for 151 onward, not 131–140.

### Full delivery diagnostics and status

```bash
sudo /usr/libexec/vyos/op_mode/event_handler.py show --deliveries --raw
sudo /usr/libexec/vyos/op_mode/event_handler.py show --deliveries --count 20 --raw
sudo /usr/libexec/vyos/op_mode/event_handler.py show --status --raw
```

Explicit delivery diagnostics return `records`, including per-attempt timestamps,
sequence, alert ID, channel, result/error, and recorded recipient details when
available. Internal SMS destinations use `recipient.number`; email destinations
use `recipient.email`. Older history may have `address` or no destination snapshot.
No recipient lookup is performed to invent the address used by old attempts.

### Delivery results

| Result | Meaning |
|---|---|
| `sent` | Submission succeeded; handset/inbox receipt is not confirmed. |
| `muted` | Recipient disabled; nothing submitted and no retry queued. |
| `retrying` | Attempt failed and remains queued for retry. |
| `gave-up` | Queued item expired after 24 hours. |
| `dropped` | Item removed for rate limiting or queue overflow. |

`error` is null on success, or a type/reason such as `ValueError`, `RuntimeError`,
`TimeoutError`, or `RateLimited`. Detailed exception messages are not retained.
A later successful result replaces an earlier failure in the alert summary;
all attempts remain visible in delivery diagnostics. The design mentions
`failed`, but the current worker does not emit that result.

## 11. Clearing History and Removing Configuration

### `clear event-handler alerts`

```bash
clear event-handler alerts
```

**Script:** `event_handler.py clear`

Clears saved alert and delivery history, resets the sequence so the next record
is 1, and creates a new `history_id`. GUI clients must discard their saved cursor
and cached alerts when `history_id` changes. Restarts and reboots preserve the
counter. This command does not delete rules or contacts or cancel queued deliveries.
This does not erase copies already written to journald, delivered SMS/email,
or the separate SMS message store. There is currently no command to delete just
one alert UUID from history, and no dedicated command to cancel pending jobs.

Pending notifications can still finish after clearing; once their parent alert
has been cleared, their audit records are not retained as normal linked history.

### Remove a rule or recipient

```bash
configure
delete service event-handler alert wan-down notify email backup
delete service event-handler alert wan-down notify sms backup
commit
save
exit
```

After removing every reference to the backup recipient, contacts can be deleted:

```bash
configure
delete system email recipient backup
delete system sms recipient backup
commit
save
exit
```

SMS command authorization may also reference a shared SMS contact; remove those
references before deleting it. Recipient `enable` is the way to mute outbound
alerts while keeping a contact and its references.

## 12. Test Delivery Channels Without an Alert

### Direct modem SMS

```bash
generate interfaces wwan wwan0 sms number '+15199917438' message 'Direct SMS test'
show interfaces wwan wwan0 sms
```

This calls the modem's SMS send path directly. It does not test an alert rule,
its queue, or its recipient enable flag.

### System test email

```bash
generate test-email
generate test-email message 'Email transport test'
```

Sends to **all enabled system email recipients**, not just contacts referenced by
one alert. The test command and alert worker share the same `send_mail()` helper, including
MIME/header handling and a 30-second SMTP subprocess timeout. The generated
`msmtprc` also sets `timeout 30` for network operations. The test command
does not exercise the alert queue or alert-worker retry logic.

## 13. Logs and Troubleshooting

```bash
sudo systemctl status vyos-event-handler --no-pager
sudo journalctl -u vyos-event-handler --since '15 minutes ago' --no-pager
sudo journalctl -t igos-alert --since '15 minutes ago' --no-pager
sudo journalctl -t msmtp --since '15 minutes ago' --no-pager
```

| Symptom | Check |
|---|---|
| Rule missing from history | Confirm rule is enabled, type parameters match, and the producer emitted a matching journal entry. |
| Custom regex never fires | Remember full-message matching; check source identifier and message text. |
| SMS result is `muted` | Check `system sms recipient <name> enable`. |
| SMS retries | Confirm `system sms interface`, modem registration, number, and SMS transport. |
| Email result is `muted` | Check `system email recipient <name> enable`. |
| Email retries with `ValueError` | Recipient lookup is one possible cause; the error type alone does not prove it. Check configuration and commit timing. |
| Email retries with `RuntimeError` | Check the active profile, SMTP logs, and transport; the type alone is insufficient to identify the cause. |
| Duplicate-looking deliveries | The explicit deliveries command lists attempts; the alert summary keeps only the latest per channel/name. |
| Empty result after `--since 150` | Check `history_id`: a clear resets the cursor. If it changed, discard the old cursor and reload. Otherwise there may be no newer matching records. |
| Service stopped with no rules | Expected; conf-mode stops it when neither alerts nor events are configured. |

Events logged while the alert daemon is stopped are not replayed. Interface edge
state is in memory; its first matching observation after startup may generate an
alert. Queues/history survive normal restarts and reboots. Current image
installation code copies alert history and pending deliveries with migrated data;
a fresh installation without preserved configuration/data starts a new history.

### ISO image upgrade versus reboot

A normal service restart or reboot preserves history, queued deliveries, channel
status, `history_id` and sequence numbering. Only explicit history clearing
resets the history cursor.

When installing a new image and choosing **Yes** to copy configuration, the
current installer snapshots `/var/lib/vyos/alerts/` into the new image alongside
the saved configuration:

| Data | Copied to the new image? |
|---|---|
| Saved alert rules, SMS/email contacts and settings | Yes, through `/config/`. Save configuration before upgrading. |
| Saved SMS-command authorization and password hash | Yes, through `/config/`. |
| Alert history and delivery-result records | Yes. |
| Pending alert jobs, channel status, sequence and `history_id` | Yes. |
| SMS inbox/sent-message history in `/var/lib/wwan/sms/` | No; it is separate from alert history. |
| In-memory SMS command executions and confirmation tokens | No. |

This requires the installer running on the old image to include `migrate_alerts()`;
putting the code only in the new ISO does not update the installer already
running on the router. The snapshot reflects installation time: later activity
in the old image is not synchronized into the new image. Choosing not to copy
configuration starts without that migrated alert state.

## 14. Underlying Files

| Purpose | Source / runtime path |
|---|---|
| Standard types | `data/alerts/catalog.json` → `/usr/share/vyos/alerts/catalog.json` |
| Operational script | `src/op_mode/event_handler.py` → `/usr/libexec/vyos/op_mode/event_handler.py` |
| Configuration owner | `src/conf_mode/service_event-handler.py` |
| Daemon | `src/system/vyos-event-handler.py` |
| Service | `vyos-event-handler.service` |
| Runtime rule configuration | `/run/vyos-event-handler.conf` |
| Alert history | `/var/lib/vyos/alerts/history.jsonl` |
| Persistent cursor state | `/var/lib/vyos/alerts/state.json` |
| Channel queues | `/var/lib/vyos/alerts/queue/{email,sms,script}.json` |
| Channel status | `/var/lib/vyos/alerts/status.json` |

The igOS configuration version is currently 2. SMS alert/contact migration is
not registered because these schemas are new and unshipped. Existing current
SMS/email settings are preserved by copying the saved configuration during an
ISO upgrade; that is separate from converting older schema formats.
