# Configuration file for the Sphinx documentation builder.
#
# For the full list of built-in configuration values, see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html

# -- Project information -----------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#project-information

project = "pyespargos"
copyright = "ESPARGOS Project"
author = "Florian Euchner"

# -- General configuration ---------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#general-configuration

extensions = ["sphinx.ext.todo", "sphinx.ext.viewcode", "sphinx.ext.autodoc", "sphinx.ext.mathjax", "sphinxcontrib.openapi"]

exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

# -- Autodoc -----------------------------------------------------------------

import os
import sys
import json
from pathlib import Path

import yaml

sys.path.insert(0, os.path.abspath(".."))

import espargos

# -- Options for HTML output -------------------------------------------------
# https://www.sphinx-doc.org/en/master/usage/configuration.html#options-for-html-output

html_theme = "sphinx_rtd_theme"
html_static_path = ["_static"]
html_show_sphinx = False
html_css_files = ["custom.css"]
html_logo = "_static/logo-white.png"
html_theme_options = {
    "style_external_links": True,
    "logo_only": True,
}

sys.path.insert(0, os.path.abspath("_ext"))
extensions.append("controller_api")


kit_files = {size: Path(__file__).resolve().parents[1] / "config" / f"aperture-kit-{size}.yml" for size in ("4x4", "6x4", "8x4")}


def track_layout_presets(app, docname, source):
    if docname == "array-layouts":
        for path in kit_files.values():
            app.env.note_dependency(path)


def add_layout_editor_assets(app, pagename, templatename, context, doctree):
    if pagename == "array-layouts":
        presets = {size: yaml.safe_load(path.read_text()) for size, path in kit_files.items()}
        app.add_js_file(None, type="application/json", id="array-presets", body=json.dumps(presets).replace("<", "\\u003c"))
        app.add_css_file("array-editor.css")
        app.add_js_file("array-preview.js", defer="defer")
        app.add_js_file("array-editor.js", defer="defer")


def setup(app):
    app.connect("source-read", track_layout_presets)
    app.connect("html-page-context", add_layout_editor_assets)
