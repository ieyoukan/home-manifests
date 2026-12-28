import asyncio
import os
import subprocess
import sys
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException, Request
from app import create_app

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"Authorization": "Bearer local"}
METRICS = (
    "agent_runs_total", "agent_active_runs", "agent_run_duration_seconds",
    "agent_node_duration_seconds", "agent_approval_waiting",
    "agent_last_heartbeat_timestamp_seconds",
)


class HermesMock:
    def __init__(self, scenario):
        self.scenario = scenario
        self.inputs = []
        self.approvals = []
        self.app = FastAPI()
        self.app.add_api_route("/v1/runs", self.start, methods=["POST"])
        self.app.add_api_route("/v1/runs/{run_id}", self.poll, methods=["GET"])
        self.app.add_api_route("/v1/runs/{run_id}/approval", self.approve, methods=["POST"])

    async def start(self, request: Request):
        assert request.headers["Authorization"] == "Bearer mock"
        self.inputs.append(await request.json())
        return {"run_id": f"mock-{len(self.inputs)}", "session_id": "mock-session"}

    async def poll(self, run_id: str):
        if self.scenario == "missing":
            raise HTTPException(404)
        if self.scenario == "approval" and not self.approvals:
            return {"status": "waiting_for_approval", "execution_generation": 7, "pending_controls": [
                {"kind": "clarify", "prompt_id": "question"},
                {"kind": "approval", "prompt_id": "approval-1", "description": "confirm test"},
            ]}
        if (self.scenario == "failed" or (self.scenario == "retry" and run_id == "mock-1")
                or any(approval["choice"] == "deny" for approval in self.approvals)):
            return {"status": "failed", "error": "mock failure"}
        response = {"status": "completed", "output": "mock complete"}
        if self.scenario == "retry":
            response["runtime"] = {"model": "served-model", "provider": "served-provider"}
        return response

    async def approve(self, run_id: str, request: Request):
        assert run_id == "mock-1"
        self.approvals.append(await request.json())
        return {"resolved": 1}


class AppTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def client(self, scenario="success", token="local"):
        mock = HermesMock(scenario)
        with patch.dict(os.environ, {"ORCHESTRATOR_TOKEN": token, "HERMES_API_URL": "http://mock", "HERMES_API_KEY": "mock"}):
            app = create_app(transport=httpx.ASGITransport(app=mock.app), poll_interval=0.001)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test", headers=AUTH,
            ) as client:
                yield client, mock

    async def start(self, client):
        response = await client.post("/runs", json={"task": "check", "purpose": "smoke", "session": "existing"})
        self.assertEqual(response.status_code, 202)
        return "/runs/" + response.json()["run_id"]

    async def wait(self, client, path, status):
        async with asyncio.timeout(5):
            while True:
                response = await client.get(path)
                response.raise_for_status()
                if response.json()["status"] == status:
                    return response.json()
                await asyncio.sleep(0.01)

    async def test_completed_graph_and_metrics(self):
        async with self.client() as (client, mock):
            run = await self.wait(client, await self.start(client), "completed")
            self.assertEqual(run["node"], "report")
            self.assertEqual(run["purpose"], "smoke")
            self.assertEqual(run["result_summary"], "mock complete")
            self.assertEqual(mock.inputs, [{"input": "check", "session_id": "existing"}])
            self.assertEqual((await client.get("/runs")).json(), [run])
            metrics = (await client.get("/metrics", headers={"Authorization": ""})).text
            for name in METRICS:
                self.assertIn("# HELP " + name, metrics)
            self.assertIn('agent_runs_total{agent="hermes",status="completed"} 1.0', metrics)
            self.assertIn('agent_run_duration_seconds_count{agent="hermes"} 1.0', metrics)
            self.assertNotIn(run["run_id"], metrics)
            self.assertNotIn("smoke", metrics)

    async def test_approval_pauses_and_resumes(self):
        async with self.client("approval") as (client, mock):
            path = await self.start(client)
            waiting = await self.wait(client, path, "approval_waiting")
            self.assertTrue(waiting["approval_waiting"])
            self.assertEqual(waiting["node"], "approval_waiting")
            metrics = (await client.get("/metrics")).text
            self.assertIn("agent_approval_waiting 1.0", metrics)
            self.assertIn('agent_active_runs{agent="hermes",node="approval_waiting"} 1.0', metrics)
            self.assertIn('agent_active_runs{agent="hermes",node="poll"} 0.0', metrics)
            self.assertEqual((await client.post(path + "/approval", json={"choice": "once"}, headers={"Authorization": ""})).status_code, 401)
            stale = await client.post(path + "/approval", json={"choice": "once", "request_id": "other"})
            self.assertEqual(stale.status_code, 409)
            response = await client.post(path + "/approval", json={"choice": "once"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(mock.approvals, [{"choice": "once", "request_id": "approval-1", "execution_generation": 7}])
            self.assertFalse((await self.wait(client, path, "completed"))["approval_waiting"])
            self.assertIn("agent_approval_waiting 0.0", (await client.get("/metrics")).text)

    async def test_retry_passes_feedback_and_session(self):
        async with self.client("retry") as (client, mock):
            await self.wait(client, await self.start(client), "completed")
            self.assertEqual(len(mock.inputs), 2)
            self.assertIn("mock failure", mock.inputs[1]["input"])
            self.assertEqual(mock.inputs[1]["session_id"], "mock-session")

    async def test_model_selection_is_forwarded_on_every_attempt_and_recorded(self):
        async with self.client("retry") as (client, mock):
            selection = {"model": "requested-model", "provider": "requested-provider"}
            options = {"model_options": {"reasoning": {"effort": "high"}, "fast": False}}
            response = await client.post("/runs", json={"task": "check", **selection, **options})
            self.assertEqual(response.status_code, 202)
            run = await self.wait(client, "/runs/" + response.json()["run_id"], "completed")
            self.assertEqual(len(mock.inputs), 2)
            for payload, session in zip(mock.inputs, (None, "mock-session")):
                self.assertEqual({key: payload.get(key) for key in selection | options}, selection | options)
                self.assertEqual(payload.get("session_id"), session)
            self.assertEqual({key: run[key] for key in selection}, selection)
            self.assertEqual(run["effective_model"], "served-model")
            self.assertEqual(run["effective_provider"], "served-provider")
            self.assertNotIn("model_options", run)
            self.assertEqual((await client.get("/runs")).json(), [run])
            self.assertNotIn("requested-model", (await client.get("/metrics")).text)

    async def test_invalid_model_selection_is_rejected(self):
        async with self.client() as (client, mock):
            for fields in ({"model": "   "}, {"provider": 123}, {"model_options": []}):
                with self.subTest(fields=fields):
                    self.assertEqual((await client.post("/runs", json={"task": "check", **fields})).status_code, 422)
            self.assertEqual(mock.inputs, [])

    async def test_retry_cap(self):
        async with self.client("failed") as (client, mock):
            await self.wait(client, await self.start(client), "failed")
            self.assertEqual(len(mock.inputs), 3)

    async def test_missing_hermes_run_is_not_redispatched(self):
        async with self.client("missing") as (client, mock):
            run = await self.wait(client, await self.start(client), "failed")
            self.assertIn("HTTP 404", run["result_summary"])
            self.assertEqual(len(mock.inputs), 1)

    async def test_denial_is_not_redispatched(self):
        async with self.client("approval") as (client, mock):
            path = await self.start(client)
            await self.wait(client, path, "approval_waiting")
            self.assertEqual((await client.post(path + "/approval", json={"choice": "deny"})).status_code, 202)
            await self.wait(client, path, "failed")
            self.assertEqual(len(mock.inputs), 1)

    async def test_requires_bearer(self):
        async with self.client() as (client, mock):
            self.assertEqual((await client.post("/runs", json={"task": "check"}, headers={"Authorization": ""})).status_code, 401)
            self.assertEqual((await client.get("/runs", headers={"Authorization": ""})).status_code, 401)
            self.assertEqual(mock.inputs, [])

    async def test_missing_token_fails_closed(self):
        async with self.client(token="") as (client, _):
            self.assertEqual((await client.post("/runs", json={"task": "check"})).status_code, 503)
            self.assertEqual((await client.get("/healthz")).status_code, 200)

    async def test_external_heartbeat_only_updates_heartbeat_gauge(self):
        async with self.client() as (client, _):
            before = time.time()
            response = await client.post("/runs/events", json={"agent": "muse", "status": "heartbeat"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True})
            self.assertEqual((await client.get("/runs")).json(), [])
            metrics = (await client.get("/metrics")).text
            muse_samples = [line for line in metrics.splitlines() if 'agent="muse"' in line]
            self.assertEqual(len(muse_samples), 1)
            name, stamp = muse_samples[0].split()
            self.assertEqual(name, 'agent_last_heartbeat_timestamp_seconds{agent="muse"}')
            self.assertLessEqual(before, float(stamp))
            self.assertLessEqual(float(stamp), time.time())

    async def test_external_events_require_bearer_and_valid_agent_and_status(self):
        async with self.client() as (client, _):
            payload = {"agent": "muse", "status": "heartbeat"}
            response = await client.post("/runs/events", json=payload, headers={"Authorization": ""})
            self.assertEqual(response.status_code, 401)
            for invalid in ({}, {"agent": "muse"}, {"status": "heartbeat"},
                            {**payload, "agent": "Muse/other"}, {**payload, "agent": "hermes"},
                            {**payload, "status": "queued"}):
                with self.subTest(payload=invalid):
                    response = await client.post("/runs/events", json=invalid)
                    self.assertEqual(response.status_code, 422)

    async def test_external_run_upsert_records_duration_and_active_run(self):
        async with self.client() as (client, mock):
            event = {"agent": "muse", "external_id": "task-42"}
            response = await client.post("/runs/events", json={**event, "status": "running",
                                                             "purpose": "check files", "node": "custom-node"})
            self.assertEqual(response.status_code, 200)
            started = response.json()
            self.assertEqual(started["node"], "custom-node")
            metrics = (await client.get("/metrics")).text
            self.assertIn('agent_active_runs{agent="muse",node="external"} 1.0', metrics)
            self.assertIn('agent_runs_total{agent="muse",status="completed"} 0.0', metrics)

            response = await client.post("/runs/events", json={**event, "status": "completed", "summary": "ok"})
            self.assertEqual(response.status_code, 200)
            run = response.json()
            self.assertEqual(run["run_id"], started["run_id"])
            self.assertEqual(run["started_at"], started["started_at"])
            self.assertEqual(run["agent"], "muse")
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["purpose"], "check files")
            self.assertEqual(run["result_summary"], "ok")
            self.assertEqual((await client.get("/runs")).json(), [run])
            self.assertEqual((await client.get("/runs/" + run["run_id"])).json(), run)
            self.assertEqual(mock.inputs, [])

            metrics = (await client.get("/metrics")).text
            self.assertIn('agent_active_runs{agent="muse",node="external"} 0.0', metrics)
            self.assertIn('agent_runs_total{agent="muse",status="completed"} 1.0', metrics)
            self.assertIn('agent_run_duration_seconds_count{agent="muse"} 1.0', metrics)
            duration = next(line.split()[-1] for line in metrics.splitlines()
                            if line.startswith('agent_run_duration_seconds_sum{agent="muse"} '))
            self.assertGreater(float(duration), 0)
            for value in ("check files", "custom-node", "task-42", run["run_id"]):
                self.assertNotIn(value, metrics)

    async def test_external_terminal_replays_do_not_count_twice(self):
        async with self.client() as (client, _):
            event = {"agent": "muse", "external_id": "task-42"}
            response = await client.post("/runs/events", json={**event, "status": "failed"})
            self.assertEqual(response.status_code, 200)
            run = response.json()
            for status in ("failed", "completed", "running"):
                response = await client.post("/runs/events", json={**event, "status": status})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), run)
            metrics = (await client.get("/metrics")).text
            self.assertIn('agent_runs_total{agent="muse",status="failed"} 1.0', metrics)
            self.assertIn('agent_runs_total{agent="muse",status="completed"} 0.0', metrics)
            self.assertIn('agent_run_duration_seconds_count{agent="muse"} 1.0', metrics)

    async def test_external_approval_waiting_is_visible_but_cannot_be_approved(self):
        async with self.client() as (client, mock):
            event = {"agent": "muse", "external_id": "task-42", "status": "approval_waiting"}
            response = await client.post("/runs/events", json=event)
            self.assertEqual(response.status_code, 200)
            run = response.json()
            self.assertTrue(run["approval_waiting"])
            self.assertIsNone(run["approval"])
            path = "/runs/" + run["run_id"]
            self.assertEqual((await client.post(path + "/approval", json={"choice": "once"})).status_code, 409)
            self.assertEqual(mock.approvals, [])

            def oldest(metrics):
                return next(float(line.split()[-1]) for line in metrics.splitlines()
                            if line.startswith("agent_approval_oldest_waiting_timestamp_seconds "))

            waiting_since = oldest((await client.get("/metrics")).text)
            self.assertGreater(waiting_since, 0)
            await client.post("/runs/events", json=event)
            metrics = (await client.get("/metrics")).text
            self.assertEqual(oldest(metrics), waiting_since)
            self.assertIn("agent_approval_waiting 1.0", metrics)
            self.assertIn('agent_active_runs{agent="muse",node="approval_waiting"} 1.0', metrics)

            response = await client.post("/runs/events", json={**event, "status": "running"})
            self.assertFalse(response.json()["approval_waiting"])
            metrics = (await client.get("/metrics")).text
            self.assertEqual(oldest(metrics), 0)
            self.assertIn("agent_approval_waiting 0.0", metrics)
            self.assertIn('agent_active_runs{agent="muse",node="approval_waiting"} 0.0', metrics)
            self.assertIn('agent_active_runs{agent="muse",node="external"} 1.0', metrics)

    async def test_external_id_is_agent_scoped_and_optional(self):
        async with self.client() as (client, _):
            ids = set()
            for fields in ({"external_id": "shared"}, {"agent": "other", "external_id": "shared"}, {}, {}):
                response = await client.post("/runs/events", json={"agent": "muse", "status": "running", **fields})
                self.assertEqual(response.status_code, 200)
                ids.add(response.json()["run_id"])
            self.assertEqual(len(ids), 4)
            self.assertEqual(len((await client.get("/runs")).json()), 4)


