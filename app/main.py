"""FastAPI server exposing SSE streaming Agent analysis, scenarios, snapshots, and Eval data."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, load_settings
from app.data.scenarios import SCENARIOS
from app.engine.baseline import run_baseline
from app.engine.llm_client import LLMError
from app.engine.pipeline import ClientDisconnectedError, run_agent_harness
from app.models import AgentReport, AnalyzeRequest


BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "app" / "static"
SNAPSHOT_DIR = BASE_DIR / "app" / "data" / "snapshots"
EVAL_LATEST_PATH = BASE_DIR / "eval" / "results" / "latest.json"

_SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{6,}")


def _sanitize_error(text: str) -> str:
    return _SECRET_PATTERN.sub("sk-***", text)


class RateLimiter:
    """In-memory per-IP hourly sliding window + global daily cap."""

    def __init__(self, per_ip_per_hour: int, daily_global_limit: int):
        self.per_ip_per_hour = per_ip_per_hour
        self.daily_global_limit = daily_global_limit
        self._ip_hits: dict[str, deque[float]] = defaultdict(deque)
        self._day: date = date.today()
        self._global_count: int = 0

    def check_and_record(self, client_ip: str, *, has_key_override: bool) -> tuple[bool, str]:
        now = time.monotonic()
        window_start = now - 3600.0
        hits = self._ip_hits[client_ip]
        while hits and hits[0] < window_start:
            hits.popleft()
        if len(hits) >= self.per_ip_per_hour:
            return False, f"当前 IP 小时请求已达上限（{self.per_ip_per_hour} 次/小时），请稍后再试。"

        today = date.today()
        if today != self._day:
            self._day = today
            self._global_count = 0

        if not has_key_override and self._global_count >= self.daily_global_limit:
            return False, "服务端内置 Key 今日体验配额已满，请在右上角填入您自己的 DeepSeek API Key 继续实时体验。"

        hits.append(now)
        if not has_key_override:
            self._global_count += 1
        return True, ""


def _extract_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        # Use the right-most proxy-appended hop or single value cleanly without trusting spoofed prefixes
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "unknown"


def _load_snapshots() -> dict[str, AgentReport]:
    loaded: dict[str, AgentReport] = {}
    if not SNAPSHOT_DIR.exists():
        return loaded
    for sid in ("A", "B", "C"):
        path = SNAPSHOT_DIR / f"{sid}.json"
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            report = AgentReport.model_validate(data)
            report.is_cached_snapshot = True
            loaded[sid] = report
        except Exception:
            continue
    return loaded


def _format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    app = FastAPI(title="沧汀水下科技 · AI 销售助手 Agent", version="2.0.0")
    limiter = RateLimiter(cfg.rate_limit_per_ip_per_hour, cfg.daily_global_limit)
    snapshots = _load_snapshots()

    app.state.settings = cfg
    app.state.limiter = limiter
    app.state.snapshots = snapshots

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return JSONResponse({"message": "Frontend not built yet. Visit /healthz or /api/scenarios."})
        return FileResponse(str(index_file))

    @app.get("/healthz")
    async def healthz():
        return {
            "status": "ok",
            "model": cfg.deepseek_model,
            "snapshots_loaded": sorted(app.state.snapshots.keys()),
            "has_server_key": bool(cfg.deepseek_api_key.strip()),
        }

    @app.get("/api/scenarios")
    async def list_scenarios():
        return {"scenarios": [SCENARIOS["C"], SCENARIOS["B"], SCENARIOS["A"]]}

    @app.get("/api/snapshots/{scenario_id}")
    async def get_snapshot(scenario_id: str):
        sid = scenario_id.upper()
        # Reload lazily if freshly generated on disk
        if sid not in app.state.snapshots:
            app.state.snapshots = _load_snapshots()
        report = app.state.snapshots.get(sid)
        if report is None:
            raise HTTPException(status_code=404, detail=f"场景 {sid} 尚未生成预跑快照。")
        return report.model_dump(mode="json")

    @app.get("/api/eval/latest")
    async def get_eval_latest():
        if not EVAL_LATEST_PATH.exists():
            raise HTTPException(status_code=404, detail="尚未生成 Eval 评测报告。")
        try:
            return json.loads(EVAL_LATEST_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"读取评测报告失败: {type(exc).__name__}")

    @app.post("/api/analyze/stream")
    async def analyze_stream(payload: AnalyzeRequest, request: Request):
        key_override = payload.api_key_override.strip() if payload.api_key_override else None
        client_ip = _extract_client_ip(request)
        allowed, limit_msg = limiter.check_and_record(client_ip, has_key_override=bool(key_override))

        async def event_generator():
            if not allowed:
                yield _format_sse("error", {"code": "RATE_LIMITED", "message": limit_msg, "retryable": True})
                yield _format_sse("done", {"status": "error"})
                return

            queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

            async def on_event(event_name: str, data: dict[str, Any]) -> None:
                await queue.put((event_name, data))

            async def producer() -> None:
                try:
                    if payload.mode == "baseline":
                        report = await run_baseline(
                            payload.visit_input,
                            cfg,
                            api_key_override=key_override,
                        )
                    else:
                        report = await run_agent_harness(
                            payload.visit_input,
                            cfg,
                            api_key_override=key_override,
                            on_event=on_event,
                            is_disconnected=request.is_disconnected,
                        )
                    await queue.put(("report", report.model_dump(mode="json")))
                    await queue.put(("done", {"status": "ok"}))
                except ClientDisconnectedError:
                    pass
                except LLMError as exc:
                    await queue.put((
                        "error",
                        {
                            "code": exc.code,
                            "message": _sanitize_error(str(exc)),
                            "retryable": exc.code != "INVALID_API_KEY",
                        },
                    ))
                    await queue.put(("done", {"status": "error"}))
                except Exception:
                    await queue.put((
                        "error",
                        {
                            "code": "INTERNAL_ERROR",
                            "message": "分析服务内部异常，请稍后重试。",
                            "retryable": True,
                        },
                    ))
                    await queue.put(("done", {"status": "error"}))
                finally:
                    await queue.put(None)

            task = asyncio.create_task(producer())
            try:
                while True:
                    if await request.is_disconnected():
                        task.cancel()
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=5.0)
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"
                        continue
                    if item is None:
                        break
                    ev_name, ev_data = item
                    yield _format_sse(ev_name, ev_data)
            finally:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()
