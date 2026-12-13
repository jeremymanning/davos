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
that answers `get_ipynb`. Other request types are recorded and not
answered (they time out).

Its `get_ipynb` replies are built only from what real Colab sent:
- `github_notebook`: the reply recorded in hosted Colab for a notebook
  opened from GitHub (`RECORDED_GITHUB_METADATA`): no notebook name.
- `drive_notebook_unrecorded`: a Drive notebook's reply, NOT recorded
  yet; its one assumption is in `unrecorded_drive_metadata`, the place
  to replace with the recording.
- `without_data`: a reply without a `data` field. Not a recorded reply:
  the protocol case google/colab/_message.py handles by returning None.
"""

from __future__ import annotations

import contextlib
import copy
import queue
import threading
from types import TracebackType
from typing import Any, Final

from jupyter_client import BlockingKernelClient

# Recorded in hosted Colab, 2026-12-13 (.superpowers/sdd/2026-12-10-davos-0.3.0-m2-notebooks/
# colab-browser-check-1.md (b)): the `get_ipynb` reply for a notebook opened from GitHub
# (jeremymanning/davos tests/colab/manual_check.ipynb, not renamed) was `{"ipynb": {...}}` with
# exactly this `metadata`: no `colab.name`.
RECORDED_GITHUB_METADATA: Final[dict[str, Any]] = {
    "colab": {"provenance": []},
    "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
}


def unrecorded_drive_metadata(name: str) -> dict[str, Any]:
    """NOT RECORDED: REPLACE WITH THE RECORDING of a Drive notebook's `get_ipynb` reply.

    The one place the stand-in assumes a reply shape (U1): that a notebook
    saved in Drive has its name in `metadata.colab.name`, next to the fields
    recorded for a GitHub notebook. A real-Colab check of a Drive notebook
    will record the actual reply; until then, tests that get a name from
    the front-end rest on this assumption.
    """
    metadata = copy.deepcopy(RECORDED_GITHUB_METADATA)
    metadata["colab"]["name"] = name
    return metadata


class ColabFrontend:
    """Answer `get_ipynb` requests of the kernel behind `connection_file` while in use (a context manager).

    Build one with `github_notebook`, `drive_notebook_unrecorded` or
    `without_data`.
    """

    def __init__(self, connection_file: str, ipynb: dict[str, Any] | None) -> None:
        self.connection_file = connection_file
        # the reply's `data.ipynb`; None: a reply without `data`
        self.ipynb = ipynb
        # request types seen, in order
        self.requests: list[str] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="colab-frontend", daemon=True)

    @staticmethod
    def _with_metadata(notebook: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        ipynb = dict(notebook)
        ipynb["metadata"] = metadata
        return ipynb

    @classmethod
    def github_notebook(cls, connection_file: str, notebook: dict[str, Any]) -> ColabFrontend:
        """Replies as hosted Colab did for a notebook opened from GitHub: `notebook` with the recorded metadata (no name)."""
        return cls(connection_file, cls._with_metadata(notebook, copy.deepcopy(RECORDED_GITHUB_METADATA)))

    @classmethod
    def drive_notebook_unrecorded(cls, connection_file: str, notebook: dict[str, Any], name: str) -> ColabFrontend:
        """Replies with `notebook` named `name` the way a Drive notebook is ASSUMED to be (`unrecorded_drive_metadata`)."""
        return cls(connection_file, cls._with_metadata(notebook, unrecorded_drive_metadata(name)))

    @classmethod
    def without_data(cls, connection_file: str) -> ColabFrontend:
        """Replies without a `data` field (a protocol case, not a recorded reply)."""
        return cls(connection_file, None)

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
