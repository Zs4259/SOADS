"""共享工具：UTC 时间、JSON 缓存、httpx GET（含超时/重试）与 curl 兜底。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import httpx

UA = "soads-orbit-module/0.1 (satellite operations prototype)"


class UpstreamTimeout(TimeoutError):
    """上游超时（service 映射为 504）。"""


class UpstreamError(RuntimeError):
    """上游错误（service 映射为 502/503）。"""


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> datetime:
    s = str(s).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def dump_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=1)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def cache_fresh(path: Path, max_age_hours: float) -> bool:
    if not path.exists():
        return False
    return time.time() - path.stat().st_mtime <= max_age_hours * 3600


def http_get(url: str, *, params=None, timeout=30.0, retries=1, headers=None) -> httpx.Response:
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    last = ""
    for attempt in range(retries + 1):
        try:
            # trust_env=False：本机系统代理会把 127.0.0.1 的 ENV Gateway 请求也转发出去导致 502
            with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
                r = client.get(url, params=params, headers=h)
            if r.status_code == 200:
                return r
            body = r.text[:240].strip().replace("\r", " ")
            if r.status_code in (400, 401, 403, 404):
                raise UpstreamError(f"HTTP {r.status_code}: {body}")
            last = f"HTTP {r.status_code}: {body}"
        except httpx.TimeoutException as exc:
            last = f"timeout: {type(exc).__name__}"
            if attempt >= retries:
                raise UpstreamTimeout(f"请求超时（{timeout:g}s）") from exc
        except httpx.HTTPError as exc:
            last = f"{type(exc).__name__}"
        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))
    raise UpstreamError(f"上游请求失败：{last}")


class CurlResponse:
    def __init__(self, status_code: int, content: bytes, url: str, headers: dict):
        self.status_code = status_code
        self.content = content
        self.url = url
        self.headers = headers

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content.decode("utf-8-sig"))


def curl_request(url: str, *, params=None, timeout=60, headers=None) -> CurlResponse:
    """HTTP via system curl（CelesTrak 对 Python TLS 客户端会重置握手，保留已验证的 curl 兜底）。"""
    curl = shutil.which("curl") or "curl"
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    fd_body, body_path = tempfile.mkstemp(prefix="soads_o_b_")
    fd_head, head_path = tempfile.mkstemp(prefix="soads_o_h_")
    os.close(fd_body)
    os.close(fd_head)
    cmd = [curl, "-sS", "-L", "--max-time", str(int(timeout)), "-A", UA,
           "-o", body_path, "-D", head_path, "-w", "%{http_code}"]
    if headers:
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]
    cmd.append(url)
    try:
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 15)
        except subprocess.TimeoutExpired as exc:
            raise UpstreamTimeout(f"请求超时（{timeout:g}s）") from exc
        if proc.returncode == 28:
            raise UpstreamTimeout(f"请求超时（{timeout:g}s）")
        if proc.returncode != 0:
            raise UpstreamError(f"curl 失败 rc={proc.returncode}")
        status = int(proc.stdout.decode().strip().splitlines()[-1] or 0)
        content = Path(body_path).read_bytes()
        head_txt = Path(head_path).read_text(encoding="iso-8859-1", errors="replace")
        hdrs = {}
        for line in head_txt.splitlines():
            if ":" in line and not line.startswith("HTTP/"):
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        return CurlResponse(status, content, url, hdrs)
    finally:
        for p in (body_path, head_path):
            try:
                os.remove(p)
            except OSError:
                pass


def curl_get(url: str, *, params=None, timeout=60) -> CurlResponse:
    r = curl_request(url, params=params, timeout=timeout)
    if r.status_code != 200:
        raise UpstreamError(f"HTTP {r.status_code}: {r.text[:200].strip()}")
    return r
