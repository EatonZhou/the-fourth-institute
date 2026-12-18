"""Portable read readiness for small groups of sockets, including high Unix fds."""
import selectors

# poll handles high descriptor numbers without allocating a kernel epoll fd
# per wait. Windows' socket selector accepts handles of any numeric value.
_Selector = getattr(selectors, "PollSelector", selectors.DefaultSelector)


def readable_sockets(readers, timeout):
    with _Selector() as selector:
        for reader in readers:
            selector.register(reader, selectors.EVENT_READ)
        return [key.fileobj for key, _ in selector.select(timeout)]
