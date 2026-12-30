"""A second API process for the tests: the real application under uvicorn, on the test
database, with a scripted provider whose answers wait for ``POST /_test/release``.

Run by ``test_multi_process``: ``python -m tests.peer_process <port>``.
"""

import sys
from contextlib import AsyncExitStack

import anyio
import uvicorn

from magi.balthasar.registry import registry
from magi.casper import bus
from magi.main import create_app
from tests.fake_provider import FakeProvider

DELTAS = ["PEERCANARY one ", "[S1] PEERCANARY two"]


async def main(port: int) -> None:
    bus.BEAT_SECONDS = 0.5
    app = create_app()
    fake = FakeProvider(deltas=list(DELTAS), hang_after=1)

    @app.post("/_test/release")
    async def release() -> None:
        # The answer waiting now goes on; the next one waits again.
        fake.release.set()
        fake.release = anyio.Event()

    @app.get("/_test/requests")
    async def requests() -> list[str]:
        # What this process sent to its providers.
        return [repr(r) for r in fake.requests]

    async with AsyncExitStack() as stack:
        for kind in ("claude", "openai_compatible"):
            await stack.enter_async_context(registry.override_kind(kind, fake.factory))
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        await uvicorn.Server(config).serve()


if __name__ == "__main__":
    anyio.run(main, int(sys.argv[1]))
