"""Route explicit literal appends through OpenClaw's existing wecom-cli tool."""

import json
import os
import re
import time
from uuid import uuid4

from starlette.responses import JSONResponse


MODEL = "wecom-qwen"
TOOL = "wecom-cli"
CALL_PREFIX = "callwecomappend"
DOC_URL = r"https://doc\.weixin\.qq\.com/doc/(?P<docid>[A-Za-z0-9_-]+)(?:\?[^\s<>「」]+)?"
SHARE = re.compile(rf"(?:【企业微信文档】[^\n]*?\s+)?{DOC_URL}")
POLITE = r"(?:(?:请|帮我|麻烦你?)\s*)*"
APPEND = r"(?:追加(?:内容)?|添加(?:内容)?|加(?:上|入)?|补充内容)"
SEPARATOR = r"\s*(?:[，,:：]\s*|\s+|一句[：:]?\s*|(?=[「“]))"
LITERAL_APPEND = re.compile(
    rf"{POLITE}(?:(?:给|向|往|在)(?:这份|该|我的)?(?:企微|企业微信)?(?:在线)?文档(?:中|里|末尾)?\s*{APPEND}"
    rf"|{APPEND}(?:到)?(?:这份|该|我的)?(?:企微|企业微信)?(?:在线)?文档(?:中|里|末尾)?)"
    rf"{SEPARATOR}(?P<content>[\s\S]+)"
)
LINK_APPEND = re.compile(
    rf"{POLITE}(?:给|向|往|在)\s*{DOC_URL}\s*(?:的)?(?:文档)?(?:中|里|末尾)?\s*{APPEND}"
    rf"{SEPARATOR}(?P<content>[\s\S]+)"
)
LINK_REQUEST = re.compile(r"(?:请|麻烦|需要).{0,24}(?:文档.{0,8}(?:链接|ID)|链接或文档)", re.I | re.S)
CONTINUATION = re.compile(
    r"(?:是的[，, ]*)?(?:请)?(?:更新|追加|添加)(?:内容)?[。！!]?"
    r"|(?:你[^。？！\n]{0,20}文档链接|文档链接[^。？！\n]{0,20})吗[？?]?"
)
STATUS = re.compile(r"(?:刚才)?(?:操作|追加|写入|修改|更新)(?:文档)?(?:已经|有)?成功了吗[？?]?")
METADATA = re.compile(
    r"\A(?:Conversation info|Sender)(?: \(untrusted metadata\):|: ⟦openclaw:ctx⟧)"
    r"\s*\n```json\n[\s\S]*?\n```\s*",
    re.I,
)
ENVELOPE = re.compile(r"\A\[(?:[A-Z][a-z]{2} )?\d{4}-\d{2}-\d{2} [^\]\n]{1,32}\]\s*")
RUNTIME_SUFFIX = re.compile(r"\n\nRuntime: name=[^\n]* \| agent=wecom-weekly \| session=agent:wecom-weekly:[^\n]*\Z")
RUNTIME_CONTEXT = re.compile(r"\AOpenClaw runtime context:\n[\s\S]*\nEnd OpenClaw runtime context\.\Z")
NO_RECEIPT = "企微没有返回写入成功回执，无法确认是否追加。请先查看文档，避免重复追加。"


def message_text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in content
    ):
        return "\n".join(part["text"] for part in content)
    return ""


def user_text(message):
    if message.get("role") != "user":
        return ""
    text = message_text(message).strip()
    # OpenClaw may prepend channel metadata blocks to the original user text.
    for _ in range(3):
        text = ENVELOPE.sub("", METADATA.sub("", text, count=1), count=1)
    return RUNTIME_SUFFIX.sub("", text, count=1).strip()


def literal_content(match):
    text = match["content"].strip()
    if text and (text[0], text[-1]) in {("「", "」"), ("『", "』"), ("“", "”"), ('"', '"')}:
        return text[1:-1]
    return text


