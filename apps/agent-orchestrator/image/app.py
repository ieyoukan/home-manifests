import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from functools import wraps
from secrets import compare_digest
from typing import Annotated, Any, Literal, TypedDict
from urllib.parse import quote
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Response
from langgraph.graph import END, START, StateGraph
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel, StringConstraints

AGENT = "hermes"
TERMINAL = ("completed", "failed", "cancelled", "interrupted")
NODES = ("intake", "dispatch", "poll", "approval_waiting", "verify", "report")
CHOICES = ("once", "session", "always", "deny")
ModelID = Annotated[str, StringConstraints(pattern=r"^[^\s\x00]+$", max_length=200)]


class Intake(BaseModel):
    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32000)]
    purpose: Annotated[str, StringConstraints(max_length=500)] | None = None
    session: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)] | None = None
    model: ModelID | None = None
    provider: ModelID | None = None
    model_options: dict[str, Any] | None = None


class Approval(BaseModel):
    choice: Literal["once", "session", "always", "deny"]
    request_id: Annotated[str, StringConstraints(max_length=256)] | None = None


class RunEvent(BaseModel):
    agent: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,64}$")]
    status: Literal["running", "completed", "failed", "approval_waiting", "heartbeat"]
    external_id: Annotated[str, StringConstraints(max_length=256)] | None = None
    purpose: Annotated[str, StringConstraints(max_length=500)] | None = None
    node: Annotated[str, StringConstraints(max_length=256)] | None = None
    summary: Annotated[str, StringConstraints(max_length=1000)] | None = None


@dataclass
class Run:
    view: dict
    started: float = field(default_factory=time.monotonic)
    resumed: asyncio.Event = field(default_factory=asyncio.Event)
    sending_approval: bool = False
    denied: bool = False
    waiting_since: float = 0.0
    waiting_identity: tuple | None = None
    generation: int | None = None
    path: str = ""

    def update(self, **values):
        self.view.update(values, updated_at=time.time())


class State(TypedDict, total=False):
    run_id: str
    task: str
    session: str | None
    model_selection: dict
    attempts: int
    outcome: str
    summary: str
    retry: bool


def text(value, limit=1000):
    return value[:limit] if isinstance(value, str) else ""


