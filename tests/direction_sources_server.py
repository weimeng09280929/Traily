"""Loopback-only acceptance service with a sanitized public bibliography log."""

import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import parse_qsl, unquote, urlsplit

import requests

from tools.serve_local import configure, disable_live_calls


def configure_test(root, port, mode):
    data = root / "data"
    data.mkdir()
    os.environ["SRA_CHANNEL_DATA_DB"] = str(data / "isolated.sqlite")
    configure("demo", port, data, False)
    disable_live_calls(allow_bibliography=True, allow_challenges=True)
    from core.invocation_audit import ACTIVE

    if mode == "replay":
        from core.workspace.channel_evaluation import import_rows
        from tests.question_paper_reading_fixture import make_pdf
        import core.tools

        core.tools.mineru_is_available = lambda: False
        (root / "fixture.pdf").write_bytes(
            make_pdf(
                [
                    "Android permission evolution - REPLAY\nFictional local file for testing linkage.\nNo research finding.",
                    "Second page.\nThis is an isolated test fixture.",
                ]
            )
        )
        import_rows(Path(__file__).parent / "fixtures/channel_evaluation_synthetic.json")
    original = requests.sessions.Session.request
    lock = threading.Lock()

    def observed(session, method, url, *args, **kwargs):
        parts = urlsplit(url)
        params = dict(parse_qsl(parts.query))
        params.update(kwargs.get("params") or {})
        scope = ACTIVE.get()
        row = {
            "target": parts.hostname,
            "path": unquote(parts.path),
            "mode": mode,
            "operation_id": getattr(scope, "operation_id", None),
            "params": {
                key: val
                for key, val in params.items()
                if key
                in {
                    "search",
                    "filter",
                    "query",
                    "query.title",
                    "query.bibliographic",
                    "rows",
                    "per_page",
                    "per-page",
                }
            },
        }
        start = time.perf_counter()
        try:
            if mode == "live":
                response = original(session, method, url, *args, **kwargs)
            else:
                response = replay(parts, params)
            row["status"] = response.status_code
            return response
        except Exception as exc:
            row["failure"] = type(exc).__name__
            raise
        finally:
            row["ms"] = round((time.perf_counter() - start) * 1000)
            with lock, (root / "requests.jsonl").open("a", encoding="utf8") as stream:
                print(json.dumps(row, ensure_ascii=False), file=stream)

    requests.sessions.Session.request = observed


def replay(parts, params):
    from tests.test_direction_discovery import _work
    from tests.test_direction_discovery import _response

    items = []
    for index, (title, work_type, venue, year) in enumerate(
        (
            (
                "Survey of Android permission evolution · REPLAY",
                "journal",
                "IEEE Transactions on Dependable and Secure Computing",
                2024,
            ),
            (
                "Short paper: Android permissions across versions · REPLAY",
                "conference",
                "IEEE Symposium on Security and Privacy",
                2023,
            ),
            ("Android app permission evolution · REPLAY", "repository", "arXiv", 2022),
            (
                "Android permissions across versions · REPLAY",
                "conference",
                "IEEE Symposium on Security and Privacy Workshops",
                2021,
            ),
        ),
        1,
    ):
        item = _work(title, index)
        item.update(
            type={"conference": "conference-paper", "journal": "article", "repository": "preprint"}[
                work_type
            ],
            publication_year=year,
            primary_location={
                "source": {
                    "type": work_type,
                    "display_name": venue,
                    "issn": ["1545-5971"] if work_type == "journal" else [],
                }
            },
        )
        items.append(item)
    if parts.hostname == "api.crossref.org" and unquote(parts.path) == "/works/10.5555/replay-1":
        time.sleep(0.75)
        return _response(
            {
                "message": {
                    "DOI": "10.5555/replay-1",
                    "title": [items[0]["title"]],
                    "container-title": [items[0]["primary_location"]["source"]["display_name"]],
                    "type": "journal-article",
                    "author": [{"given": "Replay", "family": "Author"}],
                    "published": {"date-parts": [[2024]]},
                    "ISSN": ["1545-5971"],
                }
            }
        )
    if parts.hostname != "api.openalex.org":
        raise AssertionError("No external calls permitted during replay")
    if params.get("filter") == "doi:https://doi.org/10.5555/replay-1":
        items = items[:1]
    elif not params.get("search"):
        raise AssertionError("Unexpected request in replay")
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({"results": items, "meta": {"count": len(items)}}).encode("utf8")
    return response


if __name__ == "__main__":
    root, port, mode = Path(sys.argv[1]).resolve(), int(sys.argv[2]), sys.argv[3]
    configure_test(root, port, mode)
    import uvicorn
    from web.api import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
