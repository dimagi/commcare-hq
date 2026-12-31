import datetime

from django.test import TestCase, override_settings

import time_machine

from corehq.util.email_event_utils import get_bounced_system_emails
from dimagi.utils.django.email import get_valid_recipients
from corehq.toggles import (
    BLOCKED_EMAIL_DOMAIN_RECIPIENTS,
    NAMESPACE_EMAIL_DOMAIN,
)
from corehq.util.models import (
    BouncedEmail,
    PermanentBounceMeta,
    BounceSubType,
    BOUNCE_EVENT_THRESHOLD,
    ComplaintBounceMeta,
    TransientBounceEmail,
    LEGACY_BOUNCE_MANAGER_DATE,
    HOURS_UNTIL_TRANSIENT_BOUNCES_EXPIRE,
)
from corehq.util.test_utils import flag_enabled


EMAIL = 'bouncer@example.com'
SYSTEM_EMAIL = 'system_email@example.com'


class TestBouncedEmails(TestCase):
    def test_expired_transient_bounces_are_deleted(self):
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD + 1, expired=True)
        assert TransientBounceEmail.get_expired_query().count() == (
            BOUNCE_EVENT_THRESHOLD + 1
        )

        TransientBounceEmail.delete_expired_bounces()

        assert TransientBounceEmail.get_expired_query().count() == 0

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_bounced_system_email_is_returned(self):
        _create_permanent(
            SYSTEM_EMAIL, BounceSubType.GENERAL, BOUNCE_EVENT_THRESHOLD + 1
        )
        assert get_bounced_system_emails() == [SYSTEM_EMAIL]

    def test_recipients_are_dropped_only_when_sender_domain_is_blocked(self):
        recipients = ['imok@gmail.com', 'foo@gmail.com', 'jdoe@dimagi.com']
        assert get_valid_recipients(recipients) == recipients
        assert (
            get_valid_recipients(
                recipients, domain='test-domain', is_conditional_alert=True
            )
            == recipients
        )
        with flag_enabled('BLOCKED_DOMAIN_EMAIL_SENDERS'):
            assert (
                get_valid_recipients(
                    recipients, domain='test-domain', is_conditional_alert=True
                )
                == []
            )


class TestGetHardBouncedEmails(TestCase):
    def test_email_is_not_blocked_without_bounces(self):
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_nothing_is_blocked_without_emails(self):
        assert BouncedEmail.get_hard_bounced_emails([]) == set()

    def test_email_is_blocked_when_domain_is_blocked(self):
        BLOCKED_EMAIL_DOMAIN_RECIPIENTS.set(
            'example.com', True, namespace=NAMESPACE_EMAIL_DOMAIN
        )
        self.addCleanup(
            BLOCKED_EMAIL_DOMAIN_RECIPIENTS.set,
            'example.com',
            False,
            namespace=NAMESPACE_EMAIL_DOMAIN,
        )
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_when_missing_tld(self):
        emails = ['bouncer@example']
        assert BouncedEmail.get_hard_bounced_emails(emails) == set(emails)

    def test_email_is_blocked_when_missing_at(self):
        emails = ['bouncer.example.com']
        assert BouncedEmail.get_hard_bounced_emails(emails) == set(emails)

    def test_email_is_blocked_after_suppressed_bounce(self):
        _create_permanent(EMAIL, BounceSubType.SUPPRESSED)
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_after_undetermined_bounce(self):
        _create_permanent(EMAIL, BounceSubType.UNDETERMINED)
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_after_complaint(self):
        bounced_email = BouncedEmail.objects.create(email=EMAIL)
        ComplaintBounceMeta.objects.create(
            bounced_email=bounced_email,
            timestamp=datetime.datetime.utcnow(),
        )
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_after_legacy_bounce(self):
        BouncedEmail.objects.create(email=EMAIL)
        BouncedEmail.objects.filter(email=EMAIL).update(
            created=LEGACY_BOUNCE_MANAGER_DATE - datetime.timedelta(days=1)
        )
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_by_bounce_record_alone(self):
        BouncedEmail.objects.create(email=EMAIL)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_after_general_bounce(self):
        _create_permanent(EMAIL, BounceSubType.GENERAL)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_when_general_bounces_at_threshold(self):
        _create_permanent(EMAIL, BounceSubType.GENERAL, BOUNCE_EVENT_THRESHOLD)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_when_general_bounces_above_threshold(self):
        _create_permanent(
            EMAIL, BounceSubType.GENERAL, BOUNCE_EVENT_THRESHOLD + 1
        )
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_when_transient_bounces_at_threshold(self):
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_when_transient_bounces_above_threshold(self):
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD + 1)
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_by_expired_transient_bounces(self):
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD + 1, expired=True)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_not_blocked_when_mixed_bounces_at_threshold(self):
        _create_permanent(EMAIL, BounceSubType.GENERAL)
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD - 1)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_email_is_blocked_when_mixed_bounces_above_threshold(self):
        _create_permanent(EMAIL, BounceSubType.GENERAL)
        _create_transient(EMAIL, BOUNCE_EVENT_THRESHOLD)
        assert EMAIL in BouncedEmail.get_hard_bounced_emails([EMAIL])

    def test_expired_transient_bounces_are_not_added_to_general_bounces(self):
        _create_permanent(EMAIL, BounceSubType.GENERAL, BOUNCE_EVENT_THRESHOLD)
        _create_transient(EMAIL, 1, expired=True)
        assert EMAIL not in BouncedEmail.get_hard_bounced_emails([EMAIL])

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_system_email_is_whitelisted_after_suppressed_bounce(self):
        _create_permanent(SYSTEM_EMAIL, BounceSubType.SUPPRESSED)
        assert SYSTEM_EMAIL not in BouncedEmail.get_hard_bounced_emails(
            [SYSTEM_EMAIL]
        )

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_system_email_is_whitelisted_when_above_threshold(self):
        _create_permanent(
            SYSTEM_EMAIL, BounceSubType.GENERAL, BOUNCE_EVENT_THRESHOLD + 1
        )
        assert SYSTEM_EMAIL not in BouncedEmail.get_hard_bounced_emails(
            [SYSTEM_EMAIL]
        )

    def test_only_blocked_emails_are_returned(self):
        _create_permanent(EMAIL, BounceSubType.SUPPRESSED)
        _create_transient('transient@example.com', 1)
        emails = [
            EMAIL,
            'transient@example.com',
            'fine@example.com',
            'bad-format@example',
        ]

        assert BouncedEmail.get_hard_bounced_emails(emails) == {
            EMAIL,
            'bad-format@example',
        }


def _create_permanent(email, sub_type, count=1):
    bounced_email = BouncedEmail.objects.create(email=email)
    for _ in range(count):
        PermanentBounceMeta.objects.create(
            bounced_email=bounced_email,
            timestamp=datetime.datetime.utcnow(),
            sub_type=sub_type,
        )


def _create_transient(email, count, expired=False):
    created = datetime.datetime.utcnow()
    if expired:
        created -= datetime.timedelta(
            hours=HOURS_UNTIL_TRANSIENT_BOUNCES_EXPIRE + 1
        )
    with time_machine.travel(created, tick=False):
        for _ in range(count):
            TransientBounceEmail.objects.create(email=email, timestamp=created)
