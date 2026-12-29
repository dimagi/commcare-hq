"""Tables of the document templates pages"""

from django.utils.translation import gettext_lazy

from django_tables2 import columns

from corehq.apps.hqwebapp.tables.htmx import BaseHtmxTable


class DocumentTemplateTable(BaseHtmxTable):
    """The document templates of a domain, with links to preview, edit and delete them"""

    class Meta(BaseHtmxTable.Meta):
        template_name = 'document_templates/tables/template_table.html'
        orderable = False

    name = columns.TemplateColumn(
        template_name='document_templates/columns/name.html',
        verbose_name=gettext_lazy("Name"),
    )
    slug = columns.Column(
        verbose_name=gettext_lazy("Slug"),
    )
    actions = columns.TemplateColumn(
        template_name='document_templates/columns/actions.html',
        verbose_name=gettext_lazy("Actions"),
    )

    def __init__(self, domain, can_edit_linked, **kwargs):
        super().__init__(**kwargs)
        self.domain = domain
        self.can_edit_linked = can_edit_linked
