from functools import cached_property

from attrs import define, field
from django.db import models
from django.utils.translation import gettext_lazy

from corehq.util.jsonattrs import AttrsDict


class AreaType(models.TextChoices):
    MARKDOWN = 'markdown', gettext_lazy('Markdown')
    IMAGE = 'image', gettext_lazy('Image')


@define
class Area:
    value = field(default='')
    type = field(default=AreaType.MARKDOWN)


class Template(models.Model):
    domain = models.CharField(max_length=255, db_index=True)
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=50)
    areas = AttrsDict(Area)
    deleted = models.BooleanField(default=False)
    # Copied from the template with the same slug in the upstream domain
    is_linked = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['domain', 'slug'],
                condition=models.Q(deleted=False),
                name='document_templates_template_domain_slug',
            ),
        ]

    def __str__(self):
        return self.name

    @cached_property
    def loaded_areas(self):
        """The areas with their images loaded, once for however many documents are generated

        :raises ImageError: if an image cannot be used
        """
        # ponytail: an ImageError is not cached, so a template with a broken image
        # loads its images again for each document; cache the error if that matters
        # images and rendering import this module, so they are imported here
        from corehq.apps.document_templates.images import load_images
        return load_images(self.domain, self.areas)

    def generate_document(self, context):
        """Render the template with ``context``

        :returns: a :class:`~corehq.apps.document_templates.rendering.Document`
        :raises ImageError: if an image cannot be used
        :raises DocumentRenderError: if an area is invalid or fails to render
        """
        from corehq.apps.document_templates.rendering import generate_document
        return generate_document(self.loaded_areas, context)
