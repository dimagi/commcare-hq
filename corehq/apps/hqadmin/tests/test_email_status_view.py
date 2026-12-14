from datetime import datetime

from django.test import TestCase
from django.urls import reverse

from corehq.apps.users.models import WebUser
from corehq.util.models import (
    BouncedEmail,
    BounceSubType,
    PermanentBounceMeta,
)

EMAIL = 'bouncer@example.com'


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
