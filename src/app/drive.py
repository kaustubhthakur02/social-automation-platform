"""The only file that talks to Google Drive. It can only read.

It logs in as a "service account": a robot Google user that sees only the folders shared with its email address.
Save its key in .env with: uv run python -m app.drive path/to/key.json
"""

import base64
import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import requests
from dotenv import set_key
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

from app.config import settings

log = logging.getLogger("drive")
API = "https://www.googleapis.com/drive/v3/files"
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
TIMEOUT_SECONDS = 30
FOLDER = "application/vnd.google-apps.folder"
SHARED_DRIVES = {"supportsAllDrives": "true"}
FOLDER_ID = re.compile(r"[A-Za-z0-9_-]{10,200}")
IN_LINK = re.compile(r"(?:/folders/|[?&]id=)([A-Za-z0-9_-]{10,200})")


class DriveError(Exception):
    """The message is shown to the admin."""


@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    type: str
    size: int = 0
    md5: str = ""  # changes when the file's content changes

    @property
    def is_folder(self) -> bool:
        return self.type == FOLDER


def folder_id(link: str) -> str | None:
    """The ID in a Drive folder's link, or the ID itself."""
    found = IN_LINK.search(link)
    if found:
        return found[1]
    return link if FOLDER_ID.fullmatch(link) else None


def key_info() -> dict:
    if not settings.google_key:
        raise DriveError("Google Drive isn't connected yet: GOOGLE_KEY is missing in .env.")
    try:
        info = json.loads(base64.b64decode(settings.google_key, validate=True))
        info["client_email"], info["private_key"]
    except (ValueError, KeyError, TypeError) as error:
        raise DriveError("GOOGLE_KEY in .env is damaged. Save the key again.") from error
    return info


def robot_email() -> str | None:
    """The address to share Drive folders with."""
    try:
        return key_info()["client_email"]
    except DriveError:
        return None


def connect() -> requests.Session:
    try:
        return AuthorizedSession(Credentials.from_service_account_info(key_info(), scopes=SCOPES))
    except (ValueError, GoogleAuthError) as error:
        raise DriveError("GOOGLE_KEY in .env is damaged. Save the key again.") from error


class Drive:
    def __init__(self):
        self.session = connect()

    def _get(self, url: str, **params) -> requests.Response:
        try:
            response = self.session.get(url, params=params | SHARED_DRIVES, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as error:
            raise DriveError("Could not reach Google Drive. Try again.") from error
        except GoogleAuthError as error:
            log.error("Google login failed: %s", type(error).__name__)
            raise DriveError("Could not log in to Google Drive. Try again; if it stays, make a new key.") from error
        if response.ok:
            return response

        log.error("Google Drive error %s", response.status_code)
        if response.status_code == 404:
            raise DriveError(f"Google Drive can't find it. Is the folder shared with {robot_email()}?")
        if "accessNotConfigured" in response.text or "SERVICE_DISABLED" in response.text:
            raise DriveError("The Google Drive API is off. Turn it on in the Google Cloud project of the key.")
        raise DriveError(f"Google Drive returned an error ({response.status_code}). Try again later.")

    def folder_name(self, id: str) -> str:
        file = self._get(f"{API}/{id}", fields="name,mimeType,trashed").json()
        if file["mimeType"] != FOLDER:
            raise DriveError("This link is a file, not a folder.")
        if file.get("trashed"):
            raise DriveError("This folder is in the Drive bin.")
        return file["name"]

    def children(self, id: str) -> list[DriveFile]:
        """Everything directly inside a folder."""
        if not FOLDER_ID.fullmatch(id):  # it goes into the search text below
            raise DriveError("The client's Drive folder is not valid. Paste its link again.")
        params = {
            "q": f"'{id}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType,size,md5Checksum)",
            "pageSize": 1000,
            "includeItemsFromAllDrives": "true",
        }
        files = []
        while True:
            page = self._get(API, **params).json()
            files += [
                DriveFile(f["id"], f["name"], f["mimeType"], int(f.get("size", 0)), f.get("md5Checksum", ""))
                for f in page.get("files", [])
            ]
            if not page.get("nextPageToken"):
                return files
            params["pageToken"] = page["nextPageToken"]

    def download(self, file: DriveFile) -> bytes:
        return self._get(f"{API}/{file.id}", alt="media").content


def save_key(path: Path) -> None:
    """Put the key in .env as one line, next to the other secrets."""
    env_file = Path(".env")
    if not env_file.exists():
        raise SystemExit("No .env here. Run this from the platform folder.")
    try:
        info = json.loads(path.read_text())
        email = info["client_email"]
        Credentials.from_service_account_info(info)
    except OSError as error:
        raise SystemExit(f"Can't open {path}.") from error
    except (ValueError, KeyError, TypeError, GoogleAuthError) as error:
        raise SystemExit("This isn't a service account key (JSON). Nothing was changed.") from error
    set_key(env_file, "GOOGLE_KEY", base64.b64encode(json.dumps(info).encode()).decode(), quote_mode="never")
    print(f"Saved in .env. Restart the app, and share the Drive folder with:\n{email}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Use: uv run python -m app.drive path/to/key.json")
    save_key(Path(sys.argv[1]))
