"""Check the structured append and its receipt without writing a real document."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from wecom_document_middleware import NO_RECEIPT, document_completion


LINK = "https://doc.weixin.qq.com/doc/w3_testdoc?scode=example"


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


def route(messages, **options):
    request = {
        "model": "wecom-qwen",
        "tools": [{"type": "function", "function": {"name": "wecom-cli"}}],
        "messages": messages,
        **options,
    }
    response = document_completion(request)
    return response["choices"][0]["message"] if response else None


def test_append_can_resume_after_the_user_sends_the_link():
    metadata = 'Conversation info: ⟦openclaw:ctx⟧\n```json\n{"sender":{"id":"test"}}\n```\n\n'
    runtime = user('OpenClaw runtime context:\nCurrent date: 2026-11-26\nEnd OpenClaw runtime context.')
    history = [
        user(metadata + "给文档添加内容，今天是11月26日\n\nRuntime: name=企微助手 | agent=wecom-weekly | session=agent:wecom-weekly:test"),
        runtime, assistant("请提供文档的 ID 或链接。"),
        user("是的，请更新内容"), assistant("请提供目标文档的链接。"),
        user("文档链接你不是知道了吗"), assistant("请提供文档的 ID 或链接，以便更新。"),
        user(metadata + f"【企业微信文档】无标题文档\n{LINK}"), runtime,
    ]
    message = route(history)
    call = message["tool_calls"][0]
    assert message["content"] is None
    assert call["function"]["name"] == "wecom-cli"
    assert call["id"].isalnum() and len(call["id"]) <= 32
    arguments = json.loads(call["function"]["arguments"])["args"]
    assert arguments[:4] == ["doc", "contents", "append", "--json"]
    assert json.loads(arguments[4]) == {"docid": "w3_testdoc", "content": "今天是11月26日"}
    assert route(history, tools=[]) is None
    assert route(history[-2:]) is None


def test_only_a_positive_tool_receipt_confirms_an_append():
    history = [user(f"在 {LINK} 末尾追加「验收」")]
    call_message = route(history)
    receipt = {
        "role": "tool",
        "tool_call_id": call_message["tool_calls"][0]["id"],
        "content": '{"appended":true}',
    }
    succeeded = history + [call_message, receipt]
    assert route(succeeded)["content"].startswith("已追加")
    native = {**receipt, "content": '{"errcode":0,"errmsg":"ok"}'}
    assert route(history + [call_message, native])["content"].startswith("已追加")
    assert route(succeeded + [assistant("已追加"), user("操作成功了吗？")])["content"].startswith("已追加")
    assert route(succeeded + [assistant("已追加"), user(LINK)]) is None
    assert route(history + [assistant("操作成功"), user("操作成功了吗")])["content"] == NO_RECEIPT
    assert route(history + [call_message, {**receipt, "content": '{"error":"拒绝"}'}])["content"] == NO_RECEIPT


def test_regular_conversation_and_unrelated_links_are_left_to_the_model():
    assert route([user("你好")]) is None
    assert route([user("教我怎么给文档添加内容")]) is None
    assert route([
        user("给文档添加内容，今天是11月26日"), assistant("请提供文档链接。"),
        user("你好"), assistant("你好"), user(LINK),
    ]) is None
