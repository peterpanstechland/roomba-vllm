"""CLI entry: ``python -m vlm_client {probe,list,describe,bench,tools-probe,bench-streaming,demo-live}``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from PIL import Image
from pydantic import ValidationError

from vision import FixtureFrameSource, VisionSettings, VisionWorker, VisionWorkerCallbacks
from vlm_client.bench import (
    format_markdown,
    format_streaming_markdown,
    run_benchmark,
    run_streaming_benchmark,
)
from vlm_client.service import VLMService, VLMStreamResult
from vlm_client.settings import VLMSettings
from vlm_client.tools import (
    PATROL_SYSTEM_PROMPT,
    PATROL_TOOL_MODELS,
    build_openai_tools,
    model_for_tool,
)

logger = logging.getLogger(__name__)


def _build_settings(args: argparse.Namespace) -> VLMSettings:
    base = VLMSettings()
    return base.model_copy(
        update={
            "api_base": args.api_base or base.api_base,
            "api_key": args.api_key or base.api_key,
            "model": args.model or base.model,
        }
    )


async def _cmd_probe(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    svc = VLMService(s)
    try:
        ok = await svc.health()
        print(f"backend: {s.api_base}")
        print(f"healthy: {ok}")
        if ok:
            try:
                models = await svc.list_models()
                print(f"models : {len(models)} found")
                for m in models:
                    print(f"  - {m}")
            except Exception as e:
                print(f"models : list failed ({e!r})")
        return 0 if ok else 1
    finally:
        await svc.aclose()


async def _cmd_list(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    svc = VLMService(s)
    try:
        for m in await svc.list_models():
            print(m)
        return 0
    finally:
        await svc.aclose()


async def _cmd_describe(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    svc = VLMService(s)
    img = Image.open(args.image)
    try:
        result = await svc.analyze_image(img, prompt=args.prompt)
        print(f"# {result.model} on {Path(args.image).name}")
        parts = [f"latency={result.latency_s:.2f}s"]
        if result.completion_tokens is not None:
            parts.append(f"completion_tokens={result.completion_tokens}")
        if result.tokens_per_second is not None:
            parts.append(f"tok/s={result.tokens_per_second:.1f}")
        print("  ".join(parts))
        print()
        print(result.text)
        return 0
    finally:
        await svc.aclose()


async def _cmd_tools_probe(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    image_paths = [Path(p) for p in args.images]
    models = args.models or [s.model]
    tools = build_openai_tools(PATROL_TOOL_MODELS)

    svc = VLMService(s)
    rows: list[str] = []
    blocks: list[str] = []
    rows.append(
        "| Model | Image | Latency (s) | Tools called | Schema valid | Notes |"
    )
    rows.append("| --- | --- | ---: | --- | :---: | --- |")

    try:
        for model in models:
            for path in image_paths:
                if not path.is_file():
                    raise FileNotFoundError(f"image not found: {path}")
                img = Image.open(path)
                logger.info("tools-probe: %s on %s", model, path.name)
                result = await svc.analyze_image_with_tools(
                    img,
                    tools=tools,
                    prompt="Analyse this scene and report by calling the appropriate tool(s).",
                    system=PATROL_SYSTEM_PROMPT,
                    model=model,
                    max_tokens=512,
                    temperature=0.1,
                )

                tool_names: list[str] = []
                schema_ok = True
                notes: list[str] = []

                for tc in result.tool_calls:
                    tool_names.append(tc.name)
                    if tc.parse_error:
                        schema_ok = False
                        notes.append(f"`{tc.name}` arg JSON parse: {tc.parse_error}")
                        continue
                    model_cls = model_for_tool(tc.name)
                    if model_cls is None:
                        schema_ok = False
                        notes.append(f"unknown tool `{tc.name}`")
                        continue
                    try:
                        model_cls.model_validate(tc.arguments)
                    except ValidationError as e:
                        schema_ok = False
                        notes.append(f"`{tc.name}` validation: {e.errors()[0]['msg']}")

                if not result.tool_calls:
                    notes.append(
                        f"NO tool call (finish_reason={result.finish_reason}, "
                        f"text_len={len(result.text)})"
                    )
                    schema_ok = False

                rows.append(
                    f"| `{model}` | `{path.name}` | {result.latency_s:.2f} | "
                    f"{', '.join(f'`{n}`' for n in tool_names) or '—'} | "
                    f"{'OK' if schema_ok else 'FAIL'} | "
                    f"{'; '.join(notes) or '—'} |"
                )

                blocks.append(f"\n#### `{model}` on `{path.name}`\n")
                if result.text:
                    blocks.append(f"_text_: {result.text}\n")
                for tc in result.tool_calls:
                    args_pretty = json.dumps(tc.arguments, indent=2, ensure_ascii=False)
                    blocks.append(
                        f"- **{tc.name}**\n```json\n{args_pretty}\n```"
                    )
                if not result.tool_calls:
                    blocks.append("- (no tool calls)")
    finally:
        await svc.aclose()

    md = "\n".join(rows) + "\n\n### Tool call payloads\n" + "\n".join(blocks) + "\n"
    sys.stdout.write(md)
    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
        print(f"\n(written to {args.output})", file=sys.stderr)
    return 0


async def _cmd_bench(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    image_paths = [Path(p) for p in args.images]
    models = args.models
    results = await run_benchmark(
        models=models,
        image_paths=image_paths,
        runs_per_pair=args.runs,
        prompt=args.prompt,
        settings=s,
        warmup=not args.no_warmup,
    )
    md = format_markdown(results)
    sys.stdout.write(md)
    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
        print(f"\n(written to {args.output})", file=sys.stderr)
    return 0


async def _cmd_bench_streaming(args: argparse.Namespace) -> int:
    s = _build_settings(args)
    image_paths = [Path(p) for p in args.images]
    results = await run_streaming_benchmark(
        models=args.models,
        image_paths=image_paths,
        runs_per_pair=args.runs,
        prompt=args.prompt,
        max_tokens=args.max_tokens,
        settings=s,
        warmup=not args.no_warmup,
    )
    md = format_streaming_markdown(results)
    sys.stdout.write(md)
    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
        print(f"\n(written to {args.output})", file=sys.stderr)
    return 0


async def _cmd_demo_live(args: argparse.Namespace) -> int:
    """Simulate a live video stream against the same VisionWorker that powers
    the gateway. Demonstrates token streaming, drop-frame behaviour, and FTL
    stats with no camera. The CLI just plugs callbacks in; the loop, dropping,
    and inference plumbing all live in ``vision.VisionWorker``."""
    s = _build_settings(args)
    paths = [Path(p) for p in args.images]
    source = FixtureFrameSource(paths, fps=args.fps)
    settings = VisionSettings(
        enabled=True,
        source_kind="fixture",
        fps=args.fps,
        prompt=args.prompt,
        model=s.model,
        max_tokens=args.max_tokens,
        stats_hz=0.0,
    )

    stream_started = False

    def on_inference_started(inf_id: int, frame_id: int, label: str) -> None:
        nonlocal stream_started
        sys.stdout.write(f"\n[inf #{inf_id:03d} frame {frame_id:03d} -> {label}] >>> ")
        sys.stdout.flush()
        stream_started = True

    def on_token(_inf_id: int, text: str, _is_reasoning: bool) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def on_observation(inf_id: int, _frame_id: int, result: VLMStreamResult) -> None:
        nonlocal stream_started
        ftl = f"{result.first_token_latency_s:.2f}" if result.first_token_latency_s else "—"
        if stream_started:
            sys.stdout.write("\n")
            stream_started = False
        sys.stdout.write(
            f"<<< inf #{inf_id:03d} done [model={result.model} ftl={ftl}s "
            f"total={result.total_latency_s:.2f}s chunks={result.chunk_count}]\n"
        )
        sys.stdout.flush()

    callbacks = VisionWorkerCallbacks(
        on_inference_started=on_inference_started,
        on_token=on_token,
        on_observation=on_observation,
    )
    worker = VisionWorker(
        source=source,
        settings=settings,
        vlm_settings=s,
        callbacks=callbacks,
    )

    print(
        f"demo-live: fps={args.fps:.1f} duration={args.duration_s}s "
        f"frames cycled from {len(paths)} fixture(s) on {s.model}"
    )

    await worker.start()
    try:
        await asyncio.sleep(args.duration_s)
    finally:
        await worker.stop()

    st = worker.stats
    print("\n=== session stats ===")
    print(f"  submitted : {st.submitted}")
    print(f"  processed : {st.processed}")
    print(f"  dropped   : {st.dropped} ({st.drop_rate * 100:.1f}%)")
    print(f"  failed    : {st.failed}")
    if st.last_first_token_latency_s is not None:
        print(f"  last FTL  : {st.last_first_token_latency_s:.2f}s")
    if st.last_total_latency_s is not None:
        print(f"  last total: {st.last_total_latency_s:.2f}s")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m vlm_client", description="VLM client / bench CLI")
    p.add_argument("--api-base", help="Override VLM_API_BASE (e.g. http://127.0.0.1:11434/v1)")
    p.add_argument("--api-key", help="Override VLM_API_KEY")
    p.add_argument("--model", help="Override VLM_MODEL (used by probe/describe; bench uses --models)")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("probe", help="Health-check backend and list models")
    sp.set_defaults(func=_cmd_probe)

    sl = sub.add_parser("list", help="List available models on backend")
    sl.set_defaults(func=_cmd_list)

    sd = sub.add_parser("describe", help="Describe a single image with one model")
    sd.add_argument("image", help="Path to image (jpg/png/webp)")
    sd.add_argument("--prompt", help="Override prompt")
    sd.set_defaults(func=_cmd_describe)

    sb = sub.add_parser("bench", help="Cross-model benchmark over a list of images")
    sb.add_argument(
        "--models",
        nargs="+",
        required=True,
        help="Models to compare (e.g. gemma4:e2b gemma4:e4b gemma3:12b)",
    )
    sb.add_argument("--images", nargs="+", required=True, help="Image paths")
    sb.add_argument("--runs", type=int, default=1, help="Runs per (model, image) pair")
    sb.add_argument("--prompt", help="Override prompt")
    sb.add_argument("--no-warmup", action="store_true", help="Skip warmup inference per model")
    sb.add_argument("--output", help="Also write the markdown report to this file")
    sb.set_defaults(func=_cmd_bench)

    st = sub.add_parser(
        "tools-probe",
        help="Verify image+tool-calling end-to-end on the patrol tool schema",
    )
    st.add_argument("--images", nargs="+", required=True, help="Image paths")
    st.add_argument(
        "--models",
        nargs="*",
        help="Models to probe (default: VLM_MODEL). e.g. gemma4:e4b gemma4:e2b",
    )
    st.add_argument("--output", help="Also write the markdown report to this file")
    st.set_defaults(func=_cmd_tools_probe)

    sbs = sub.add_parser(
        "bench-streaming",
        help="Cross-model streaming benchmark (reports first-token-latency)",
    )
    sbs.add_argument("--models", nargs="+", required=True, help="Models to compare")
    sbs.add_argument("--images", nargs="+", required=True, help="Image paths")
    sbs.add_argument("--runs", type=int, default=1, help="Runs per (model, image) pair")
    sbs.add_argument("--prompt", help="Override prompt")
    sbs.add_argument("--max-tokens", type=int, help="Override max tokens for the streamed response")
    sbs.add_argument("--no-warmup", action="store_true", help="Skip warmup inference per model")
    sbs.add_argument("--output", help="Also write the markdown report to this file")
    sbs.set_defaults(func=_cmd_bench_streaming)

    sdl = sub.add_parser(
        "demo-live",
        help="Simulate a live video stream against a single model (drop-frame + token streaming)",
    )
    sdl.add_argument("--images", nargs="+", required=True, help="Fixture images cycled as 'frames'")
    sdl.add_argument("--fps", type=float, default=5.0, help="Submit rate of synthetic frames")
    sdl.add_argument("--duration-s", type=float, default=20.0, help="How long to run the loop")
    sdl.add_argument("--prompt", help="Override prompt")
    sdl.add_argument("--max-tokens", type=int, default=128, help="Cap reply length to keep loop snappy")
    sdl.set_defaults(func=_cmd_demo_live)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
