"""重排（rerank）接入测试。

分两部分：
- ``Reranker`` 报文与降级行为：用打桩的 HTTP，不触网。
- ``Retriever`` 集成：用假的 reranker 断言排序真的被改写，且没配 reranker
  时行为与改造前完全一致。

真实网关的连通性由 ``_t_rerank.py`` 这类手工脚本验证，不进自动化测试——
CI 不该依赖外部付费接口的可用性。
"""
from __future__ import annotations

from typing import Optional

import pytest

from core.knowledge import rerank as rerank_mod
from core.knowledge.rerank import RerankHit, Reranker, _endpoint
from core.knowledge.retriever import Retriever
from core.knowledge.schema import Paper, PaperChunk
from core.knowledge.store import KnowledgeStore
from core.knowledge.vector_store import VectorRecord, VectorStore


class FakeVectorStore(VectorStore):
    """按点积排序的内存向量库，返回顺序完全由 seeding 决定。

    重排测试要的正是「向量顺序是错的，看 rerank 能不能纠正」，
    所以这里刻意不做任何语义判断。
    """

    def __init__(self, texts: list[str], paper_id: str = "p1"):
        self._records = [
            VectorRecord(
                chunk_id=f"c{i}",
                paper_id=paper_id,
                text=text,
                # 让第 0 条的向量与查询最接近，使向量检索把它排在第一位。
                embedding=[1.0 - i * 0.1, 0.0, 0.0],
                metadata={},
            )
            for i, text in enumerate(texts)
        ]

    def add(self, records):
        self._records.extend(records)

    def query(self, query_embedding, top_k=5, paper_id_filter=None):
        records = self._records
        if paper_id_filter is not None:
            records = [r for r in records if r.paper_id == paper_id_filter]
        scored = sorted(
            records,
            key=lambda r: sum(x * y for x, y in zip(query_embedding, r.embedding)),
            reverse=True,
        )
        return [
            type("R", (), {
                "chunk_id": r.chunk_id, "paper_id": r.paper_id,
                "text": r.text, "score": 1.0, "metadata": dict(r.metadata),
            })()
            for r in scored[:top_k]
        ]

    def delete_by_paper(self, paper_id):
        return 0

    def count(self):
        return len(self._records)


class FakeReranker:
    """把指定文本顶到第一位，用来验证 Retriever 确实采纳了重排结果。"""

    def __init__(self, order: list[int]):
        self._order = order
        self.calls: list[tuple[str, int]] = []

    def rerank(self, query, documents, top_n=None):
        self.calls.append((query, len(documents)))
        return [
            RerankHit(index=i, score=1.0 / (position + 1))
            for position, i in enumerate(self._order)
            if i < len(documents)
        ]


def _build(tmp_path, texts: list[str], reranker=None):
    store = KnowledgeStore(db_path=tmp_path / "k.db")
    store.save_paper(Paper(paper_id="p1", title="P", year=2024, abstract=""))
    store.save_paper_chunks([
        PaperChunk(chunk_id=f"c{i}", paper_id="p1", chunk_index=i, text=text)
        for i, text in enumerate(texts)
    ])
    vector = FakeVectorStore(texts)
    retriever = Retriever(
        store=store,
        vector_store=vector,
        embedding_fn=lambda texts: [[1.0, 0.0, 0.0] for _ in texts],
        reranker=reranker,
    )
    return retriever


def test_endpoint_folds_gateway_v1():
    assert (
        _endpoint("https://tokendance.space/gateway/v1")
        == "https://tokendance.space/gateway/alibaba/text-rerank/v1"
    )
    # 已经是不带版本号的根地址时不能重复拼 gateway 前缀
    assert (
        _endpoint("https://tokendance.space")
        == "https://tokendance.space/gateway/alibaba/text-rerank/v1"
    )
    assert _endpoint("") == "/gateway/alibaba/text-rerank/v1"


def test_reranker_unavailable_without_credentials():
    assert Reranker(api_key=None, base_url=None).available is False
    # 不可用时直接返回 None，调用方据此保留原顺序
    assert Reranker(api_key=None, base_url=None).rerank("q", ["a", "b"]) is None


def test_rerank_single_document_is_skipped(monkeypatch):
    """只有一条候选时不必调上游：重排没有可比较的对象，白花钱。"""
    calls = []
    monkeypatch.setattr(rerank_mod, "_post_json", lambda *a, **k: calls.append(1) or {})
    client = Reranker(api_key="k", base_url="https://x/gateway/v1")
    assert client.rerank("q", ["only one"]) is None
    assert calls == []


def test_rerank_parses_upstream_and_clamps_top_n(monkeypatch):
    captured = {}

    def fake_post(url, payload, headers, timeout):
        captured.update(url=url, payload=payload, headers=headers)
        return {
            "output": {"results": [
                {"index": 1, "relevance_score": 0.9},
                {"index": 0, "relevance_score": 0.1},
            ]}
        }

    monkeypatch.setattr(rerank_mod, "_post_json", fake_post)
    client = Reranker(api_key="k", base_url="https://x/gateway/v1")
    hits = client.rerank("问题", ["a", "b"], top_n=99)

    assert hits[0].index == 1 and hits[0].score == pytest.approx(0.9)
    assert captured["payload"]["model"] == "qwen3.7-text-rerank"
    assert captured["payload"]["input"] == {"query": "问题", "documents": ["a", "b"]}
    # top_n 不能超过候选数，否则上游会拒
    assert captured["payload"]["parameters"]["top_n"] == 2
    assert captured["headers"]["Authorization"] == "Bearer k"


