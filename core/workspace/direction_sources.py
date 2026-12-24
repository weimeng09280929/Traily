"""Project-scoped previews and explicit, transactional saves from a recommendation.

A recommendation stays immutable in the chat. The current state is projected
from the same identity key used by the library, even before a paper is added.
"""

from datetime import datetime
from hashlib import sha256
import json
from typing import Annotated

from pydantic import Field

from core.workspace.channel_evaluation import evaluate, journal_rows, kind
from core.workspace.conversation_lock import hold
from core.workspace.conversation_moves import history
from core.workspace.direction_discovery import paper_origin
from core.workspace.discovery import (
    _matching_paper,
    attach_source,
    discovery_paper_id,
    now,
    project_library,
    work_key,
)
from core.workspace.full_paper import local_original, pdf_version
from core.workspace.official_challenges import CHINA_TIME, registration_status
from core.workspace.paper_identity import Decision, IdentityService, candidate_for, normalize_doi
from core.workspace.schema import Contract
from core.workspace.service import RevisionConflict, WorkspaceError


SelectionId = Annotated[str, Field(min_length=1, max_length=180)]


class Selection(Contract):
    revision: int = Field(ge=0)
    papers: list[SelectionId] = Field(default_factory=list, max_length=12)
    teams: list[SelectionId] = Field(default_factory=list, max_length=12)
    challenges: list[SelectionId] = Field(default_factory=list, max_length=12)
    reason: str = Field(default="", max_length=1000)


class DirectionDecision(Decision):
    binding: str = Field(pattern=r"^[0-9a-f]{24}$")


def _key(cid, mid):
    return f"direction-selection:{cid}:{mid}"


def _snapshot(service, cid, mid, conn):
    from core.workspace.conversations import ConversationNotFound

    service._row(conn, cid)
    if service._has_tables(conn):
        moves = history(conn, cid)
        origins = moves[-1]["message_origins"] if moves else {}
        row = conn.execute(
            """SELECT data FROM sra_chat_messages
            WHERE project_id=? AND conversation_id=? AND message_id=?""",
            (service.project_id, cid, mid),
        ).fetchone()
        if row and mid not in origins:
            snapshot = json.loads(row[0]).get("direction_discovery")
            if snapshot:
                return snapshot
    raise ConversationNotFound("这条推荐不属于当前项目的对话")


def _binding(service, library, candidate):
    papers, adopted = library
    work = candidate["work"]
    paper = _matching_paper(list(papers.values()), work, adopted)
    pid = paper.paper_id if paper else discovery_paper_id(work)
    if not paper and pid in papers:
        raise ValueError("已有记录的身份与推荐不一致，请到文献库核对")
    identity = IdentityService(service.db_path, pid, recommendation=candidate)
    return identity, paper


def _tag(identity):
    return sha256(identity.key.encode()).hexdigest()[:24]


def identity_for(service, cid, mid, candidate_id, *, binding=None):
    from core.workspace.conversations import ConversationNotFound

    with service._connection() as conn:
        snapshot = _snapshot(service, cid, mid, conn)
        candidate = next((c for c in snapshot.get("candidates", []) if c["id"] == candidate_id), None)
        if not candidate:
            raise ConversationNotFound("这篇论文不属于当前推荐")
        identity, _ = _binding(service, project_library(conn), candidate)
        if binding is not None and binding != _tag(identity):
            raise RevisionConflict("项目书目已变化，请重新打开核对")
        return identity


def identity_details(identity, **choices):
    data = identity.read()
    result = evaluate(data, **choices)
    # Do not duplicate a PDF's front page or disclose unrelated working data.
    local = {
        k: data["local"].get(k)
        for k in ("title", "authors", "doi", "year", "version", "title_source", "notice")
    }
    return {
        **{
            k: data.get(k)
            for k in (
                "status",
                "status_label",
                "revision",
                "adopted",
                "candidates",
                "errors",
                "queried_at",
                "decided_at",
                "history",
            )
        },
        "local": local,
        "binding": _tag(identity),
        "channel_evaluation": result,
    }


