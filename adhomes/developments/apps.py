from django.apps import AppConfig


class DevelopmentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "adhomes.developments"
    verbose_name = "Property Development"

    def ready(self):
        # Upload size cap + resized WebP copies (images.py).
        from .images import connect_signals

        connect_signals()