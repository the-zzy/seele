"""
Agent FastAPI 路由
"""

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from openai import APIError, AuthenticationError, PermissionDeniedError, RateLimitError
from sqlalchemy.orm import Session

from app import models
from app.agent.client import LlmClient, get_available_models, get_planner_model, is_model_available
from app.agent.context import build_system_context
from app.agent.executor import ToolExecutor
from app.agent.schemas import ChatRequest, ChatResponse, ChatEvent
from app.agent.session import session_manager
from app.agent.tools import registry
from app.config import get_settings
from app.database import SessionLocal, get_db
from app.response import success

router = APIRouter(prefix='/agent', tags=['AI Agent'])


def _handle_llm_error(exc: APIError) -> HTTPException:
    """将 openai 异常转换为友好的 HTTP 异常"""
    if isinstance(exc, PermissionDeniedError):
        return HTTPException(status_code=403, detail=f'LLM API 权限被拒绝: {exc.body.get("error", {}).get("message", str(exc))}')
    if isinstance(exc, AuthenticationError):
        return HTTPException(status_code=401, detail='LLM API Key 无效或已过期')
    if isinstance(exc, RateLimitError):
        return HTTPException(status_code=429, detail='LLM API 速率限制，请稍后再试')
    return HTTPException(status_code=502, detail=f'LLM API 调用失败: {getattr(exc, "message", str(exc))}')


def _validate_model(model: str | None) -> str:
    """校验请求模型，返回最终使用的模型 ID"""
    settings = get_settings()
    chosen = model or settings.llm_model or settings.moonshot_model
    if not is_model_available(chosen):
        raise HTTPException(
            status_code=400,
            detail=f'未知或未配置的模型: {chosen}，可用模型请查看 GET /agent/models',
        )
    return chosen


def _make_client(model: str | None) -> LlmClient:
    """按模型创建客户端（每次请求独立，支持动态切换）"""
    return LlmClient(model=_validate_model(model))


def _ensure_api_key(client: LlmClient):
    """校验 API Key 是否已配置"""
    if not client.api_key or client.api_key.strip() == '' or client.api_key == 'dummy':
        raise HTTPException(status_code=503, detail='LLM API Key 未配置，请在 .env 中设置 DEEPSEEK_API_KEY 或 MOONSHOT_API_KEY')


def _append_session(session_id: str, messages: list[dict]):
    """在独立数据库会话中追加消息（供 SSE 生成器内部调用）"""
    db = SessionLocal()
    try:
        session_manager.append(session_id, messages, db)
    finally:
        db.close()


def _build_assistant_message(assistant_msg):
    """将 OpenAI 的 assistant message 转为 dict"""
    msg = {
        'role': 'assistant',
        'content': assistant_msg.content or '',
    }
    # Kimi Code 模型会返回 reasoning_content，二次调用时必须保留
    reasoning = getattr(assistant_msg, 'reasoning_content', None)
    if reasoning:
        msg['reasoning_content'] = reasoning
    if assistant_msg.tool_calls:
        msg['tool_calls'] = [
            {
                'id': tc.id,
                'type': tc.type,
                'function': {
                    'name': tc.function.name,
                    'arguments': tc.function.arguments,
                },
            }
            for tc in assistant_msg.tool_calls
        ]
    return msg


@router.get('/models')
def list_models():
    """获取可用模型列表（仅返回已配置 API Key 的模型）"""
    settings = get_settings()
    return success({
        'default': settings.llm_model or settings.moonshot_model,
        'models': get_available_models(),
    })


