from decimal import Decimal

from django.core.exceptions import ValidationError

import pytest

from corehq.apps.domain.views.accounting import parse_credit_amount


@pytest.mark.parametrize(
    'value, expected',
    [
        ('0.50', Decimal('0.50')),
        ('5', Decimal('5')),
        ('12.34', Decimal('12.34')),
        ('1000000', Decimal('1000000')),
    ],
)
def test_parse_credit_amount(value, expected):
    assert parse_credit_amount(value) == expected


@pytest.mark.parametrize(
    'value, message',
    [
        (None, 'Please enter a valid amount.'),
        ('', 'Please enter a valid amount.'),
        ('abc', 'Please enter a valid amount.'),
        ('NaN', 'Please enter a valid amount.'),
        ('Infinity', 'Please enter a valid amount.'),
        ('-5', 'Please enter an amount of at least $0.50.'),
        ('0', 'Please enter an amount of at least $0.50.'),
        ('0.49', 'Please enter an amount of at least $0.50.'),
        ('0.509', 'Please enter an amount in whole cents.'),
        ('4.1111111', 'Please enter an amount in whole cents.'),
    ],
)
def test_parse_credit_amount_rejects(value, message):
    with pytest.raises(ValidationError) as error:
        parse_credit_amount(value)
    assert error.value.message == message
