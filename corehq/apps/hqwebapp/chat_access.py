"""Eligibility for CommCare Companion."""
from functools import wraps

from django.http import HttpResponseForbidden

from corehq.apps.domain.models import ChatbotDomainSettings


def chatbot_enabled_for_request(request):
    user = getattr(request, 'couch_user', None)
    if not user:
        return False
    domain = getattr(request, 'domain', None)
    if not domain:
        return False
    return chatbot_enabled_for_domain(domain)


def chatbot_enabled_for_domain(domain):
    return not ChatbotDomainSettings.objects.filter(domain=domain, disabled=True).exists()


def require_chatbot_enabled(view_func):
    @wraps(view_func)
    def _inner(request, domain, *args, **kwargs):
        if not chatbot_enabled_for_domain(domain):
            return HttpResponseForbidden()
        return view_func(request, domain, *args, **kwargs)
    return _inner
