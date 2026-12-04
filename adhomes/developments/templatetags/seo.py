"""Template tags for the SEO head (roadmap 4B); logic lives in developments/seo.py.

base.html renders every tag once; pages only override small blocks:
`canonical` (empty on error pages), `social_image` and `structured_data`.
"""

from django import template
from django.urls import reverse
from django.utils.html import format_html
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe

from adhomes.developments import seo

register = template.Library()


class CaptureNode(template.Node):
    def __init__(self, nodelist, var_name):
        self.nodelist = nodelist
        self.var_name = var_name

    def render(self, context):
        # Rendered template output is already escaped, so it is safe as is.
        context[self.var_name] = mark_safe(self.nodelist.render(context).strip())  # noqa: S308
        return ""


@register.tag
def capture(parser, token):
    """{% capture name %}...{% endcapture %}: render once, reuse as {{ name }}.
    Lets base.html use one {% block title %} for <title>, og:title and
    twitter:title, so they always match. Blocks inside still work."""
    bits = token.split_contents()
    if len(bits) != 2:  # noqa: PLR2004
        msg = "Usage: {% capture name %}...{% endcapture %}"
        raise template.TemplateSyntaxError(msg)
    nodelist = parser.parse(("endcapture",))
    parser.delete_first_token()
    return CaptureNode(nodelist, bits[1])


@register.simple_tag(takes_context=True)
def canonical_url(context, path=None):
    """Absolute canonical URL for this page (or for `path`, e.g. an object's
    get_absolute_url). Only ?page=N survives."""
    return seo.canonical_url(context.get("request"), path)


@register.simple_tag
def og_image(obj=None):
    """og:image (+ size, alt) and twitter:image for `obj` or the default."""
    image = seo.social_image(obj)
    return format_html_join(
        "\n  ",
        '<meta {}="{}" content="{}">',
        [
            ("property", "og:image", image["url"]),
            ("property", "og:image:type", "image/jpeg"),
            ("property", "og:image:width", image["width"]),
            ("property", "og:image:height", image["height"]),
            ("property", "og:image:alt", image["alt"]),
            ("name", "twitter:image", image["url"]),
            ("name", "twitter:image:alt", image["alt"]),
        ],
    )


@register.simple_tag
def organization_ld():
    return seo.ld_script(seo.organization())


@register.simple_tag(takes_context=True)
def breadcrumb_ld(context, *crumbs):
    """BreadcrumbList after "Home". Arguments are name, url_name pairs for
    the middle levels, then the current page's name (its URL is the
    canonical): {% breadcrumb_ld "Properties" "developments:property_list" property.name %}"""
    *middle, current = crumbs
    trail = [(middle[i], reverse(middle[i + 1])) for i in range(0, len(middle), 2)]
    request = context.get("request")
    trail.append((str(current), request.path if request else "/"))
    return seo.ld_script(seo.breadcrumbs(trail))


@register.simple_tag
def project_ld(project, units=None):
    return seo.ld_script(seo.project(project, units))


@register.simple_tag
def property_ld(prop):
    return seo.ld_script(seo.property_(prop))


@register.simple_tag
def site_name():
    return format_html("{}", seo.SITE_NAME)
