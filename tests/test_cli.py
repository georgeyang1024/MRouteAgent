import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest


@pytest.mark.skipif(os.name == "nt", reason="Uvicorn handles POSIX signals in the server process")
def test_serve_shutdown_does_not_wait_for_an_open_event_stream(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    code = (
        "from mrouteagent.asr import Engine; "
        "Engine.start_download = lambda self: False; "
        "from mrouteagent.cli import main; main()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code, "serve", "--host", "127.0.0.1", "--port", str(port),
         "--data-dir", str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "MROUTEAGENT_SEED_HOME": str(tmp_path)},
    )
    stream = None
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            assert proc.poll() is None, proc.communicate(timeout=5)[0]
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("the server did not start")

        stream = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/stream", timeout=2)
        assert stream.readline(), "the event stream did not start"

        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            output = proc.communicate(timeout=5)[0]
            pytest.fail(f"the server did not stop with an event stream open:\n{output}")
        assert proc.returncode in (0, -signal.SIGTERM)
    finally:
        if stream is not None:
            stream.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
