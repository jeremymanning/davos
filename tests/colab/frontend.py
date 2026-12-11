"""
A stand-in for Colab's browser front-end, for Colab-like kernels.

google.colab asks its front-end for things with
`google.colab._message.blocking_request(type, ...)`: it publishes an
iopub message `colab_request` (metadata `colab_request_type`,
`colab_msg_id`) and reads the answer from its stdin socket, an
`input_reply` whose `value` is `{"type": "colab_reply",
"colab_msg_id": <id>, "data": ...}` (google/colab/_message.py).
`ColabFrontend` is a second kernel client (its own iopub subscription
and stdin socket, so it works next to any other client, e.g. nbclient's)
that answers `get_ipynb` with the notebook, whose `metadata.colab.name`
is the notebook's name, the way the hosted front-end is assumed to (U1:
the reply's shape is unconfirmed; Maintainer action 2 checks it); with
`ipynb=None` the reply has no `data` field. Other request types are
recorded and not answered (they time out).
"""

from __future__ import annotations

import contextlib
import queue
import threading
from types import TracebackType
from typing import Any

from jupyter_client import BlockingKernelClient


class ColabFrontend:
    """Answer `get_ipynb` requests of the kernel behind `connection_file` while in use (a context manager)."""

    def __init__(self, connection_file: str, ipynb: dict[str, Any] | None) -> None:
        self.connection_file = connection_file
        self.ipynb = ipynb
        # request types seen, in order
        self.requests: list[str] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="colab-frontend", daemon=True)

    @classmethod
    def for_notebook(cls, connection_file: str, notebook: dict[str, Any], name: str) -> ColabFrontend:
        """A front-end that answers `get_ipynb` with `notebook` named `name` (in `metadata.colab.name`)."""
        ipynb = dict(notebook)
        metadata = dict(ipynb.get("metadata", {}))
        metadata["colab"] = {**metadata.get("colab", {}), "name": name}
        ipynb["metadata"] = metadata
        return cls(connection_file, ipynb)

    def __enter__(self) -> ColabFrontend:
        self._thread.start()
        if not self._ready.wait(60):
            raise RuntimeError("the Colab front-end stand-in did not connect to the kernel")
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self._stop.set()
        self._thread.join(10)

    def _serve(self) -> None:
        client = BlockingKernelClient()
        client.load_connection_file(self.connection_file)
        client.start_channels()
        try:
            # a kernel_info round trip; afterwards the iopub subscription is live
            client.wait_for_ready(timeout=60)
            self._ready.set()
            while not self._stop.is_set():
                try:
                    msg = client.get_iopub_msg(timeout=0.1)
                except queue.Empty:
                    continue
                if msg["msg_type"] != "colab_request":
                    continue
                kind = msg["metadata"].get("colab_request_type")
                self.requests.append(str(kind))
                if kind == "get_ipynb":
                    value = {"type": "colab_reply", "colab_msg_id": msg["metadata"]["colab_msg_id"]}
                    if self.ipynb is not None:
                        value["data"] = {"ipynb": self.ipynb}
                    client.session.send(client.stdin_channel.socket, "input_reply", content={"value": value})
        finally:
            with contextlib.suppress(Exception):
                client.stop_channels()