def _reading(conn, service, papers, paper, candidate):
    reading = {"scope": candidate.get("scope") or "仅书目与题名", "has_pdf": False}
    if not paper:
        return reading
    linked = paper.metadata.get("discovery_pdf_id") if paper.metadata.get("bibliographic_only") else None
    original = papers.get(linked) if linked else paper
    path = local_original(original, service.db_path.parent)
    if not path or path.suffix.lower() != ".pdf":
        if linked or original and original.pdf_path:
            reading["notice"] = "关联的原件暂时无法打开，仍可查看书目和旧引用。"
        return reading
    try:
        version = pdf_version(path)
    except OSError:
        reading["notice"] = "无法读取原件，仍可查看书目和旧引用。"
        return reading
    reading.update(
        has_pdf=True,
        pdf_id=original.paper_id,
        title=original.title,
        version=version,
        link_revision=paper.metadata.get("discovery_link_revision", 0),
        scope="项目 PDF · " + ("已关联" if linked else "已上传"),
    )
    if service._has_tables(conn):
        row = conn.execute(
            """SELECT json_extract(m.data,'$.created_at') AS created,
                    json_extract(r.value,'$.pdf_version') AS version
                FROM sra_chat_messages m, json_each(m.data,'$.reading_materials') r
                WHERE m.project_id=? AND json_extract(r.value,'$.paper_id')=?
                ORDER BY created DESC LIMIT 1""",
            (service.project_id, original.paper_id),
        ).fetchone()
        if row:
            reading["last_read"] = row["created"]
            reading["read_status"] = (
                "此版本有阅读记录"
                if row["version"] == version
                else "旧阅读记录指向另一版本" if row["version"] else "有历史阅读记录，原件版本待核对"
            )
    reading.setdefault("read_status", "暂无项目阅读记录")
    return reading


def _current(service, conn, library, candidate, rows):
    try:
        identity, paper = _binding(service, library, candidate)
    except ValueError as error:
        return {
            "status": "ambiguous",
            "status_label": "存在同名或重复记录",
            "reason": str(error),
            "reading": {"scope": candidate.get("scope") or "仅书目与题名"},
        }
    data = identity.read()
    proposed = candidate_for(candidate["work"], candidate["checked_at"])
    record = data.get("adopted")
    evaluation = evaluate(data, rows=rows)
    confirmed = evaluation["status"] == "evaluated"
    reason = (
        "请核对题名、作者和年份。只有单一书目来源，尚未确认发表出处。"
        if candidate["work"].get("doi")
        else "缺少可用于自动匹配的正式 DOI，请核对论文原始出处。"
    )
    if data.get("errors"):
        reason = "；".join(data["errors"])
    elif data.get("queried_at") and not record:
        reason = "现有书目未达到自动匹配条件，请核对题名、署名、年份和正式出处。"
    conflicts = list(dict.fromkeys(c for option in data["candidates"] for c in option.get("conflicts", [])))
    if conflicts:
        # The detail view retains the individual differences for comparison.
        distinct = [
            c.removeprefix("不同来源的").removesuffix("不一致")
            for c in conflicts
            if c.startswith("不同来源的")
        ]
        reason = (
            "来源记录的" + "、".join(distinct) + "有差异，请对照原始书目。"
            if distinct
            else "；".join(conflicts)
        )
    if data["status"] == "querying":
        reason = "正在交叉核对书目，完成后会在这里更新。"
    elif data["status"] == "rejected":
        reason = "已拒绝原候选，未采用发表出处。"
    if record and not confirmed:
        reason = "已核对书目，发表渠道仍待补充。"
    return {
        "paper_id": paper.paper_id if paper else None,
        "binding": _tag(identity),
        "status": data["status"],
        "status_label": data["status_label"],
        "revision": data["revision"],
        "checked_at": data.get("decided_at") or data.get("queried_at"),
        "proposal": proposed["candidate_id"],
        "reason": "" if confirmed else reason,
        "record": record,
        "evaluation": evaluation if confirmed else None,
        "kind": kind(record or candidate["work"]),
        "reading": _reading(conn, service, library[0], paper, candidate),
    }


def freeze_recommendations(service, snapshot):
    if not snapshot["candidates"]:
        return
    with service._connection() as conn:
        library = project_library(conn)
        rows = journal_rows()
        for candidate in snapshot["candidates"]:
            state = _current(service, conn, library, candidate, rows)
            # Preserve only the evidence that was visible at delivery. The
            # underlying file and private notes never enter the message.
            candidate["at_recommendation"] = {
                key: state.get(key) for key in ("status_label", "reason", "evaluation", "kind", "revision")
            }
            candidate["at_recommendation"]["scope"] = state["reading"]["scope"]


