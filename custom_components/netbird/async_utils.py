"""Lifetime management for bounded batches of NetBird requests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from .const import TOPOLOGY_REQUEST_CONCURRENCY
from .models import NetBirdNetwork


async def async_fetch_sections(
    networks: tuple[NetBirdNetwork, ...],
    resources: Callable[[str], Awaitable[object]],
    routers: Callable[[str], Awaitable[object]],
) -> None:
    """Share a lazy queue so neither setup nor polling creates 2N tasks."""
    pending = (
        (fetch, network.id) for network in networks for fetch in (resources, routers)
    )
    stopped = False

    async def worker() -> None:
        nonlocal stopped
        try:
            for fetch, network_id in pending:
                if stopped:
                    break
                await fetch(network_id)
        finally:
            # No new requests after a fatal error, even before gather wakes up.
            stopped = True

    tasks = [
        asyncio.create_task(worker())
        for _ in range(min(TOPOLOGY_REQUEST_CONCURRENCY, 2 * len(networks)))
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