def smoke():
    # CI・手元で ASGI のインプロセス接続ではなく実際の HTTP を通す。
    import socket

    with socket.socket() as mock_socket, socket.socket() as app_socket:
        for sock in (mock_socket, app_socket):
            sock.bind(("127.0.0.1", 0))
            sock.listen()
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "ORCHESTRATOR_TOKEN": "local", "HERMES_API_KEY": "mock",
               "HERMES_API_URL": f"http://127.0.0.1:{mock_socket.getsockname()[1]}"}
        processes = []
        try:
            for target, sock, args in [("test_app:mock_server", mock_socket, ["--factory"]), ("app:app", app_socket, [])]:
                fd = sock.fileno()
                processes.append(subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", target, "--fd", str(fd), "--log-level", "warning", *args],
                    pass_fds=(fd,), env={**env, "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "tests")))},
                ))
            with httpx.Client(base_url=f"http://127.0.0.1:{app_socket.getsockname()[1]}", headers=AUTH, timeout=0.3) as client:
                until = time.monotonic() + 15
                while time.monotonic() < until:
                    try:
                        client.get("/healthz").raise_for_status()
                        httpx.get(env["HERMES_API_URL"] + "/openapi.json", timeout=0.3).raise_for_status()
                        break
                    except httpx.TransportError:
                        time.sleep(0.1)
                else:
                    raise AssertionError("HTTP startup timed out")
                selection = {"model": "smoke-model", "provider": "smoke-provider"}
                response = client.post("/runs", json={"task": "smoke", "purpose": "local HTTP", **selection})
                assert response.status_code == 202, response.text
                print("POST /runs", response.status_code, response.json())
                path = "/runs/" + response.json()["run_id"]
                until = time.monotonic() + 10
                while time.monotonic() < until:
                    response = client.get(path)
                    response.raise_for_status()
                    if response.json()["status"] == "completed":
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError(response.text)
                assert {key: response.json()[key] for key in selection} == selection
                print("GET /runs/{id}", response.status_code, response.json())
                event = {"agent": "muse", "external_id": "http-smoke"}
                started = client.post("/runs/events", json={**event, "status": "running"}).raise_for_status().json()
                completed = client.post("/runs/events", json={**event, "status": "completed"}).raise_for_status()
                assert completed.json()["run_id"] == started["run_id"]
                assert completed.json()["status"] == "completed"
                print("POST /runs/events (running -> completed)", completed.status_code)
                response = client.get("/metrics", headers={"Authorization": ""})
                response.raise_for_status()
                assert 'agent_runs_total{agent="hermes",status="completed"} 1.0' in response.text
                assert 'agent_runs_total{agent="muse",status="completed"} 1.0' in response.text
                print("GET /metrics", response.status_code)
                for line in response.text.splitlines():
                    if line.startswith(("agent_runs_total", "agent_active_runs", "agent_approval_waiting", "agent_last_heartbeat",
                                        "agent_run_duration_seconds_count", "agent_node_duration_seconds_count")):
                        print(line)
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait(timeout=10)


def mock_server():
    return HermesMock("success").app


if __name__ == "__main__":
    smoke()
