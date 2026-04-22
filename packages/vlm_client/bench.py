"""Cross-model VLM benchmark.

Runs ``models × images × runs`` inferences against an OpenAI-compatible backend
(default: local Ollama) and prints a markdown comparison table plus the raw
generated text for each (model, image) pair.

Results are intentionally derived from a single VLMService — switching backends
or models is just a CLI flag away (see ``packages.vlm_client.__main__``).
"""

from __future__ import annotations

import asyncio
import logging
import statistics
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from vlm_client.service import VLMResult, VLMService, VLMStreamResult
from vlm_client.settings import VLMSettings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class PairStats:
    model: str
    image: str
    runs: int
    latency_avg_s: float
    latency_min_s: float
    latency_max_s: float
    completion_tokens_avg: float | None
    tokens_per_second_avg: float | None
    sample_text: str
    error: str | None = None


async def _run_pair(
    service: VLMService,
    model: str,
    image_path: Path,
    image: Image.Image,
    runs: int,
    prompt: str | None,
) -> PairStats:
    latencies: list[float] = []
    completion_tokens: list[int] = []
    tps: list[float] = []
    sample_text = ""
    error: str | None = None

    for i in range(runs):
        try:
            result: VLMResult = await service.analyze_image(image, prompt=prompt, model=model)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            logger.exception("inference failed for %s on %s", model, image_path.name)
            break
        latencies.append(result.latency_s)
        if result.completion_tokens:
            completion_tokens.append(result.completion_tokens)
        if result.tokens_per_second:
            tps.append(result.tokens_per_second)
        if i == 0:
            sample_text = result.text

    return PairStats(
        model=model,
        image=image_path.name,
        runs=len(latencies),
        latency_avg_s=statistics.fmean(latencies) if latencies else 0.0,
        latency_min_s=min(latencies) if latencies else 0.0,
        latency_max_s=max(latencies) if latencies else 0.0,
        completion_tokens_avg=(
            statistics.fmean(completion_tokens) if completion_tokens else None
        ),
        tokens_per_second_avg=statistics.fmean(tps) if tps else None,
        sample_text=sample_text,
        error=error,
    )


async def run_benchmark(
    models: list[str],
    image_paths: list[Path],
    *,
    runs_per_pair: int = 1,
    prompt: str | None = None,
    settings: VLMSettings | None = None,
    warmup: bool = True,
) -> list[PairStats]:
    settings = settings or VLMSettings()
    service = VLMService(settings)
    try:
        loaded: list[tuple[Path, Image.Image]] = []
        for p in image_paths:
            if not p.is_file():
                raise FileNotFoundError(f"image not found: {p}")
            loaded.append((p, Image.open(p)))

        results: list[PairStats] = []
        for model in models:
            if warmup:
                _, img0 = loaded[0]
                logger.info("warming up %s ...", model)
                try:
                    await service.analyze_image(img0, prompt=prompt, model=model, max_tokens=8)
                except Exception:
                    logger.exception("warmup failed for %s", model)
            for path, img in loaded:
                logger.info("benchmarking %s on %s (runs=%d)", model, path.name, runs_per_pair)
                stats = await _run_pair(service, model, path, img, runs_per_pair, prompt)
                results.append(stats)
        return results
    finally:
        await service.aclose()


