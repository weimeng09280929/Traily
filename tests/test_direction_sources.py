"""Direction-source transactions. Fixtures are offline and project-local."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from core.knowledge.schema import Paper
from core.tools import openalex_search
from core.workspace import channel_evaluation as ce
from core.workspace import direction_discovery as discovery
from core.workspace import paper_identity as ids
from core.workspace.discovery import discovery_paper_id
from tests.test_direction_discovery import _send, _work, _works
from tests.test_local_account_isolation import _login, isolated
from tests.test_major_catalog import _abstract, _privacy, PRIVACY, ANDROID
from tests.test_project_conversations import chat, create
from tests.test_channel_evaluation import CCS, TDSC, chosen


@pytest.fixture(autouse=True)
def separate(monkeypatch, tmp_path):
    monkeypatch.setenv("SRA_CHANNEL_DATA_DB", str(tmp_path / "unlicensed.db"))


def _article(number=7, title=None, venue=TDSC):
    item = _privacy()
    item.update(_work(title or item["title"], number))
    item["primary_location"] = {
        "version": "publishedVersion",
        "source": {"type": "journal", "display_name": venue, "issn": ["1545-5971"]},
    }
    return item


def search(chat, monkeypatch, *works):
    hits = []

    def find(url, *, params, **kw):
        hits.append(params["search"])
        return _works(*(works or [_article()]))

    monkeypatch.setattr(openalex_search, "http_get", find)
    cid = create(chat)
    _send(chat, cid, "intro", "我想分析隐私政策，每周五小时")
    assert not hits
    msg = _send(chat, cid, "discover", "查找相关方向")
    snap = msg["direction_discovery"]
    assert hits == [PRIVACY] and not chat.calls
    assert snap["official_challenges"]["status"] == "not_covered"
    assert "每周五小时" in snap["candidates"][0]["advice"]
    root = f"/api/projects/p1/conversations/{cid}/messages/{msg['message_id']}"
    return root, snap


def endpoint(root, candidate):
    return root + "/directions/" + candidate["id"] + "/identity"


def decide(client, url, action="confirm", **fields):
    before = client.get(url).json()
    body = {"binding": before["binding"], "revision": before["revision"], "action": action, **fields}
    if action == "confirm":
        body.setdefault("candidate_id", before["candidates"][0]["candidate_id"])
    r = client.put(url, json=body)
    assert r.status_code == 200, r.text
    assert client.put(url, json=body).status_code == 409
    return r.json()


def test_projection_history_and_saving_do_not_mutate_chat(chat, monkeypatch):
    root, snap = search(chat, monkeypatch)
    c = snap["candidates"][0]
    client, store = chat.client, chat.services["p1"].store
    before = store.list_papers()
    url = endpoint(root, c)
    key = "paper-identity:" + discovery_paper_id(c["work"])
    assert not store.get_kv(key)
    assert c["at_recommendation"]["evaluation"] is None
    assert client.get(url).json()["channel_evaluation"]["status"] == "pending"
    assert not store.get_kv(key)
    assert not client.get(root + "/sources").json()["papers"][c["id"]]["evaluation"]
    decided = decide(client, url)
    grade = decided["channel_evaluation"]
    assert grade["ccf"]["label"] == "CCF A 类"
    assert not any(value["rows"] for value in grade["journals"].values())
    assert store.list_papers() == before
    assert client.get(root + "/sources").json()["papers"][c["id"]]["evaluation"] == grade
    chosen_items = {
        "revision": 0,
        "papers": [c["id"], c["id"]],
        "teams": [snap["teams"][0]["id"]],
        "reason": "先读数据用途",
    }
    save = client.put(root + "/sources", json=chosen_items)
    assert save.status_code == 200, save.text
    first = save.json()
    assert len(first["papers"]) == len(first["teams"]) == len(first["imports"]) == 1
    assert first["papers"][0]["at_save"]["evaluation"] == grade
    same = client.put(root + "/sources", json=chosen_items)
    assert same.json()["repeated"] and len(store.list_papers()) == len(before) + 1
    assert client.put(root + "/sources", json={**chosen_items, "reason": "别的理由"}).status_code == 409
    pid = first["imports"][0]["paper_id"]
    identity = ids.IdentityService(store._db_path, pid)
    assert identity.read()["adopted"] == decided["adopted"]
    fixed = decide(
        client,
        url,
        "correct",
        correction={"title": c["work"]["title"], "work_type": "preprint", "venue": "arXiv"},
    )
    assert fixed["channel_evaluation"]["ccf"]["status"] == "not_applicable"
    assert fixed["history"][0]["evaluation"] == grade
    assert identity.read()["status"] == "corrected"
    detail = client.get(root + "/sources").json()
    assert detail["saved"] == first
    assert detail["papers"][c["id"]]["evaluation"] == fixed["channel_evaluation"]
    assert (
        client.get(root.rsplit("/", 1)[0] + "?tail=true").json()["messages"][-1]["direction_discovery"]
        == snap
    )
    edited = client.put(
        root + "/sources", json={"revision": 1, "reason": "只看团队", "teams": chosen_items["teams"]}
    ).json()
    assert edited["revision"] == 2 and not edited["papers"] and len(store.list_papers()) == len(before) + 1
    identity.decide(ids.Decision(revision=2, action="reject"))
    assert not client.get(root + "/sources").json()["papers"][c["id"]]["evaluation"]
    assert not chat.calls


def test_ranking_diversity_dedupe_and_late_abstract(chat, monkeypatch):
    works = [
        _article(1, "A survey of mobile app privacy policy and data use"),
        _article(2, "Comparing mobile app privacy policies and data use"),
        _article(3, "A model for mobile app privacy policies and data use"),
        _article(3, "A model for mobile app privacy policies and data use"),
        _article(4, "An unrelated paper on instruments"),
        _abstract(_article(5), "background " * 350 + "data sharing"),
    ]
    works[3]["cited_by_count"] = 100000
    works[4]["publication_year"] = 2026
    _, snap = search(chat, monkeypatch, *works)
    results = snap["candidates"]
    assert len(results) == 4 and len({c["work"]["doi"] for c in results}) == 4
    assert {c["role"] for c in results} == {"适合了解背景", "与问题直接相关", "可进一步查看方法"}
    assert "data sharing" in results[-1]["abstract_evidence"][0]
    assert all(c["ranking"] and c["next_read"] and "题名" in c["reason"] for c in results)


def test_scope_and_atomicity(chat, monkeypatch):
    root, snap = search(chat, monkeypatch, _article(1), _article(2))
    a, b = snap["candidates"]
    store, client = chat.services["p1"].store, chat.client
    for pid in ("dup1", "dup2"):
        store.save_paper(Paper(paper_id=pid, title=pid, doi=b["work"]["doi"]))
    count = len(store.list_papers())
    values = {"revision": 0, "papers": [a["id"], b["id"]], "teams": [snap["teams"][0]["id"]]}
    assert client.put(root + "/sources", json=values).status_code == 422
    assert len(store.list_papers()) == count and not client.get(root + "/sources").json()["saved"]
    assert not store.get_kv("paper-identity:" + discovery_paper_id(a["work"]))
    for bad in [
        {"teams": ["foreign"]},
        {"challenges": ["missing"]},
        {"papers": ["foreign"]},
        {"unknown": True},
    ]:
        assert client.put(root + "/sources", json={**values, **bad}).status_code == 422
    assert client.get(endpoint(root, {"id": "foreign"})).status_code == 404
    assert client.get(root.replace("/p1/", "/p2/") + "/sources").status_code == 404
    url = endpoint(root, a)
    body = {"revision": 0, "action": "reject", "binding": "0" * 24}
    assert client.put(url, json=body).status_code == 409
    assert client.get(url).json()["revision"] == 0


@pytest.mark.parametrize(
    "case,expected",
    [
        ("match", "matched"),
        ("self", "review"),
        ("year", "review"),
        ("timeout", "review"),
        ("channel", "review"),
        ("issn", "review"),
        ("kind", "review"),
        ("missing-year", "review"),
    ],
)
def test_strict_independent_corroboration(chat, monkeypatch, case, expected):
    root, snap = search(chat, monkeypatch)
    c = snap["candidates"][0]
    url = endpoint(root, c)
    store = chat.services["p1"].store
    service = ids.IdentityService(store._db_path, discovery_paper_id(c["work"]), recommendation=c)

    def lookup(provider, doi, title):
        assert doi == c["work"]["doi"] and title == c["work"]["title"]
        if provider == "Crossref" and case == "self":
            return []
        if case == "timeout":
            raise TimeoutError()
        work = {**c["work"], "provider": provider}
        if provider == "Crossref":
            if case == "year":
                work.update(year=2023)
            if case == "channel":
                work.update(venue="Different journal")
            if case == "issn":
                work.update(issn=["0092-8674"])
            if case == "kind":
                work.update(work_type="proceedings-article", source_type="conference")
            if case == "missing-year":
                work.update(year=None)
        return [work]

    monkeypatch.setattr(ids, "lookup", lookup)
    service.query()
    detail = chat.client.get(url).json()
    assert detail["status"] == expected and bool(detail["adopted"]) == (case == "match")
    assert len(store.list_papers()) == 1
    if case in ("year", "channel"):
        assert any(c["conflicts"] for c in detail["candidates"])
    if case == "timeout":
        assert detail["errors"]
    assert not chat.calls


def test_uploaded_version_is_read_not_replaced_and_stale_binding_is_blocked(chat, monkeypatch):
    root, snap = search(chat, monkeypatch)
    c = snap["candidates"][0]
    url = endpoint(root, c)
    old = chat.client.get(url).json()
    store = chat.services["p1"].store
    original = store._db_path.parent / "fixture.pdf"
    from pypdf import PdfWriter

    blank = PdfWriter()
    blank.add_blank_page(width=100, height=100)
    blank.write(str(original))
    digest = sha256(original.read_bytes()).hexdigest()
    store.save_paper(
        Paper(paper_id="pdf", title="Old project title", source_stage="upload", pdf_path=str(original))
    )
    service = ids.IdentityService(store._db_path, "pdf")
    service.decide(
        ids.Decision(
            action="correct",
            revision=0,
            correction=ids.Correction(
                title=c["work"]["title"],
                doi=c["work"]["doi"],
                year=2024,
                venue=TDSC,
                work_type="journal-article",
            ),
        )
    )
    switched = chat.client.get(url).json()
    assert switched["binding"] != old["binding"] and switched["status"] == "corrected"
    assert (
        chat.client.put(url, json={"action": "reject", "revision": 0, "binding": old["binding"]}).status_code
        == 409
    )
    read = chat.client.get(root + "/sources").json()["papers"][c["id"]]["reading"]
    assert read["version"] == digest and read["pdf_id"] == "pdf"
    assert read["read_status"] == "暂无项目阅读记录" and "PDF" in read["scope"]
    saved = chat.client.put(root + "/sources", json={"revision": 0, "papers": [c["id"]]}).json()
    assert saved["imports"][0]["already_added"] and saved["imports"][0]["paper_id"] == "pdf"
    assert store.get_paper("pdf").title == "Old project title" and len(store.list_papers()) == 2
    assert original.read_bytes() and sha256(original.read_bytes()).hexdigest() == digest
    assert "front_text" not in json.dumps(switched)


def test_account_cannot_read_update_or_refresh_someone_elses_evidence(isolated, monkeypatch):
    _, _, a, b, pa, pb = isolated
    _login(a, "tester-a@example.com", pa)
    _login(b, "tester-b@example.com", pb)
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: _works(_article()))

    def project(client):
        pid = client.post("/api/projects", json={"topic": "topic", "domain": "security"}).json()["project_id"]
        base = f"/api/projects/{pid}/conversations"
        cid = client.post(base, json={"title": "testing"}).json()["conversation"]["conversation_id"]
        return base + "/" + cid + "/messages"

    msgs = project(a)
    msg = a.post(msgs, json={"request_id": "r", "content": "帮我找隐私政策方向"}).json()["messages"][-1]
    c = msg["direction_discovery"]["candidates"][0]
    root = msgs + "/" + msg["message_id"]
    url = endpoint(root, c)
    confirmation = decide(a, url)
    body = {"revision": 0, "reason": "account-a-only", "papers": [c["id"]]}
    assert a.put(root + "/sources", json=body).status_code == 200
    for m, link, payload in [
        ("GET", root + "/sources", None),
        ("GET", url, None),
        ("PUT", root + "/sources", body),
        ("POST", url + "/query", None),
        ("PUT", url, {"action": "reject", "binding": confirmation["binding"], "revision": 1}),
    ]:
        r = b.request(m, link, json=payload)
        assert r.status_code == 404 and "account-a-only" not in r.text
    own = project(b)
    ref = {"message_id": msg["message_id"], "candidate_id": c["id"], "author_index": 0}
    for chat_url in (msgs, own):
        denied = b.post(chat_url, json={"request_id": "foreign-author", "content": "查作者", "author_selection": ref})
        assert denied.status_code == 404 and "account-a-only" not in denied.text
    other = b.post(own, json={"request_id": "r", "content": "帮我找隐私政策方向"}).json()["messages"][-1]
    polled = b.get(own + "/" + other["message_id"] + "/sources").json()
    assert not polled["saved"] and not polled["papers"][c["id"]]["evaluation"]


@pytest.mark.parametrize(
    "work_type,form,expected",
    [
        ("proceedings-article", "unknown", "review"),
        ("conference-paper", "short", "excluded"),
        ("conference-paper", "demo", "excluded"),
        ("conference-paper", "findings", "excluded"),
        ("conference-paper", "workshop", "excluded"),
        ("short-paper", "", "excluded"),
        ("proceedings-article", "full", "review"),
        ("preprint", "", "excluded"),
    ],
)
def test_conference_forms_are_not_venue_grades(work_type, form, expected):
    r = ce.evaluate(chosen(CCS, work_type, paper_form=form))
    assert r["ccf"]["applicability"]["status"] == expected
    if work_type == "preprint":
        assert "entry" not in r["ccf"]
    else:
        assert r["ccf"]["label"] == "CCF A 类"
    assert all(v["status"] == "not_applicable" for v in r["journals"].values())


def test_curated_conference_proof_never_generalises_by_title():
    cat = ce.catalogs()[-1]
    assert cat["official_verified"] and len(cat["entries"]) == 70
    name = "neural information processing systems"
    title = "The Hateful Memes Challenge: Detecting Hate Speech in Multimodal Memes"
    source = "https://proceedings.neurips.cc/paper_files/paper/2020/hash/1b84c4cee2b8b3d823b30e2d604b1878-Abstract.html"
    candidate = chosen(
        name, "conference-paper", 2020, title=title, source_url=source, authors=["Douwe Kiela"]
    )
    assert ce.evaluate(candidate)["ccf"]["status"] == "review"
    candidate["adopted"]["source_id"] = "https://openalex.org/S4363606243"
    c = ce.evaluate(candidate)["ccf"]
    assert c["entry"]["scope"] == "人工智能目录节选" and c["applicability"]["status"] == "eligible"
    for field, value in (("authors", ["Other"]), ("year", 2019), ("source_url", "https://example.org")):
        changed = deepcopy(candidate)
        changed["adopted"][field] = value
        assert ce.evaluate(changed)["ccf"]["applicability"]["status"] == "review"
    candidate["adopted"]["doi"] = "10.48550/arXiv.2005.04790"
    assert ce.evaluate(candidate)["kind"] == "preprint"
    assert (
        ce.evaluate(chosen("Not Covered Symposium", "conference-paper"))["ccf"]["label"]
        == "当前已收录目录未匹配"
    )


def test_two_windy_editions_keep_cited_words_and_notes(chat, monkeypatch):
    from core.workspace import direction_practice

    current = direction_practice.practice_catalog()
    old = json.loads(Path("content/discovery/practice-privacy.json").read_text(encoding="utf8"))
    monkeypatch.setattr(direction_practice, "practice_catalog", lambda: (old,))
    cid = create(chat)
    monkeypatch.setattr(openalex_search, "http_get", lambda *a, **kw: _works(_article()))
    intro = _send(chat, cid, "intro", "我学信息安全，还没想好")
    result = _send(
        chat,
        cid,
        "search",
        "查这个问题",
        catalog_selection={"message_id": intro["message_id"], "question_id": "app-policy-purpose"},
    )
    root = f"/api/projects/p1/conversations/{cid}/messages/{result['message_id']}"
    assert result["direction_discovery"]["practice"] == old
    values = {
        "sides": [
            {"fields": {"purpose": "保留原观察"}, "citation": material["excerpt"]}
            for material in old["materials"]
        ],
        "observation": "旧版两段摘录",
    }
    assert (
        chat.client.put(
            root + "/practice", json={"action": "save", "revision": 0, "observation": values}
        ).status_code
        == 200
    )
    monkeypatch.setattr(direction_practice, "practice_catalog", lambda: current)
    _, recent = search(chat, monkeypatch)
    assert recent["practice"]["version"] > old["version"]
    reading = recent["practice"]["reading"]
    assert reading["url"] == "https://petsymposium.org/popets/2019/popets-2019-0037.pdf#page=4"
    assert reading["publication_url"] == "https://petsymposium.org/popets/2019/popets-2019-0037.php"
    assert reading["excerpt"] == old["reading"]["excerpt"]
    assert "天气" in recent["practice"]["materials"][0]["context"]
    assert recent["practice"]["materials"][0]["excerpt"] != old["materials"][0]["excerpt"]
    record = chat.client.get(root + "/practice").json()
    assert record["exercise"] == old and record["observation"] == values
    assert record["source_notices"]


def test_topics_and_plain_paper_search_are_distinct():
    for text in (
        "帮我找图文结合的内容安全方向",
        "我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。",
    ):
        assert discovery.intent(text) == "search"
        assert discovery.topics_from([text], "") == [discovery.IMAGE_TEXT]
    assert discovery.topics_from(["Android 权限变化"], "")[0].query == ANDROID
    assert discovery.intent("帮我查一下联邦学习隐私保护方向的代表性论文") is None
    assert discovery.intent("先不要联网，帮我找图文内容安全方向") == "blocked"


def test_android_reasons_need_actual_android_evidence():
    from types import SimpleNamespace

    topic = discovery.topics_from(["Android 权限变化"], "")[0]
    sample = SimpleNamespace(
        title="How do apps evolve in their permission requests?", abstract="iOS applications"
    )
    assert not discovery._paper_match(topic, sample)
    sample.abstract = "Android application releases"
    _, reason = discovery._paper_match(topic, sample)
    assert "摘要提到Android 应用（android）" in reason


def test_paper_and_challenge_batch_reuses_one_requirement(chat, monkeypatch):
    from tests.test_direction_official_challenges import TOPIC

    monkeypatch.setenv("SRA_ALLOW_CHALLENGE_SOURCES", "0")
    monkeypatch.setattr(
        openalex_search, "http_get", lambda *a, **kw: _works(_work("Coastal ocean chlorophyll forecasting"))
    )
    cid = create(chat)
    msg = _send(chat, cid, "ocean", TOPIC)
    snap = msg["direction_discovery"]
    c = snap["candidates"][0]
    ch = snap["official_challenges"]["by_topic"][c["name"]][0]
    root = f"/api/projects/p1/conversations/{cid}/messages/{msg['message_id']}"
    choice = {"revision": 0, "papers": [c["id"]], "challenges": [ch["id"]]}
    saved = chat.client.put(root + "/sources", json=choice)
    assert saved.status_code == 200, saved.text
    assert {v["kind"] for v in saved.json()["imports"]} == {"paper", "requirement"}
    assert saved.json()["challenges"][0]["attachment_url"].endswith("#page=1")
    assert chat.client.post(root + f"/challenges/{ch['id']}/save").json()["already_added"]
    assert len(chat.services["p1"].store.get_kv("discovery.requirements")) == 1
    assert chat.client.get(root + "/sources").json()["challenge_status"][ch["id"]].startswith("已截止")
    assert not chat.calls


def test_legacy_confirmation_is_not_backdated_or_invented(chat, monkeypatch):
    c = _article()
    store = chat.services["p1"].store
    store.save_paper(Paper(paper_id="legacy", title="Original work", doi=c["doi"]))
    original = {
        "revision": 1,
        "status": "confirmed",
        "local": {
            "title": c["title"],
            "authors": [],
            "year": 2024,
            "version": "unknown",
            "front_text": "",
            "doi": "10.5555/replay-7",
        },
        "decision": "confirm",
        "candidates": [],
        "errors": [],
        "adopted": {
            "title": c["title"],
            "venue": TDSC,
            "year": 2024,
            "work_type": "journal-article",
            "doi": "10.5555/replay-7",
            "authors": ["Replay Author"],
        },
    }
    store.save_kv("paper-identity:legacy", original)
    root, snap = search(chat, monkeypatch, c)
    item = snap["candidates"][0]
    assert item["at_recommendation"]["evaluation"]["ccf"]["label"] == "CCF A 类"
    assert store.get_kv("paper-identity:legacy") == original
    result = decide(chat.client, endpoint(root, item), "reject")
    assert result["history"][0]["evaluation"] is None
    assert result["history"][0]["record"] == original["adopted"]
    assert result["channel_evaluation"]["status"] == "pending"
    assert chat.client.get(root + "/sources").json()["papers"][item["id"]]["paper_id"] == "legacy"


def test_same_name_cutoff_and_form_source():
    anonymous = chosen("Cybersecurity")
    assert ce.evaluate(anonymous)["ccf"]["status"] == "review"
    assert ce.evaluate(chosen("Cybersecurity", issn=["0092-8674"]))["ccf"]["status"] == "review"
    assert ce.evaluate(chosen("Cybersecurity", issn=["2523-3246"]))["ccf"]["label"] == "CCF B 类"
    for form in ("full", "regular"):
        main = chosen(
            CCS,
            "proceedings-article",
            track="main",
            paper_form=form,
            form_source="https://example.org/isolated-main-evidence",
        )
        assert ce.evaluate(main)["ccf"]["applicability"]["status"] == "eligible"
        main["adopted"]["track"] = "companion"
        assert ce.evaluate(main)["ccf"]["applicability"]["status"] == "excluded"


def test_comparison_uses_a_literal_excerpt_or_leaves_it_unknown():
    text = "A short introduction. We investigated the data disclosed by mobile apps. No findings stated."
    focus = discovery.focus_excerpt(text)
    assert focus["text"] == "We investigated the data disclosed by mobile apps."
    assert focus["text"] in text and not focus["suffix"]
    long = "Our aim is to examine " + "the data used by mobile applications " * 9
    shortened = discovery.focus_excerpt(long)
    assert shortened["suffix"] and shortened["text"] in long and len(shortened["text"]) <= 180
    assert discovery.focus_excerpt("") is None
    assert discovery.focus_excerpt("A title without an abstract") is None
