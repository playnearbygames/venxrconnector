import os


def _env(name: str, default: str = "") -> str:
    """Read env and strip inline ``#`` comments (same as agent_os MCP config).

    Ops often leave alternate client IDs after ``#`` on the same line. Without
    stripping, Google's token endpoint sees a contaminated client_id and returns
    ``Could not determine client ID from request``.
    """
    return os.getenv(name, default).split("#")[0].strip()


GOOGLE_ADS_DEVELOPER_TOKEN = _env("GOOGLE_ADS_DEVELOPER_TOKEN")
# OAuth client the user's refresh token was issued to. The connector's own names
# (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET) win; the original service names are
# the fallback.
GOOGLE_ADS_APP_ID = _env("GOOGLE_CLIENT_ID") or _env("GOOGLE_ADS_APP_ID")
GOOGLE_ADS_APP_SECRET = _env("GOOGLE_CLIENT_SECRET") or _env("GOOGLE_ADS_APP_SECRET")
