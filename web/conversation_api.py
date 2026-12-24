"""Versioned project conversations; no research execution or layout changes."""

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from core.research_scope import normalize_public_domain
from core.research_tasks.detect import classify_search_request
from core.research_tasks.service import TaskConflict as _TaskConflict
from core.research_tasks.service import TaskError as _TaskError
from core.research_tasks.service import TaskNotFound as _TaskNotFound
from core.workspace.paper_reading import PaperReadingTargetError, single_paper_target
from core.workspace.service import WorkspaceError, RevisionConflict
from core.workspace.direction_practice import PracticeUpdate, practice_state
from core.workspace.direction_sources import (
    DirectionDecision, Selection, identity_details, identity_for, save_selection, sources,
)
from core.workspace.conversations import (
    ConversationService,
    ConversationNotFound,
    ConversationStorageError,
)
from core.workspace.conversation_schema import (
    ConversationCreate,
    ConversationPatch,
    ConversationSend,
    ConversationRetry,
    ConversationRestart,
    ConversationApply,
)


def result_response(result):
    status = result["status"]
    code = (
        202
        if status in ("processing", "search_started")
        else 200 if status == "completed" else result.get("error_code") or 409
    )
    return JSONResponse(
        status_code=code,
        content={
            **result,
            **(
                {"detail": result.get("error") or "请求未完成，请明确重试"}
                if code >= 400
                else {}
            ),
        },
    )


