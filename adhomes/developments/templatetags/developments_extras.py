from django import template

register = template.Library()


@register.filter
def split_commas(value):
    """Split a comma-separated string into a list of trimmed, non-empty parts.

    Used for fields like Property.outdoor_areas where the admin enters
    'Garden 52 m², Pool area 110 m²' and the template renders each as a row.
    """
    if not value:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]

@register.simple_tag
def img(source, alt="", sizes="100vw", cls="", lazy=True, priority=False, fallback=""):  # noqa: PLR0913
    """Responsive <img> for an uploaded image or a static theme image.

    `source` is an image field (e.g. project.main_image) or a static path
    ('images/hero/hero-9/kiti.jpg'). If the field is empty, the static
    `fallback` path is used. Outputs srcset/sizes from the WebP copies that
    exist (see developments/images.py), plus width/height so the browser can
    reserve space.

    - lazy=True (default): loading="lazy" decoding="async", for below the fold.
    - priority=True: the page's main (first hero) image: fetchpriority="high",
      never lazy. Use it on one image per page.
    """
    from django.core.files.storage import default_storage
    from django.templatetags.static import static
    from django.utils.html import format_html
    from django.utils.safestring import mark_safe

    from adhomes.developments import images

    if source and not isinstance(source, str):
        name = source.name
        info = images.media_image_info(name)
        original = source.url
        srcset = [(default_storage.url(images.variant_name(name, w)), w) for w in info["widths"]]
    else:
        path = source if isinstance(source, str) and source else fallback
        if not path:
            return ""
        info = images.static_manifest().get(path, {"width": None, "height": None, "widths": []})
        original = static(path)
        srcset = [(static(images.variant_name(path, w, images.STATIC_VARIANT_ROOT)), w) for w in info["widths"]]

    attrs = []
    if srcset:
        # Largest copy as plain src: never the full-size original.
        attrs.append(format_html(' src="{}" srcset="{}" sizes="{}"', srcset[-1][0],
                                 ", ".join(f"{url} {w}w" for url, w in srcset), sizes))
    else:
        attrs.append(format_html(' src="{}"', original))
    if info["width"] and info["height"]:
        attrs.append(format_html(' width="{}" height="{}"', info["width"], info["height"]))
    attrs.append(format_html(' alt="{}"', alt))
    if cls:
        attrs.append(format_html(' class="{}"', cls))
    if priority:
        attrs.append(mark_safe(' fetchpriority="high"'))  # noqa: S308
    elif lazy:
        attrs.append(mark_safe(' loading="lazy" decoding="async"'))  # noqa: S308
    return mark_safe("<img" + "".join(attrs) + ">")  # noqa: S308
