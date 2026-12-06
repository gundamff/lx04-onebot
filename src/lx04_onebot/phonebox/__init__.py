"""Official PhoneBox public-API companion helpers (Pages + Custom HTML + webhooks).

Never decompiles, forks, or vendors PhoneBox APK. Strictly uses public
ersinkoc/phonebox HTTP endpoints: GET/PUT /api/settings, POST /api/goto/<page>,
and POST /api/push/<key>.
"""

from lx04_onebot.phonebox.client import (
    DEFAULT_ADMIN_SETTINGS_PAGE_ID,
    DEFAULT_ADMIN_SHORTCUT_ID,
    DEFAULT_ORB_PAGE_ID,
    DEFAULT_PHONEBOX_AGENT_URL,
    PhoneBoxClient,
    PhoneBoxInstallResult,
    build_admin_settings_page_config,
    build_admin_settings_shortcut,
    build_custom_html_orb_snippet,
    build_exportable_pages_bundle,
    build_orb_page_config,
    build_orb_push_payload,
)

__all__ = [
    "DEFAULT_ADMIN_SETTINGS_PAGE_ID",
    "DEFAULT_ADMIN_SHORTCUT_ID",
    "DEFAULT_ORB_PAGE_ID",
    "DEFAULT_PHONEBOX_AGENT_URL",
    "PhoneBoxClient",
    "PhoneBoxInstallResult",
    "build_admin_settings_page_config",
    "build_admin_settings_shortcut",
    "build_custom_html_orb_snippet",
    "build_exportable_pages_bundle",
    "build_orb_page_config",
    "build_orb_push_payload",
]
