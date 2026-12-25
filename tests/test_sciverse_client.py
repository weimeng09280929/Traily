"""Sciverse 客户端：参数名与响应解析。

这里的用例大多锁的是**具体踩过的坑**，不是通用的接口健康检查：

- ``agentic-search`` 的参数是 ``top_k``。写成 ``limit`` 会被服务端静默忽略
  （HTTP 200，永远回默认 10 条）——这种错不报错，只会让「取 50 条」悄悄
  变成 10 条，是靠运行时观察条数才发现的。
- ``meta-search`` 的参数是 ``page_size``，写成 ``limit`` 直接 HTTP 400
  ``extra_forbidden``，整条调用链完全不可用。
- ``content`` 的参数是 ``limit``，写成 ``length`` 同样被静默忽略，
  永远返回默认 700 字符。
- 两个检索接口的 ``author`` 格式不同：agentic 是 ``list[str]``，
  meta 是 ``list[dict]``；``doc_id`` 也只有 agentic 才有。
  共用一个解析器的实现必然在其中一边解析错。

全部用假响应，不打真实网络（有 token 的环境里跑测试不该付费/触网）。
"""
import pytest

from core.tools import sciverse_search as sv


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("SCIVERSE_API_TOKEN", "sv-test-token")


@pytest.fixture
def capture(monkeypatch):
    """截获请求，返回 (payload, params) 供断言，不给真实响应。

    patch 的是 ``_request_strict`` 而不是 ``_request``：参数构造发生在严格版里
    （``_request`` 只是它的降级包装）。只 patch ``_request`` 会让
    ``meta_search`` 这类走严格版的调用真的出网。
    """
    import requests

    calls = []

    def fake_strict(method, path, **kwargs):
        calls.append({"method": method, "path": path, **kwargs})
        resp = requests.Response()
        resp.status_code = 200
        resp._content = b"{}"
        # 统一出口会给响应挂调用痕迹；这里同样补上，保持形状一致。
        resp.sra_call_info = [{"host": "api.sciverse.space", "http_status": 200}]
        return {"hits": [], "results": [], "items": []}, resp

    monkeypatch.setattr(sv, "_request_strict", fake_strict)
    # 限流 sleep 在测试里没有意义，且会让十几条用例累积成几秒。
    monkeypatch.setattr(sv, "_RATE_LIMIT_SLEEP", 0)
    return calls


# ---------------------------------------------------------------------------
# 参数名：这三个是最容易再犯回去的错
# ---------------------------------------------------------------------------


def test_agentic_search_sends_top_k_not_limit(capture):
    """条数参数必须是 top_k；写成 limit 会被静默忽略。"""
    sv.agentic_search("query", max_results=42)
    payload = capture[0]["json"]
    assert payload["top_k"] == 42
    assert "limit" not in payload


def test_agentic_search_clamps_top_k_to_service_bounds(capture):
    """官方范围 1–100，越界要在本地夹住，别让服务端报错。"""
    sv.agentic_search("q", max_results=500)
    assert capture[-1]["json"]["top_k"] == 100
    sv.agentic_search("q", max_results=0)  # 0 直接短路，不该发请求
    assert len(capture) == 1


def test_meta_search_sends_page_size_and_list_filters(capture):
    """page_size + FieldFilter 数组。用 limit 或 dict filters 会 400。"""
    sv.meta_search(
        query="federated learning",
        filters=[{"field": "publication_published_year",
                  "operator": "FILTER_OP_GTE", "value": 2023}],
        max_results=15,
    )
    payload = capture[0]["json"]
    assert payload["page_size"] == 15
    assert "limit" not in payload
    # filters 必须是 list（FieldFilter[]），dict 形态会被判 list_type 错误。
    assert isinstance(payload["filters"], list)


def test_read_content_sends_limit_not_length(capture):
    """content 的长度参数是 limit；length 会被静默忽略，永远 700。"""
    sv.read_content("doc-1", offset=100, limit=250)
    params = capture[0]["params"]
    assert params["limit"] == 250
    assert "length" not in params
    assert params["offset"] == 100