def _challenges(snapshot):
    return {
        item["id"]: item
        for group in (snapshot.get("official_challenges") or {}).get("by_topic", {}).values()
        for item in group
    }


def _latest_status(item):
    status = registration_status(item, datetime.now(CHINA_TIME).date().isoformat())["event_status"]
    if status == "报名中" and item["event_status"] != status:
        return "报名状态待核实"
    return status


def _saved(conn, key):
    row = conn.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def sources(service, cid, mid):
    with service._connection() as conn:
        snapshot = _snapshot(service, cid, mid, conn)
        library, rows = project_library(conn), journal_rows()
        return {
            "papers": {
                c["id"]: _current(service, conn, library, c, rows) for c in snapshot.get("candidates", [])
            },
            "challenge_status": {k: _latest_status(item) for k, item in _challenges(snapshot).items()},
            "saved": _saved(conn, _key(cid, mid)),
        }


def save_selection(service, cid, mid, selection):
    """Resolve every selected object from its message, then commit all or none."""
    with hold(service.db_path, "discovery-add") as acquired:
        if not acquired:
            raise RevisionConflict("正在保存其他资料，请稍后重试")
        with service._connection(True) as conn:
            snapshot = _snapshot(service, cid, mid, conn)
            key = _key(cid, mid)
            last = _saved(conn, key)
            groups = {
                "papers": {c["id"]: c for c in snapshot.get("candidates", [])},
                "teams": {t["id"]: t for t in snapshot.get("teams", [])},
                "challenges": _challenges(snapshot),
            }
            choices = {k: list(dict.fromkeys(getattr(selection, k))) for k in groups}
            if not any(choices.values()) and not last:
                raise WorkspaceError("请先选择要保存的资料")
            if any(set(values) - groups[k].keys() for k, values in choices.items()):
                raise WorkspaceError("包含不属于这条推荐的资料，未保存")
            reason = selection.reason.strip()
            if last and last["choices"] == choices and last["reason"] == reason:
                return {**last, "repeated": True}
            if selection.revision != (last["revision"] if last else 0):
                raise RevisionConflict("资料选择已更新，请重新打开后核对")
            library = project_library(conn)
            imports = []
            for paper_id in choices["papers"]:
                candidate = groups["papers"][paper_id]
                result = attach_source(conn, library, paper_origin(candidate), work_key(candidate["work"]))
                imports.append({"candidate_id": paper_id, **result})
            for challenge_id in choices["challenges"]:
                imports.append(
                    {
                        "candidate_id": challenge_id,
                        **attach_source(conn, library, groups["challenges"][challenge_id]),
                    }
                )
            rows = journal_rows()
            # The snapshot, links and selected team/challenge records can be
            # revisited without discovery, refreshing a feed or running a model.
            saved = {
                "message_id": mid,
                "conversation_id": cid,
                "choices": choices,
                "revision": selection.revision + 1,
                "reason": reason,
                "saved_at": now(),
                "imports": imports,
                "papers": [],
                "teams": [groups["teams"][t] for t in choices["teams"]],
                "challenges": [groups["challenges"][c] for c in choices["challenges"]],
            }
            for candidate_id in choices["papers"]:
                candidate = groups["papers"][candidate_id]
                state = _current(service, conn, library, candidate, rows)
                saved["papers"].append(
                    {
                        "id": candidate_id,
                        "work": candidate["work"],
                        "question": candidate.get("question"),
                        "focus_excerpt": candidate.get("focus_excerpt"),
                        "role": candidate.get("role"),
                        "reason": candidate.get("reason"),
                        "ranking": candidate.get("ranking"),
                        "next_read": candidate.get("next_read"),
                        "checked_at": candidate["checked_at"],
                        "at_recommendation": candidate.get("at_recommendation"),
                        "at_save": {
                            k: state.get(k) for k in ("status_label", "evaluation", "reason", "revision")
                        },
                    }
                )
            conn.execute(
                "INSERT OR REPLACE INTO kv_store(key,value,updated_at) VALUES (?,?,?)",
                (key, json.dumps(saved, ensure_ascii=False), saved["saved_at"]),
            )
            return saved
