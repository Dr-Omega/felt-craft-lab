#!/usr/bin/env python3
"""Run on an idle Linux GPU from the repository root."""
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import mkdtemp
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from PIL import Image

PROMPT = "a red apple with a green leaf, isolated on a solid white background"
FINAL = "feltcraft-smoke-step100"
EARLY = "feltcraft-smoke-step50"


def record(folder, **data):
    line = json.dumps(data)
    print(line, flush=True)
    with (folder / "metrics.jsonl").open("a") as stream:
        stream.write(line + "\n")


@contextmanager
def service(folder):
    token = secrets.token_hex(24)
    opener = build_opener(ProxyHandler({}))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        start = time.monotonic()
        proc = subprocess.Popen(
            [sys.executable, "-m", "inference.smoke", "--serve", str(fd)],
            pass_fds=(fd,), env={**os.environ, "FELT_API_TOKEN": token})

        def call(route, body=None):
            req = Request(url + route, data=json.dumps(body).encode() if body else None,
                          headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + token})
            with opener.open(req, timeout=1800 if body else 5) as res:
                return json.load(res)

        try:
            while time.monotonic() - start < 1200:
                if proc.poll() is not None:
                    raise RuntimeError("Service exited before ready")
                try:
                    if call("/ready")["ok"]:
                        break
                except HTTPError as exc:
                    if exc.code != 503:
                        raise
                except (URLError, TimeoutError):
                    pass
                time.sleep(2)
            else:
                raise TimeoutError("Model startup exceeded 20 minutes")
            record(folder, readySeconds=time.monotonic() - start, models=call("/models"))
            yield call
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def render(call, folder, name, key, prompt=PROMPT, scale=1):
    response = call("/generate", dict(prompt=prompt, model_id=key, seed=42,
                                      width=1024, height=1024, steps=6,
                                      guidance_scale=1, lora_scale=scale))
    result = response["result"]
    data = base64.b64decode(result.pop("imageBase64"), validate=True)
    with Image.open(BytesIO(data), formats=["PNG"]) as img:
        if (not response["ok"] or result["mimeType"] != "image/png" or
                img.size != (1024, 1024) or img.size != (result["width"], result["height"])
                or result["modelId"] != key or result["seed"] != 42
                or result["peakAllocatedBytes"] <= 0):
            raise ValueError("Unexpected generation result")
        digest = hashlib.sha256(img.convert("RGB").tobytes()).hexdigest()
    (folder / (name + ".png")).write_bytes(data)
    record(folder, case=name, pixelHash=digest, prompt=prompt, scale=scale, **result)
    return digest


def probe(folder):
    from .h3_pipeline import H3Pipeline
    from .model_registry import read_config
    from .schemas import Generate

    pipe = H3Pipeline(read_config())
    pipe.load()
    start = time.monotonic()
    size = None
    try:
        img, _ = pipe.generate(Generate(prompt=PROMPT, model_id=FINAL, width=2048, height=2048))
        size = img.size
        img.save(folder / "probe.png")
        if img.size != (2048, 2048):
            raise ValueError(img.size)
    finally:
        record(folder, case="probe", elapsedMs=round((time.monotonic()-start)*1000),
               size=size, **pipe.metrics())


def main():
    folder = Path(mkdtemp(prefix="smoke-", dir="inference")).resolve()
    print(folder, flush=True)
    with service(folder) as call:
        final = render(call, folder, "step100", FINAL)
        repeat = render(call, folder, "repeat", FINAL)
        base = render(call, folder, "base", "base")
        same_text = render(call, folder, "base_trigger", "base", "feltcraft_style " + PROMPT)
        early = render(call, folder, "step50", EARLY)
        after = render(call, folder, "base_after", "base")
        switched = render(call, folder, "step100_after", FINAL)
        zero = render(call, folder, "zero", FINAL, scale=0)
        isolated = (final == repeat == switched and base == after == zero
                    and len({early, final, same_text}) == 3)
        record(folder, isolationHashesMatch=isolated)

    # Never test an unverified shape in the long-lived HTTP worker.
    try:
        status = subprocess.run([sys.executable, "-m", "inference.smoke", "--probe",
                                 str(folder)], timeout=2400).returncode
    except subprocess.TimeoutExpired:
        status = "timeout"
    record(folder, probeExit=status)
    with service(folder) as call:
        recovery = render(call, folder, "recovery", FINAL)
    if not isolated or recovery != final:
        raise SystemExit("Review isolation/determinism and saved images")
    if status != 0:
        raise SystemExit("2048 failed separately. Fresh 1024 check succeeded.")
    print("Inspect images and checkpoint identity before acceptance.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        probe(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == "--serve":
        import uvicorn

        config = uvicorn.Config("inference.server:create_app", factory=True, workers=1,
                                proxy_headers=False)
        with socket.socket(fileno=int(sys.argv[2])) as sock:
            uvicorn.Server(config).run(sockets=[sock])
    else:
        main()
