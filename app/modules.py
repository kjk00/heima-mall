"""Shared handler modules for HTTP dispatch and OpenAPI introspection."""
from app import auth_mvp, features, photo_search, shops, system_settings, notifications


MODULES = {
    'shops': shops,
    'features': features,
    'photo_search': photo_search,
    'auth_mvp': auth_mvp,
    'system_settings': system_settings,
    'notifications': notifications,
}
