"""HTTP-адаптер единого Assessment. Владение определяется только сессией."""
import logging
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from Api import database
from Api.assessment import runtime, storage as db, incidents, problems, recovery, retirement
from Api.org_access import has_superadmin_access
from Api.assessment.validation import require

router=APIRouter(prefix='/users/assessment')
logger = logging.getLogger(__name__)

class Command(BaseModel):
    request_id: str=Field(min_length=1,max_length=160)
    kind: Literal['start','next','turn','submit','finish','retry','skip']
    expected_position: int=Field(ge=0)
    situation_id: UUID | None=None
    expected_revision: int | None=None
    turn_id: UUID | None=None
    text: str=Field(default='',max_length=100000)
    recipients: list[str] | None=Field(default=None,max_length=100)
    work_id: UUID | None=None
    action_id: UUID | None=None
    failure_version: int | None=Field(default=None,gt=0,strict=True)
    draft_version: int | None=Field(default=None,ge=0,strict=True)
    draft_edit_id: UUID | None=None
    draft_predecessor_id: UUID | None=None
    expected_state: str | None=None
    confirmation: Literal['answer','empty','skip','finish'] | None=None


class CommandWithdrawal(BaseModel):
    request_id: str = Field(min_length=1, max_length=160)


class OperatorRetry(BaseModel):
    problem_reference: str=Field(pattern=r'^P4K-[0-9A-F]{24}$')
    request_id: str=Field(min_length=1,max_length=160)
    work_id: UUID
    situation_id: UUID
    action_id: UUID | None=None
    failure_version: int=Field(gt=0,strict=True)

class RecipientChoices(BaseModel):
    turn: list[str] = Field(max_length=100)
    submit: list[str] = Field(max_length=100)


class Draft(BaseModel):
    expected_version: int=Field(ge=0)
    expected_revision: int | None=Field(default=None,ge=0,strict=True)
    edit_id: UUID | None=None
    text: str=Field(max_length=100000)
    recipients: list[str]=Field(default_factory=list,max_length=100)
    recipient_choices: RecipientChoices | None=None

class Problem(BaseModel):
    cause_key: str=Field(min_length=1,max_length=160)
    requirement: str=Field(min_length=1,max_length=10000)
    premise: str=Field(min_length=1,max_length=10000)
    consequence: str=Field(min_length=1,max_length=10000)
    sources_checked: list[str]=Field(min_length=1,max_length=100)
    history_ids: list[UUID]=Field(min_length=1,max_length=100)


def owner(request):
    from Api.routes import SESSION_COOKIE_NAME, web_session_service
    token=request.cookies.get(SESSION_COOKIE_NAME)
    user=web_session_service.get_user_by_token(token) if token else None
    if user is None:raise HTTPException(401,detail='Сессия не найдена. Войдите заново.')
    return user


def invoke(request,identity,operation,*args,**kwargs):
    user=owner(request)
    try:
        with database.get_connection() as c:
            closed=False
            scope = incidents.assessment_scope(c,identity,owner=int(user.id))
            if not scope:
                raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
            if scope.get("is_withdrawn") and (operation is not runtime.read or scope["status"] != "collection_closed"):
                raise ValueError(retirement.ERROR)
            command = args[1].get('kind') if operation is runtime.command else None
            stage = ('transition' if command in {'start','next'} else 'closure' if command in {'submit','skip','finish'}
                     else 'prepare' if operation is runtime.prepare else 'clock' if operation is runtime.read else None)
            operation_id = f"http:{scope['position']}" if scope else 'http'
            try:
                with c.transaction():
                    try:result=operation(c,identity,int(user.id),*args,**kwargs)
                    except runtime.CollectionClosed as exc:result=exc.result;closed=True
            except PermissionError:
                raise
            except (ValueError, KeyError, OSError) as exc:
                code = str(exc)
                if stage and scope and scope['status']!='awaiting_profile' and (not isinstance(exc,ValueError) or code in {
                    'ASSESSMENT_PLAN_NOT_READY_OR_CHANGED','ASSESSMENT_CASE_CHECKSUM_MISMATCH',
                    'ASSESSMENT_PROFILE_CHECKSUM_MISMATCH','ASSESSMENT_PROMPT_PACKAGE_INVALID',
                    'ASSESSMENT_PROMPT_CHECKSUM_MISMATCH','ASSESSMENT_PROMPT_PACKAGE_INCOMPLETE',
                    'ASSESSMENT_UNKNOWN_MATERIAL','ASSESSMENT_UNPRESENTED_CASE_CANNOT_CLOSE',
                }):
                    incidents.transition(c,scope,stage,operation_id,'failed',code=code)
                    closed = False
                    failure = JSONResponse(status_code=409,content={'detail':'ASSESSMENT_STAGE_BLOCKED'})
                else:
                    if isinstance(exc,ValueError):
                        raise
                    raise ValueError('ASSESSMENT_STAGE_BLOCKED') from exc
            else:
                failure = None
                if stage and not closed:
                    incidents.transition(c,scope,stage,operation_id,'resolved')
        if failure is not None:
            return failure
        if closed:
            return JSONResponse(status_code=409,content={'detail':'ASSESSMENT_COLLECTION_CLOSED','runtime':result},
                headers={'Cache-Control': 'private, no-store'} if 'final_situation' in result else None)
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
        return result
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except (ValueError,TypeError) as exc:raise HTTPException(409,detail=str(exc)) from exc

