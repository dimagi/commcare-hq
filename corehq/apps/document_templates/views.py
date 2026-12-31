import json
from dataclasses import dataclass
from io import BytesIO

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from django.views.decorators.http import require_POST
from django.views.generic.edit import ModelFormMixin, ProcessFormView

from dimagi.utils.logging import notify_error

from corehq import toggles
from corehq.apps.cloudcare.decorators import require_cloudcare_access
from corehq.apps.document_templates.case_documents import (
    CaseDocumentError,
    render_case_documents,
    render_context_document,
)
from corehq.apps.document_templates.images import (
    ImageError,
    expire_unused_images,
    get_image,
    get_image_url,
    keep_images,
    read_image,
    save_image,
)
from corehq.apps.document_templates.models import (
    Area,
    AreaType,
    Template,
)
from corehq.apps.document_templates.rendering import (
    DocumentRenderError,
    get_area_definitions,
    get_area_names,
    get_variable_names,
    render_pdf,
)
from corehq.apps.domain.decorators import login_and_domain_required
from corehq.apps.domain.views.base import BaseDomainView
from corehq.apps.hqwebapp.decorators import use_bootstrap5
from corehq.apps.locations.permissions import location_safe
from corehq.apps.ota.utils import is_permitted_to_restore
from corehq.apps.users.decorators import require_permission
from corehq.apps.users.models import CouchUser, HqPermissions
from corehq.apps.users.util import get_complete_username


class BaseDocumentTemplatesView(BaseDomainView):
    """Document templates sit in the messaging section but have permissions of their own"""

    section_name = gettext_noop("Messaging")

    @property
    def section_url(self):
        return reverse(DocumentTemplatesView.urlname, args=[self.domain])


@method_decorator(use_bootstrap5, name='dispatch')
@method_decorator(toggles.DOCUMENT_TEMPLATES.required_decorator(), name='dispatch')
@method_decorator(require_permission(HqPermissions.edit_document_templates), name='dispatch')
class DocumentTemplatesView(BaseDocumentTemplatesView):
    urlname = 'document_templates'
    page_title = gettext_lazy('Document Templates')
    template_name = 'document_templates/template_list.html'

    @property
    def page_url(self):
        return reverse(self.urlname, args=[self.domain])

    @property
    def page_context(self):
        return {
            'templates': Template.objects.filter(
                domain=self.domain,
                deleted=False,
            )
            .order_by('name'),
            'can_edit_linked': self.request.couch_user.can_edit_linked_data(self.domain),
        }


AREA_FIELD_PREFIX = 'area_'
CONTEXT_FIELD_PREFIX = 'context_'


@dataclass
class AreaFields:
    """What the editor shows for an area

    :param type: ``'markdown'`` or ``'image'``, to show the matching field
    :param image: the context of the image fields, see :func:`area_image_context`
    """
    name: str
    label: str
    description: str
    type: str
    type_field: forms.BoundField
    markdown_field: forms.BoundField
    image: dict


