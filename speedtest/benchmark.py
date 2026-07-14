from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import config  # noqa: E402
from bili_client import BiliTopicClient  # noqa: E402
from credential_manager import CredentialManager  # noqa: E402


RISK_CODES = {-352, -412, -509, 403, 412, 429, 509}
RISK_MARKERS = (
    "captcha",
    "risk",
    "风控",
    "验证码",
    "请求过于频繁",
    "请求太频繁",
    "访问权限不足",
    "账号未登录",
    "登录失效",
)


@dataclass
class ProbeResult:
    elapsed_seconds: float
    credential_slot: int
    reaction_probes: int = 0
    comment_probes: int = 0
    reaction_items: int = 0
    comment_items: int = 0
    sub_comment_items: int = 0
    error_kind: str = ""
    error_code: int | None = None
    risk_signal: bool = False


@dataclass
class CredentialSlot:
    index: int
    credential: Any
    semaphore: asyncio.Semaphore
    in_flight: int = 0
    max_in_flight: int = 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely benchmark the monitor's read-only Bilibili query path.",
    )
    parser.add_argument("--concurrency", default="1,2,3,4", help="Comma-separated worker stages.")
    parser.add_argument("--samples", type=int, default=12, help="Dynamic probes per stage.")
    parser.add_argument("--feed-size", type=int, default=40, help="Candidate dynamics fetched before testing.")
    parser.add_argument("--warmup", type=int, default=2, help="Untimed probes before each stage.")
    parser.add_argument("--cooldown", type=float, default=20.0, help="Seconds between stages.")
    parser.add_argument("--request-delay", type=float, default=float(config.REQUEST_DELAY))
    parser.add_argument(
        "--per-credential-limit",
        type=int,
        default=2,
        help="Maximum concurrent dynamic probes using one credential.",
    )
    parser.add_argument(
        "--credential-count",
        type=int,
        default=0,
        help="Use at most this many credentials; zero uses every available credential.",
    )
    parser.add_argument("--max-reaction-pages", type=int, default=int(config.MAX_REACTION_PAGES))
    parser.add_argument("--max-comment-pages", type=int, default=int(config.MAX_COMMENT_PAGES))
    parser.add_argument("--max-sub-comment-pages", type=int, default=int(config.MAX_SUB_COMMENT_PAGES))
    parser.add_argument("--sub-comment-page-size", type=int, default=int(config.SUB_COMMENT_PAGE_SIZE))
    parser.add_argument(
        "--error-stop-rate",
        type=float,
        default=0.20,
        help="Stop escalation when a stage's non-risk error rate reaches this value.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "speedtest" / "results" / "latest.json",
    )
    return parser.parse_args()


def parse_concurrency(value: str) -> list[int]:
    stages = sorted({int(part.strip()) for part in value.split(",") if part.strip()})
    if not stages or stages[0] < 1:
        raise ValueError("concurrency stages must be positive integers")
    return stages


def exception_code(exc: BaseException) -> int | None:
    for name in ("code", "status", "status_code"):
        value = getattr(exc, name, None)
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def is_risk_exception(exc: BaseException) -> bool:
    code = exception_code(exc)
    if code in RISK_CODES:
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in RISK_MARKERS)


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = round((len(ordered) - 1) * fraction)
    return ordered[index]


def dynamic_stats(dynamic_item: dict[str, Any]) -> tuple[int, int, int]:
    modules = dynamic_item.get("modules", {}) or {}
    stats = modules.get("module_stat", {}) or {}
    return (
        _stat_count(stats, "like"),
        _stat_count(stats, "forward"),
        _stat_count(stats, "comment"),
    )


def _stat_count(stats: dict[str, Any], name: str) -> int:
    value = stats.get(name, 0)
    if isinstance(value, dict):
        value = value.get("count", value.get("num", 0))
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def dynamic_id(dynamic_item: dict[str, Any]) -> str:
    return str(dynamic_item.get("id_str") or dynamic_item.get("id") or "")


