"""Real Docker tests for python.run.

Opt-in: set CA_TEST_DOCKER=1. They mount ONE fixed folder inside the project
(server/data/sandbox-test) — never random temp dirs: Docker Desktop asks for
file-sharing permission for every new host folder, and while the dialog is open it
drops `docker run` with "error during connect: EOF".
"""

import asyncio
import os
import shutil
from pathlib import Path

import pytest

from coreassistant.tools.builtin import python_sandbox
from coreassistant.tools.spec import ToolContext

IMAGE = "coreassistant-sandbox:1"
WORKDIR = Path(__file__).resolve().parents[2] / "data" / "sandbox-test"

pytestmark = pytest.mark.skipif(os.environ.get("CA_TEST_DOCKER") != "1",
                                reason="Docker sandbox tests are opt-in (CA_TEST_DOCKER=1)")


@pytest.fixture(scope="module")
def available():
    st = asyncio.run(python_sandbox.sandbox_status(IMAGE))
    if not (st["docker"] and st["image"]):
        pytest.skip(f"sandbox unavailable: {st['error']}")


@pytest.fixture
def tmp_path(available):
    shutil.rmtree(WORKDIR, ignore_errors=True)
    WORKDIR.mkdir(parents=True)
    yield WORKDIR
    shutil.rmtree(WORKDIR, ignore_errors=True)


@pytest.fixture
def run(tmp_path):
    (tmp_path / "data.csv").write_text("x,y\n1,2\n3,4\n", encoding="utf-8")
    tool = python_sandbox.make_tool(IMAGE)
    ctx = ToolContext(run_id="r", principal="secretary", workspace=tmp_path)
    return lambda code, **kw: tool.invoke({"code": code, **kw}, ctx)


async def test_runs_code_with_pandas_and_reads_workspace(run):
    res = await run("import pandas as pd\nprint(pd.read_csv('data.csv')['y'].sum())")
    assert not res.is_error and "stdout:\n6" in res.content


async def test_no_network(run):
    res = await run("import socket\nsocket.create_connection(('1.1.1.1', 53), timeout=3)")
    assert res.is_error and ("Network is unreachable" in res.content or "OSError" in res.content)


async def test_workspace_is_read_only(run, tmp_path):
    res = await run("open('pwned.txt', 'w').write('x')")
    assert res.is_error and "Read-only file system" in res.content
    assert not (tmp_path / "pwned.txt").exists()


async def test_timeout_kills_container(run):
    res = await run("while True: pass", timeout_s=2)
    assert res.is_error and "не завершился" in res.content