@router.post('/chat')
async def chat(req: ChatRequest, db: Session = Depends(get_db)):
    """Agent 对话接口"""
    chosen_model = _validate_model(req.model)
    planner_model = get_planner_model(chosen_model)
    planner_client = LlmClient(model=planner_model)
    _ensure_api_key(planner_client)
    temperature = req.temperature if req.temperature is not None else 1.0

    session_id = req.session_id or str(uuid.uuid4())
    history = session_manager.get(session_id, db)

    messages = [
        {'role': 'system', 'content': build_system_context(db)},
        *history,
        {'role': 'user', 'content': req.message},
    ]
    # 用户消息立即落库，保证多轮对话历史完整、刷新后可恢复
    session_manager.append(session_id, [{'role': 'user', 'content': req.message}], db)

    allowed = {'read'}
    if req.allow_write:
        allowed.add('write')
    tools = registry.get_openai_tools(allowed_categories=allowed)

    # 第一次 LLM 调用：快速模型判断是否需要工具
    try:
        response = await planner_client.chat(messages=messages, tools=tools if tools else None, temperature=temperature)
    except APIError as exc:
        raise _handle_llm_error(exc)
    choice = response.choices[0]
    assistant_msg = choice.message

    # 需要工具调用
    if assistant_msg.tool_calls:
        session_manager.append(session_id, [_build_assistant_message(assistant_msg)], db)

        executor = ToolExecutor(db, allow_write=req.allow_write)
        tool_results = await executor.run(assistant_msg.tool_calls)
        session_manager.append(session_id, tool_results, db)

        # 第二次 LLM 调用（用户选择的模型，带入工具结果）
        messages.append(_build_assistant_message(assistant_msg))
        messages.extend(tool_results)
        final_client = LlmClient(model=chosen_model)
        try:
            final_response = await final_client.chat(messages=messages, tools=None, temperature=temperature)
        except APIError as exc:
            raise _handle_llm_error(exc)
        final_content = final_response.choices[0].message.content
        session_manager.append(session_id, [{'role': 'assistant', 'content': final_content}], db)

        return ChatResponse(
            session_id=session_id,
            reply=final_content or '',
            tool_calls=[
                ChatEvent(
                    name=tc.function.name,
                    arguments=json.loads(tc.function.arguments),
                    result=next(
                        (json.loads(r['content']) for r in tool_results if r.get('tool_call_id') == tc.id),
                        None,
                    ),
                )
                for tc in assistant_msg.tool_calls
            ],
        )

    # 无需工具调用：仍用用户选择的模型生成最终回答
    final_client = LlmClient(model=chosen_model)
    try:
        final_response = await final_client.chat(messages=messages, tools=None, temperature=temperature)
    except APIError as exc:
        raise _handle_llm_error(exc)
    final_content = final_response.choices[0].message.content
    session_manager.append(session_id, [{'role': 'assistant', 'content': final_content}], db)
    return ChatResponse(
        session_id=session_id,
        reply=final_content or '',
        tool_calls=[],
    )