def test_rerank_drops_out_of_range_index(monkeypatch):
    """上游越界下标必须丢弃，不能让调用方在取原文时炸掉。"""
    monkeypatch.setattr(
        rerank_mod, "_post_json",
        lambda *a, **k: {"output": {"results": [
            {"index": 0, "relevance_score": 0.5},
            {"index": 7, "relevance_score": 0.9},
        ]}},
    )
    hits = Reranker(api_key="k", base_url="https://x/gateway/v1").rerank("q", ["a", "b"])
    assert [h.index for h in hits] == [0]


def test_rerank_failure_returns_none(monkeypatch):
    """网络/配额问题必须降级，不能把检索拖挂。"""
    def boom(*a, **k):
        raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(rerank_mod, "_post_json", boom)
    assert Reranker(api_key="k", base_url="https://x/gateway/v1").rerank("q", ["a", "b"]) is None


def test_retriever_without_reranker_keeps_vector_order(tmp_path):
    """不传 reranker 时行为与改造前一致：直接返回向量 top_k。"""
    retriever = _build(tmp_path, ["first", "second", "third"])
    result = retriever.search_papers("q", top_k=2)
    assert [c.text for c in result.paper_chunks] == ["first", "second"]


def test_retriever_applies_rerank_and_returns_top_k(tmp_path):
    """重排把向量排名第三的顶上来，最终结果必须按重排走。"""
    reranker = FakeReranker(order=[2, 0, 1])
    retriever = _build(tmp_path, ["first", "second", "third"], reranker=reranker)
    result = retriever.search_papers("q", top_k=2)

    assert [c.text for c in result.paper_chunks] == ["third", "first"]
    # 召回池要放大，否则重排只能在漏掉正确答案的小池子里挑
    assert reranker.calls and reranker.calls[0][1] >= 3


def test_retriever_rerank_can_be_disabled_per_call(tmp_path):
    reranker = FakeReranker(order=[2, 0, 1])
    retriever = _build(tmp_path, ["first", "second", "third"], reranker=reranker)
    result = retriever.search_papers("q", top_k=2, rerank=False)

    assert [c.text for c in result.paper_chunks] == ["first", "second"]
    assert reranker.calls == []


def test_retriever_falls_back_when_rerank_returns_none(tmp_path):
    """上游失败时保留向量顺序，不能返回空结果。"""
    class BrokenReranker:
        def rerank(self, query, documents, top_n=None):
            return None

    retriever = _build(tmp_path, ["first", "second", "third"], reranker=BrokenReranker())
    result = retriever.search_papers("q", top_k=2)
    assert [c.text for c in result.paper_chunks] == ["first", "second"]


# ===== 真实生产链路的接入点 =====
# 上面测的是 Retriever，但生产检索根本不走 Retriever（它只在测试里被实例化），
# 实际走 paper_reading.provided_paper 的词法打分。所以重排真正生效的地方
# 是 _rerank_adjust 折算出的加分，必须单独覆盖，否则「接进 Retriever」会
# 给人一种已经生效的错觉。


class _Chunk:
    def __init__(self, text):
        self.text = text


def test_rerank_adjust_bonus_cannot_outrank_section_hit(monkeypatch):
    """加分上限必须低于 SECTION_HIT_SCORE，否则语义相近的零散段落会挤掉整节首段。"""
    from core.knowledge import rerank as rerank_mod
    from core.workspace import paper_reading as pr

    monkeypatch.delenv("SRA_RERANK_DISABLE", raising=False)
    monkeypatch.setattr(rerank_mod.Reranker, "from_env", classmethod(
        lambda cls: rerank_mod.Reranker(api_key="k", base_url="https://x/gateway/v1")))
    monkeypatch.setattr(rerank_mod, "_post_json", lambda *a, **k: {"output": {"results": [
        {"index": 2, "relevance_score": 0.99},
        {"index": 0, "relevance_score": 0.50},
        {"index": 1, "relevance_score": 0.01},
    ]}})

    pieces = [(4.0, _Chunk("a" * 50), 0, 50),
              (4.0, _Chunk("b" * 50), 0, 50),
              (4.0, _Chunk("c" * 50), 0, 50)]
    bonus = pr._rerank_adjust("问题", pieces)

    assert set(bonus) == {0, 1, 2}
    assert max(bonus.values()) < pr.SECTION_HIT_SCORE
    # 重排第一名的加分必须高于最后一名，否则等于没排
    assert bonus[2] > bonus[0] > bonus[1]


def test_rerank_adjust_off_without_credentials(monkeypatch):
    """没配 key 时必须零开销返回空字典，所有排序退化为改造前行为。"""
    from core.knowledge import rerank as rerank_mod
    from core.workspace import paper_reading as pr

    monkeypatch.delenv("SRA_RERANK_DISABLE", raising=False)
    monkeypatch.setattr(rerank_mod.Reranker, "from_env", classmethod(lambda cls: None))
    pieces = [(1.0, _Chunk("a"), 0, 1)] * 4
    assert pr._rerank_adjust("问题", pieces) == {}


def test_rerank_adjust_respects_kill_switch(monkeypatch):
    """测试套件靠这个开关保证离线；它失效会让单测去请求真实网关。"""
    from core.workspace import paper_reading as pr

    monkeypatch.setenv("SRA_RERANK_DISABLE", "1")
    pieces = [(1.0, _Chunk("a"), 0, 1)] * 4
    assert pr._rerank_adjust("问题", pieces) == {}
