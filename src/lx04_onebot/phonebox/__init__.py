"""Official PhoneBox public-API companion helpers (Pages + Custom HTML + webhooks + self-hosted pet).

Never decompiles, forks, or vendors PhoneBox APK or dsh-pet source code. Strictly uses public
ersinkoc/phonebox HTTP endpoints (GET/PUT /api/settings, POST /api/goto/<page>, POST /api/push/<key>).
The optional `laoai-dsh-pet` page is self-hosted on :8875 using the default-role `.webm` pack from
PC2005-cloud/dsh-pet (CC BY-NC-SA 4.0; catalog pinned to npm 0.4.14) with no DSH runtime required.
"""

from lx04_onebot.phonebox.client import (
    COMPANION_DESKTOP_PAGE_IDS,
    DEFAULT_ADMIN_SETTINGS_PAGE_ID,
    DEFAULT_ADMIN_SHORTCUT_ID,
    DEFAULT_DESKTOP_PAGE_TITLE,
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
from lx04_onebot.phonebox.dsh_pet import (
    DEFAULT_DSH_PET_ID,
    DEFAULT_DSH_PET_PAGE_ICON,
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_DSH_PET_PAGE_TITLE,
    DEFAULT_DSH_PET_UPSTREAM_URL,
    DSH_PET_API_PREFIX,
    DSH_PET_ASSETS_ROOT_PREFIX,
    DSH_PET_ASSETS_STATIC_PREFIX,
    DSH_PET_ASSETS_VERSION,
    DSH_PET_REPO_URL,
    SELF_HOSTED_STATE_CLIPS,
    WORK_STATUS_INDEX,
    WORK_STATUS_STATES,
    DshPetClient,
    DshPetProxyResult,
    DshPetStateAction,
    build_custom_html_caption_widget_snippet,
    build_custom_html_dsh_pet_widget_snippet,
    build_dsh_pet_exportable_pages_bundle,
    build_dsh_pet_page_config,
    is_allowed_dsh_pet_proxy_path,
    list_self_hosted_asset_files,
    load_animation_catalog,
    map_orb_state_to_dsh_pet,
    normalize_pet_character,
    normalize_pet_clip_name,
    proxy_dsh_pet_request,
    sanitize_dsh_pet_payload,
    select_self_hosted_clip,
    self_hosted_boredom_clips,
    self_hosted_click_clips,
    self_hosted_double_click_clips,
    trim_work_status_task,
    with_pet_character_query,
)

__all__ = [
    "COMPANION_DESKTOP_PAGE_IDS",
    "DEFAULT_ADMIN_SETTINGS_PAGE_ID",
    "DEFAULT_ADMIN_SHORTCUT_ID",
    "DEFAULT_DESKTOP_PAGE_TITLE",
    "DEFAULT_DSH_PET_ID",
    "DEFAULT_DSH_PET_PAGE_ICON",
    "DEFAULT_DSH_PET_PAGE_ID",
    "DEFAULT_DSH_PET_PAGE_TITLE",
    "DEFAULT_DSH_PET_UPSTREAM_URL",
    "DEFAULT_ORB_PAGE_ID",
    "DEFAULT_PHONEBOX_AGENT_URL",
    "DSH_PET_API_PREFIX",
    "DSH_PET_ASSETS_ROOT_PREFIX",
    "DSH_PET_ASSETS_STATIC_PREFIX",
    "DSH_PET_ASSETS_VERSION",
    "DSH_PET_REPO_URL",
    "DshPetClient",
    "DshPetProxyResult",
    "DshPetStateAction",
    "PhoneBoxClient",
    "PhoneBoxInstallResult",
    "SELF_HOSTED_ASSET_FILES",
    "SELF_HOSTED_BOREDOM_CLIPS",
    "SELF_HOSTED_CLICK_CLIPS",
    "SELF_HOSTED_DOUBLE_CLICK_CLIPS",
    "SELF_HOSTED_STATE_CLIPS",
    "WORK_STATUS_INDEX",
    "WORK_STATUS_STATES",
    "build_admin_settings_page_config",
    "build_admin_settings_shortcut",
    "build_custom_html_caption_widget_snippet",
    "build_custom_html_dsh_pet_widget_snippet",
    "list_self_hosted_asset_files",
    "load_animation_catalog",
    "normalize_pet_character",
    "normalize_pet_clip_name",
    "self_hosted_boredom_clips",
    "self_hosted_click_clips",
    "self_hosted_double_click_clips",
    "build_custom_html_orb_snippet",
    "build_dsh_pet_exportable_pages_bundle",
    "build_dsh_pet_page_config",
    "build_exportable_pages_bundle",
    "build_orb_page_config",
    "build_orb_push_payload",
    "is_allowed_dsh_pet_proxy_path",
    "map_orb_state_to_dsh_pet",
    "proxy_dsh_pet_request",
    "sanitize_dsh_pet_payload",
    "select_self_hosted_clip",
    "trim_work_status_task",
    "with_pet_character_query",
]


def __getattr__(name: str):
    """Re-export live asset tuples from dsh_pet (avoid freezing a partial pack)."""
    if name == "SELF_HOSTED_ASSET_FILES":
        return list_self_hosted_asset_files()
    if name == "SELF_HOSTED_CLICK_CLIPS":
        return self_hosted_click_clips()
    if name == "SELF_HOSTED_DOUBLE_CLICK_CLIPS":
        return self_hosted_double_click_clips()
    if name == "SELF_HOSTED_BOREDOM_CLIPS":
        return self_hosted_boredom_clips()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
