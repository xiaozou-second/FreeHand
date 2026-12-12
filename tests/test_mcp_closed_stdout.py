"""A live MCP process can close stdout before exiting; report it as a transport error."""
from __future__ import annotations

import os
import sys
import time

import pytest

from freehand import mcp


@pytest.mark.skipif(os.name == "nt", reason="os.close(1) in a Windows child does not give the parent EOF")
def test_a_server_that_closes_stdout_without_exiting_reports_an_mcp_error():
    transport = mcp.Stdio({"command": sys.executable, "args": ["-c", "import os,time; os.close(1); time.sleep(15)"]})
    try:
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(1)
        assert transport.proc.poll() is None
    finally:
        transport.proc.terminate()
        transport.close()


@pytest.mark.skipif(os.name == "nt", reason="os.close(1) in a Windows child does not give the parent EOF")
def test_a_server_that_closes_stdout_fails_subsequent_receives_immediately():
    transport = mcp.Stdio({"command": sys.executable, "args": ["-c", "import os,time; os.close(1); time.sleep(15)"]})
    try:
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(5)
        started = time.monotonic()
        with pytest.raises(mcp.McpError, match="closed.*output"):
            transport.receive(5)
        assert time.monotonic() - started < 1.0
        transport.proc.terminate()
        transport.proc.wait(3)
        with pytest.raises(mcp.McpError, match="stopped"):
            transport.receive(1)
    finally:
        transport.proc.terminate()
        transport.close()
