from datetime import datetime, timedelta

from django.test import TestCase, override_settings
from django.urls import reverse

from corehq.apps.users.models import WebUser
from corehq.util.models import (
    LEGACY_BOUNCE_MANAGER_DATE,
    BouncedEmail,
    BounceSubType,
    PermanentBounceMeta,
)

EMAIL = 'bouncer@example.com'
SYSTEM_EMAIL = 'system_email@example.com'


class TestEmailStatusView(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.superuser = WebUser.create(
            None,
            'superuser@dimagi.com',
            'password',
            None,
            None,
            is_superuser=True,
        )
        cls.addClassCleanup(cls.superuser.delete, None, None)

    def setUp(self):
        self.client.login(
            username=self.superuser.username, password='password'
        )

    def test_shows_bounce_events_with_escaped_reason(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        PermanentBounceMeta.objects.create(
            bounced_email=bounced,
            timestamp=datetime.utcnow(),
            sub_type=BounceSubType.GENERAL,
            reason='<b>Recipient address rejected</b>',
        )

        response = self.client.get(reverse('email_status'), {'q': EMAIL})

        assert response.status_code == 200
        assert response.context['bounce_details'].general_bounce_count == 1
        content = response.content.decode()
        assert '&lt;b&gt;Recipient address rejected&lt;/b&gt;' in content
        assert '<b>Recipient' not in content
        assert 'Bounces counted toward the limit: 1 (1 General permanent' in (
            ' '.join(content.split())
        )

    def test_no_bounces(self):
        response = self.client.get(reverse('email_status'), {'q': EMAIL})

        assert response.status_code == 200
        assert response.context['bounce_details'].events == []
        assert 'No bounce events recorded' in response.content.decode()

    def test_blocked_without_bounce_events(self):
        bounced = BouncedEmail.objects.create(email=EMAIL)
        BouncedEmail.objects.filter(pk=bounced.pk).update(
            created=LEGACY_BOUNCE_MANAGER_DATE - timedelta(days=1)
        )

        response = self.client.get(reverse('email_status'), {'q': EMAIL})

        assert response.context['block_status'].is_blocked is True
        content = ' '.join(response.content.decode().split())
        assert 'yes, because legacy_bounced' in content
        assert 'The block does not come from bounce events.' in content

    @override_settings(SOFT_ASSERT_EMAIL=SYSTEM_EMAIL)
    def test_whitelisted_shows_overridden_reason(self):
        bounced = BouncedEmail.objects.create(email=SYSTEM_EMAIL)
        PermanentBounceMeta.objects.create(
            bounced_email=bounced,
            timestamp=datetime.utcnow(),
            sub_type=BounceSubType.SUPPRESSED,
        )

        response = self.client.get(
            reverse('email_status'), {'q': SYSTEM_EMAIL}
        )

        content = ' '.join(response.content.decode().split())
        assert (
            'no, because it is whitelisted as a system email. It would '
            'otherwise be blocked because permanently_bounced.'
        ) in content
