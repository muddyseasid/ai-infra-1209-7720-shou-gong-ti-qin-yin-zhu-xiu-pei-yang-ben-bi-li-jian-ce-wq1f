"""Standard-library ThreadingHTTPServer and pure-function router for violin_luthier_ab."""

from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from violin_luthier_ab.luthier_req_router import prepare_repair_tickets
from violin_luthier_ab.luthier_store import (
    LuthierRegistryStore,
    RegistryHashMismatchError,
    RegistryRevisionConflictError,
)
from violin_luthier_ab.adaptive_noise_policy import adjudicate_noise_suppression
from violin_luthier_ab.pipeline import LuthierExperimentPipeline, read_json_config
from violin_luthier_ab.probe_workstation_guard import evaluate_probe_fleet
from violin_luthier_ab.strings_oos_probe import screen_ticket_batch

API_ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and store fallback status"},
    {"method": "GET", "path": "/routes", "summary": "Discover available HTTP JSON endpoints"},
    {"method": "GET", "path": "/api/ab/registry", "summary": "Inspect active experiment registry edition"},
    {"method": "POST", "path": "/api/ab/registry/publish", "summary": "Commit edition with optimistic lock"},
    {"method": "POST", "path": "/api/ab/route", "summary": "Screen OOD tickets and assign orthogonal layers"},
    {"method": "POST", "path": "/api/ab/monitor/srm", "summary": "Evaluate SRM chi-square and Welford buzz stats"},
    {"method": "POST", "path": "/api/ab/breaker/evaluate", "summary": "Evaluate and trigger buzz circuit breaker"},
    {"method": "POST", "path": "/api/ab/uplift", "summary": "Compute Welch uplift and confidence interval"},
    {"method": "POST", "path": "/api/ab/oos-probe", "summary": "Run OOD specialty calibration screening"},
    {"method": "POST", "path": "/api/ab/monitor/verdict", "summary": "Probe isolation, noise scale, consolidated stop/release verdict"},
    {"method": "GET", "path": "/api/ab/verdicts", "summary": "Read back persisted monitoring verdict records"},
    {"method": "POST", "path": "/api/ab/probe/guard", "summary": "Detect probe glitches and isolate probes/workstations"},
    {"method": "POST", "path": "/api/ab/noise/policy", "summary": "Adjudicate noise-suppression scale with review basis"},
    {"method": "GET", "path": "/api/ab/ledger", "summary": "Inspect A/B ledger receipts and breaker trips"},
)


def build_http_pipeline(
    db_path: str | Path = ":memory:",
    policy_path: str | Path | None = None,
    seed_path: str | Path | None = None,
    monitoring_path: str | Path | None = None,
) -> tuple[LuthierRegistryStore, LuthierExperimentPipeline]:
    root = Path(__file__).resolve().parents[2]
    pol = read_json_config(policy_path or root / "configs" / "ab_policy.json")
    seed = read_json_config(seed_path or root / "configs" / "luthier_seed.json")
    mon_path = monitoring_path or os.environ.get("LUTHIER_MONITORING_POLICY_PATH")
    if mon_path is None and (root / "configs" / "monitoring_policy.json").exists():
        mon_path = root / "configs" / "monitoring_policy.json"
    monitoring = read_json_config(mon_path) if mon_path and Path(mon_path).exists() else {}
    store = LuthierRegistryStore(db_path)
    return store, LuthierExperimentPipeline(
        store=store, policy_spec=pol, seed_cfg=seed, monitoring_cfg=monitoring
    )


