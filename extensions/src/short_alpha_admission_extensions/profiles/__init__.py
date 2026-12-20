"""Drop-in profile modules auto-discovered by ``profile_registry``.

To add a new profile without touching ``config.py``, place a module here and
decorate a builder with ``@register_profile("my_profile_id")``.
"""
