from datetime import datetime, timedelta

from django.test import TestCase, override_settings

import time_machine

from corehq.util.bounced_email_utils import (
    BLOCKING_STATUSES,
    BounceKind,
    get_block_status,
    get_bounce_details,
    get_email_statuses,
)
from corehq.util.models import (
    BOUNCE_EVENT_THRESHOLD,
    HOURS_UNTIL_TRANSIENT_BOUNCES_EXPIRE,
    LEGACY_BOUNCE_MANAGER_DATE,
    BouncedEmail,
    BounceSubType,
    ComplaintBounceMeta,
    PermanentBounceMeta,
    TransientBounceEmail,
)

EMAIL = 'bouncer@example.com'
SYSTEM_EMAIL = 'system_email@example.com'


class TestGetEmailStatuses(TestCase):
    def test_every_status_is_blocking_or_whitelisted(self):
        statuses = get_email_statuses([EMAIL])[EMAIL]
        assert set(statuses) == {*BLOCKING_STATUSES, 'whitelisted'}

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_whitelisted_only_for_never_bounce_emails(self):
        statuses = get_email_statuses(['someone@example.com', SYSTEM_EMAIL])
        assert statuses['someone@example.com']['whitelisted'] is False
        assert statuses[SYSTEM_EMAIL]['whitelisted'] is True


class TestGetBlockStatus(TestCase):
    def test_not_blocked(self):
        status = _block_status(EMAIL)
        assert status.is_blocked is False
        assert status.reasons == []
        assert status.whitelisted is False

    def test_invalid_format(self):
        status = _block_status('no-tld@example')
        assert status.is_blocked is True
        assert status.reasons == ['invalid_format']

    def test_legacy_bounce_without_events(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        BouncedEmail.objects.filter(pk=bounced.pk).update(
            created=LEGACY_BOUNCE_MANAGER_DATE - timedelta(days=1)
        )

        status = _block_status(EMAIL)

        assert status.is_blocked is True
        assert status.reasons == ['legacy_bounced']
        assert get_bounce_details(EMAIL).events == []

    def test_multiple_reasons(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        now = datetime.utcnow()
        _create_permanent(bounced, now, BounceSubType.SUPPRESSED)
        for _ in range(BOUNCE_EVENT_THRESHOLD + 1):
            _create_permanent(bounced, now, BounceSubType.GENERAL)

        status = _block_status(EMAIL)

        assert status.is_blocked is True
        assert status.reasons == ['permanently_bounced', 'over_limits']

    def test_general_bounces_under_threshold_not_blocked(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        for _ in range(BOUNCE_EVENT_THRESHOLD):
            _create_permanent(
                bounced, datetime.utcnow(), BounceSubType.GENERAL
            )

        status = _block_status(EMAIL)

        assert status.is_blocked is False
        assert status.reasons == []

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_whitelist_overrides_reasons(self):
        bounced = BouncedEmail.objects.create(email=SYSTEM_EMAIL)
        _create_permanent(bounced, datetime.utcnow(), BounceSubType.SUPPRESSED)

        status = _block_status(SYSTEM_EMAIL)

        assert status.is_blocked is False
        assert status.reasons == ['permanently_bounced']
        assert status.whitelisted is True


class TestGetBounceDetails(TestCase):
    def test_no_bounces(self):
        details = get_bounce_details(EMAIL)
        assert details.events == []
        assert details.limit_count == 0
        assert details.last_bounce_at is None
        assert not details.is_over_limit

    def test_only_expired_transient_bounces(self):
        expired = datetime.utcnow() - timedelta(
            hours=HOURS_UNTIL_TRANSIENT_BOUNCES_EXPIRE + 1
        )
        _create_transient(EMAIL, expired)

        details = get_bounce_details(EMAIL)

        assert details.events == []
        assert details.transient_bounce_count == 0
        assert details.last_bounce_at is None

    def test_mixed_kinds_newest_first(self):
        now = datetime.utcnow()
        bounced = BouncedEmail.objects.create(email=EMAIL)
        _create_permanent(
            bounced,
            now - timedelta(days=3),
            BounceSubType.GENERAL,
            reason='Recipient address rejected: Access denied',
            destination=[EMAIL],
        )
        _create_permanent(
            bounced, now - timedelta(days=1), BounceSubType.SUPPRESSED
        )
        _create_complaint(
            bounced,
            now - timedelta(days=2),
            feedback_type='abuse',
            sub_type='OnAccountSuppressionList',
            destination=[EMAIL],
        )
        _create_transient(EMAIL, now - timedelta(hours=1))
        _create_transient(EMAIL, now - timedelta(days=5))  # expired

        details = get_bounce_details(EMAIL)

        assert [(e.kind, e.sub_type) for e in details.events] == [
            (BounceKind.TRANSIENT, None),
            (BounceKind.PERMANENT, BounceSubType.SUPPRESSED),
            (BounceKind.COMPLAINT, 'OnAccountSuppressionList'),
            (BounceKind.PERMANENT, BounceSubType.GENERAL),
        ]
        general = details.events[-1]
        assert general.reason == 'Recipient address rejected: Access denied'
        assert general.destination == [EMAIL]
        complaint = details.events[2]
        assert complaint.feedback_type == 'abuse'
        assert details.general_bounce_count == 1
        assert details.transient_bounce_count == 1
        assert details.limit_count == 2
        assert details.last_bounce_at == now - timedelta(hours=1)

    def test_ignores_other_emails(self):
        other = BouncedEmail.objects.create(email='other@example.com')
        _create_permanent(other, datetime.utcnow(), BounceSubType.GENERAL)
        _create_transient('other@example.com', datetime.utcnow())

        assert get_bounce_details(EMAIL).events == []

    def test_null_destination_becomes_empty_list(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        _create_permanent(
            bounced, datetime.utcnow(), BounceSubType.GENERAL, destination=None
        )

        assert get_bounce_details(EMAIL).events[0].destination == []

    def test_threshold_matches_is_email_over_limits(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        now = datetime.utcnow()
        for _ in range(BOUNCE_EVENT_THRESHOLD - 1):
            _create_permanent(bounced, now, BounceSubType.GENERAL)
        _create_permanent(
            bounced, now, BounceSubType.SUPPRESSED
        )  # doesn't count toward limit
        _create_transient(EMAIL, now)

        details = get_bounce_details(EMAIL)
        assert details.limit_count == BOUNCE_EVENT_THRESHOLD
        assert (
            details.is_over_limit
            is BouncedEmail.is_email_over_limits(EMAIL)
            is False
        )

        _create_transient(EMAIL, now)

        details = get_bounce_details(EMAIL)
        assert details.limit_count == BOUNCE_EVENT_THRESHOLD + 1
        assert (
            details.is_over_limit
            is BouncedEmail.is_email_over_limits(EMAIL)
            is True
        )


def _create_permanent(
    bounced_email, recorded, sub_type, reason=None, destination=()
):
    with time_machine.travel(recorded, tick=False):
        PermanentBounceMeta.objects.create(
            bounced_email=bounced_email,
            timestamp=recorded,
            sub_type=sub_type,
            reason=reason,
            destination=list(destination) if destination is not None else None,
        )


def _create_complaint(bounced_email, recorded, **kwargs):
    with time_machine.travel(recorded, tick=False):
        ComplaintBounceMeta.objects.create(
            bounced_email=bounced_email, timestamp=recorded, **kwargs
        )


def _create_transient(email, recorded):
    with time_machine.travel(recorded, tick=False):
        TransientBounceEmail.objects.create(email=email, timestamp=recorded)


def _block_status(email):
    return get_block_status(get_email_statuses([email])[email])
