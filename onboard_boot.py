"""يحقن صفحات الأونبوردنج (onboard.py) في أي Flask app بيتعمل بعد الاستيراد.

مفيش تعديل في app.py غير سطر الاستيراد ده، عشان ملف app.py كبير ومبيتحملش كامل في المحرر.
"""
import flask

_orig_init = flask.Flask.__init__


def _patched_init(self, *args, **kwargs):
    _orig_init(self, *args, **kwargs)
    try:
        import onboard
        onboard.register(self)
    except Exception:  # noqa: BLE001
        pass
    try:
        import admin_panel
        admin_panel.register(self)
    except Exception:  # noqa: BLE001
        pass


if flask.Flask.__init__ is not _patched_init:
    flask.Flask.__init__ = _patched_init
