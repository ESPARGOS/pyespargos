"""Render the operations for one OpenAPI tag on each reference page."""

from docutils.parsers.rst import directives
from sphinxcontrib.openapi.directive import create_directive_from_renderer
from sphinxcontrib.openapi.renderers import HttpdomainRenderer


class ControllerApiRenderer(HttpdomainRenderer):
    option_spec = {**HttpdomainRenderer.option_spec, "tag": directives.unchanged_required}

    def render(self, spec):
        tag = self._options["tag"]
        paths = {}
        for path, item in spec["paths"].items():
            operations = {method: op for method, op in item.items() if isinstance(op, dict) and tag in op.get("tags", ())}
            if operations:
                paths[path] = operations
        if not paths:
            raise ValueError(f"No controller API operations for {tag!r}")
        return super().render({**spec, "paths": paths})


def setup(app):
    app.add_directive("controller-api", create_directive_from_renderer(ControllerApiRenderer))
    return {"parallel_read_safe": True, "parallel_write_safe": True}
