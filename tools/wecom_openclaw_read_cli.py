#!/usr/bin/env python3
"""Keep model tool calls read-only and support explicit document appends."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def read_document(binary, docid):
    payload = json.dumps({"docid": docid, "content_type": "text"})
    with TemporaryDirectory() as directory:
        result = subprocess.run(
            [binary, "doc", "contents", "get", "--json", payload],
            cwd=directory, capture_output=True, text=True, timeout=18,
        )
        if result.returncode:
            print("企微文档读取失败，请检查链接和访问权限。", file=sys.stderr)
            return result.returncode

        document = json.loads(result.stdout)
        content = document.get("content")
        if not isinstance(content, str) and isinstance(document.get("file_path"), str):
            export = (Path(directory) / document["file_path"]).resolve()
            if export.is_relative_to(directory) and export.is_file():
                with export.open(encoding="utf-8") as source:
                    content = source.read(12001)
        if not isinstance(content, str):
            content = ""
        print(json.dumps({
            "name": document.get("name"),
            "content": content[:12000],
            "excerpt": len(content) > 12000,
        }, ensure_ascii=False))
    return 0


def append_document(binary, docid, content):
    payload = json.dumps({"docid": docid, "content": content}, ensure_ascii=False)
    with TemporaryDirectory() as directory:
        result = subprocess.run(
            [binary, "doc", "contents", "append", "--json", payload],
            cwd=directory, capture_output=True, text=True, timeout=18,
        )
    if result.returncode or json.loads(result.stdout).get("errcode", 0) != 0:
        return 1
    print(json.dumps({"appended": True}))
    return 0


def main():
    binary = Path(__file__).resolve().parents[1] / "wecom-cli/target/debug/wecom-cli"
    args = sys.argv[1:]
    if args == ["--version"]:
        os.execv(binary, [str(binary), "--version"])

    if len(args) == 5 and args[:2] == ["doc", "contents"] and args[3] == "--json":
        try:
            payload = json.loads(args[4])
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            docid = payload.get("docid")
            if isinstance(docid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", docid):
                try:
                    if args[2] == "get":
                        return read_document(binary, docid)
                    content = payload.get("content")
                    if (args[2] == "append" and os.environ.get("WECOM_EXPLICIT_DOC_APPEND") == "1"
                            and isinstance(content, str) and content.strip() and len(content) <= 4000):
                        return append_document(binary, docid, content)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    print("企微文档操作未确认成功。", file=sys.stderr)
                    return 1

    print("本助手的企微工具仅支持读取在线 Word 文档。", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