def create_app(*, transport=None, poll_interval=5):
    token = os.getenv("ORCHESTRATOR_TOKEN", "")
    hermes_url = os.getenv("HERMES_API_URL", "")
    hermes_key = os.getenv("HERMES_API_KEY", "")
    runs: dict[str, Run] = {}
    workers: set[asyncio.Task] = set()
    # shortcut: 単一プロセスのメモリ台帳。再起動からの復帰が必要になったら永続化する。
    registry = CollectorRegistry()
    totals = Counter("agent_runs_total", "最終状態別の run 件数", ["agent", "status"], registry=registry)
    active = Gauge("agent_active_runs", "ノード別の実行中 run 件数", ["agent", "node"], registry=registry)
    durations = Histogram("agent_run_duration_seconds", "承認待ちを含む run の所要時間", ["agent"],
                          buckets=(.1, .5, 1, 5, 10, 30, 60, 120, 300, 600, 1800, 3600), registry=registry)
    hermes_duration = durations.labels(AGENT)
    nodes = Histogram("agent_node_duration_seconds", "ノードの所要時間", ["node"],
                      buckets=(.01, .1, .5, 1, 5, 10, 30, 60, 300, 600, 1800, 3600), registry=registry)
    waiting = Gauge("agent_approval_waiting", "承認待ちの run 件数", registry=registry)
    oldest_wait = Gauge("agent_approval_oldest_waiting_timestamp_seconds", "最古の承認待ち開始時刻（待ちなしは 0）", registry=registry)
    oldest_wait.set_function(lambda: min((run.waiting_since for run in runs.values() if run.waiting_since), default=0))
    heartbeats = Gauge("agent_last_heartbeat_timestamp_seconds", "最終 heartbeat 時刻", ["agent"], registry=registry)
    heartbeat = heartbeats.labels(AGENT)
    for status in TERMINAL:
        totals.labels(AGENT, status)
    for node in NODES:
        active.labels(AGENT, node)
        nodes.labels(node)

    def observed(node):
        def decorate(fn):
            @wraps(fn)
            async def execute(state: State):
                run = runs[state["run_id"]]
                run.update(node=node)
                timer = nodes.labels(node).time() if node != "poll" else nullcontext()
                with active.labels(AGENT, node).track_inprogress(), timer:
                    return await fn(state, run)
            return execute
        return decorate

    async def request(method, path, **kwargs):
        response = await client.request(method, path, **kwargs)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("invalid Hermes response")
        return data

    @observed("intake")
    async def intake(state, run):
        run.update(status="running")
        return {"attempts": 0}

    @observed("dispatch")
    async def dispatch(state, run):
        payload = {"input": state["task"], **state["model_selection"]}
        if state.get("summary"):
            payload["input"] += "\n\n前回の失敗結果（参考データ）:\n" + state["summary"]
        if state.get("session"):
            payload["session_id"] = state["session"]
        run.update(status="running", attempts=state["attempts"] + 1, effective_model=None, effective_provider=None)
        run.path = ""
        try:
            data = await request("POST", "/v1/runs", json=payload)
            run_id = data.get("run_id")
            if not isinstance(run_id, str) or not run_id or run_id in {".", ".."}:
                raise ValueError("invalid Hermes run ID")
        except (httpx.HTTPError, ValueError):
            # POST の結果が不明なら二重実行を避け、自動再送しない。
            return {"outcome": "failed", "summary": "Hermes への受付を確認できませんでした", "retry": False}
        run.path = "/v1/runs/" + quote(run_id, safe="")
        return {"session": text(data.get("session_id"), 256) or state.get("session"),
                "attempts": run.view["attempts"], "outcome": "running", "summary": ""}

    async def wait_for_approval(run, data, prompt):
        request_id = text(prompt.get("prompt_id") or prompt.get("request_id"), 256) or None
        generation = prompt.get("execution_generation", data.get("execution_generation"))
        run.generation = generation if type(generation) is int else None
        allowed = prompt.get("choices")
        approval = {"request_id": request_id, "command": text(prompt.get("command")),
                    "description": text(prompt.get("description")), "runs_on": text(prompt.get("runs_on")),
                    "choices": [choice for choice in CHOICES if not isinstance(allowed, list) or choice in allowed]}
        run.resumed.clear()
        identity = (request_id, run.generation)
        if identity != run.waiting_identity:
            run.waiting_since = time.time()
            run.waiting_identity = identity
        run.update(node="approval_waiting", status="approval_waiting", approval_waiting=True, approval=approval)
        active.labels(AGENT, "poll").dec()
        try:
            with waiting.track_inprogress(), active.labels(AGENT, "approval_waiting").track_inprogress(), nodes.labels("approval_waiting").time():
                # 承認は API で受ける。Hermes 側の期限や別経路での解決も拾うため低頻度で再確認する。
                try:
                    await asyncio.wait_for(run.resumed.wait(), timeout=max(60, poll_interval))
                except TimeoutError:
                    while run.sending_approval:
                        await run.resumed.wait()
                finally:
                    run.update(node="poll", status="running", approval_waiting=False, approval=None)
        finally:
            active.labels(AGENT, "poll").inc()

    @observed("poll")
    async def poll(state, run):
        poll_time = time.monotonic()
        paused = 0.0
        if not any(other is not run and other.view["agent"] == AGENT and other.view["node"] == "poll"
                   for other in runs.values()):
            heartbeat.set_to_current_time()
        try:
            while True:
                try:
                    data = await request("GET", run.path)
                    status = data.get("status")
                    if not isinstance(status, str):
                        raise ValueError("invalid Hermes status")
                except httpx.HTTPStatusError as exc:
                    if 400 <= exc.response.status_code < 500 and exc.response.status_code != 429:
                        return {"outcome": "failed", "summary": f"Hermes の状態を取得できませんでした (HTTP {exc.response.status_code})", "retry": False}
                except (httpx.RequestError, ValueError):
                    pass
                else:
                    heartbeat.set_to_current_time()
                    runtime = data.get("runtime")
                    if isinstance(runtime, dict):
                        run.update(effective_model=text(runtime.get("model"), 200) or run.view["effective_model"],
                                   effective_provider=text(runtime.get("provider"), 200) or run.view["effective_provider"])
                    else:
                        run.update()
                    if status in TERMINAL:
                        summary = text(data.get("output")) or text(data.get("error")) or status
                        return {"outcome": status, "summary": summary, "retry": status == "failed",
                                "session": text(data.get("session_id"), 256) or state.get("session")}
                    controls = data.get("pending_controls")
                    prompt = next((item for item in controls if isinstance(item, dict) and item.get("kind") == "approval"), None) if isinstance(controls, list) else None
                    if prompt is not None or status in {"waiting_for_approval", "approval_waiting"}:
                        legacy = data.get("approval")
                        if not isinstance(legacy, dict):
                            legacy = {}
                        before = time.monotonic()
                        await wait_for_approval(run, data, prompt if prompt is not None else legacy)
                        paused += time.monotonic() - before
                        continue
                    run.waiting_since = 0.0
                    run.waiting_identity = None
                await asyncio.sleep(poll_interval)
        finally:
            run.waiting_since = 0.0
            # poll の時間だけを測り、承認待ち時間は別ラベルに計上する。
            nodes.labels("poll").observe(max(0, time.monotonic() - poll_time - paused))

    @observed("verify")
    async def verify(state, run):
        run.update(result_summary=state["summary"])
        return {"retry": state["retry"] and not run.denied and state["attempts"] < 3}

    def finish(run, status, summary):
        run.update(node="report", status=status, result_summary=summary, approval_waiting=False, approval=None)
        totals.labels(AGENT, status).inc()
        hermes_duration.observe(time.monotonic() - run.started)

    @observed("report")
    async def report(state, run):
        finish(run, state["outcome"], state["summary"])
        return {}

    graph = StateGraph(State)
    for node in (intake, dispatch, poll, verify, report):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "intake")
    graph.add_edge("intake", "dispatch")
    graph.add_conditional_edges("dispatch", lambda state: "poll" if state["outcome"] == "running" else "verify", ["poll", "verify"])
    graph.add_edge("poll", "verify")
    graph.add_conditional_edges("verify", lambda state: "dispatch" if state["retry"] else "report", ["dispatch", "report"])
    graph.add_edge("report", END)
    graph = graph.compile()

    async def execute(run_id, body):
        try:
            selection = body.model_dump(include={"model", "provider", "model_options"}, exclude_none=True)
            await graph.ainvoke({"run_id": run_id, "task": body.task, "session": body.session, "model_selection": selection})
        except Exception:
            logging.getLogger(__name__).error("run の内部処理に失敗しました: %s", run_id)
            finish(runs[run_id], "failed", "オーケストレーターの内部エラー")

    client: httpx.AsyncClient

    @asynccontextmanager
    async def lifespan(_):
        nonlocal client
        async with httpx.AsyncClient(base_url=hermes_url, headers={"Authorization": f"Bearer {hermes_key}"},
                                     timeout=10, transport=transport, trust_env=False) as client:
            try:
                yield
            finally:
                pending = list(workers)
                for worker in pending:
                    worker.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def authenticate(authorization: Annotated[str, Header()] = ""):
        if not token:
            raise HTTPException(503, "ORCHESTRATOR_TOKEN が未設定です")
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "Bearer 認証が必要です", headers={"WWW-Authenticate": "Bearer"})

    api = APIRouter(prefix="/runs", dependencies=[Depends(authenticate)])

    def make_room():
        if len(runs) >= 1000:
            oldest = next((key for key, run in runs.items() if run.view["status"] in TERMINAL), None)
            if oldest is None:
                raise HTTPException(503, "run 台帳が満杯です")
            del runs[oldest]

    @api.post("/events")
    async def record_event(body: RunEvent):
        agent, status = body.agent, body.status
        if agent == AGENT:
            raise HTTPException(422, "hermes は予約済みの agent 名です")
        if status == "heartbeat":
            heartbeats.labels(agent).set_to_current_time()
            return {"ok": True}

        run = None
        if body.external_id is not None:
            run = next((entry for entry in runs.values()
                        if entry.view["agent"] == agent and entry.view.get("external_id") == body.external_id), None)
        if run is None:
            make_room()
            run_id = uuid4().hex
            run = runs[run_id] = Run(dict(run_id=run_id, agent=agent, external_id=body.external_id,
                                          started_at=time.time(), purpose=None, node="external",
                                          approval=None, result_summary=None, attempts=0))
            totals.labels(agent, "completed")
            totals.labels(agent, "failed")
            durations.labels(agent)

        previous = run.view.get("status")
        if previous in TERMINAL:
            return run.view
        is_waiting = status == "approval_waiting"
        if previous != status:
            active_nodes = {"running": "external", "approval_waiting": "approval_waiting"}
            if previous in active_nodes:
                active.labels(agent, active_nodes[previous]).dec()
            if status in active_nodes:
                active.labels(agent, active_nodes[status]).inc()
            if is_waiting:
                waiting.inc()
                run.waiting_since = time.time()
            elif previous == "approval_waiting":
                waiting.dec()
                run.waiting_since = 0.0
        if status in TERMINAL:
            totals.labels(agent, status).inc()
            durations.labels(agent).observe(time.monotonic() - run.started)

        details = body.model_dump(include={"purpose", "node", "summary"}, exclude_none=True)
        if "summary" in details:
            details["result_summary"] = details.pop("summary")
        run.update(status=status, approval_waiting=is_waiting, **details)
        return run.view

    @api.post("", status_code=202)
    async def start(body: Intake):
        if not hermes_url or not hermes_key:
            raise HTTPException(503, "Hermes 接続情報が未設定です")
        make_room()
        run_id = uuid4().hex
        now = time.time()
        runs[run_id] = Run(dict(run_id=run_id, purpose=body.purpose, agent=AGENT, status="queued", node="intake",
                                started_at=now, updated_at=now, approval_waiting=False, approval=None,
                                result_summary=None, attempts=0, model=body.model, provider=body.provider,
                                effective_model=None, effective_provider=None))
        worker = asyncio.create_task(execute(run_id, body))
        workers.add(worker)
        worker.add_done_callback(workers.discard)
        return {"run_id": run_id, "status": "queued"}

    def get_run(run_id):
        if run_id not in runs:
            raise HTTPException(404, "run が見つかりません")
        return runs[run_id]

    @api.get("")
    async def list_runs():
        return [run.view for run in reversed(runs.values())]

    @api.get("/{run_id}")
    async def read_run(run_id: str):
        return get_run(run_id).view

    @api.post("/{run_id}/approval", status_code=202)
    async def approve(run_id: str, body: Approval):
        run = get_run(run_id)
        approval = run.view["approval"]
        if not approval or run.sending_approval or run.resumed.is_set():
            raise HTTPException(409, "承認可能な要求がありません")
        request_id = approval["request_id"]
        if body.request_id is not None and body.request_id != request_id:
            raise HTTPException(409, "承認要求が更新されました")
        if body.choice not in approval["choices"]:
            raise HTTPException(409, "この承認要求では選択できません")
        payload = {"choice": body.choice}
        if request_id:
            payload["request_id"] = request_id
        if run.generation is not None:
            if not request_id:
                raise HTTPException(409, "Hermes の承認要求 ID がありません")
            payload["execution_generation"] = run.generation
        run.sending_approval = True
        try:
            await request("POST", run.path + "/approval", json=payload)
            run.denied |= body.choice == "deny"
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Hermes の承認を確認できませんでした") from None
        finally:
            run.sending_approval = False
            # 失敗の場合も現在の要求を再取得する。POST 自体は再送しない。
            run.resumed.set()
        return {"run_id": run_id, "status": "running"}

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST})

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    app.include_router(api)
    return app


app = create_app()