class TemplateForm(forms.ModelForm):
    class Meta:
        model = Template
        fields = ['name', 'slug']

    def __init__(self, *args, domain, area_names, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.domain = domain
        self.fields['slug'].disabled = self.instance.pk is not None
        self.area_names = area_names
        saved_areas = self.instance.areas or {}
        for area_name in area_names:
            area = saved_areas.get(area_name) or Area()
            is_image = area.type == AreaType.IMAGE
            # both values are kept in the form so switching the type does not lose what was typed;
            # only the one of the selected type is saved
            self.fields[self._field_name(area_name)] = forms.CharField(
                label=area_name,
                required=False,
                initial='' if is_image else area.value,
                widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}),
            )
            self.fields[self._type_field_name(area_name)] = forms.ChoiceField(
                choices=AreaType.choices,
                required=False,
                initial=area.type,
                widget=forms.Select(attrs={
                    'class': 'form-select',
                    'x-model': 'type',
                    'aria-label': gettext('Type of {area}').format(area=area_name),
                }),
            )
            self.fields[self._image_field_name(area_name)] = forms.CharField(
                required=False,
                initial=area.value if is_image else '',
                widget=forms.HiddenInput(),
            )

    def clean_slug(self):
        slug = self.cleaned_data['slug']
        others = Template.objects.filter(
            domain=self.instance.domain, slug=slug, deleted=False,
        ).exclude(pk=self.instance.pk)
        if others.exists():
            raise forms.ValidationError(gettext('A template with this slug already exists.'))
        return slug

    def clean(self):
        cleaned_data = super().clean()
        for area_name in self.area_names:
            image_id = cleaned_data.get(self._image_field_name(area_name))
            if cleaned_data.get(self._type_field_name(area_name)) == AreaType.IMAGE and image_id:
                try:
                    get_image(self.instance.domain, image_id)
                except ImageError as error:
                    self.add_error(self._image_field_name(area_name), error.message)
        return cleaned_data

    @staticmethod
    def _field_name(area_name):
        return f'{AREA_FIELD_PREFIX}{area_name}'

    @staticmethod
    def _type_field_name(area_name):
        return f'{AREA_FIELD_PREFIX}{area_name}_type'

    @staticmethod
    def _image_field_name(area_name):
        return f'{AREA_FIELD_PREFIX}{area_name}_image'

    def _area_field_names(self, area_name):
        return [
            self._field_name(area_name),
            self._type_field_name(area_name),
            self._image_field_name(area_name),
        ]

    def areas(self):
        """The fields of each area, for the editor"""
        return [self._area_fields(area_name) for area_name in self.area_names]

    def _area_fields(self, area_name):
        image_field = self[self._image_field_name(area_name)]
        image_id = image_field.value() or ''
        image_error = next(iter(image_field.errors), None)
        area_type = self[self._type_field_name(area_name)].value()
        definition = {area.name: area for area in get_area_definitions()}.get(area_name)
        return AreaFields(
            name=area_name,
            label=definition.label if definition else area_name,
            description=definition.description if definition else '',
            type=area_type if area_type in AreaType.values else AreaType.MARKDOWN,
            type_field=self[self._type_field_name(area_name)],
            markdown_field=self[self._field_name(area_name)],
            image=area_image_context(self.instance.domain, area_name, image_id, image_error),
        )

    def get_areas(self):
        areas = {}
        for area_name in self.area_names:
            if self.cleaned_data[self._type_field_name(area_name)] == AreaType.IMAGE:
                image_key = self.cleaned_data[self._image_field_name(area_name)]
                areas[area_name] = Area(type=AreaType.IMAGE, value=image_key)
            else:
                areas[area_name] = Area(value=self.cleaned_data[self._field_name(area_name)])
        return areas

    def preview_areas(self):
        """The areas as posted, for a preview: errors of other fields, like a missing name, are ignored

        :raises DocumentRenderError: if an area field is invalid; the message names the area
        """
        self.full_clean()
        errors = [
            f'{area_name}: {error}'
            for area_name in self.area_names
            for field_name in self._area_field_names(area_name)
            for error in self.errors.get(field_name, [])
        ]
        if errors:
            raise DocumentRenderError('\n'.join(errors))
        return self.get_areas()

    def save(self, commit=True):
        old_areas = self.instance.areas
        self.instance.areas = self.get_areas()
        if commit:
            keep_images(self.instance.domain, self.instance.areas)
        template = super().save(commit=commit)
        if commit:
            expire_unused_images(self.instance.domain, old_areas, self.instance.areas)
        return template


