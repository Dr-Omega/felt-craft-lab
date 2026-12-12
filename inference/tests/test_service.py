import base64
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from inference.h3_pipeline import H3Pipeline
from inference.model_registry import Registry, read_config
from inference.schemas import Generate
from inference.server import create_app

BODY = {"prompt": "apple", "model_id": "base"}
STYLE = "feltcraft-smoke-step100"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.delenv("FELT_CONFIG", raising=False)
    monkeypatch.delenv("FELT_API_TOKEN", raising=False)


@pytest.fixture
def engine():
    mock = Mock()
    mock.generate.return_value = (Image.new("RGB", (100, 80)), {})
    return mock


def wait_ready(client):
    for _ in range(100):
        if client.get("/ready").status_code == 200:
            return
        time.sleep(.01)
    pytest.fail("startup timed out")


@pytest.fixture
def client(engine):
    with TestClient(create_app(pipeline=engine)) as c:
        wait_ready(c)
        yield c


@pytest.mark.parametrize("bad", [
    {"prompt": "  "}, {"prompt": "a"*2049}, {"model_id": "../test"},
    {"seed": -1}, {"seed": True}, {"seed": "42"}, {"steps": 7},
    {"guidance_scale": 2}, {"lora_scale": -1}, {"lora_scale": 3},
    {"width": 2048}, {"height": 512}, {"height": 2048, "width": 2048},
    {"url": "https://example.com"}, {"path": "/tmp/a"},
])
def test_invalid(client, engine, bad):
    response = client.post("/generate", json=BODY | bad)
    assert response.status_code == 422 and not response.json()["ok"]
    engine.generate.assert_not_called()


def test_png(client, engine):
    assert client.get("/health").json()["ok"]
    assert client.post("/generate", json=BODY | {"model_id": "unknown"}).status_code == 404
    assert client.get("/models").json()["result"]["modelIds"] == [
        "base", "feltcraft-smoke-step50", STYLE]
    r = client.post("/generate", json=BODY).json()["result"]
    assert UUID(r["requestId"]) and r["elapsedMs"] >= 0
    assert r["seed"] == 42 and r["modelId"] == "base"
    png = Image.open(BytesIO(base64.b64decode(r["imageBase64"], validate=True)))
    assert png.format == "PNG" and r["mimeType"] == "image/png"
    assert png.size == (r["width"], r["height"]) == (100, 80)
    png.verify()
    engine.load.assert_called_once()


@pytest.mark.parametrize("text", ["apple", "feltcraft_style apple FELTCRAFT_STYLE",
                                   "苹果feltcraft_style，feltcraft_style"])
def test_prompt(text):
    req = Generate(prompt=text, model_id=STYLE)
    assert req.text().startswith("feltcraft_style ")
    assert req.text().lower().count("feltcraft_style") == 1
    assert req.model_copy(update={"model_id": "base"}).text() == text
    assert req.model_copy(update={"lora_scale": 0}).text() == text


@pytest.mark.parametrize("loras", [{"base": "a.safetensors"}, {"x": "../a.safetensors"},
    {"x": "https://other/a.safetensors"}, {"x": "a.pt"},
    {"x": "a.safetensors", "y": "a.safetensors"}])
def test_registry(loras):
    with pytest.raises(ValidationError):
        Registry.model_validate(read_config().model_dump() | {"loras": loras})


def test_auth_unready(engine, monkeypatch):
    monkeypatch.setenv("FELT_API_TOKEN", "local-test")
    engine.load.side_effect = RuntimeError("private")
    with TestClient(create_app(pipeline=engine)) as c:
        assert c.get("/models").status_code == 401
        c.headers["Authorization"] = "Bearer local-test"
        assert c.get("/health").status_code == 200
        assert c.get("/ready").status_code == 503
        assert c.post("/generate", json=BODY).status_code == 503


def test_failure(client, engine):
    engine.generate.side_effect = RuntimeError("private")
    r = client.post("/generate", json=BODY)
    assert r.status_code == 500 and "private" not in r.text
    assert client.get("/ready").status_code == 503


@pytest.mark.parametrize("limit,code", [(0, "queue_full"), (1, "queue_timeout"), (2, None)])
def test_serial(engine, limit, code):
    cfg = read_config()
    cfg.max_waiting = limit
    cfg.wait_seconds = .05 if code else 2
    started, release = threading.Event(), threading.Event()

    def slow(req):
        started.set()
        assert release.wait(3)
        return engine.generate.return_value

    engine.generate.side_effect = slow
    with TestClient(create_app(cfg, engine)) as c, ThreadPoolExecutor(2) as pool:
        wait_ready(c)
        first = pool.submit(c.post, "/generate", json=BODY)
        assert started.wait(2)
        second = pool.submit(c.post, "/generate", json=BODY)
        if code:
            assert second.result(2).json()["error"]["code"] == code
        else:
            time.sleep(.1)
            assert not second.done()
        assert engine.generate.call_count == 1
        assert c.get("/health").status_code == 200
        release.set()
        assert first.result().status_code == 200
        if not code:
            assert second.result().status_code == 200
        engine.load.assert_called_once()


def test_adapter(tmp_path):
    cfg = read_config()
    cfg.lora_root = tmp_path
    for path in cfg.models.values():
        if path:
            path.touch()
    adapter = H3Pipeline(cfg)
    adapter.cuda = Mock()
    adapter.sample_type = SimpleNamespace
    adapter.holder = Mock()
    adapter.stack_type = Mock()
    stack = adapter.stack_type.return_value
    stack.loras = [SimpleNamespace(unmatched=[], num_skipped_keys=0, convert_error=None)]

    def sample(samples):
        gen, = samples
        assert gen.width == 1024 and gen.num_inference_steps == 6
        assert gen.prompt.endswith("apple --w 8192")
        Image.new("RGB", (2, 2)).save(Path(gen.output_folder) / "out.png")

    adapter.holder.generate_images.side_effect = sample
    for key in (STYLE, "base", "feltcraft-smoke-step50"):
        adapter.generate(Generate(model_id=key, prompt="apple --w 8192", lora_scale=.7))
    assert stack.apply.call_count == 2 and stack.remove.call_count == 3
    assert stack.load.call_args.args[0] == [
        {"path": str(cfg.models["feltcraft-smoke-step50"]), "strength": .7}]
    adapter.holder.generate_images.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        adapter.generate(Generate(model_id=STYLE, prompt="apple"))
    assert stack.remove.call_count == 4
    stack.loras[0].unmatched = ["layer"]
    with pytest.raises(ValueError):
        adapter.generate(Generate(model_id=STYLE, prompt="apple"))
    assert stack.remove.call_count == 5
