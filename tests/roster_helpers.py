"""Driving the roster import the way the page does (ticket 156): the upload checks the
file and redirects to a stored preview; "Uvezi" posts to the preview's URL."""

import io

from flask.testing import FlaskClient
from web_helpers import csrf_token_for
from werkzeug.test import TestResponse


def upload_file(
    client: FlaskClient,
    csv_text: str,
    class_ids: list[int | str] | None = None,
    with_token: bool = True,
) -> TestResponse:
    """POST the file to /roster/import without following the redirect."""
    data: dict[str, object] = {
        "roster": (io.BytesIO(csv_text.encode("utf-8")), "razred.csv"),
        "classes": [str(i) for i in class_ids or []],
    }
    if with_token:
        data["csrf_token"] = csrf_token_for(client)
    return client.post("/roster/import", data=data, content_type="multipart/form-data")


def check_file(
    client: FlaskClient, csv_text: str, class_ids: list[int | str] | None = None
) -> TestResponse:
    """Upload and land where the browser lands: the preview, or the problems."""
    response = upload_file(client, csv_text, class_ids)
    if response.status_code == 303:
        return client.get(response.headers["Location"])
    return response


def confirm(client: FlaskClient, preview_url: str) -> TestResponse:
    """Click "Uvezi" on a preview page and land where the browser lands: the result
    page after the redirect, or the page the POST itself answered."""
    response = client.post(preview_url, data={"csrf_token": csrf_token_for(client)})
    if response.status_code == 303:
        return client.get(response.headers["Location"])
    return response


def import_file(
    client: FlaskClient, csv_text: str, class_ids: list[int | str] | None = None
) -> TestResponse:
    """Upload, then click "Uvezi" if the file reached the preview."""
    response = upload_file(client, csv_text, class_ids)
    if response.status_code != 303:
        return response
    return confirm(client, response.headers["Location"])