@router.get('/{assessment_id}/research-export')
def download_research_export(assessment_id: UUID, request: Request):
    from Api.assessment import research_export

    user = owner(request)
    try:
        with database.get_connection() as c:
            data = research_export.build(c, assessment_id, int(user.id))
    except PermissionError as exc:
        raise HTTPException(404, detail='ASSESSMENT_NOT_AVAILABLE') from exc
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return Response(research_export.archive(data), media_type='application/zip',
        headers={'Content-Disposition': 'attachment; filename=assessment-research.zip',
                 'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.get('/{assessment_id}/runtime')
def read(assessment_id: UUID, request: Request, response: Response):
    result = invoke(request, assessment_id, runtime.read)
    if isinstance(result, dict) and 'final_situation' in result:
        response.headers['Cache-Control'] = 'private, no-store'
    return result

@router.get('/{assessment_id}/problems')
def list_owned_problems(assessment_id:UUID,request:Request):
    user=owner(request)
    with database.get_connection() as c:
        if not incidents.assessment_scope(c,assessment_id,owner=int(user.id)):
            raise HTTPException(404,detail='ASSESSMENT_NOT_AVAILABLE')
        return {'items':incidents.list_active(c,assessment_id=assessment_id)}


@router.post('/{assessment_id}/runtime/prepare')
def prepare(assessment_id:UUID,request:Request):return invoke(request,assessment_id,runtime.prepare)


@router.get('/{assessment_id}/runtime/receipt')
def read_receipt(assessment_id: UUID, request: Request, request_id: str = Query(min_length=1, max_length=160)):
    user = owner(request)
    headers = {'Cache-Control': 'no-store'}
    with database.get_connection() as c:
        receipt = db.participant_receipt(c, assessment_id, int(user.id), request_id)
    if receipt is None:
        raise HTTPException(404, detail='ASSESSMENT_NOT_AVAILABLE', headers=headers)
    return JSONResponse({'request_id': request_id, **receipt}, headers=headers)


@router.post('/{assessment_id}/runtime/receipt/withdraw')
def withdraw_receipt(assessment_id: UUID, payload: CommandWithdrawal, request: Request):
    user = owner(request)
    headers = {'Cache-Control': 'no-store'}
    try:
        with database.get_connection() as c:
            receipt = runtime.withdraw_command(c, assessment_id, int(user.id), payload.request_id)
    except PermissionError as exc:
        raise HTTPException(404, detail=str(exc), headers=headers) from exc
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc), headers=headers) from exc
    return JSONResponse({'request_id': payload.request_id, **receipt}, headers=headers)


@router.post('/{assessment_id}/runtime/commands')
def command(assessment_id:UUID,payload:Command,request:Request):
    if payload.kind == 'retry':
        value = payload.model_dump(mode='json', exclude={'request_id','draft_version','draft_edit_id'}, exclude_none=True)
        return invoke_recovery(request, assessment_id, payload.request_id, value)
    excluded = {'request_id','work_id','action_id','failure_version'}
    if payload.kind not in {'turn','submit','skip','finish'}:
        excluded.update(('draft_version','draft_edit_id'))
    value=payload.model_dump(mode='json',exclude=excluded,exclude_none=True)
    return invoke(request,assessment_id,runtime.command,payload.request_id,value,
                  text_provided='text' in payload.model_fields_set)


def invoke_recovery(request, assessment_id, request_id, value, *, problem_reference=None, path_work_id=None):
    user = owner(request)
    try:
        with database.get_connection() as c:
            with c.transaction():
                if problem_reference is not None:
                    from Api.routes import ADMIN_EMAIL

                    recovery.lock_purge(c)
                    if (str(user.email or '').strip().lower() != ADMIN_EMAIL.lower()
                            and not has_superadmin_access(c, user)):
                        raise HTTPException(403, detail='Superadmin access required')
                if problem_reference is None and not incidents.assessment_scope(c, assessment_id, owner=int(user.id)):
                    raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
                result = recovery.retry(c, assessment_id, int(user.id), request_id, value,
                                        problem_reference=problem_reference, path_work_id=path_work_id)
    except recovery.Conflict as exc:
        return JSONResponse(status_code=409, content={'detail': str(exc), **exc.state})
    except PermissionError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except ValueError as exc:
        if str(exc) != 'ASSESSMENT_PLAN_NOT_READY_OR_CHANGED':
            raise
        raise HTTPException(409, detail=str(exc)) from exc

    from Api.assessment.worker import dispatcher

    try:
        dispatcher.notify()
    except Exception:
        # Квитанция подтверждает запись в очереди. Воркер также опрашивает её сам.
        logger.exception('Assessment recovery dispatcher notification failed')
        dispatcher.wake.set()
    return result


