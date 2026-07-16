import base64
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

import requests
from dify_plugin.entities.datasource import DatasourceOAuthCredentials
from dify_plugin.errors.tool import (
    DatasourceOAuthError,
    ToolProviderCredentialValidationError,
)
from dify_plugin.interfaces.datasource import DatasourceProvider
from werkzeug import Request

_TIMEOUT = 60 * 60


class ConfluenceDatasourceProvider(DatasourceProvider):
    _AUTH_URL = "https://auth.atlassian.com/authorize"
    _TOKEN_URL = "https://auth.atlassian.com/oauth/token"
    _RESOURCE_URL = "https://api.atlassian.com/oauth/token/accessible-resources"
    _API_BASE = "https://api.atlassian.com/ex/confluence"

    def _oauth_get_authorization_url(self, redirect_uri: str, system_credentials: Mapping[str, Any]) -> str:
        deployment_type = system_credentials.get("deployment_type", "cloud")

        if deployment_type == "server":
            params = {
                "code": "direct_auth",
                "state": "server",
            }
            return f"{redirect_uri}?{urllib.parse.urlencode(params)}"

        client_id = system_credentials.get("client_id")
        if not client_id:
            raise DatasourceOAuthError("Client ID is required for Confluence Cloud OAuth.")
        params = {
            "audience": "api.atlassian.com",
            "client_id": client_id,
            "scope": "offline_access read:confluence-content.all read:confluence-space.summary read:confluence-props read:confluence-user read:page:confluence",
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "prompt": "consent",
        }
        return f"{self._AUTH_URL}?{urllib.parse.urlencode(params)}"

    def _oauth_get_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], request: Request
    ) -> DatasourceOAuthCredentials:
        deployment_type = system_credentials.get("deployment_type", "cloud")

        if deployment_type == "server":
            server_url = (system_credentials.get("server_url") or "").rstrip("/")
            server_token_type = system_credentials.get("server_token_type") or "Bearer"
            server_token = system_credentials.get("server_token") or ""

            if not server_url:
                raise DatasourceOAuthError("Confluence URL is required for Server/Data Center.")
            if not server_token:
                raise DatasourceOAuthError("API Token is required for Server/Data Center.")

            headers = {
                "Authorization": f"{server_token_type} {server_token}",
                "Accept": "application/json",
            }
            resp = requests.get(f"{server_url}/rest/api/space?limit=1", headers=headers, timeout=30)
            if resp.status_code >= 400:
                raise DatasourceOAuthError(
                    f"Failed to connect to Confluence Server (HTTP {resp.status_code}). "
                    f"Verify URL, token type, and token."
                )

            parsed = urllib.parse.urlparse(server_url)
            workspace_name = f"Confluence ({parsed.netloc})"

            return DatasourceOAuthCredentials(
                name=workspace_name,
                avatar_url="",
                credentials={
                    "access_token": server_token,
                    "refresh_token": "",
                    "workspace_id": server_url,
                    "workspace_name": workspace_name,
                    "workspace_icon": "",
                    "deployment_type": "server",
                    "server_url": server_url,
                    "server_token_type": server_token_type,
                    "server_token": server_token,
                },
                expires_at=-1,
            )

        code = request.args.get("code")
        if not code:
            raise DatasourceOAuthError("No code provided")
        client_secret = system_credentials.get("client_secret")
        if not client_secret:
            raise DatasourceOAuthError("Client Secret is required for Confluence Cloud OAuth.")
        client_id = system_credentials.get("client_id")
        if not client_id:
            raise DatasourceOAuthError("Client ID is required for Confluence Cloud OAuth.")

        data = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        response = requests.post(self._TOKEN_URL, data=data, timeout=_TIMEOUT)
        if response.status_code != 200:
            raise DatasourceOAuthError(f"Token request failed: {response.status_code} {response.text}")

        response_json = response.json()
        access_token = response_json.get("access_token")
        refresh_token = response_json.get("refresh_token")
        expires_in = response_json.get("expires_in")
        if not access_token:
            raise DatasourceOAuthError(f"OAuth failed: {response_json}")

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        res = requests.get(self._RESOURCE_URL, headers=headers, timeout=10)
        if res.status_code != 200:
            raise DatasourceOAuthError(f"Failed to get resources: {res.status_code} {res.text}")

        resources = res.json()
        if not resources or len(resources) == 0:
            raise DatasourceOAuthError("No Confluence workspace found for this account.")

        resource = resources[0]
        cloud_id = resource["id"]
        workspace_name = resource["name"]
        workspace_url = resource.get("url")

        return DatasourceOAuthCredentials(
            name=workspace_name,
            avatar_url=workspace_url,
            credentials={
                "access_token": access_token,
                "refresh_token": refresh_token,
                "workspace_id": cloud_id,
                "workspace_name": workspace_name,
                "workspace_icon": workspace_url,
                "deployment_type": "cloud",
            },
            expires_at=int(time.time()) + expires_in if expires_in else -1,
        )

    def _oauth_refresh_credentials(
        self, redirect_uri: str, system_credentials: Mapping[str, Any], credentials: Mapping[str, Any]
    ):
        deployment_type = system_credentials.get("deployment_type", "cloud")

        if deployment_type == "server":
            return DatasourceOAuthCredentials(
                name=credentials.get("workspace_name", "Confluence"),
                avatar_url=credentials.get("workspace_icon", ""),
                credentials=dict(credentials),
                expires_at=-1,
            )

        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            raise DatasourceOAuthError("No refresh token available. Please reauthorize.")

        data = {
            "grant_type": "refresh_token",
            "client_id": system_credentials.get("client_id"),
            "client_secret": system_credentials.get("client_secret"),
            "refresh_token": refresh_token,
        }
        response = requests.post(self._TOKEN_URL, data=data, timeout=_TIMEOUT)
        if response.status_code != 200:
            raise DatasourceOAuthError(f"Token refresh failed: {response.status_code} {response.text}")

        response_json = response.json()
        new_access_token = response_json.get("access_token")
        new_refresh_token = response_json.get("refresh_token", refresh_token)

        if not new_access_token:
            raise DatasourceOAuthError(f"Token refresh failed: {response_json}")

        return DatasourceOAuthCredentials(
            name=credentials.get("workspace_name", "Confluence"),
            avatar_url=credentials.get("workspace_icon"),
            credentials={
                "access_token": new_access_token,
                "refresh_token": new_refresh_token,
                "workspace_id": credentials.get("workspace_id"),
                "workspace_name": credentials.get("workspace_name"),
                "workspace_icon": credentials.get("workspace_icon"),
                "deployment_type": credentials.get("deployment_type", "cloud"),
            },
        )

    def _validate_credentials(self, credentials: Mapping[str, Any]):
        deployment_type = credentials.get("deployment_type", "cloud")

        if deployment_type == "server":
            server_url = (credentials.get("server_url") or "").rstrip("/")
            server_token_type = credentials.get("server_token_type") or "Bearer"
            server_token = credentials.get("server_token") or ""

            if not server_url:
                raise ToolProviderCredentialValidationError("Confluence URL is required.")
            if not server_token:
                raise ToolProviderCredentialValidationError("API Token is required.")

            headers = {
                "Authorization": f"{server_token_type} {server_token}",
                "Accept": "application/json",
            }
            try:
                resp = requests.get(
                    f"{server_url}/rest/api/space?limit=1",
                    headers=headers,
                    timeout=30,
                )
                if resp.status_code >= 400:
                    raise ToolProviderCredentialValidationError(
                        f"Connection failed (HTTP {resp.status_code}). Verify URL and token."
                    )
            except requests.RequestException as e:
                raise ToolProviderCredentialValidationError(
                    f"Connection failed: {e}"
                ) from e
        else:
            access_token = credentials.get("access_token") or ""
            workspace_id = credentials.get("workspace_id") or ""

            if not access_token:
                raise ToolProviderCredentialValidationError("Access Token is required.")
            if not workspace_id:
                raise ToolProviderCredentialValidationError("Workspace ID is required.")

            headers = {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            }
            try:
                resp = requests.get(
                    f"{self._API_BASE}/{workspace_id}/wiki/api/v2/spaces?limit=1",
                    headers=headers,
                    timeout=30,
                )
                if resp.status_code >= 400:
                    raise ToolProviderCredentialValidationError(
                        f"Connection failed (HTTP {resp.status_code}). Verify credentials."
                    )
            except requests.RequestException as e:
                raise ToolProviderCredentialValidationError(
                    f"Connection failed: {e}"
                ) from e
