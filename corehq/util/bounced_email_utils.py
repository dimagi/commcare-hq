from dataclasses import dataclass, field
from datetime import datetime

from corehq.toggles import BLOCKED_EMAIL_DOMAIN_RECIPIENTS
from corehq.util.email_event_utils import get_emails_to_never_bounce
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


def get_blocked_emails(emails):
    whitelisted_emails = set(get_emails_to_never_bounce())
    return {
        email
        for email in emails
        if email not in whitelisted_emails and get_block_reason(email)
    }


def get_block_reason(email):
    """
    The first reason ``email`` is blocked from being sent to, or None.
    Ignores the whitelist, so that the email status page can say what the
    whitelist overrides.
    """
    if BLOCKED_EMAIL_DOMAIN_RECIPIENTS.enabled(email):
        return 'blocked'
    if BouncedEmail.is_bad_email_format(email):
        return 'invalid_format'
    if not _has_bounced(email):
        return None
    if _is_legacy_bounced(email):
        return 'legacy_bounced'
    if _is_permanently_bounced(email):
        return 'permanently_bounced'
    if _is_complaint_bounced(email):
        return 'complaint_bounced'
    if BouncedEmail.is_email_over_limits(email):
        return 'over_limits'
    return None


def _has_bounced(email):
    return (
        BouncedEmail.objects.filter(email=email).exists()
        or TransientBounceEmail.get_active_query().filter(email=email).exists()
    )


def _is_legacy_bounced(email):
    # see note surrounding LEGACY_BOUNCE_MANAGER_DATE
    return BouncedEmail.objects.filter(
        email=email,
        created__lte=LEGACY_BOUNCE_MANAGER_DATE,
    ).exists()


def _is_permanently_bounced(email):
    # Suppressed or Undetermined in the SNS metadata means the email
    # definitely hard bounced
    return PermanentBounceMeta.objects.filter(
        bounced_email__email=email,
        sub_type__in=[BounceSubType.UNDETERMINED, BounceSubType.SUPPRESSED],
    ).exists()


def _is_complaint_bounced(email):
    # These are definite complaints against us
    return ComplaintBounceMeta.objects.filter(
        bounced_email__email=email
    ).exists()


@dataclass
class BlockStatus:
    """
    Whether an email is blocked from being sent to, and why. ``reason`` is
    set even when the email is whitelisted, so that support can see what
    the whitelist is overriding.
    """

    is_blocked: bool
    reason: str | None
    whitelisted: bool


def get_block_status(email):
    reason = get_block_reason(email)
    whitelisted = email in get_emails_to_never_bounce()
    return BlockStatus(
        is_blocked=reason is not None and not whitelisted,
        reason=reason,
        whitelisted=whitelisted,
    )


class BounceKind:
    PERMANENT = 'Permanent'
    COMPLAINT = 'Complaint'
    TRANSIENT = 'Transient'


@dataclass
class BounceEvent:
    """
    ``recorded`` is when HQ stored the bounce. That is what decides
    whether a transient bounce is still active.
    """

    kind: str
    recorded: datetime
    sub_type: str | None = None
    reason: str | None = None
    feedback_type: str | None = None
    destination: list[str] = field(default_factory=list)


@dataclass
class BounceDetails:
    """
    The bounce events recorded for an email, newest first, and the counts
    that ``BouncedEmail.is_email_over_limits`` compares against
    ``BOUNCE_EVENT_THRESHOLD``.
    """

    events: list[BounceEvent]
    general_bounce_count: int
    transient_bounce_count: int
    threshold: int = BOUNCE_EVENT_THRESHOLD
    transient_window_hours: int = HOURS_UNTIL_TRANSIENT_BOUNCES_EXPIRE

    @property
    def limit_count(self):
        return self.general_bounce_count + self.transient_bounce_count

    @property
    def is_over_limit(self):
        return self.limit_count > self.threshold

    @property
    def last_bounce_at(self):
        return self.events[0].recorded if self.events else None


def get_bounce_details(email):
    permanent = [
        BounceEvent(
            kind=BounceKind.PERMANENT,
            recorded=meta.created,
            sub_type=meta.sub_type,
            reason=meta.reason,
            destination=meta.destination or [],
        )
        for meta in PermanentBounceMeta.objects.filter(
            bounced_email__email=email
        ).defer('headers')
    ]
    complaints = [
        BounceEvent(
            kind=BounceKind.COMPLAINT,
            recorded=meta.created,
            sub_type=meta.sub_type,
            feedback_type=meta.feedback_type,
            destination=meta.destination or [],
        )
        for meta in ComplaintBounceMeta.objects.filter(
            bounced_email__email=email
        ).defer('headers')
    ]
    transient = [
        BounceEvent(kind=BounceKind.TRANSIENT, recorded=created)
        for created in TransientBounceEmail.get_active_query()
        .filter(email=email)
        .values_list('created', flat=True)
    ]
    events = sorted(
        permanent + complaints + transient,
        key=lambda e: e.recorded,
        reverse=True,
    )
    return BounceDetails(
        events=events,
        general_bounce_count=sum(
            1 for e in permanent if e.sub_type == BounceSubType.GENERAL
        ),
        transient_bounce_count=len(transient),
    )
