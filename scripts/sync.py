"""一键同步：同步契约类型 → 自检 → 提交 → 拉取变基 → 推送 GitHub（DNS 异常时自动换 IP）。

用法（仓库根）：backend/.venv/Scripts/python.exe scripts/sync.py ["提交说明"]
不传提交说明时使用默认文案；任何一步失败都会停下并给出原因，不会推送有问题的代码。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 本机 github.com 常被 DNS 污染；直连失败时依次用这些可用 IP 重试（IP 失效就换 curl --resolve 试通的新 IP）
FALLBACK_GITHUB_IPS = ("20.205.243.166", "140.82.112.3", "140.82.113.3", "140.82.114.3")
FORBIDDEN_PREFIXES = ("backend/var/", "frontend/dist/", "node_modules/")
DEFAULT_MESSAGE = "chore: 本地更新同步"
TRAILER = "Co-Authored-By: Claude Code <noreply@anthropic.com>"


def venv_python() -> str:
    for rel in ("backend/.venv/Scripts/python.exe", "backend/.venv/bin/python"):
        path = ROOT / rel
        if path.is_file():
            return str(path)
    raise SystemExit("未找到 backend/.venv 的 Python，请先在 backend 下创建虚拟环境并安装依赖")


def run(cmd: list[str], cwd: Path = ROOT, capture: bool = False, timeout: int = 600) -> subprocess.CompletedProcess:
    print("$ " + " ".join(cmd), flush=True)
    result = subprocess.run(
        cmd, cwd=cwd, text=True, encoding="utf-8", errors="replace",
        capture_output=capture, timeout=timeout,
    )
    if capture:
        print((result.stdout or "").strip())
        if result.returncode != 0:
            print((result.stderr or "").strip())
    if result.returncode != 0:
        raise SystemExit(f"失败（exit {result.returncode}）：{' '.join(cmd)}")
    return result


def git_out(*args: str) -> str:
    return run(["git", *args], capture=True).stdout.strip()


def _rebase_in_progress() -> bool:
    return (ROOT / ".git" / "rebase-merge").exists() or (ROOT / ".git" / "rebase-apply").exists()


def git_net(*args: str) -> None:
    """网络 git 操作：先试可用 IP（curloptResolve），全失败再直连。"""
    base = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20"]
    configs = [base + ["-c", f"http.curloptResolve=github.com:443:{ip}"] for ip in FALLBACK_GITHUB_IPS]
    configs.append(base)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
    last_err = ""
    for cfg in configs:
        result = subprocess.run(
            ["git", *cfg, *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=120, env=env,
        )
        if result.returncode == 0:
            out = (result.stdout or "").strip() or (result.stderr or "").strip()
            if out:
                print(out)
            return
        last_err = ((result.stderr or "") + (result.stdout or "")).strip()
        if _rebase_in_progress():
            conflicts = git_out("diff", "--name-only", "--diff-filter=U")
            run(["git", "rebase", "--abort"])
            raise SystemExit(
                "拉取时发生冲突，已自动中止变基（本地提交保留）。\n"
                f"冲突文件：{conflicts}\n请手动执行 git pull --rebase origin main，解决冲突并 git add 后 "
                "git rebase --continue，再重新运行本脚本。"
            )
    raise SystemExit(f"git {' '.join(args)} 失败（已尝试 DNS 备选 IP 与直连）：\n{last_err}")


def check_forbidden(staged: list[str]) -> list[str]:
    bad = []
    for f in staged:
        if f == ".env" or (f.startswith(".env.") and f != ".env.example") or f.startswith(FORBIDDEN_PREFIXES):
            bad.append(f)
    return bad


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    message = " ".join(sys.argv[1:]).strip() or DEFAULT_MESSAGE

    branch = git_out("rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        print(f"当前分支是 {branch}，本脚本只同步 main；请先切回 main。")
        return 1

    py = venv_python()
    npm = shutil.which("npm")
    if not npm:
        print("未找到 npm，请先安装 Node.js。")
        return 1

    # 1) 契约同步：重新导出 openapi.json；有变化则重新生成前端类型
    run([py, "scripts/export_openapi.py"])
    if git_out("status", "--porcelain", "--", "openapi.json"):
        run([npm, "run", "gen:api"], cwd=ROOT / "frontend")

    # 2) 自检：未通过不提交
    run([py, "-m", "pytest"], cwd=ROOT / "backend")
    run([npm, "run", "check"], cwd=ROOT / "frontend")
    run([py, "scripts/check_modules.py"])
    run([npm, "run", "build"], cwd=ROOT / "frontend")

    # 3) 提交
    run(["git", "add", "-A"])
    staged = [line for line in git_out("diff", "--cached", "--name-only").splitlines() if line]
    forbidden = check_forbidden(staged)
    if forbidden:
        run(["git", "reset"])
        print("检测到不应提交的文件，已取消暂存：" + ", ".join(forbidden))
        return 1
    if staged:
        run(["git", "commit", "-m", f"{message}\n\n{TRAILER}"])
    else:
        print("没有需要提交的本地改动。")

    # 4) 拉取最新并变基，然后推送
    git_net("pull", "--rebase", "origin", "main")
    git_net("push", "origin", "main")
    print("同步完成：" + git_out("log", "-1", "--oneline"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
