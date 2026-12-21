import uuid
from datetime import datetime, timedelta

from django.test import RequestFactory, TestCase

from corehq.apps.domain.shortcuts import create_domain
from corehq.apps.es.cases import case_adapter
from corehq.apps.es.tests.utils import es_test
from corehq.apps.es.users import user_adapter
from corehq.apps.reports.standard.monitoring import CaseActivityReport
from corehq.apps.users.models import WebUser
from corehq.form_processor.models import CommCareCase

DOMAIN = 'case-activity-report-test'
ACTIVE_TOTAL_COLUMN = 13  # of the default 15 columns


@es_test(requires=[case_adapter, user_adapter], setup_class=True)
class TestCaseActivityReportSorting(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        domain = create_domain(DOMAIN)
        cls.addClassCleanup(domain.delete)
        cls.web_user = WebUser.create(DOMAIN, 'admin@example.com', '***', None, None)
        cls.web_user.is_superuser = True
        cls.web_user.save()
        cls.addClassCleanup(cls.web_user.delete, DOMAIN, deleted_by=None)

        # user-a and user-b tie on active cases. user-a has more cases in
        # all, so ordering by doc count or by ascending key would put
        # user-a first, whatever the sort direction.
        cls._index_case('user-a')
        cls._index_case('user-a', closed=True)
        cls._index_case('user-b')
        cls._index_case('user-c')
        cls._index_case('user-c')

    @classmethod
    def _index_case(cls, user_id, closed=False):
        now = datetime.utcnow() - timedelta(days=1)
        case = CommCareCase(
            case_id=uuid.uuid4().hex,
            domain=DOMAIN,
            owner_id=user_id,
            modified_by=user_id,
            type='patient',
            opened_on=now,
            opened_by=user_id,
            modified_on=now,
            server_modified_on=now,
            closed=closed,
            closed_on=now if closed else None,
        )
        case_adapter.index(case, refresh=True)

    def _owner_ids_sorted_by_active_cases(self, direction):
        request = RequestFactory().get(f'/a/{DOMAIN}/reports/case_activity/', {
            'iSortCol_0': ACTIVE_TOTAL_COLUMN,
            'sSortDir_0': direction,
            'iColumns': 15,
        })
        request.couch_user = self.web_user
        request.domain = DOMAIN
        request.can_access_all_locations = True
        report = CaseActivityReport(request, domain=DOMAIN)
        results = report.es_queryset(['user-a', 'user-b', 'user-c'], size=10)
        return [bucket.key for bucket in results.aggregations.owners.buckets_list]

    def test_ties_are_broken_by_owner_id_descending(self):
        assert self._owner_ids_sorted_by_active_cases('desc') == ['user-c', 'user-b', 'user-a']

    def test_ties_are_broken_by_owner_id_ascending(self):
        assert self._owner_ids_sorted_by_active_cases('asc') == ['user-a', 'user-b', 'user-c']