@method_decorator(use_bootstrap5, name='dispatch')
@method_decorator(toggles.DOCUMENT_TEMPLATES.required_decorator(), name='dispatch')
@method_decorator(require_permission(HqPermissions.edit_document_templates), name='dispatch')
class BaseDocumentTemplateFormView(BaseDocumentTemplatesView, ModelFormMixin, ProcessFormView):
    template_name = 'document_templates/template_form.html'
    form_class = TemplateForm

    def get_queryset(self):
        return Template.objects.filter(domain=self.domain, deleted=False)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['domain'] = self.domain
        kwargs['area_names'] = get_area_names()
        return kwargs

    def get_success_url(self):
        return reverse(DocumentTemplatesView.urlname, args=[self.domain])


class NewDocumentTemplateView(BaseDocumentTemplateFormView):
    urlname = 'new_document_template'
    page_title = gettext_lazy('New Template')

    def get(self, request, *args, **kwargs):
        self.object = None
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = None
        return super().post(request, *args, **kwargs)


class EditDocumentTemplateView(BaseDocumentTemplateFormView):
    urlname = 'edit_document_template'
    page_title = gettext_lazy('Edit Document Template')

    @property
    def page_url(self):
        return reverse(self.urlname, args=[self.domain, self.kwargs['pk']])

    def get_object(self, queryset=None):
        template = super().get_object(queryset)
        if template.is_linked and not self.request.couch_user.can_edit_linked_data(self.domain):
            raise PermissionDenied
        return template

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().post(request, *args, **kwargs)


@method_decorator(toggles.DOCUMENT_TEMPLATES.required_decorator(), name='dispatch')
@method_decorator(require_permission(HqPermissions.edit_document_templates), name='dispatch')
class DeleteDocumentTemplateView(BaseDocumentTemplatesView):
    urlname = 'delete_document_template'
    http_method_names = ['post']

    @property
    def page_url(self):
        return reverse(self.urlname, args=[self.domain, self.kwargs['pk']])

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(Template, domain=self.domain, pk=kwargs['pk'], deleted=False)
        template.deleted = True
        template.save(update_fields=['deleted'])
        return HttpResponseRedirect(
            reverse(DocumentTemplatesView.urlname, args=[self.domain])
        )


def _posted_areas(request, domain):
    """The areas of the template form as posted, for a preview

    :raises DocumentRenderError: if an area is invalid
    """
    return TemplateForm(request.POST, domain=domain, area_names=get_area_names()).preview_areas()


def _posted_context(request, names):
    """The values posted for the variables ``names``; unfilled variables are empty"""
    return {name: request.POST.get(f'{CONTEXT_FIELD_PREFIX}{name}', '') for name in names}


@require_permission(HqPermissions.edit_document_templates)
@toggles.DOCUMENT_TEMPLATES.required_decorator()
@require_POST
def preview_document_variables(request, domain):
    """HTMX partial for the preview modal: an input for each variable the posted areas use

    The form is posted with the request, so values already typed into the modal are kept.
    """
    try:
        names = get_variable_names(_posted_areas(request, domain))
    except DocumentRenderError as error:
        template_context = {'error': error.message}
    else:
        template_context = {'context': _posted_context(request, names), 'field_prefix': CONTEXT_FIELD_PREFIX}
    return HttpResponse(render_to_string('document_templates/partials/preview_modal_body.html', template_context))


