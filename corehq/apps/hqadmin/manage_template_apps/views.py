from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View

from corehq.apps.app_manager.const import TEMPLATE_APP_SOURCE_DOMAIN
from corehq.apps.app_manager.models import TemplateAppSector
from corehq.apps.domain.decorators import require_superuser
from corehq.apps.hqadmin.manage_template_apps.forms import TemplateAppForm, TemplateAppSectorForm
from corehq.apps.hqadmin.manage_template_apps.helpers import (
    TemplateAppSourceDomainMissing,
    get_released_source_applications,
)
from corehq.apps.hqadmin.views.utils import BaseAdminSectionView
from corehq.apps.hqwebapp.decorators import use_bootstrap5
from corehq.util.htmx_action import HqHtmxActionMixin, hq_hx_action


SOURCE_MISSING_MESSAGE = gettext_lazy(
    'The source project space {domain} does not exist in this environment. '
    'Create it to manage template apps.'
)


@method_decorator([require_superuser, use_bootstrap5], name='dispatch')
class ManageTemplateAppsView(BaseAdminSectionView):
    urlname = 'manage_template_apps'
    page_title = gettext_lazy('Manage Template Apps')
    template_name = 'hqadmin/manage_template_apps/manage_template_apps.html'

    @property
    def page_context(self):
        try:
            get_released_source_applications()
        except TemplateAppSourceDomainMissing:
            message = SOURCE_MISSING_MESSAGE.format(domain=TEMPLATE_APP_SOURCE_DOMAIN)
            return {'source_missing': True, 'source_missing_message': message}
        return {'source_missing': False}


@method_decorator([require_superuser, use_bootstrap5], name='dispatch')
class AddTemplateAppView(HqHtmxActionMixin, View):
    urlname = 'add_template_app'
    template_name = 'hqadmin/manage_template_apps/apps/add_template_app_modal_content.html'

    def get(self, request):
        applications = get_released_source_applications()
        form = TemplateAppForm(applications=applications)
        return render(request, self.template_name, {'form': form})

    def post(self, request):
        applications = get_released_source_applications()
        form = TemplateAppForm(request.POST, applications=applications)
        if form.is_valid():
            form.save()
            messages.success(request, _("Template app added."))
            return self.render_htmx_redirect(reverse(ManageTemplateAppsView.urlname))
        return render(request, self.template_name, {'form': form})


@method_decorator([require_superuser, use_bootstrap5], name='dispatch')
class TemplateAppSectorsView(HqHtmxActionMixin, View):
    urlname = 'manage_template_app_sectors'

    def get(self, request):
        return self.render_sectors(request)

    @hq_hx_action('post')
    def add_sector(self, request, *args, **kwargs):
        return self.save_sector(request)

    @hq_hx_action('post')
    def rename_sector(self, request, *args, **kwargs):
        sector = get_object_or_404(TemplateAppSector, pk=request.POST.get('sector_id'))
        return self.save_sector(request, sector=sector)

    @hq_hx_action('post')
    def delete_sector(self, request, *args, **kwargs):
        sector = get_object_or_404(TemplateAppSector, pk=request.POST.get('sector_id'))
        sector.delete()
        return self.render_sectors(request, success_message=_("Sector label deleted."))

    def save_sector(self, request, sector=None):
        form = TemplateAppSectorForm(request.POST, instance=sector)
        if form.is_valid():
            form.save()
            message = _("Sector label saved.") if sector else _("Sector label added.")
            return self.render_sectors(request, success_message=message)
        if sector is None:
            return self.render_sectors(request, add_new_sector_form=form)
        return self.render_sectors(request, rename_sector_form=form, rename_sector_id=sector.pk)

    def render_sectors(
        self,
        request,
        add_new_sector_form=None,
        rename_sector_form=None,
        rename_sector_id=None,
        success_message=None,
    ):
        sectors = TemplateAppSector.objects.annotate(
            template_count=Count('exchange_applications')
        ).order_by('name')
        if add_new_sector_form is None:
            add_new_sector_form = TemplateAppSectorForm()
        if success_message:
            add_new_sector_form.fields['name'].widget.attrs['autofocus'] = True
        return render(request, 'hqadmin/manage_template_apps/sectors/manage_sector_modal_body.html', {
            'sectors': sectors,
            'add_new_sector_form': add_new_sector_form,
            'rename_sector_form': rename_sector_form,
            'rename_sector_id': rename_sector_id,
            'success_message': success_message,
        })
