"""Cancellation handling for owned asynchronous operations."""

import asyncio


async def finish_owned[T](future: asyncio.Future[T]) -> T:
    """Finish owned work before propagating even repeated caller cancellation.

    The caller must retain ownership of the future. This protects atomic writes
    and worker cleanup; it does not suppress cancellation of the future itself.

    Args:
        future: An owned operation that must settle before its caller exits.

    Returns:
        The operation's result when neither it nor the caller was cancelled.

    Raises:
        asyncio.CancelledError: After owned work settles if the caller was cancelled,
            or immediately if the owned operation itself was cancelled.
    """
    interrupted = False
    while True:
        try:
            result = await asyncio.shield(future)
            break
        except asyncio.CancelledError:
            if future.cancelled():
                raise
            interrupted = True
    if interrupted:
        raise asyncio.CancelledError
    return result