def pending_append(messages):
    if not messages or messages[-1].get("role") != "assistant":
        return None
    if not LINK_REQUEST.search(message_text(messages[-1])):
        return None
    for message in reversed(messages[-10:]):
        role = message.get("role")
        if role == "tool" or message.get("tool_calls"):
            return None
        if role == "user":
            text = user_text(message)
            match = LITERAL_APPEND.fullmatch(text)
            if match:
                return literal_content(match)
            if not CONTINUATION.fullmatch(text):
                return None
        elif role != "assistant":
            return None
    return None


def append_request(messages):
    text = user_text(messages[-1])
    if match := LINK_APPEND.fullmatch(text):
        return match["docid"], literal_content(match)
    if share := SHARE.fullmatch(text):
        if content := pending_append(messages[:-1]):
            return share["docid"], content
        return None
    if match := LITERAL_APPEND.fullmatch(text):
        if len(messages) >= 3 and messages[-2].get("role") == "assistant":
            if share := SHARE.fullmatch(user_text(messages[-3])):
                return share["docid"], literal_content(match)
        return "", literal_content(match)
    return None


def append_receipt(message):
    call_id = message.get("tool_call_id")
    if (message.get("role") != "tool" or not isinstance(call_id, str)
            or not call_id.replace("_", "").startswith(CALL_PREFIX)):
        return None
    try:
        result = json.loads(message_text(message))
    except ValueError:
        return NO_RECEIPT
    if isinstance(result, dict):
        errcode = result.get("errcode")
        if result.get("appended") is True or (type(errcode) is int and errcode == 0):
            return "已追加到文档末尾，企微已确认写入。"
    return NO_RECEIPT


def completion(*, model, content=None, tool_call=None):
    message = {"role": "assistant", "content": content}
    if tool_call:
        message["tool_calls"] = [tool_call]
    return {
        "id": f"chatcmpl-{uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": "tool_calls" if tool_call else "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def document_completion(payload, *, model=MODEL):
    if not isinstance(payload, dict) or payload.get("model") != model or payload.get("stream"):
        return None
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return None
    messages = [message for message in messages if not (
        message.get("role") == "user" and RUNTIME_CONTEXT.fullmatch(message_text(message).strip())
    )]
    if not messages:
        return None
    latest = messages[-1]
    if receipt := append_receipt(latest):
        return completion(model=model, content=receipt)
    if STATUS.fullmatch(user_text(latest)):
        for index in range(len(messages) - 2, -1, -1):
            if receipt := append_receipt(messages[index]):
                return completion(model=model, content=receipt)
            if messages[index].get("role") == "user":
                if append_request(messages[:index + 1]):
                    return completion(model=model, content=NO_RECEIPT)
                break
    tools = payload.get("tools")
    if payload.get("tool_choice") not in (None, "auto") or not isinstance(tools, list) or not any(
        isinstance(tool, dict) and isinstance(tool.get("function"), dict) and tool["function"].get("name") == TOOL
        for tool in tools
    ):
        return None
    intent = append_request(messages)
    if not intent:
        return None
    docid, content = intent
    if not docid:
        return completion(model=model, content="请发目标企微文档链接。")
    if not content.strip():
        return completion(model=model, content="请发要追加的原文。")
    args = ["doc", "contents", "append", "--json", json.dumps({"docid": docid, "content": content}, ensure_ascii=False)]
    return completion(model=model, tool_call={
        "id": CALL_PREFIX + uuid4().hex[:32 - len(CALL_PREFIX)],
        "type": "function",
        "function": {"name": TOOL, "arguments": json.dumps({"args": args}, ensure_ascii=False)},
    })


async def route_document_chat(request, call_next):
    if request.method == "POST" and request.url.path == "/v1/chat/completions":
        api_key = os.environ.get("VLLM_API_KEY")
        if api_key and request.headers.get("Authorization") != f"Bearer {api_key}":
            return await call_next(request)
        try:
            payload = await request.json()
        except ValueError:
            return await call_next(request)
        if routed := document_completion(payload):
            return JSONResponse(routed)
    return await call_next(request)
