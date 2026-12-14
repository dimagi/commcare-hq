from django.test import TestCase, override_settings

from corehq.util.bounced_email_utils import get_email_statuses

SYSTEM_EMAIL = 'system_email@example.com'


class TestGetEmailStatuses(TestCase):
    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_whitelisted_only_for_never_bounce_emails(self):
        statuses = get_email_statuses(['someone@example.com', SYSTEM_EMAIL])
        assert statuses['someone@example.com']['whitelisted'] is False
        assert statuses[SYSTEM_EMAIL]['whitelisted'] is True