def test_paper_relations_uses_unique_id_and_validates_relation(capture):
    """关系接口认 unique_id，不认 doc_id；关系类型必须受控。"""
    sv.paper_relations("paper:10.1000/x", relation=sv.RELATION_CITATIONS, page_size=10)
    payload = capture[0]["json"]
    assert payload["unique_id"] == "paper:10.1000/x"
    assert "doc_id" not in payload
    assert payload["relation"] == "CITATIONS"

    # 非法关系类型不该发请求（发了也只会拿到空/报错）。
    before = len(capture)
    sv.paper_relations("paper:10.1000/x", relation="BOGUS")
    assert len(capture) == before


# ---------------------------------------------------------------------------
# 响应解析：两个接口的 author / doc_id 形态不同
# ---------------------------------------------------------------------------


def test_agentic_parser_reads_str_authors_and_doc_id():
    data = {"hits": [{
        "doc_id": "abc123", "unique_id": "paper:10.1/x",
        "title": "A Paper", "chunk": "evidence text",
        "offset": 19156, "page_no": 4, "score": 1.5,
        "section_path": "Title > Abstract",
        "author": ["ching pui wan", "qifeng chen"],
        "doi": "10.1/x", "publication_published_year": 2022,
        "publication_venue_name_unified": "arxiv",
        "citation_count": 34, "influential_citation_count": 5,
        "lang": "en",
    }]}
    ev = sv.parse_agentic_response(data)[0]
    assert ev.doc_id == "abc123"
    assert ev.unique_id == "paper:10.1/x"
    assert ev.authors == ["ching pui wan", "qifeng chen"]
    assert ev.snippet == "evidence text"
    assert ev.page_no == 4
    assert ev.offset == 19156
    assert ev.section_path == "Title > Abstract"
    assert ev.year == 2022
    assert ev.citation_count == 34
    assert ev.influential_citation_count == 5


def test_agentic_parser_splits_pipe_joined_author_string():
    """author 元素可能是 ``a|b|c`` 串，要拆开。"""
    data = {"hits": [{"author": ["xin, deyu|tie, shujie", "solo, one"]}]}
    ev = sv.parse_agentic_response(data)[0]
    assert ev.authors == ["xin, deyu", "tie, shujie", "solo, one"]


def test_meta_parser_reads_dict_authors_and_has_no_doc_id():
    """meta-search 的 author 是 list[dict]，且根本不返回 doc_id。"""
    data = {"results": [{
        "unique_id": "paper:10.14711/thesis-hdl167715",
        "title": "Trustworthiness in VFL",
        "author": [{"orcid": "https://orcid.org/0000-0001-8520-4069",
                    "name": "Duanyi Yao"},
                   {"orcid": "", "name": "Second Author"}],
        "doi": "10.14711/thesis-hdl167715",
        "publication_published_year": 2025,
        "relevance_score": 121.94,
        "citation_count": 0.0,
        "language": "en",
    }]}
    ev = sv.parse_meta_response(data)[0]
    assert ev.authors == ["Duanyi Yao", "Second Author"]
    # 关键：meta-search 没有 doc_id，不能凭空造一个，否则调用 /content 会 404。
    assert ev.doc_id == ""
    assert ev.unique_id == "paper:10.14711/thesis-hdl167715"
    assert ev.snippet == ""      # 元数据接口没有正文片段
    assert ev.score == pytest.approx(121.94)


def test_parsers_are_not_interchangeable():
    """同一个响应喂给错误的解析器必然丢数据——这正是要拆两个函数的原因。"""
    meta_shape = {"results": [{"title": "T", "author": [{"name": "N"}]}]}
    hits_shape = {"hits": [{"title": "T", "author": ["N"]}]}
    # 结构不同，各自只看自己的键，互相喂进去都是空。
    assert sv.parse_agentic_response(meta_shape) == []
    assert sv.parse_meta_response(hits_shape) == []


# ---------------------------------------------------------------------------
# 降级与容错
# ---------------------------------------------------------------------------