@require_permission(HqPermissions.edit_document_templates)
@toggles.DOCUMENT_TEMPLATES.required_decorator()
@require_POST
def preview_document(request, domain):
    """The rendered document as a PDF, or status 400 with the error as plain text"""
    try:
        areas = _posted_areas(request, domain)
        context = _posted_context(request, get_variable_names(areas))
        pdf = render_pdf([Template(domain=domain, areas=areas).generate_document(context)])
    except (DocumentRenderError, ImageError) as error:
        return HttpResponseBadRequest(error.message, content_type='text/plain')
    response = FileResponse(BytesIO(pdf), filename='preview.pdf')
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@location_safe
@login_and_domain_required
@require_cloudcare_access
@toggles.DOCUMENT_TEMPLATES.required_decorator()
@require_POST
def render_document(request, domain):
    """Called from web apps with JSON ``{"case_ids": [...], "restore_as": ...}``

    Responds with a PDF with a document for each case. If any case fails,
    responds with status 400 and JSON
    ``{"error": message, "failed": [{"case_id", "name", "reason"}]}``.
    ``failed`` is empty if the request itself is invalid.
    """
    data = json.loads(request.body)
    user = request.couch_user
    if data.get('restore_as'):
        user = CouchUser.get_by_username(get_complete_username(data['restore_as'], domain))
        if user is None:
            message = gettext('Invalid login-as user {}').format(data['restore_as'])
            return JsonResponse({'error': message, 'failed': []}, status=403)
        is_permitted, message = is_permitted_to_restore(domain, request.couch_user, user)
        if not is_permitted:
            return JsonResponse({'error': message, 'failed': []}, status=403)
    try:
        case_ids = data.get('case_ids')
        if not isinstance(case_ids, list):
            raise CaseDocumentError(gettext('"case_ids" must be a JSON array'))
        pdf = render_case_documents(domain, case_ids, user)
    except CaseDocumentError as error:
        return _render_failed(domain, error)
    return _pdf_response(pdf)


@location_safe
@login_and_domain_required
@require_cloudcare_access
@toggles.DOCUMENT_TEMPLATES.required_decorator()
@require_POST
def render_document_from_context(request, domain):
    """Called from web apps with a JSON object as the request body

    The object is the template context, and its ``document_template_slug``
    picks the template. Responds with a PDF with one document, or with status
    400 and JSON ``{"error": message, "failed": []}``.
    """
    try:
        context = json.loads(request.body)
    except ValueError:
        context = None
    try:
        if not isinstance(context, dict):
            raise CaseDocumentError(gettext('The request body must be a JSON object'))
        pdf = render_context_document(domain, context)
    except CaseDocumentError as error:
        return _render_failed(domain, error)
    return _pdf_response(pdf)


def _render_failed(domain, error):
    notify_error('Document template render failed', details={
        'domain': domain,
        'error': error.message,
        'failed': [
            {'case_id': failure.case_id, 'reason': failure.reason}
            for failure in error.failures
        ],
    })
    return JsonResponse({
        'error': error.message,
        'failed': [
            {'case_id': failure.case_id, 'name': failure.name, 'reason': failure.reason}
            for failure in error.failures
        ],
    }, status=400)


def _pdf_response(pdf):
    response = FileResponse(BytesIO(pdf), filename='document.pdf')
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def area_image_context(domain, area_name, image_id, error=None):
    return {
        'domain': domain,
        'area': area_name,
        'image_id': image_id,
        'thumbnail_url': get_image_url(domain, image_id) if image_id else '',
        'error': error,
    }


@require_permission(HqPermissions.edit_document_templates)
@toggles.DOCUMENT_TEMPLATES.required_decorator()
@require_POST
def upload_area_image(request, domain, area):
    """HTMX partial for the editor: stores the uploaded image and returns the image fields of the area"""
    if area not in get_area_names():
        raise Http404()
    image_id = request.POST.get(f'{AREA_FIELD_PREFIX}{area}_image', '')
    error = None
    try:
        image_id = save_image(domain, request.FILES.get('image_file'))
    except ImageError as exception:
        error = str(exception)
    context = area_image_context(domain, area, image_id, error)
    return HttpResponse(render_to_string('document_templates/partials/area_image.html', context))


@require_permission(HqPermissions.edit_document_templates)
@toggles.DOCUMENT_TEMPLATES.required_decorator()
def download_area_image(request, domain, key):
    try:
        meta = get_image(domain, key)
        data = read_image(meta)
    except ImageError:
        raise Http404()
    response = HttpResponse(data, content_type=meta.content_type)
    response['X-Content-Type-Options'] = 'nosniff'
    return response
