import base64
import logging
import re
import urllib.parse
from collections.abc import Generator
from typing import Any

import requests
from bs4 import BeautifulSoup
from dify_plugin.entities.datasource import (
    DatasourceGetPagesResponse,
    DatasourceMessage,
    GetOnlineDocumentPageContentRequest,
    OnlineDocumentInfo,
    OnlineDocumentPage,
)
from dify_plugin.interfaces.datasource.online_document import OnlineDocumentDatasource

logger = logging.getLogger(__name__)


class ConfluenceDataSource(OnlineDocumentDatasource):
    _CLOUD_API_BASE = "https://api.atlassian.com/ex/confluence"

    def _is_cloud(self) -> bool:
        return self.runtime.credentials.get("deployment_type", "cloud") == "cloud"

    def _auth_headers(self) -> dict[str, str]:
        if self._is_cloud():
            access_token = self.runtime.credentials.get("access_token")
            return {
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            }
        server_token = self.runtime.credentials.get("server_token")
        server_token_type = self.runtime.credentials.get("server_token_type", "Bearer")
        return {
            "Authorization": f"{server_token_type} {server_token}",
            "Accept": "application/json",
        }

    def _get_pages(self, datasource_parameters: dict[str, Any]) -> DatasourceGetPagesResponse:
        if self._is_cloud():
            return self._get_pages_cloud()
        return self._get_pages_server()

    def _get_pages_cloud(self) -> DatasourceGetPagesResponse:
        access_token = self.runtime.credentials.get("access_token")
        workspace_id = self.runtime.credentials.get("workspace_id")

        if not access_token:
            raise ValueError("Access token not found in credentials")

        headers = self._auth_headers()
        url = f"{self._CLOUD_API_BASE}/{workspace_id}/wiki/api/v2/pages"
        params = {
            "limit": 100,
            "sort": "-modified-date",
        }

        all_pages = []
        next_cursor = None

        while True:
            if next_cursor:
                params["cursor"] = next_cursor

            resp = requests.get(url, headers=headers, params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()

            for item in data.get("results", []):
                page = OnlineDocumentPage(
                    page_name=item.get("title", ""),
                    page_id=item.get("id", ""),
                    type="page",
                    last_edited_time=item.get("version", {}).get("createdAt", ""),
                    parent_id=item.get("parentId", ""),
                    page_icon=None,
                )
                all_pages.append(page)

            links = data.get("_links", {})
            if links.get("next"):
                parsed = urllib.parse.urlparse(links["next"])
                query_params = urllib.parse.parse_qs(parsed.query)
                next_cursor = query_params.get("cursor", [None])[0]
                if not next_cursor:
                    break
            else:
                break

        workspace_name = self.runtime.credentials.get("workspace_name", "Confluence")
        workspace_icon = self.runtime.credentials.get("workspace_icon", "")

        online_document_info = OnlineDocumentInfo(
            workspace_name=workspace_name,
            workspace_icon=workspace_icon,
            workspace_id=str(workspace_id),
            pages=all_pages,
            total=len(all_pages),
        )
        return DatasourceGetPagesResponse(result=[online_document_info])

    def _get_pages_server(self) -> DatasourceGetPagesResponse:
        server_url = (self.runtime.credentials.get("server_url") or "").rstrip("/")
        headers = self._auth_headers()
        url = f"{server_url}/rest/api/content"
        params = {
            "type": "page",
            "limit": 100,
            "orderby": "lastmodified desc",
        }

        all_pages = []
        next_start = 0

        while True:
            if next_start:
                params["start"] = next_start

            resp = requests.get(url, headers=headers, params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()

            for item in data.get("results", []):
                parent_id = ""
                ancestors = item.get("ancestors", [])
                if ancestors:
                    parent_id = ancestors[-1].get("id", "")

                page = OnlineDocumentPage(
                    page_name=item.get("title", ""),
                    page_id=item.get("id", ""),
                    type=item.get("type", "page"),
                    last_edited_time=item.get("version", {}).get("when", ""),
                    parent_id=parent_id,
                    page_icon=None,
                )
                all_pages.append(page)

            links = data.get("_links", {})
            if links.get("next"):
                parsed = urllib.parse.urlparse(links["next"])
                query_params = urllib.parse.parse_qs(parsed.query)
                start_vals = query_params.get("start", ["0"])
                next_start = int(start_vals[0])
            else:
                break

        parsed_url = urllib.parse.urlparse(server_url)
        workspace_name = f"Confluence ({parsed_url.netloc})"

        online_document_info = OnlineDocumentInfo(
            workspace_name=workspace_name,
            workspace_icon="",
            workspace_id=server_url,
            pages=all_pages,
            total=len(all_pages),
        )
        return DatasourceGetPagesResponse(result=[online_document_info])

    def _get_content(self, page: GetOnlineDocumentPageContentRequest) -> Generator[DatasourceMessage, None, None]:
        if self._is_cloud():
            yield from self._get_content_cloud(page)
        else:
            yield from self._get_content_server(page)

    def _get_content_cloud(self, page: GetOnlineDocumentPageContentRequest) -> Generator[DatasourceMessage, None, None]:
        access_token = self.runtime.credentials.get("access_token")
        workspace_id = self.runtime.credentials.get("workspace_id")

        if not access_token:
            raise ValueError("Access token not found in credentials")
        if not workspace_id:
            raise ValueError("Workspace ID not found in credentials")

        headers = self._auth_headers()
        url = f"{self._CLOUD_API_BASE}/{workspace_id}/wiki/api/v2/pages/{page.page_id}"
        params = {"body-format": "storage"}

        resp = requests.get(url, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        page_title = data.get("title", "")
        body = data.get("body", {})
        content_html = ""

        if "storage" in body:
            content_html = body["storage"].get("value", "")
        elif "atlas_doc_format" in body:
            content_html = body["atlas_doc_format"].get("value", "")
        else:
            content_html = "<p>No content available</p>"

        content_text = self._html_to_text(content_html)

        yield self.create_variable_message("content", content_text)
        yield self.create_variable_message("page_id", page.page_id)
        yield self.create_variable_message("workspace_id", page.workspace_id or str(workspace_id))
        yield self.create_variable_message("title", page_title)

    def _get_content_server(self, page: GetOnlineDocumentPageContentRequest) -> Generator[DatasourceMessage, None, None]:
        server_url = (self.runtime.credentials.get("server_url") or "").rstrip("/")
        headers = self._auth_headers()
        url = f"{server_url}/rest/api/content/{page.page_id}"
        params = {"expand": "body.storage"}

        resp = requests.get(url, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        page_title = data.get("title", "")
        body = data.get("body", {})
        storage = body.get("storage", {})
        content_html = storage.get("value", "<p>No content available</p>")

        content_text = self._html_to_text(content_html)

        yield self.create_variable_message("content", content_text)
        yield self.create_variable_message("page_id", page.page_id)
        yield self.create_variable_message("workspace_id", page.workspace_id or server_url)
        yield self.create_variable_message("title", page_title)

    def _html_to_text(self, html: str) -> str:
        if not html:
            return ""

        soup = BeautifulSoup(html, "html.parser")

        for tag in soup(["script", "style", "meta", "noscript", "link"]):
            tag.decompose()

        for macro in soup.find_all("ac:structured-macro"):
            macro_name = macro.get("ac:name", "")
            if macro_name == "code":
                code_body = macro.find("ac:plain-text-body")
                if code_body:
                    code_text = code_body.get_text()
                    new_tag = soup.new_tag("p")
                    new_tag.string = f"\n```\n{code_text}\n```\n"
                    macro.replace_with(new_tag)
            elif macro_name in ("info", "note"):
                rich_body = macro.find("ac:rich-text-body")
                if rich_body:
                    note_text = rich_body.get_text(strip=True)
                    new_tag = soup.new_tag("p")
                    new_tag.string = f"\n[{str(macro_name).upper()}]: {note_text}\n"
                    macro.replace_with(new_tag)
            else:
                macro.decompose()

        for table in soup.find_all("table"):
            rows = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
                if cells:
                    rows.append(" | ".join(cells))
            if rows:
                table_text = "\n".join(rows)
                new_tag = soup.new_tag("p")
                new_tag.string = f"\n{table_text}\n"
                table.replace_with(new_tag)

        text_parts = []
        for element in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div", "blockquote", "pre"]):
            text = element.get_text(strip=True)
            if text:
                element_name = element.name
                if element_name and element_name.startswith("h"):
                    level = int(element_name[1])
                    text = f"\n{'#' * level} {text}\n"
                elif element_name == "li":
                    parent = element.parent
                    if parent and hasattr(parent, 'name') and parent.name == "ol":
                        text = f"  * {text}"
                    else:
                        text = f"  - {text}"
                elif element_name == "blockquote":
                    text = f"\n> {text}\n"
                elif element_name == "pre":
                    text = f"\n```\n{text}\n```\n"
                text_parts.append(text)

        result = "\n".join(text_parts)
        result = re.sub(r'\n{3,}', '\n\n', result)
        return result.strip()
