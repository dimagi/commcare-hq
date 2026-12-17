from unittest.mock import patch

from django.urls import reverse

import stripe

from corehq.apps.accounting.models import PaymentRecord
from corehq.apps.accounting.tests.wire_invoice_base import (
    WirePrepaymentTestCase,
)


class CreditsStripePaymentViewTest(WirePrepaymentTestCase):
    @patch.object(stripe.Charge, 'create')
    def test_invalid_amount_is_not_charged(self, mock_create):
        url = reverse('domain_credits_payment', args=[self.domain_obj.name])

        response = self.admin_client.post(
            url, {'stripeToken': 'tok_visa', 'general_credit': '4.1111111'}
        )

        assert response.json() == {
            'error': {'message': 'Please enter an amount in whole cents.'}
        }
        assert not mock_create.called
        assert not PaymentRecord.objects.exists()
