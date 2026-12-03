# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
# SPDX-License-Identifier: GPL-2.0-or-later

from unittest import TestCase

from vyos.utils.wwan.interfaces_wwan_service_manager import ConfigServiceManager


class TestUsageAlertMapping(TestCase):
    def test_usage_events_match_catalog_codes(self):
        manager = ConfigServiceManager.__new__(ConfigServiceManager)
        manager._alert_sequence = 0
        events = {
            'data_usage_warning': 'WWAN_USAGE_WARNING',
            'data_usage_limit_reached': 'WWAN_USAGE_LIMIT_EXCEEDED',
        }
        for event_type, expected_code in events.items():
            with self.subTest(event_type=event_type):
                alert = manager._normalize_alert({
                    'type': event_type,
                    'interface_number': 0,
                })
                self.assertEqual(alert['code'], expected_code)
                self.assertEqual(alert['category'], 'usage')