def format_markdown(results: list[PairStats]) -> str:
    lines = [
        "| Model | Image | Runs | Avg latency (s) | Min | Max | Tokens out (avg) | Tok/s (avg) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in results:
        if r.error:
            lines.append(f"| `{r.model}` | `{r.image}` | 0 | — | — | — | — | ERROR: {r.error} |")
            continue
        tok = f"{r.completion_tokens_avg:.0f}" if r.completion_tokens_avg else "—"
        tps = f"{r.tokens_per_second_avg:.1f}" if r.tokens_per_second_avg else "—"
        lines.append(
            f"| `{r.model}` | `{r.image}` | {r.runs} | {r.latency_avg_s:.2f} | "
            f"{r.latency_min_s:.2f} | {r.latency_max_s:.2f} | {tok} | {tps} |"
        )
    lines.append("")
    lines.append("### Sample outputs")
    last_model = None
    for r in results:
        if r.model != last_model:
            lines.append(f"\n**{r.model}**")
            last_model = r.model
        text = r.sample_text.replace("\n", " ").strip()
        lines.append(f"- `{r.image}`: {text or '(empty)' if not r.error else 'ERROR ' + r.error}")
    return "\n".join(lines) + "\n"


def run_benchmark_sync(
    models: list[str],
    image_paths: list[Path],
    *,
    runs_per_pair: int = 1,
    prompt: str | None = None,
    settings: VLMSettings | None = None,
    warmup: bool = True,
) -> list[PairStats]:
    return asyncio.run(
        run_benchmark(
            models,
            image_paths,
            runs_per_pair=runs_per_pair,
            prompt=prompt,
            settings=settings,
            warmup=warmup,
        )
    )


@dataclass(slots=True)
class StreamingPairStats:
    """Per (model, image) streaming-bench result.

    The interesting numbers vs ``PairStats`` are ``ftl_avg_s`` (first-token
    latency, the user-perceived "live" responsiveness) and ``tok_per_s_avg``
    (sustained decode throughput).
    """

    model: str
    image: str
    runs: int
    ftl_avg_s: float | None
    ftl_min_s: float | None
    ftl_max_s: float | None
    total_avg_s: float
    total_min_s: float
    total_max_s: float
    completion_tokens_avg: float | None
    tok_per_s_avg: float | None
    sample_text: str
    error: str | None = None


async def _run_streaming_pair(
    service: VLMService,
    model: str,
    image_path: Path,
    image: Image.Image,
    runs: int,
    prompt: str | None,
    max_tokens: int | None,
) -> StreamingPairStats:
    ftls: list[float] = []
    totals: list[float] = []
    completions: list[int] = []
    tps: list[float] = []
    sample_text = ""
    error: str | None = None

    extra: dict[str, int] = {}
    if max_tokens is not None:
        extra["max_tokens"] = max_tokens

    for i in range(runs):
        try:
            result: VLMStreamResult = await service.analyze_image_streaming(
                image, prompt=prompt, model=model, **extra
            )
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            logger.exception("streaming inference failed for %s on %s", model, image_path.name)
            break
        if result.first_token_latency_s is not None:
            ftls.append(result.first_token_latency_s)
        totals.append(result.total_latency_s)
        n = result.effective_completion_tokens
        if n:
            completions.append(n)
        if result.tokens_per_second:
            tps.append(result.tokens_per_second)
        if i == 0:
            sample_text = result.visible_text

    return StreamingPairStats(
        model=model,
        image=image_path.name,
        runs=len(totals),
        ftl_avg_s=statistics.fmean(ftls) if ftls else None,
        ftl_min_s=min(ftls) if ftls else None,
        ftl_max_s=max(ftls) if ftls else None,
        total_avg_s=statistics.fmean(totals) if totals else 0.0,
        total_min_s=min(totals) if totals else 0.0,
        total_max_s=max(totals) if totals else 0.0,
        completion_tokens_avg=statistics.fmean(completions) if completions else None,
        tok_per_s_avg=statistics.fmean(tps) if tps else None,
        sample_text=sample_text,
        error=error,
    )


async def run_streaming_benchmark(
    models: list[str],
    image_paths: list[Path],
    *,
    runs_per_pair: int = 1,
    prompt: str | None = None,
    max_tokens: int | None = None,
    settings: VLMSettings | None = None,
    warmup: bool = True,
) -> list[StreamingPairStats]:
    settings = settings or VLMSettings()
    service = VLMService(settings)
    try:
        loaded: list[tuple[Path, Image.Image]] = []
        for p in image_paths:
            if not p.is_file():
                raise FileNotFoundError(f"image not found: {p}")
            loaded.append((p, Image.open(p)))

        results: list[StreamingPairStats] = []
        for model in models:
            if warmup:
                _, img0 = loaded[0]
                logger.info("warming up %s ...", model)
                try:
                    await service.analyze_image_streaming(
                        img0, prompt=prompt, model=model, max_tokens=8
                    )
                except Exception:
                    logger.exception("warmup failed for %s", model)
            for path, img in loaded:
                logger.info(
                    "streaming-benchmarking %s on %s (runs=%d)", model, path.name, runs_per_pair
                )
                stats = await _run_streaming_pair(
                    service, model, path, img, runs_per_pair, prompt, max_tokens
                )
                results.append(stats)
        return results
    finally:
        await service.aclose()


def format_streaming_markdown(results: list[StreamingPairStats]) -> str:
    lines = [
        "| Model | Image | Runs | FTL avg (s) | FTL min | FTL max | Total avg (s) | Tokens out (avg) | Tok/s |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in results:
        if r.error:
            lines.append(
                f"| `{r.model}` | `{r.image}` | 0 | — | — | — | — | — | ERROR: {r.error} |"
            )
            continue
        ftl_a = f"{r.ftl_avg_s:.2f}" if r.ftl_avg_s is not None else "—"
        ftl_min = f"{r.ftl_min_s:.2f}" if r.ftl_min_s is not None else "—"
        ftl_max = f"{r.ftl_max_s:.2f}" if r.ftl_max_s is not None else "—"
        tok = f"{r.completion_tokens_avg:.0f}" if r.completion_tokens_avg else "—"
        tps = f"{r.tok_per_s_avg:.1f}" if r.tok_per_s_avg else "—"
        lines.append(
            f"| `{r.model}` | `{r.image}` | {r.runs} | {ftl_a} | {ftl_min} | {ftl_max} | "
            f"{r.total_avg_s:.2f} | {tok} | {tps} |"
        )
    lines.append("")
    lines.append("### Sample outputs")
    last_model = None
    for r in results:
        if r.model != last_model:
            lines.append(f"\n**{r.model}**")
            last_model = r.model
        text = r.sample_text.replace("\n", " ").strip()
        lines.append(
            f"- `{r.image}`: {text or '(empty)' if not r.error else 'ERROR ' + r.error}"
        )
    return "\n".join(lines) + "\n"