def anonymized_sample_fingerprint(dynamic_items: list[dict[str, Any]]) -> str:
    joined = ",".join(dynamic_id(item) for item in dynamic_items)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def select_samples(dynamic_items: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    eligible = [item for item in dynamic_items if dynamic_id(item) and any(dynamic_stats(item))]
    if not eligible:
        raise RuntimeError("topic feed contained no dynamics with reactions or comments")
    return [eligible[index % len(eligible)] for index in range(count)]


async def probe_dynamic(
    client: BiliTopicClient,
    item: dict[str, Any],
    slot: CredentialSlot,
    args: argparse.Namespace,
) -> ProbeResult:
    started = time.perf_counter()
    result = ProbeResult(elapsed_seconds=0.0, credential_slot=slot.index)
    like_count, forward_count, comment_count = dynamic_stats(item)

    async with slot.semaphore:
        slot.in_flight += 1
        slot.max_in_flight = max(slot.max_in_flight, slot.in_flight)
        try:
            if args.max_reaction_pages > 0 and (like_count > 0 or forward_count > 0):
                _, stats = await client.find_target_reactions(
                    dyn_id=dynamic_id(item),
                    target_uids=list(config.TARGET_UIDS),
                    credential=slot.credential,
                    cred_name=f"credential-{slot.index}",
                    max_pages=args.max_reaction_pages,
                    page_delay=args.request_delay,
                )
                result.reaction_probes = 1
                result.reaction_items = int(stats.get("items", 0))
                await asyncio.sleep(args.request_delay)

            if args.max_comment_pages > 0 and comment_count > 0:
                _, stats = await client.find_target_comments(
                    dyn_id=dynamic_id(item),
                    target_uids=list(config.TARGET_UIDS),
                    credential=slot.credential,
                    cred_name=f"credential-{slot.index}",
                    max_pages=args.max_comment_pages,
                    max_sub_pages=args.max_sub_comment_pages,
                    sub_page_size=args.sub_comment_page_size,
                    page_delay=args.request_delay,
                )
                result.comment_probes = 1
                result.comment_items = int(stats.get("items", 0))
                result.sub_comment_items = int(stats.get("sub_items", 0))
                await asyncio.sleep(args.request_delay)
        except Exception as exc:
            result.error_kind = type(exc).__name__
            result.error_code = exception_code(exc)
            result.risk_signal = is_risk_exception(exc)
        finally:
            slot.in_flight -= 1
            result.elapsed_seconds = time.perf_counter() - started
    return result


async def run_batch(
    samples: list[dict[str, Any]],
    concurrency: int,
    slots: list[CredentialSlot],
    args: argparse.Namespace,
) -> tuple[list[ProbeResult], float]:
    client = BiliTopicClient(comment_meta_cache_size=max(100, len(samples) * 2))
    queue: asyncio.Queue[tuple[int, dict[str, Any]]] = asyncio.Queue()
    for index, item in enumerate(samples):
        queue.put_nowait((index, item))

    results: list[ProbeResult] = []
    risk_stop = asyncio.Event()

    async def worker() -> None:
        while not risk_stop.is_set():
            try:
                index, item = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                slot = slots[index % len(slots)]
                result = await probe_dynamic(client, item, slot, args)
                results.append(result)
                if result.risk_signal:
                    risk_stop.set()
            finally:
                queue.task_done()

    started = time.perf_counter()
    workers = [asyncio.create_task(worker()) for _ in range(min(concurrency, len(samples)))]
    await asyncio.gather(*workers)
    return results, time.perf_counter() - started


def summarize_stage(
    concurrency: int,
    results: list[ProbeResult],
    wall_seconds: float,
    slots: list[CredentialSlot],
) -> dict[str, Any]:
    latencies = [result.elapsed_seconds for result in results]
    errors = [result for result in results if result.error_kind]
    successful = len(results) - len(errors)
    return {
        "concurrency": concurrency,
        "completed": len(results),
        "successful": successful,
        "wall_seconds": round(wall_seconds, 3),
        "throughput_dynamics_per_second": round(successful / wall_seconds, 3) if wall_seconds else 0.0,
        "latency_seconds": {
            "mean": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
            "p50": round(percentile(latencies, 0.50), 3),
            "p90": round(percentile(latencies, 0.90), 3),
            "p95": round(percentile(latencies, 0.95), 3),
            "max": round(max(latencies), 3) if latencies else 0.0,
        },
        "probes": {
            "reaction": sum(result.reaction_probes for result in results),
            "comment": sum(result.comment_probes for result in results),
        },
        "items": {
            "reaction": sum(result.reaction_items for result in results),
            "comment": sum(result.comment_items for result in results),
            "sub_comment": sum(result.sub_comment_items for result in results),
        },
        "errors": dict(Counter(result.error_kind for result in errors)),
        "error_codes": dict(Counter(str(result.error_code) for result in errors if result.error_code is not None)),
        "error_rate": round(len(errors) / len(results), 4) if results else 1.0,
        "risk_signals": sum(result.risk_signal for result in results),
        "max_in_flight_by_credential": {
            f"credential-{slot.index}": slot.max_in_flight for slot in slots
        },
    }


async def main() -> int:
    args = parse_args()
    stages = parse_concurrency(args.concurrency)
    if args.samples < 1 or args.feed_size < 1 or args.warmup < 0:
        raise ValueError("samples and feed-size must be positive; warmup cannot be negative")
    if args.per_credential_limit < 1:
        raise ValueError("per-credential-limit must be positive")
    if args.credential_count < 0:
        raise ValueError("credential-count cannot be negative")
    if not 0 < args.error_stop_rate <= 1:
        raise ValueError("error-stop-rate must be in (0, 1]")

    manager = CredentialManager(config.CREDENTIALS_DIR, use_multi_credential=True)
    credential_entries = manager.credentials
    if args.credential_count > 0:
        credential_entries = credential_entries[: args.credential_count]
    slots = [
        CredentialSlot(
            index=index,
            credential=entry["cred"],
            semaphore=asyncio.Semaphore(args.per_credential_limit),
        )
        for index, entry in enumerate(credential_entries, start=1)
    ]

    feed_client = BiliTopicClient()
    feed_started = time.perf_counter()
    dynamic_items = await feed_client.get_topic_latest_dynamics(
        int(config.TOPIC_ID),
        args.feed_size,
        page_delay=max(0.0, float(getattr(config, "DYNAMIC_PAGE_DELAY", 0.3))),
    )
    feed_seconds = time.perf_counter() - feed_started
    samples = select_samples(dynamic_items, args.samples)
    warmup_samples = select_samples(dynamic_items, args.warmup) if args.warmup else []

    report: dict[str, Any] = {
        "schema_version": 1,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "safety": {
            "read_only": True,
            "notifications": False,
            "database_writes": False,
            "stop_on_risk_signal": True,
        },
        "settings": {
            "concurrency_stages": stages,
            "samples_per_stage": args.samples,
            "warmup_per_stage": args.warmup,
            "cooldown_seconds": args.cooldown,
            "request_delay_seconds": args.request_delay,
            "credential_count": len(slots),
            "per_credential_limit": args.per_credential_limit,
            "max_reaction_pages": args.max_reaction_pages,
            "max_comment_pages": args.max_comment_pages,
            "max_sub_comment_pages": args.max_sub_comment_pages,
        },
        "feed": {
            "requested": args.feed_size,
            "received": len(dynamic_items),
            "elapsed_seconds": round(feed_seconds, 3),
            "sample_fingerprint": anonymized_sample_fingerprint(samples),
        },
        "stages": [],
        "stopped_reason": "completed",
    }

    print(
        f"feed={len(dynamic_items)} credentials={len(slots)} "
        f"samples={len(samples)} stages={stages}"
    )
    for stage_index, concurrency in enumerate(stages):
        for slot in slots:
            slot.max_in_flight = 0

        if warmup_samples:
            warmup_results, _ = await run_batch(
                warmup_samples,
                min(concurrency, len(warmup_samples)),
                slots,
                args,
            )
            if any(result.risk_signal for result in warmup_results):
                report["stopped_reason"] = f"risk_signal_during_warmup_at_concurrency_{concurrency}"
                break

        results, wall_seconds = await run_batch(samples, concurrency, slots, args)
        stage = summarize_stage(concurrency, results, wall_seconds, slots)
        report["stages"].append(stage)
        print(
            f"concurrency={concurrency} successful={stage['successful']}/{stage['completed']} "
            f"wall={stage['wall_seconds']:.3f}s throughput={stage['throughput_dynamics_per_second']:.3f}/s "
            f"p95={stage['latency_seconds']['p95']:.3f}s errors={stage['error_rate']:.1%} "
            f"risk={stage['risk_signals']}"
        )

        if stage["risk_signals"]:
            report["stopped_reason"] = f"risk_signal_at_concurrency_{concurrency}"
            break
        if stage["error_rate"] >= args.error_stop_rate:
            report["stopped_reason"] = f"error_rate_at_concurrency_{concurrency}"
            break
        if stage_index < len(stages) - 1 and args.cooldown > 0:
            print(f"cooldown={args.cooldown:.1f}s")
            await asyncio.sleep(args.cooldown)

    report["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"result={args.output}")
    return 2 if report["stopped_reason"].startswith("risk_signal") else 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
