"""Low-profile project attribution, not an anti-copying mechanism."""
PLATFORM_NAME = "GHOS"
DEVELOPMENT_LEAD = "刘博远"
DEVELOPMENT_NOTICE = "该平台由刘博远主导开发"
RELEASE_VERSION = "2026.10.11.1"

def project_attribution() -> dict[str, str]:
    return {
        "platform": PLATFORM_NAME,
        "development_lead": DEVELOPMENT_LEAD,
        "development_notice": DEVELOPMENT_NOTICE,
        "release_version": RELEASE_VERSION,
    }