def build_conversation_router(config, require_project, generator, task_starter=None,
                             billing_meter=None):
    # Parent router already supplies /api/projects.
    router = APIRouter(tags=["project-conversations"])

    def service(project_id):
        project = require_project(project_id)
        return (
            ConversationService(project_id, config.paths.project_db(project_id),
                                billing_meter=billing_meter(project_id) if billing_meter else None),
            project,
        )

    def fail(exc):
        from core.workspace.conversation_moves import ConversationMoved
        if isinstance(exc,ConversationMoved):
            from web.conversation_move_api import moved_error
            moved_error(exc,config.paths,require_project)
        if isinstance(exc, PaperReadingTargetError):
            raise HTTPException(422, detail={"code": "paper_reading_target", "message": str(exc)}) from exc
        raise HTTPException(
            status_code=(
                503
                if isinstance(exc, (ConversationStorageError, _TaskError))
                else (
                    404
                    if isinstance(exc, (ConversationNotFound, _TaskNotFound))
                    else (
                        409
                        if isinstance(exc, (RevisionConflict, _TaskConflict))
                        else 422
                    )
                )
            ),
            detail=str(exc),
        ) from exc

    @router.get("/{project_id}/call-audit")
    def call_audit(project_id: str, operation_id: str | None = Query(None,max_length=400),
                   limit: int = Query(30,ge=1,le=100), offset: int = Query(0,ge=0,le=1000000)):
        s,_ = service(project_id)
        from core.invocation_audit import read_audit
        try:
            return read_audit(s.db_path,project_id,operation_id=operation_id,limit=limit,offset=offset)
        except FileNotFoundError as exc:
            raise HTTPException(404,detail="项目数据库不存在，未创建替代数据库") from exc

    @router.get("/{project_id}/conversations")
    def list_conversations(
        project_id: str,
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
    ):
        s, _ = service(project_id)
        try:
            return s.list(limit, offset)
        except WorkspaceError as exc:
            fail(exc)

    @router.post("/{project_id}/conversations")
    def create_conversation(project_id: str, request: ConversationCreate):
        s, _ = service(project_id)
        try:
            return {"conversation": s.create(request), "request_id": request.request_id}
        except WorkspaceError as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}")
    def get_conversation(project_id: str, conversation_id: str):
        s, _ = service(project_id)
        try:
            return {"conversation": s.get(conversation_id)}
        except WorkspaceError as exc:
            fail(exc)

    @router.patch("/{project_id}/conversations/{conversation_id}")
    def patch_conversation(
        project_id: str, conversation_id: str, request: ConversationPatch
    ):
        s, _ = service(project_id)
        try:
            return {"conversation": s.patch(conversation_id, request)}
        except WorkspaceError as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/research-route")
    def research_route(project_id: str, conversation_id: str):
        s, project = service(project_id)
        try:
            return s.research_route(conversation_id, project.topic)
        except WorkspaceError as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/messages")
    def messages(
        project_id: str,
        conversation_id: str,
        limit: int = Query(30, ge=1, le=100),
        after: int = Query(0, ge=0, le=9223372036854775807),
        before: int | None = Query(None, ge=1, le=9223372036854775807),
        tail: bool = False,
    ):
        s, _ = service(project_id)
        try:
            return s.messages(conversation_id, limit, after, before=before, tail=tail)
        except WorkspaceError as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/suggestions")
    def suggestions(
        project_id: str,
        conversation_id: str,
        limit: int = Query(30, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1000000),
        recent: bool = False,
    ):
        s, _ = service(project_id)
        try:
            rows = s.suggestions(
                conversation_id, limit=limit + 1, offset=offset, recent=recent
            )
            return {
                "suggestions": rows[:limit],
                "next_offset": offset + limit if len(rows) > limit else None,
            }
        except WorkspaceError as exc:
            fail(exc)

    @router.post("/{project_id}/conversations/{conversation_id}/messages")
    def send(project_id: str, conversation_id: str, request: ConversationSend):
        s, project = service(project_id)
        try:
            if request.recovery_of is not None:
                raise WorkspaceError("恢复请求须使用服务端的新一轮入口")
            from core.workspace.teaching import teaching_identity, TeachingService

            if teaching_identity(s):
                if request.passage or request.reading_guide:
                    raise WorkspaceError("教学案例暂未开放论文伴读与选段处理。")
                return result_response(
                    TeachingService(s).free(conversation_id, request)
                )
            normalize_public_domain(project.domain)
            from core.workspace.direction_discovery import intent as direction_intent
            from core.workspace.plans import requested

            if (
                task_starter is not None
                and direction_intent(request.content) is None
                and request.direction_source is None
                and request.catalog_selection is None
                and request.author_selection is None
                and not (request.passage or request.reading_guide or request.full_reading)
                and requested(request.content, request.plan_request) is None
            ):
                # 只识别明确的检索授权；普通问答、阅读材料、页面操作照常走讨论。
                intent = classify_search_request(request.content)
                if intent.is_search and not single_paper_target(
                    s.shared.store.list_papers(), request.selected_paper_ids, request.content
                ):
                    return result_response(
                        task_starter(project, conversation_id, request, intent)
                    )
            return result_response(
                s.send(conversation_id, request, project.topic, generator(project), search_available=task_starter is not None)
            )
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/messages/{message_id}/practice")
    def get_practice(project_id: str, conversation_id: str, message_id: str):
        s, _ = service(project_id)
        try:
            return practice_state(s, conversation_id, message_id)
        except WorkspaceError as exc:
            fail(exc)

    @router.put("/{project_id}/conversations/{conversation_id}/messages/{message_id}/practice")
    def update_practice(project_id: str, conversation_id: str, message_id: str, update: PracticeUpdate):
        s, _ = service(project_id)
        try:
            return practice_state(s, conversation_id, message_id, update)
        except WorkspaceError as exc:
            fail(exc)

    message_route = "/{project_id}/conversations/{conversation_id}/messages/{message_id}"
    evidence_route = message_route + "/directions/{candidate_id}/identity"

    @router.get(message_route + "/sources")
    def get_direction_sources(project_id: str, conversation_id: str, message_id: str):
        s, _ = service(project_id)
        try:
            return sources(s, conversation_id, message_id)
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.put(message_route + "/sources")
    def store_direction_sources(project_id: str, conversation_id: str, message_id: str, body: Selection):
        s, _ = service(project_id)
        try:
            return save_selection(s, conversation_id, message_id, body)
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.get(evidence_route)
    def get_direction_identity(project_id: str, conversation_id: str, message_id: str, candidate_id: str,
                               year: int | None = Query(None, ge=1900, le=2200),
                               ccf_version: str | None = None, scie_version: str | None = None,
                               jcr_version: str | None = None, cas_version: str | None = None):
        s, _ = service(project_id)
        try:
            identity = identity_for(s, conversation_id, message_id, candidate_id)
            return identity_details(identity, year=year, ccf_version=ccf_version,
                                    journal_versions={"SCIE": scie_version, "JCR_JIF": jcr_version,
                                                      "CAS": cas_version})
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.put(evidence_route)
    def set_direction_identity(project_id: str, conversation_id: str, message_id: str, candidate_id: str,
                               body: DirectionDecision):
        s, _ = service(project_id)
        try:
            identity = identity_for(s, conversation_id, message_id, candidate_id, binding=body.binding)
            identity.decide(body)
            return identity_details(identity)
        except WorkspaceError as exc:
            fail(exc)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post(evidence_route + "/query", status_code=202)
    def verify_direction_identity(project_id: str, conversation_id: str, message_id: str, candidate_id: str):
        from core.workspace.paper_identity import submit_query
        s, _ = service(project_id)
        try:
            identity = identity_for(s, conversation_id, message_id, candidate_id)
            submit_query(identity)
            return {"revision": identity.read()["revision"], "message": "已提交书目核验"}
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.post("/{project_id}/conversations/{conversation_id}/messages/{message_id}/directions/{candidate_id}/save")
    def save_direction_paper(project_id: str, conversation_id: str, message_id: str, candidate_id: str):
        s, _ = service(project_id)
        try:
            return s.save_direction_paper(conversation_id, message_id, candidate_id)
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.post("/{project_id}/conversations/{conversation_id}/messages/{message_id}/challenges/{object_id}/{action}")
    def direction_challenge(project_id: str, conversation_id: str, message_id: str, object_id: str, action: str):
        if action not in {"save", "refresh"}:
            raise HTTPException(404, "榜题操作不存在")
        s, _ = service(project_id)
        try:
            return s.act_on_direction_challenge(conversation_id, message_id, object_id, action)
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/requests/{request_id}")
    def request_state(project_id: str, conversation_id: str, request_id: str):
        s, _ = service(project_id)
        try:
            return s.request_view(conversation_id, request_id)
        except WorkspaceError as exc:
            fail(exc)

    @router.post("/{project_id}/conversations/{conversation_id}/requests/{request_id}/cancel-passage")
    def cancel_passage(project_id: str, conversation_id: str, request_id: str):
        s, _ = service(project_id)
        try:
            return s.cancel_passage(conversation_id, request_id)
        except WorkspaceError as exc:
            fail(exc)

    @router.post(
        "/{project_id}/conversations/{conversation_id}/requests/{request_id}/retry"
    )
    def retry(
        project_id: str,
        conversation_id: str,
        request_id: str,
        request: ConversationRetry = ConversationRetry(),
    ):
        s, project = service(project_id)
        try:
            normalize_public_domain(project.domain)
            return result_response(
                s.retry(
                    conversation_id,
                    request_id,
                    project.topic,
                    generator(project),
                    request.expected_revision,
                    request.wait_for_completion,
                    search_available=task_starter is not None,
                )
            )
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.post(
        "/{project_id}/conversations/{conversation_id}/requests/{request_id}/restart"
    )
    def restart(project_id: str, conversation_id: str, request_id: str,
                request: ConversationRestart):
        s, project = service(project_id)
        try:
            normalize_public_domain(project.domain)
            return result_response(s.restart(
                conversation_id, request_id, project.topic, generator(project),
                acknowledge_model_cost=request.acknowledge_model_cost,
                wait_for_completion=request.wait_for_completion,
                search_available=task_starter is not None,
            ))
        except (WorkspaceError, ValueError) as exc:
            fail(exc)

    @router.post(
        "/{project_id}/conversations/{conversation_id}/suggestions/{suggestion_id}/apply"
    )
    def apply(
        project_id: str,
        conversation_id: str,
        suggestion_id: str,
        request: ConversationApply = ConversationApply(),
    ):
        s, _ = service(project_id)
        try:
            return s.apply(conversation_id, suggestion_id, request.expected_revision)
        except WorkspaceError as exc:
            fail(exc)

    @router.post(
        "/{project_id}/conversations/{conversation_id}/messages/{message_id}/actions/{action_id}"
    )
    def guidance_action(
        project_id: str,
        conversation_id: str,
        message_id: str,
        action_id: str,
        request: ConversationApply = ConversationApply(),
    ):
        s, _ = service(project_id)
        try:
            return s.perform_action(
                conversation_id, message_id, action_id, request.expected_revision
            )
        except WorkspaceError as exc:
            fail(exc)

    @router.get("/{project_id}/conversations/{conversation_id}/guidance-actions")
    def guidance_actions(
        project_id: str,
        conversation_id: str,
        message_ids: str = Query(..., min_length=1, max_length=10000),
    ):
        s, _ = service(project_id)
        try:
            return s.guidance_actions(conversation_id, message_ids.split(","))
        except WorkspaceError as exc:
            fail(exc)

    return router
