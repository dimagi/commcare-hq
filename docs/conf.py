"""Sphinx configuration for the CommCare HQ docs.

See https://www.sphinx-doc.org/en/master/usage/configuration.html
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.abspath('..'))

import settings  # noqa: E402
from manage import init_hq_python_path, run_patches  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")
# this avoids having to import corehq.util.log.HQRequestFilter which has a chained dependency
# to OpenSSL
settings.LOGGING = {}
init_hq_python_path()
run_patches()

# -- Project information -------------------------------------------------------

project = 'CommCare HQ'
author = 'Dimagi'
copyright = f'{datetime.date.today().year}, {author}'

# -- General configuration -----------------------------------------------------

extensions = [
    'myst_parser',
    'sphinx.ext.viewcode',
    'sphinxcontrib_django',
    'sphinx_rtd_theme',
]

source_suffix = {
    '.rst': 'restructuredtext',
    '.md': 'markdown',
}

exclude_patterns = ['_build']

# mock out stubborn modules that are hard to pip install
autodoc_mock_imports = ["OpenSSL", "onelogin"]

# -- Options for HTML output ---------------------------------------------------

html_theme = 'sphinx_rtd_theme'
html_title = f'{project} documentation'
pygments_style = 'sphinx'

# -- Options for LaTeX (PDF) output --------------------------------------------

# Sphinx's default PDF title is the bare project name
latex_documents = [
    ('index', 'commcarehq.tex', f'{project} Documentation', author, 'manual'),
]