def test_no_token_returns_empty_without_network(monkeypatch):
    """无 token 时不能触网，也不能抛异常。"""
    monkeypatch.delenv("SCIVERSE_API_TOKEN", raising=False)
    monkeypatch.delenv("SCIVERSE_TOKEN", raising=False)

    def boom(*args, **kwargs):
        raise AssertionError("无 token 时不应发起网络请求")

    monkeypatch.setattr(sv, "_request", boom)
    assert sv.is_available() is False
    assert sv.agentic_search("q") == []
    assert sv.meta_search(query="q") == []
    assert sv.read_content("doc") is None
    assert sv.read_full_text("doc") == ""
    assert sv.paper_relations("paper:1")["items"] == []
    assert sv.meta_catalog() is None


def test_token_alias_still_accepted(monkeypatch):
    """两个环境变量名都读：只认一个会让「按文档配了却静默失效」。"""
    monkeypatch.delenv("SCIVERSE_API_TOKEN", raising=False)
    monkeypatch.setenv("SCIVERSE_TOKEN", "legacy")
    assert sv.is_available() is True


def test_parser_tolerates_missing_and_malformed_fields():
    """真实响应里字段会按账号权限裁剪，缺字段不能炸。"""
    ev = sv.parse_agentic_response({"hits": [{}]})[0]
    assert ev.doc_id == "" and ev.authors == [] and ev.page_no is None
    # 非 dict 元素、坏数据都跳过而不是抛。
    assert sv.parse_agentic_response({"hits": ["junk", None, 3]}) == []
    assert sv.parse_meta_response({"results": ["junk"]}) == []
    assert sv.parse_agentic_response({}) == []


def test_page_no_zero_is_treated_as_unknown():
    """page_no=0 表示未提供，不能当真页码（否则引用会标成第 0 页）。"""
    ev = sv.parse_agentic_response({"hits": [{"page_no": 0}]})[0]
    assert ev.page_no is None


def test_read_full_text_follows_next_offset_and_stops_on_no_progress(monkeypatch):
    """分页读全文要跟着 next_offset 走；服务端不推进时必须立刻停。"""
    pages = {
        0: {"text": "abc", "more": True, "next_offset": 3},
        3: {"text": "def", "more": True, "next_offset": 6},
        6: {"text": "ghi", "more": False, "next_offset": 9},
    }

    def fake_request(method, path, **kwargs):
        return pages[kwargs["params"]["offset"]]

    monkeypatch.setattr(sv, "_request", fake_request)
    assert sv.read_full_text("doc", limit_per_call=3) == "abcdefghi"

    # next_offset 不前进 → 立即停，否则会无限重复拉同一段。
    monkeypatch.setattr(sv, "_request", lambda *a, **k: {
        "text": "loop", "more": True, "next_offset": 0})
    assert sv.read_full_text("doc") == "loop"


def test_read_full_text_respects_max_chars_fuse():
    """全文可能几十万字符，必须有保险丝。"""
    def fake_request(method, path, **kwargs):
        return {"text": "x" * 700, "more": True,
                "next_offset": kwargs["params"]["offset"] + 700}

    import core.tools.sciverse_search as mod
    original = mod._request
    mod._request = fake_request
    try:
        out = mod.read_full_text("doc", limit_per_call=700, max_chars=2000)
        assert 2000 <= len(out) < 3000
    finally:
        mod._request = original


def test_build_year_filter_makes_valid_field_filters():
    """年份是最高频筛选，封装后不该再写错算子全名。"""
    single = sv.build_year_filter(2023, None)
    assert single == [{"field": "publication_published_year",
                       "operator": "FILTER_OP_GTE", "value": 2023}]
    both = sv.build_year_filter(2020, 2024)
    assert [f["operator"] for f in both] == ["FILTER_OP_GTE", "FILTER_OP_LTE"]
    assert sv.build_year_filter(None, None) == []


# ---------------------------------------------------------------------------
# 排序与去重：这两条是"看起来像正常结果"的错，必须锁住
# ---------------------------------------------------------------------------


