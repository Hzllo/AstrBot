"""Shared document parsing must leave the event loop available during cold work."""

import asyncio
import builtins
import importlib
import sys
import threading
from types import SimpleNamespace

import pytest

from astrbot.core.knowledge_base.parsers.util import select_parser


def cold_dependency(monkeypatch, convert, *, loading=None):
    package = importlib.import_module("astrbot.core.knowledge_base.parsers")
    monkeypatch.delitem(
        sys.modules, package.__name__ + ".markitdown_parser", raising=False
    )
    monkeypatch.delattr(package, "markitdown_parser", raising=False)
    calls = []

    class Converter:
        def __init__(self, *, enable_plugins):
            calls.append(("construct", enable_plugins))

        def convert(self, stream, *, stream_info):
            content = stream.read()
            calls.append(
                ("convert", content, stream_info.extension, stream_info.filename)
            )
            return convert(content)

    dependency = SimpleNamespace(
        MarkItDown=Converter, StreamInfo=lambda **kwargs: SimpleNamespace(**kwargs)
    )
    original_import = builtins.__import__

    def import_dependency(name, *args, **kwargs):
        if name == "markitdown_no_magika":
            if loading is not None:
                loading()
            return dependency
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_dependency)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["dependency_load", "conversion"])
async def test_cold_loading_and_conversion_leave_the_event_loop_responsive(
    monkeypatch, phase
):
    entered, release = threading.Event(), threading.Event()
    heartbeats = []

    def block():
        entered.set()
        assert release.wait(2), "The event loop could not release document parsing"

    def convert(content):
        if phase == "conversion":
            block()
        return SimpleNamespace(markdown=content.decode("utf-8"))

    calls = cold_dependency(
        monkeypatch, convert, loading=block if phase == "dependency_load" else None
    )

    async def heartbeat():
        assert await asyncio.to_thread(entered.wait, 2)
        heartbeats.append(True)
        release.set()

    pulse = asyncio.create_task(heartbeat())
    try:
        parser = await select_parser(".md")
        result = await parser.parse(b"# Fixture\n\nComplete body.\n", "manual.MD")
        await asyncio.wait_for(pulse, 2)
        assert result.text == "# Fixture\n\nComplete body.\n" and result.media == []
        assert calls == [
            ("construct", False),
            ("convert", b"# Fixture\n\nComplete body.\n", ".md", "manual.MD"),
        ]
        assert heartbeats == [True]
    finally:
        release.set()
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["dependency_load", "conversion"])
async def test_parser_propagates_the_original_dependency_or_conversion_error(
    monkeypatch, phase
):
    failure = RuntimeError("Fixture parser failure")

    def fail():
        raise failure

    cold_dependency(
        monkeypatch,
        lambda _content: fail(),
        loading=fail if phase == "dependency_load" else None,
    )
    with pytest.raises(RuntimeError) as caught:
        parser = await select_parser(".docx")
        await parser.parse(b"fixture input", "manual.docx")
    assert caught.value is failure


@pytest.mark.asyncio
async def test_cancelled_parse_does_not_return_success_or_leave_the_fixture_blocked(
    monkeypatch,
):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def convert(_content):
        entered.set()
        try:
            assert release.wait(2), "The cancelled conversion fixture was not released"
            return SimpleNamespace(markdown="unused fixture result")
        finally:
            finished.set()

    cold_dependency(monkeypatch, convert)
    parser = await select_parser(".txt")
    task = asyncio.create_task(parser.parse(b"fixture input", "manual.txt"))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert await asyncio.to_thread(finished.wait, 2)
