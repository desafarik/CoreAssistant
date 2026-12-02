"""Charts from python.run without Docker: the /out mount, collecting and the links."""

from pathlib import Path

from coreassistant.documents import file_links
from coreassistant.tools.builtin import python_sandbox as sbx
from coreassistant.tools.spec import ToolContext

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPG = b"\xff\xd8\xff\xe0" + b"0" * 64


def test_docker_cmd_mounts_out_writable(tmp_path):
    cmd = sbx.docker_cmd("img", tmp_path / "ws", "n1", tmp_path / "out")
    assert f"{tmp_path / 'ws'}:/workspace:ro" in cmd and f"{tmp_path / 'out'}:/out:rw" in cmd
    assert "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "/out" not in " ".join(sbx.docker_cmd("img", tmp_path, "n2"))


def test_collect_images_only_real_png_jpeg(tmp_path):
    out, ws = tmp_path / "out", tmp_path / "ws"
    out.mkdir()
    ws.mkdir()
    (out / "a chart.png").write_bytes(PNG)
    (out / "photo.jpg").write_bytes(JPG)
    (out / "evil.png").write_text("<svg onload=alert(1)>")
    (out / "big.png").write_bytes(PNG + b"0" * sbx.MAX_IMAGE_BYTES)
    (out / "dir").mkdir()
    saved, skipped = sbx.collect_images(out, ws, "S")
    assert saved == ["charts/S-a_chart.png", "charts/S-photo.jpg"]
    assert any("evil.png: не PNG/JPEG" in x for x in skipped)
    assert any(x.startswith("big.png: больше") for x in skipped)
    assert (ws / "charts" / "S-a_chart.png").read_bytes() == PNG


async def test_run_returns_image_links_and_cleans_up(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    ws.mkdir()
    seen = {}

    def fake_run(cmd, code, timeout, name):
        out = Path(cmd[cmd.index("-e") - 1].split(":/out:rw")[0])
        seen["code"], seen["out"] = code, out
        (out / "chart-1.png").write_bytes(PNG)
        return 0, "готово\n", ""

    monkeypatch.setattr(sbx, "_run_blocking", fake_run)
    monkeypatch.setattr(sbx.shutil, "which", lambda _: "docker")
    fixed = tmp_path / "sandbox-out"
    fixed.mkdir()
    (fixed / "stale.png").write_bytes(PNG)  # left over from a crashed run: must not leak
    tool = sbx.make_tool("img")
    ctx = ToolContext(run_id=None, principal="s", workspace=ws)
    r = await tool.invoke({"code": "print(1)"}, ctx)
    assert not r.is_error and "готово" in r.content
    assert seen["code"].startswith("print(1)") and "_ca_save_figures" in seen["code"]
    [path] = file_links(r.content)
    assert path.startswith("charts/") and path.endswith("-chart-1.png")
    assert (ws / path).read_bytes() == PNG
    # Always the same host folder (Docker Desktop asks once per new folder), emptied after.
    assert seen["out"] == fixed and not list(fixed.iterdir())
    first = seen["out"]
    await tool.invoke({"code": "print(2)"}, ctx)
    assert seen["out"] == first
