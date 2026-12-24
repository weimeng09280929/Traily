"""Versioned comparison exercises bound to an existing recommendation message."""

import json
from functools import lru_cache
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from core.workspace.discovery import now
from core.workspace.major_catalog import CONTENT
from core.workspace.schema import Contract, Suggestion
from core.workspace.service import RevisionConflict, WorkspaceError

CANDIDATE_FIELDS = {
    "object": "研究对象", "materials": "材料范围", "method": "比较方法",
    "output": "预期产出", "unknowns": "仍待核对",
}


@lru_cache(maxsize=1)
def practice_catalog():
    # Only offer the latest edition. Stored messages and observations own
    # their original excerpts, even after an editorial correction.
    latest = {}
    for path in sorted(CONTENT.glob("practice-*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        if item["version"] > latest.get(item["id"], {}).get("version", ""):
            latest[item["id"]] = item
    return tuple(latest.values())


def practice_for(question, topics):
    question_id = question["id"] if question else None
    names = {topic.name.casefold() for topic in topics}
    for item in practice_catalog():
        if question_id in item["question_ids"] or names.intersection(item["topics"]):
            return item
    return None


class Side(Contract):
    fields: dict[str, Annotated[str, Field(max_length=500)]] = Field(default_factory=dict, max_length=12)
    citation: str = Field(default="", max_length=1000)


class Observation(Contract):
    sides: tuple[Side, Side]
    observation: str = Field(default="", max_length=2000)


class PracticeUpdate(Contract):
    action: Literal["save", "narrow", "generate", "save_candidate", "discard"]
    revision: int = Field(ge=0)
    observation: Observation | None = None
    scope: str | None = Field(default=None, max_length=200)
    candidate: dict[str, Annotated[str, Field(max_length=1200)]] | None = Field(default=None, max_length=6)


def _validate_observation(values, exercise):
    fields = {field["id"] for field in exercise["fields"]}
    for side, source in zip(values.sides, exercise["materials"]):
        if set(side.fields) - fields:
            raise WorkspaceError("比较字段不属于这份练习。")
        if side.citation.strip() and side.citation.strip() not in source["excerpt"]:
            raise WorkspaceError("请引用对应材料中展示的原句，或留空后继续。")
    return values.model_dump(mode="json")


def _source_notices(exercise):
    current = next((item for item in practice_catalog() if item["id"] == exercise["id"]), None)
    if current is None:
        return ["这份练习已从当前材料目录移除，以下保留推荐时的原文与版本。"]
    available = {source["id"]: source for source in current["materials"]}
    notices = []
    for source in exercise["materials"]:
        latest = available.get(source["id"])
        if latest is None:
            notices.append(source["name"] + "已移出当前材料目录，仍可核对保存时的摘录。")
        elif latest.get("unavailable"):
            notices.append(source["name"] + "：" + latest["unavailable"])
        elif latest != source:
            notices.append(source["name"] + "已有更新，以下仍为推荐时的版本。")
    return notices


def practice_state(service, cid, mid, update=None):
    from core.workspace.conversation_moves import history
    from core.workspace.conversations import ConversationNotFound

    if len(mid) != 32:
        raise ConversationNotFound("练习消息不存在")
    basis = service.material_state() if update and update.action in {"generate", "save_candidate"} else None
    key = f"discovery.practice:{cid}:{mid}"
    with service._connection(write=update is not None) as conn:
        service._row(conn, cid)
        moves = history(conn, cid)
        origins = moves[-1]["message_origins"] if moves else {}
        row = conn.execute(
            "SELECT data FROM sra_chat_messages WHERE project_id=? AND conversation_id=? AND message_id=?",
            (service.project_id, cid, mid),
        ).fetchone() if service._has_tables(conn) else None
        snapshot = (json.loads(row[0]).get("direction_discovery") or {}) if row and mid not in origins else {}
        if not snapshot.get("practice"):
            raise ConversationNotFound("这条推荐消息没有可用的对照练习")
        saved = conn.execute("SELECT value FROM sra_chat_meta WHERE key=?", (key,)).fetchone()
        state = json.loads(saved[0]) if saved else {
            "revision": 0, "exercise": snapshot["practice"], "observation": None, "scope": "",
            "candidate": None, "saved_at": None, "message_id": mid,
        }
        draft = state["candidate"]
        sid = draft["suggestion_id"] if draft else None
        proposal = conn.execute(
            "SELECT data FROM sra_chat_suggestions WHERE project_id=? AND conversation_id=? AND suggestion_id=?",
            (service.project_id, cid, sid),
        ).fetchone() if sid else None
        applied = json.loads(proposal[0]).get("applied_item_id") if proposal else None
        if update is None:
            return {**state, "applied_item_id": applied, "source_notices": _source_notices(state["exercise"])}
        if state["revision"] != update.revision:
            raise RevisionConflict("练习已在别处更新。请保留当前输入，重新打开后核对。")
        exercise = state["exercise"]
        if update.action == "save" and update.observation is not None:
            state["observation"] = _validate_observation(update.observation, exercise)
            state["saved_at"] = now()
        elif update.action == "narrow" and state["saved_at"] and update.scope and update.scope.strip():
            state["scope"] = update.scope.strip()
        elif update.action == "discard" and proposal and not applied:
            conn.execute("DELETE FROM sra_chat_suggestions WHERE suggestion_id=? AND conversation_id=?", (sid, cid))
            state["candidate"] = None
        elif update.action in {"generate", "save_candidate"} and state["saved_at"]:
            if applied:
                raise WorkspaceError("候选已正式确认，可以从研究问题记录继续讨论。")
            if update.action == "generate":
                if not state["observation"]["observation"].strip():
                    raise WorkspaceError("请先写下并保存一条自己的观察。")
                if draft:
                    return {**state, "applied_item_id": applied, "source_notices": _source_notices(exercise)}
                values = dict(exercise["candidate"])
                if state["scope"]:
                    values["materials"] += " 本轮先限定为：" + state["scope"]
                draft = {"suggestion_id": uuid4().hex, "values": values,
                         "observation": state["observation"], "scope": state["scope"]}
            elif draft and update.candidate and set(update.candidate) == {"title", *CANDIDATE_FIELDS}:
                draft["values"] = {key: value.strip() for key, value in update.candidate.items()}
            else:
                raise WorkspaceError("请先形成候选问题，再编辑草稿。")
            _store_candidate(service, conn, cid, exercise, draft, basis, bool(proposal))
            state["candidate"] = draft
        else:
            raise WorkspaceError("请先保存观察，再选择下一步。")
        state["revision"] += 1
        conn.execute("INSERT OR REPLACE INTO sra_chat_meta(key,value) VALUES (?,?)",
                     (key, json.dumps(state, ensure_ascii=False)))
        return {**state, "applied_item_id": applied, "source_notices": _source_notices(exercise)}


def _store_candidate(service, conn, cid, exercise, draft, basis, exists):
    values = draft["values"]
    if not all(values.values()) or len(values["title"]) > 200:
        raise WorkspaceError("请填写候选问题及各项说明。标题最多 200 字。")
    evidence = [
        f"{source['name']}（{source['version']}，核对 {source['checked']}）：{side['citation'] or '本栏未选引文'}。{source.get('url') or source['location']}"
        for source, side in zip(exercise["materials"], draft["observation"]["sides"])
    ]
    content = [
        *(f"{label}：{values[key]}" for key, label in CANDIDATE_FIELDS.items()),
        *(["学生收窄的范围：" + draft["scope"]] if draft["scope"] else []),
        "学生的原观察：" + draft["observation"]["observation"],
        f"练习材料版本：{exercise['id']} / {exercise['version']}", *evidence, exercise["boundary"],
    ]
    suggestion = Suggestion(kind="question", title=values["title"], content="\n\n".join(content),
                            suggestion_id=draft["suggestion_id"], based_on_revision=basis["workspace"].revision,
                            conversation_id=cid)
    if exists:
        conn.execute("UPDATE sra_chat_suggestions SET data=?,material_fingerprint=? "
                     "WHERE suggestion_id=? AND conversation_id=?",
                     (suggestion.model_dump_json(), basis["fingerprint"], draft["suggestion_id"], cid))
    else:
        service._insert_suggestion(conn, cid, suggestion.model_dump(mode="json"), None, basis["fingerprint"])
