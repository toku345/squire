"""Exercise the REPL and its curl transport using an isolated database."""

import json
import os
import pty
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path


BINARY = str(Path(sys.argv[1]).resolve())
KEY = "dummy-jev-key"
QUESTION = "進行中の仕事と次のアクションを教えて"
HEADER = "次の入力を TypeSafe に送信します。\n質問> "
AFTER = "コマンドを確認してください (help)"

FAKE_CURL = r'''
import json, os, sys, time
from pathlib import Path

mode = os.environ["SQUIRE_TEST_CURL"]
if mode == "early":
    sys.exit(1)

lines = sys.stdin.read().splitlines()
header, body = (json.loads(line.split(" = ", 1)[1]) for line in lines)
request = json.loads(body)
assert header == "Authorization: Bearer dummy-jev-key"
assert os.environ.get("TYPESAFE_API_KEY", "") == ""
assert all(request["state"] not in arg and "dummy-jev-key" not in arg for arg in sys.argv)
assert sys.argv[1:5] == ["--disable", "--silent", "--config", "-"]
assert sys.argv[-2:] == ["--url", "https://api.typesafe.ai/v1/systemone"]
assert set(request) == {"state", "questions", "model"}
assert request["model"] == "jev-1.14.0"
assert request["questions"]["active_work"]["type"] == "noul"
with Path(os.environ["SQUIRE_TEST_CALLS"]).open("a") as calls:
    calls.write(json.dumps(request["state"]) + "\n")
if mode == "hang":
    time.sleep(30)
if mode == "timeout":
    sys.exit(28)
if mode == "connection":
    sys.stderr.write(header + request["state"])
    sys.exit(7)
if mode == "http":
    print(header + request["state"] + "\n401", end="")
    sys.exit(0)
if mode == "invalid":
    print(header + request["state"] + "\n200", end="")
    sys.exit(0)
score = {"boundary": 0.7, "unsupported": 0.6999, "bad-score": 1.1}.get(mode, 0.8)
print(json.dumps({
    "model": "jev-1.13.0" if mode == "wrong-model" else "jev-1.14.0",
    "answers": {"active_work": {
        "type": "choice" if mode == "wrong-type" else "noul", "noul": score,
    }},
}) + "\n200", end="")
'''