@router.post('/chat/stream')
async def chat_stream(req: ChatRequest):
    """Agent 对话流式接口 (SSE)

    不在路由参数中注入 db 会话，避免 SSE 长连接长时间占用连接池；
    工具执行时在 event_generator 内部独立创建并立即关闭会话。
    """
    chosen_model = _validate_model(req.model)
    planner_model = get_planner_model(chosen_model)
    planner_client = LlmClient(model=planner_model)
    _ensure_api_key(planner_client)
    temperature = req.temperature if req.temperature is not None else 1.0

    session_id = req.session_id or str(uuid.uuid4())

    # 系统上下文在请求开始时用短生命周期会话构建（含 60s 缓存，开销极小）
    db = SessionLocal()
    try:
        system_context = build_system_context(db)
        history = session_manager.get(session_id, db)
        # 用户消息立即落库，保证多轮对话历史完整、刷新后可恢复
        session_manager.append(session_id, [{'role': 'user', 'content': req.message}], db)
    finally:
        db.close()

    messages = [
        {'role': 'system', 'content': system_context},
        *history,
        {'role': 'user', 'content': req.message},
    ]

    allowed = {'read'}
    if req.allow_write:
        allowed.add('write')
    tools = registry.get_openai_tools(allowed_categories=allowed)

    async def event_generator():
        # 立即通知前端连接成功，AI 开始思考
        yield f"event: thinking\ndata: {json.dumps({'message': '正在分析问题...'}, ensure_ascii=False)}\n\n"
        try:
            # 第一次 LLM 调用（非流式，快速模型判断是否需要工具）
            response = await planner_client.chat(messages=messages, tools=tools if tools else None, temperature=temperature)
            if not response.choices:
                yield f"event: error\ndata: {json.dumps({'message': 'LLM 返回空响应'}, ensure_ascii=False)}\n\n"
                return
            choice = response.choices[0]
            assistant_msg = choice.message

            if assistant_msg.tool_calls:
                _append_session(session_id, [_build_assistant_message(assistant_msg)])

                # 通知前端工具开始执行
                for tc in assistant_msg.tool_calls:
                    yield f"event: tool_start\ndata: {json.dumps({'name': tc.function.name, 'arguments': json.loads(tc.function.arguments)}, ensure_ascii=False)}\n\n"

                db = SessionLocal()
                try:
                    executor = ToolExecutor(db, allow_write=req.allow_write)
                    tool_results = await executor.run(assistant_msg.tool_calls)
                finally:
                    db.close()
                _append_session(session_id, tool_results)

                # 通知前端工具执行完成
                for tc in assistant_msg.tool_calls:
                    result = next(
                        (json.loads(r['content']) for r in tool_results if r.get('tool_call_id') == tc.id),
                        None,
                    )
                    yield f"event: tool_end\ndata: {json.dumps({'name': tc.function.name, 'result': result}, ensure_ascii=False)}\n\n"

                # 第二次 LLM 调用（用户选择的模型，流式输出）
                messages.append(_build_assistant_message(assistant_msg))
                messages.extend(tool_results)
                final_client = LlmClient(model=chosen_model)
                stream_response = await final_client.chat(messages=messages, tools=None, stream=True, temperature=temperature)

                full_content = ''
                async for chunk in stream_response:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta.content or ''
                    if delta:
                        full_content += delta
                        yield f"event: content\ndata: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"

                _append_session(session_id, [{'role': 'assistant', 'content': full_content}])

                tool_calls_meta = [
                    ChatEvent(
                        name=tc.function.name,
                        arguments=json.loads(tc.function.arguments),
                        result=next(
                            (json.loads(r['content']) for r in tool_results if r.get('tool_call_id') == tc.id),
                            None,
                        ),
                    )
                    for tc in assistant_msg.tool_calls
                ]
                yield f"event: done\ndata: {json.dumps({'session_id': session_id, 'reply': full_content, 'tool_calls': [tc.model_dump() for tc in tool_calls_meta]}, ensure_ascii=False)}\n\n"
            else:
                # 无需工具，直接流式返回（用户选择的模型）
                final_client = LlmClient(model=chosen_model)
                stream_response = await final_client.chat(messages=messages, tools=None, stream=True, temperature=temperature)
                full_content = ''
                async for chunk in stream_response:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta.content or ''
                    if delta:
                        full_content += delta
                        yield f"event: content\ndata: {json.dumps({'delta': delta}, ensure_ascii=False)}\n\n"

                _append_session(session_id, [{'role': 'assistant', 'content': full_content}])
                yield f"event: done\ndata: {json.dumps({'session_id': session_id, 'reply': full_content, 'tool_calls': []}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'message': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_generator(), media_type='text/event-stream')


@router.get('/session/{session_id}/messages')
def get_session_messages(session_id: str, db: Session = Depends(get_db)):
    """获取会话历史（前端刷新后恢复聊天记录）"""
    rows = (
        db.query(models.AgentMessage)
        .filter(models.AgentMessage.session_id == session_id)
        .order_by(models.AgentMessage.id.asc())
        .all()
    )

    # 先收集工具执行结果，回填到 assistant 消息的 tool_calls
    tool_results: dict[str, dict] = {}
    for row in rows:
        try:
            payload = json.loads(row.content or '{}')
        except (ValueError, TypeError):
            continue
        if payload.get('role') == 'tool' and payload.get('tool_call_id'):
            try:
                tool_results[payload['tool_call_id']] = json.loads(payload.get('content') or '{}')
            except (ValueError, TypeError):
                tool_results[payload['tool_call_id']] = payload.get('content')

    items = []
    for row in rows:
        try:
            payload = json.loads(row.content or '{}')
        except (ValueError, TypeError):
            continue
        role = payload.get('role', row.role)
        if role == 'tool':
            # 工具结果已随 assistant 消息的 tool_calls 展示，跳过独立行
            continue

        tool_calls = []
        for tc in payload.get('tool_calls') or []:
            fn = tc.get('function', {})
            try:
                arguments = json.loads(fn.get('arguments') or '{}')
            except (ValueError, TypeError):
                arguments = fn.get('arguments') or {}
            tool_calls.append({
                'name': fn.get('name'),
                'arguments': arguments,
                'result': tool_results.get(tc.get('id')),
                'loading': False,
            })

        items.append({
            'role': role,
            'content': payload.get('content', ''),
            'tool_calls': tool_calls,
            'time': str(row.created_at) if row.created_at else None,
        })

    return success(items)


@router.delete('/session/{session_id}')
async def clear_session(session_id: str, db: Session = Depends(get_db)):
    """清除会话（数据库持久化，删除会话与全部消息）"""
    session_manager.clear(session_id, db)
    return success(message='会话已清除')
