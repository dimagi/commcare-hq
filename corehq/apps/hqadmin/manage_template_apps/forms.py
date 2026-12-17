import json

from crispy_forms.helper import FormHelper
from django import forms
from django.db.models import Value
from django.db.models.functions import Lower
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from corehq.apps.app_manager.const import TEMPLATE_APP_SOURCE_DOMAIN
from corehq.apps.app_manager.models import ExchangeApplication, TemplateAppSector


class TemplateAppSectorForm(forms.ModelForm):

    class Meta:
        model = TemplateAppSector
        fields = ['name']
        widgets = {'name': forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': gettext_lazy('For example, Agriculture'),
        })}

    def clean_name(self):
        name = self.cleaned_data['name']
        sectors = TemplateAppSector.objects.alias(normalized_name=Lower('name')).filter(
            normalized_name=Lower(Value(name))
        )
        if self.instance.pk:
            sectors = sectors.exclude(pk=self.instance.pk)
        if sectors.exists():
            raise forms.ValidationError(_('A sector with this name already exists.'), code='unique')
        return name


class TemplateAppForm(forms.ModelForm):
    app_id = forms.ChoiceField(
        label=gettext_lazy('Application'),
        help_text=gettext_lazy('Only unregistered applications with a released build are listed.'),
    )

    class Meta:
        model = ExchangeApplication
        fields = ['app_id', 'category', 'minimum_plan_edition', 'sectors', 'description', 'help_link']
        labels = {
            'minimum_plan_edition': gettext_lazy('Minimum plan'),
            'help_link': gettext_lazy('Documentation URL'),
        }
        help_texts = {
            'sectors': gettext_lazy('Create sector labels using Manage sectors before adding a template app.'),
        }
        widgets = {
            'description': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, applications, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.domain = TEMPLATE_APP_SOURCE_DOMAIN
        self.fields['app_id'].choices = self._get_app_choices(applications)
        self.fields['sectors'].queryset = TemplateAppSector.objects.order_by('name')
        self.fields['sectors'].widget.attrs.update({
            'x-select2': json.dumps({
                'placeholder': _('Select sectors'),
                'dropdownParent': '#add-template-app-modal',
            }),
        })
        self.helper = FormHelper()
        self.helper.form_tag = False

    @staticmethod
    def _get_app_choices(applications):
        registered_ids = set(
            ExchangeApplication.objects
            .filter(domain=TEMPLATE_APP_SOURCE_DOMAIN)
            .values_list('app_id', flat=True)
        )

        choices = []
        for app_id, app in applications.items():
            if app_id not in registered_ids:
                choices.append((app_id, app['name']))
        choices.sort(key=lambda choice: choice[1].lower())

        return [('', gettext_lazy('Select an application'))] + choices