def dispatch(
    method: str,
    path: str,
    payload: dict[str, Any] | None,
    pipeline: LuthierExperimentPipeline,
) -> tuple[int, dict[str, Any]]:
    """Pure-function HTTP JSON router returning (status_code, response_dict)."""
    clean_path = (urlparse(path).path or "/").rstrip("/") or "/"
    verb = method.upper()
    body = payload or {}

    try:
        if verb == "GET" and clean_path == "/healthz":
            return HTTPStatus.OK, {
                "status": "ok",
                "read_only_fallback": pipeline.store.read_only_fallback,
                "fallback_diagnostic": pipeline.store.fallback_diagnostic,
                "registry": pipeline.current_registry(),
            }
        if verb == "GET" and clean_path == "/routes":
            return HTTPStatus.OK, {"routes": list(API_ROUTE_CATALOG)}
        if verb == "GET" and clean_path == "/api/ab/registry":
            return HTTPStatus.OK, pipeline.current_registry()
        if verb == "POST" and clean_path == "/api/ab/registry/publish":
            return HTTPStatus.OK, pipeline.publish_registry(body)
        if verb == "POST" and clean_path == "/api/ab/route":
            out = pipeline.run_dispatch_cycle(
                body,
                persist=bool(body.get("persist", True)),
                apply_breaker=False,
            )
            return HTTPStatus.OK, out
        if verb == "POST" and clean_path == "/api/ab/monitor/srm":
            out = pipeline.run_dispatch_cycle(body, persist=False, apply_breaker=False)
            return HTTPStatus.OK, {"telemetry": out["telemetry"]}
        if verb == "POST" and clean_path == "/api/ab/breaker/evaluate":
            out = pipeline.run_dispatch_cycle(body, persist=True, apply_breaker=True)
            return HTTPStatus.OK, {
                "breaker": out["breaker"],
                "telemetry": out["telemetry"],
                "probe_guard": out.get("probe_guard"),
                "active_edition_after": out["active_edition_after"],
            }
        if verb == "POST" and clean_path == "/api/ab/uplift":
            return HTTPStatus.OK, pipeline.evaluate_uplift_payload(body)
        if verb == "POST" and clean_path == "/api/ab/oos-probe":
            parsed = prepare_repair_tickets(body)
            _, screening = screen_ticket_batch(parsed.valid_tickets, pipeline.seed_cfg)
            return HTTPStatus.OK, screening.to_dict()
        if verb == "POST" and clean_path == "/api/ab/monitor/verdict":
            out = pipeline.run_monitoring_verdict(
                body,
                apply_breaker=bool(body.get("apply_breaker", True)),
                persist=bool(body.get("persist", True)),
            )
            return HTTPStatus.OK, out
        if verb == "GET" and clean_path == "/api/ab/verdicts":
            query = parse_qs(urlparse(path).query)
            try:
                limit = min(200, max(1, int((query.get("limit") or ["50"])[0])))
            except ValueError:
                limit = 50
            layer_id = (query.get("layer_id") or [None])[0]
            return HTTPStatus.OK, {
                "verdicts": pipeline.store.query_verdict_records(limit=limit, layer_id=layer_id),
            }
        if verb == "POST" and clean_path == "/api/ab/probe/guard":
            probe_cfg = pipeline.monitoring_cfg.get("probe_guard") if isinstance(pipeline.monitoring_cfg, dict) else None
            report = evaluate_probe_fleet(body, cfg=probe_cfg)
            return HTTPStatus.OK, report.to_dict()
        if verb == "POST" and clean_path == "/api/ab/noise/policy":
            series = body.get("series") or body.get("values") or body.get("buzz_rates") or ()
            noise_cfg = pipeline.monitoring_cfg.get("noise_policy") if isinstance(pipeline.monitoring_cfg, dict) else None
            decision = adjudicate_noise_suppression(
                [float(v) for v in series],
                cfg=noise_cfg,
                arm_id=str(body.get("arm_id", "treatment")),
            )
            return HTTPStatus.OK, decision.to_dict()
        if verb == "POST" and clean_path == "/api/ab/bench/run":
            from violin_luthier_ab.performance_bench import run_benchmark

            report = run_benchmark(pipeline.monitoring_cfg)
            return HTTPStatus.OK if report.passed else HTTPStatus.UNPROCESSABLE_ENTITY, report.to_dict()
        if verb == "GET" and clean_path == "/api/ab/ledger":
            return HTTPStatus.OK, {
                "overview": pipeline.ledger_overview(),
                "receipts": pipeline.store.query_ledger_receipts(limit=25),
                "breaker_trips": pipeline.store.query_trip_history(),
            }
        return HTTPStatus.NOT_FOUND, {"error": "ROUTE_NOT_FOUND", "path": clean_path}
    except RegistryRevisionConflictError as exc:
        return HTTPStatus.CONFLICT, {"error": "STALE_REGISTRY_REVISION", "detail": str(exc)}
    except RegistryHashMismatchError as exc:
        return HTTPStatus.CONFLICT, {"error": "STALE_CONFIG_HASH", "detail": str(exc)}
    except (ValueError, KeyError) as exc:
        return HTTPStatus.BAD_REQUEST, {"error": "INVALID_REQUEST", "detail": str(exc)}


def create_http_handler(pipeline: LuthierExperimentPipeline) -> type[BaseHTTPRequestHandler]:
    class LuthierAbHandler(BaseHTTPRequestHandler):
        def _write_json(self, code: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            code, data = dispatch("GET", self.path, None, pipeline)
            self._write_json(code, data)

        def do_POST(self) -> None:
            content_len = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(content_len) if content_len > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("request body must be a JSON object")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self._write_json(HTTPStatus.BAD_REQUEST, {"error": "MALFORMED_JSON", "detail": str(exc)})
                return
            code, data = dispatch("POST", self.path, parsed, pipeline)
            self._write_json(code, data)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    return LuthierAbHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Violin luthier A/B HTTP server")
    parser.add_argument("--host", default=os.environ.get("LUTHIER_HTTP_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("LUTHIER_HTTP_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("LUTHIER_AB_DB_PATH", "/tmp/violin_luthier_ab.sqlite"))
    parser.add_argument("--policy", default=os.environ.get("LUTHIER_AB_POLICY_PATH"))
    parser.add_argument("--seed", default=os.environ.get("LUTHIER_SEED_PATH"))
    args = parser.parse_args(argv)

    store, pipeline = build_http_pipeline(args.db, args.policy, args.seed)
    httpd = ThreadingHTTPServer((args.host, args.port), create_http_handler(pipeline))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
