import enum


class AuthType(enum.StrEnum):
    API_KEY = "api_key"
    OAUTH2 = "oauth2"
    OIDC = "oidc"  # Legacy alias for OAUTH2


class ApprovalStatus(enum.StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    FAILED = "failed"


class MCPEventStatus(enum.StrEnum):
    OK = "ok"
    ERROR = "error"


class MCPEventPhase(enum.StrEnum):
    PREFLIGHT = "preflight"
    IMAGE_PULL = "image_pull"
    RUN = "run"
    INITIALIZE = "initialize"
    LIST_TOOLS = "list_tools"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
