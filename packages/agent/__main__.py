"""CLI: ``python -m agent step --image=... [--model=...]``.

Runs one or N agent steps against a static image. Useful for smoke-testing
the patrol decision pipeline without needing the gateway, vision worker, or
a real frame bus in the loop.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from agent.providers import StaticFrameProvider
from agent.service import AgentService
from agent.settings import AgentSettings
from agent.sinks import RingBufferEventSink
from vlm_client import VLMService, VLMSettings


def _build_vlm_settings(args: argparse.Namespace) -> VLMSettings:
    base = VLMSettings()
    return base.model_copy(
        update={
            "api_base": args.api_base or base.api_base,
            "api_key": args.api_key or base.api_key,
            "model": args.model or base.model,
        }
    )


def _build_agent_settings(args: argparse.Namespace) -> AgentSettings:
    base = AgentSettings()
    return base.model_copy(
        update={
            "model": args.model or base.model,
            "max_retries": args.max_retries if args.max_retries is not None else base.max_retries,
            "max_tokens": args.max_tokens if args.max_tokens is not None else base.max_tokens,
            "temperature": args.temperature if args.temperature is not None else base.temperature,
        }
    )


async def _cmd_step(args: argparse.Namespace) -> int:
    vlm_settings = _build_vlm_settings(args)
    agent_settings = _build_agent_settings(args)
    provider = StaticFrameProvider.from_path(args.image, label=args.label)
    sink = RingBufferEventSink(capacity=max(64, args.runs * 8))
    vlm_service = VLMService(vlm_settings)
    service = AgentService(
        settings=agent_settings,
        provider=provider,
        sink=sink,
        vlm_service=vlm_service,
    )
    try:
        ok_count = 0
        for i in range(1, args.runs + 1):
            print(f"\n--- step {i}/{args.runs} ---")
            res = await service.step_once()
            print(f"  step_id={res.step_id} ok={res.ok} duration={res.duration_s:.2f}s "
                  f"attempts={res.attempts} model={res.model} finish={res.finish_reason}")
            for tc in res.tool_calls:
                tag = "OK " if tc.ok else "BAD"
                err = "" if tc.ok else f"  err={tc.validation_error or tc.parse_error}"
                print(f"  [{tag}] {tc.name} args={json.dumps(tc.arguments, ensure_ascii=False)}{err}")
            if res.ok:
                ok_count += 1
        print(f"\nsummary: {ok_count}/{args.runs} steps had a valid tool call")
        return 0 if ok_count == args.runs else 2
    finally:
        await vlm_service.aclose()


def _common_vlm_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--api-base", default=None)
    p.add_argument("--api-key", default=None)
    p.add_argument("--model", default=None)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_step = sub.add_parser("step", help="Run one or more agent steps against a static image")
    p_step.add_argument("--image", required=True, help="Path to a fixture image")
    p_step.add_argument("--label", default=None, help="Frame label (defaults to file stem)")
    p_step.add_argument("--runs", type=int, default=1, help="How many sequential steps to run")
    p_step.add_argument("--max-retries", type=int, default=None)
    p_step.add_argument("--max-tokens", type=int, default=None)
    p_step.add_argument("--temperature", type=float, default=None)
    _common_vlm_args(p_step)
    p_step.set_defaults(func=_cmd_step)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = _build_parser()
    args = parser.parse_args(argv)
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