@router.post('/{assessment_id}/work/{work_id}/retry')
def retry_work(assessment_id: UUID, work_id: UUID, payload: OperatorRetry, request: Request):
    value = payload.model_dump(mode='json', exclude={'request_id', 'problem_reference'}, exclude_none=True)
    return invoke_recovery(request, assessment_id, payload.request_id, value,
                           problem_reference=payload.problem_reference, path_work_id=work_id)

@router.put('/{assessment_id}/runtime/{situation_id}/draft')
def draft(assessment_id:UUID,situation_id:UUID,payload:Draft,request:Request):
    return invoke(request,assessment_id,runtime.draft,situation_id,value=payload.model_dump(mode='json',exclude_none=True))

@router.post('/{assessment_id}/runtime/{situation_id}/problems',status_code=201)
def register_problem(assessment_id:UUID,situation_id:UUID,payload:Problem,request:Request):
    from Api.routes import _require_superadmin
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            row=db.assessment(c,assessment_id)
            situation=c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s AND assessment_id=%s',
                                (situation_id,assessment_id)).fetchone()
            require(situation is not None,'ASSESSMENT_CASE_NOT_FOUND')
            history={x['id']:x for x in db.history(c,situation_id)}
            require(all(str(x) in history for x in payload.history_ids),'AS_PROBLEM_HISTORY_NOT_FOUND')
            finding=payload.model_dump(mode='json',exclude={'history_ids'})
            finding.update(kind='technical_defect',evidence=[history[str(x)] for x in payload.history_ids])
            problems.record(c,row,dict(situation),finding,phase='superadmin',at=db.now(c),
                            turn_id=str(payload.history_ids[-1]),outcome='reported_after_close' if situation['state']=='closed' else 'reported')
            problems.reconcile(c)
        return {'recorded':True,'situation_id':str(situation_id),'cause_key':payload.cause_key}
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc

@router.get('/{assessment_id}/review')
def review_assessment(assessment_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            row=db.assessment(c,assessment_id)
            situations=c.execute('''SELECT situation_id,position,case_id,case_version,state,presented_at,closed_at,
                close_reason,final_checksum,input_json->'passport' AS passport,admission_json
                FROM assessment_situations WHERE assessment_id=%s ORDER BY position''',(assessment_id,)).fetchall()
            return db.encoded({'assessment_id':assessment_id,'assignment_id':row['assignment_id'],'state':row['status'],
                'situations':[{**dict(x),'history':db.history(c,x['situation_id'])} for x in situations]})
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc

@router.get('/{assessment_id}/m6')
def read_m6(assessment_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    from Api.assessment import m6
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            return m6.collection(c,assessment_id)
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc

@router.post('/{assessment_id}/m6/{work_id}/retry')
def retry_m6(assessment_id:UUID,work_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    from Api.assessment import m6
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            result=m6.retry(c,assessment_id,work_id)
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
        return result
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc


@router.get('/{assessment_id}/report/receipts')
def report_receipts(assessment_id: UUID, request: Request):
    from Api.routes import _require_superadmin
    from Api.assessment import report
    user = owner(request)
    with database.get_connection() as c:
        _require_superadmin(c, user)
        return {'receipts': report.transport_receipts(c, assessment_id)}


@router.post('/{assessment_id}/report/retry')
def retry_report(assessment_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    from Api.assessment import report
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            result=report.retry(c,assessment_id)
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
        return result
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc


@router.post('/{assessment_id}/total/retry')
def retry_total(assessment_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    from Api.assessment import total
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            result=total.retry(c,assessment_id)
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
        return result
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc


@router.post('/{assessment_id}/m6/{work_id}/revalidate')
def revalidate_m6(assessment_id:UUID,work_id:UUID,request:Request):
    from Api.routes import _require_superadmin
    from Api.assessment import m6
    user=owner(request)
    try:
        with database.get_connection() as c:
            _require_superadmin(c,user)
            result=m6.retry(c,assessment_id,work_id,revalidate=True)
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
        return result
    except PermissionError as exc:raise HTTPException(404,detail=str(exc)) from exc
    except ValueError as exc:raise HTTPException(409,detail=str(exc)) from exc
