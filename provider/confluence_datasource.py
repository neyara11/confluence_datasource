import base64
from collections.abc import Mapping
from typing import Any

import requests
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from dify_plugin.interfaces.datasource import DatasourceProvider

_TIMEOUT = 30


class ConfluenceDatasourceProvider(DatasourceProvider):
    _ACCESSIBLE_RESOURCES_URL = "https://api.atlassian.com/oauth/token/accessible-resources"
    _CLOUD_API_BASE = "https://api.atlassian.com/ex/confluence"

    def _validate_credentials(self, credentials: Mapping[str, Any]) -> None:
        deployment_type = credentials.get("deployment_type", "cloud")

        if deployment_type == "cloud":
            email = credentials.get("email")
            token = credentials.get("token")
            if not email or not token:
                raise ToolProviderCredentialValidationError(
                    "Email and API token are required for Confluence Cloud."
                )
            auth_value = base64.b64encode(f"{email}:{token}".encode()).decode()
            headers = {
                "Authorization": f"Basic {auth_value}",
                "Accept": "application/json",
            }
            try:
                resp = requests.get(self._ACCESSIBLE_RESOURCES_URL, headers=headers, timeout=_TIMEOUT)
                if resp.status_code != 200:
                    raise ToolProviderCredentialValidationError(
                        f"Failed to access Confluence Cloud (HTTP {resp.status_code}). "
                        f"Verify your email and API token."
                    )
                resources = resp.json()
                if not resources:
                    raise ToolProviderCredentialValidationError(
                        "No Confluence workspace found for this account."
                    )
                cloud_id = resources[0]["id"]
                test_url = f"{self._CLOUD_API_BASE}/{cloud_id}/wiki/api/v2/pages?limit=1"
                resp = requests.get(test_url, headers=headers, timeout=_TIMEOUT)
                if resp.status_code not in (200, 404):
                    raise ToolProviderCredentialValidationError(
                        f"Failed to access Confluence Cloud pages (HTTP {resp.status_code})."
                    )
            except requests.RequestException as e:
                raise ToolProviderCredentialValidationError(f"Connection error: {e}") from e
        else:
            url = credentials.get("url")
            token_type = credentials.get("token_type", "Bearer")
            token = credentials.get("token")
            if not url:
                raise ToolProviderCredentialValidationError(
                    "Confluence URL is required for Server/Data Center."
                )
            headers = {
                "Authorization": f"{token_type} {token}",
                "Accept": "application/json",
            }
            try:
                test_url = f"{url.rstrip('/')}/rest/api/space?limit=1"
                resp = requests.get(test_url, headers=headers, timeout=_TIMEOUT)
                if resp.status_code >= 400:
                    raise ToolProviderCredentialValidationError(
                        f"Failed to access Confluence Server/Data Center (HTTP {resp.status_code}). "
                        f"Verify the URL, token type, and token."
                    )
            except requests.RequestException as e:
                raise ToolProviderCredentialValidationError(f"Connection error: {e}") from e