def test_meta_search_must_not_send_sort(monkeypatch):
    """检索来源适配器不能给 meta-search 传 sort。

    这是实测踩出来的坑，代价很高：一旦传 ``sort``，``query`` 就退化成
    「宽松命中过滤」，服务端返回的是该过滤集里按字段排序的前 N 条，而不是
    与查询最相关的 N 条。实测同一 query「backdoor undetectable federated
    learning」：

    - 不传 sort → BaFFLe / RBBD / Silent Poisoning（真正相关）；
    - 传 citation_count 降序 → ResNet / Random Forests / LSTM / U-Net
      （被引几十万，与联邦学习后门攻击毫无关系）。

    最麻烦的是它**看起来完全正常**：status=ok、条数正确、摘要齐全，只有把
    标题逐条读一遍才发现全错。用「backdoor attack federated learning」
    这个查询时恰好还能返回相关内容，所以早期验证没抓到。

    因此这里断言的是「压根不能传」，而不是「传了效果差一点」。
    """
    from core.tools import sciverse_source as src

    captured = {}

    def fake_meta(**kwargs):
        captured.update(kwargs)
        return sv.SearchResults()

    monkeypatch.setattr(src, "search_meta_results", fake_meta)
    monkeypatch.setattr(src, "is_available", lambda: True)
    src.search_sciverse("federated backdoor detection", max_results=5)

    assert "sort" not in captured, (
        "传 sort 会让 query 退化成宽松过滤，返回被引最高的一批无关经典论文"
    )


def test_supplement_records_of_same_paper_are_merged(monkeypatch):
    """同一篇论文的补充材料（.s001/.s002）要并掉，不能算三项独立证据。

    实测数据：``10.1021/acsami.9b03726`` 的正文与两份 supporting information
    被服务端当三条记录返回，标题几乎逐字相同。用户看到三行会误以为是三项
    独立证据——这比「少一条结果」更有害。
    """
    from core.tools import sciverse_source as src

    def ev(doi, title, cite=0):
        return sv.SciverseEvidence(
            doc_id="", unique_id=f"paper:{doi}", title=title,
            doi=doi, citation_count=cite, year=2019,
        )

    rows = [
        ev("10.1021/acsami.9b03726.s001", "Stable Cycling LithiumSulfur Solid Batteries", 0),
        ev("10.1021/acsami.9b03726.s002", "Stable Cycling LithiumSulfur Solid Batteries", 0),
        # 正文 DOI：被引最高，应该被保留为唯一代表。
        ev("10.1021/acsami.9b03726", "Stable Cycling Lithium–Sulfur Solid Batteries", 108),
        ev("10.1016/j.ensm.2020.01.019", "Atomic layer deposition for improved lithiophilicity", 75),
    ]

    monkeypatch.setattr(src, "is_available", lambda: True)
    monkeypatch.setattr(
        src, "search_meta_results",
        lambda **kwargs: sv.SearchResults(
            rows, raw_count=len(rows),
            response=_fake_response(),
        ),
    )
    result = src.search_sciverse("solid electrolyte", max_results=10)

    # 三条补充材料记录并成一条，加上另一篇共 2 条。
    assert len(result) == 2
    dois = {e.doi for e in result}
    assert "10.1021/acsami.9b03726" in dois
    # 保留的是被引最高的正文版，不是零被引的补充材料。
    assert not any("s001" in (d or "") or "s002" in (d or "") for d in dois)
    # 合并要留下可核对的说明，不能静默少给结果。
    assert "重复" in result.degraded


def test_missing_title_counts_as_parse_error_not_duplicate(monkeypatch):
    """缺标题算解析失败、不算重复——两者混在一起会让提示词不达意。"""
    from core.tools import sciverse_source as src

    rows = [
        sv.SciverseEvidence(title="", doi="10.1/a"),
        sv.SciverseEvidence(title="Real Paper", doi="10.1/b"),
    ]
    monkeypatch.setattr(src, "is_available", lambda: True)
    monkeypatch.setattr(
        src, "search_meta_results",
        lambda **kwargs: sv.SearchResults(
            rows, raw_count=len(rows), response=_fake_response()),
    )
    result = src.search_sciverse("query", max_results=10)
    assert len(result) == 1
    assert result.parse_errors == 1
    assert result.status == "partial"
    # 没有重复记录，就不该冒出「已合并重复」的说明。
    assert "重复" not in (result.degraded or "")


def _fake_response():
    import requests
    resp = requests.Response()
    resp.status_code = 200
    resp._content = b"{}"
    resp.sra_call_info = [{"host": "api.sciverse.space", "http_status": 200}]
    return resp