with tempfile.TemporaryDirectory(prefix="squire-ask-") as directory:
    root = Path(directory)
    curl = root / "curl"
    curl.write_text(f"#!{sys.executable}\n{FAKE_CURL}", encoding="utf-8")
    curl.chmod(0o700)
    hc = root / "hc"
    hc.write_text(
        f"#!{sys.executable}\nimport os\nfrom pathlib import Path\n"
        f"Path({str(root / 'hc-called')!r}).write_text(str(bool(os.environ.get('TYPESAFE_API_KEY'))))\n",
        encoding="utf-8",
    )
    hc.chmod(0o700)
    calls = root / "calls"
    data = root / "data"
    env = dict(os.environ, PATH=str(root), SQUIRE_TEST_CALLS=str(calls))

    def run(*args, text=None, mode="boundary", key=KEY):
        result = subprocess.run(
            [BINARY, args[0], "--data-dir", str(data), *args[1:]],
            input=text, text=True, capture_output=True, timeout=20,
            env=dict(env, SQUIRE_TEST_CURL=mode, TYPESAFE_API_KEY=key),
        )
        assert result.returncode == 0, result
        assert not result.stderr, result.stderr
        assert KEY not in result.stdout, result.stdout
        return result.stdout

    def ask(question=QUESTION, **kwargs):
        output = run("repl", "--hc", str(hc), text=f"ask\n{question}\nunknown\nquit\n", **kwargs)
        assert AFTER in output, output
        answer = output.split(HEADER, 1)[1].split("squire> ", 1)[0]
        return answer

    def ask_on_terminal(mode, expected, *, multiline):
        master, slave = pty.openpty()
        try:
            child = subprocess.Popen(
                [BINARY, "repl", "--data-dir", str(data), "--hc", str(hc)],
                stdin=slave, stdout=slave, stderr=slave,
                env=dict(env, SQUIRE_TEST_CURL=mode, TYPESAFE_API_KEY=KEY,
                         SQUIRE_TEST_CALLS=str(root / "pty-calls")),
            )
        finally:
            os.close(slave)

        def until(prompt):
            output = b""
            deadline = time.monotonic() + 5
            while prompt.encode() not in output:
                remaining = deadline - time.monotonic()
                assert remaining > 0 and select.select([master], [], [], remaining)[0], output
                chunk = os.read(master, 8192)
                assert chunk, output
                output += chunk
            return output.decode()

        try:
            until("squire> ")
            os.write(master, b"ask\n")
            until("質問> ")
            question = QUESTION + "\n"
            if multiline:
                question += "done 1\n"
            os.write(master, question.encode())
            answer = until("squire> ")
            assert expected in answer, answer
            os.write(master, b"show 1\n")
            status = until("関連の表示は前回の観測です。")
            assert "#1 [doing] 手続き中" in status, status
            os.write(master, b"quit\n")
            assert child.wait(timeout=5) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            os.close(master)

    run("add", "手続き中")
    run("update", "1", "--status", "doing", "--next", "書類を提出")
    run("add", "確認中")
    run("update", "2", "--status", "doing", "--next", "  ")
    run("add", "未着手の仕事")
    run("add", "返答待ちの仕事")
    run("update", "4", "--status", "waiting")
    run("add", "完了した仕事")
    run("done", "5")
    db = data / "squire.sqlite"
    before = db.read_bytes()

    ask_on_terminal("boundary", "次のアクション: 書類を提出", multiline=True)
    ask_on_terminal("connection", "接続できませんでした", multiline=True)
    ask_on_terminal("boundary", "次のアクション: 書類を提出", multiline=False)
    assert db.read_bytes() == before

    answer = ask()
    assert answer == "#1 手続き中\n  次のアクション: 書類を提出\n#2 確認中\n  次のアクション: 未記録\n", answer
    quoted = '「資料A」"\\について、次は？'
    assert "書類を提出" in ask(f"  {quoted} ")
    assert "ように質問してください" in ask(mode="unsupported")
    for mode, message in [
        ("http", "HTTP 401"),
        ("invalid", "応答を読み取れませんでした"),
        ("wrong-model", "応答を読み取れませんでした"),
        ("wrong-type", "応答を読み取れませんでした"),
        ("bad-score", "応答を読み取れませんでした"),
        ("connection", "接続できませんでした"),
        ("timeout", "タイムアウト"),
        ("hang", "タイムアウト"),
        ("early", "接続できませんでした"),
    ]:
        response = ask(mode=mode)
        assert message in response and QUESTION not in response, (mode, response)
    curl.unlink()
    assert "接続できませんでした" in ask()

    seen = [json.loads(line) for line in calls.read_text().splitlines()]
    assert seen == [QUESTION, quoted] + [QUESTION] * 9, seen
    assert db.read_bytes() == before
    assert not (root / "hc-called").exists()

    output = run("repl", text="ask\n  \nask\n" + "x" * 4097 + "\nlist\nask\n", key=KEY)
    assert "4 KiB 以下" in output and "入力を中断しました" in output, output
    for key in ("", "invalid key"):
        output = run("repl", text="ask\nlist\nquit\n", key=key)
        assert "有効な TYPESAFE_API_KEY" in output and HEADER not in output, output
    assert [json.loads(line) for line in calls.read_text().splitlines()] == seen
    run("repl", "--hc", str(hc), text="sessions\nquit\n")
    assert (root / "hc-called").read_text() == "False"

    curl.write_text(f"#!{sys.executable}\n{FAKE_CURL}", encoding="utf-8")
    curl.chmod(0o700)
    run("done", "1")
    run("done", "2")
    assert ask() == "進行中の仕事はありません。\n"

print("squire ask integration: passed")
