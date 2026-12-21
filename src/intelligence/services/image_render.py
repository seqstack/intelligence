"""Raster banners: a local FLUX.1 [schnell] model, painted by one of two runners.

- mflux (Apple MLX) on Apple silicon: ``mflux-generate`` with an 8-bit model saved by ``mflux-save``.
- diffusers (PyTorch) anywhere else: NVIDIA (CUDA), AMD (ROCm), Intel (XPU) or the CPU. The flux
  env's Python runs ``flux_diffusers.py`` on the model downloaded in diffusers layout.

Either runner lives in its own conda env (``flux``) so its large ML stack stays out of the app.
``auto`` takes mflux when it is installed and diffusers otherwise. Each render is a subprocess
holding an exclusive file lock: it loads a model of 17 GB or more (about 30 s a render with mflux
when the files are cached, minutes when cold or on the CPU), so two workers must never load it at
once. The PNG it writes is never served as is: ``encode`` decodes it and re-encodes a fresh WebP,
the raster counterpart of the SVG sanitizer.

Settings (environment):
  INTELLIGENCE_FLUX=off               turn raster banners off
  INTELLIGENCE_FLUX_RUNNER            auto (default), mflux or diffusers
  INTELLIGENCE_FLUX_BIN               mflux-generate executable  (default ~/bin/miniforge3/envs/flux/bin/mflux-generate)
  INTELLIGENCE_FLUX_MODEL             mflux's saved 8-bit model  (default ~/models/flux-schnell-8bit)
  INTELLIGENCE_FLUX_PYTHON            Python with torch + diffusers  (default ~/bin/miniforge3/envs/flux/bin/python)
  INTELLIGENCE_FLUX_DIFFUSERS_MODEL   FLUX.1-schnell in diffusers layout  (default ~/models/flux-schnell)
  INTELLIGENCE_FLUX_DEVICE            diffusers device: auto (default: cuda, then xpu, then cpu), cuda, xpu, cpu or mps
  INTELLIGENCE_FLUX_QUANTIZE          diffusers on NVIDIA: none (default), 8 or 4 (bitsandbytes), for GPUs under 24 GB
  INTELLIGENCE_FLUX_TIMEOUT           seconds a render may take  (default 600 for mflux, 1800 for diffusers)
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

NAME = "flux-schnell"
WIDTH, HEIGHT = 1600, 400   # FLUX needs multiples of 16; 4:1 like the SVG viewBox
STEPS = 4                   # schnell is distilled for 1–4 steps
TIMEOUTS = {"mflux": 600, "diffusers": 1800}
MAX_PNG_BYTES = 20_000_000
LOCK = Path(tempfile.gettempdir()) / "intelligence-flux.lock"
DIFFUSERS_SCRIPT = Path(__file__).with_name("flux_diffusers.py")


class RenderFailed(RuntimeError):
    pass


def _path(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or default).expanduser()


def _bin() -> Path:
    return _path("INTELLIGENCE_FLUX_BIN", "~/bin/miniforge3/envs/flux/bin/mflux-generate")


def _model() -> Path:
    return _path("INTELLIGENCE_FLUX_MODEL", "~/models/flux-schnell-8bit")


def _python() -> Path:
    return _path("INTELLIGENCE_FLUX_PYTHON", "~/bin/miniforge3/envs/flux/bin/python")


def _diffusers_model() -> Path:
    return _path("INTELLIGENCE_FLUX_DIFFUSERS_MODEL", "~/models/flux-schnell")


def runner() -> str | None:
    """'mflux' or 'diffusers', whichever is installed, chosen and not turned off; else None."""
    if os.environ.get("INTELLIGENCE_FLUX", "").lower() in ("off", "0", "false"):
        return None
    want = (os.environ.get("INTELLIGENCE_FLUX_RUNNER") or "auto").lower()
    if want in ("auto", "mflux") and _bin().is_file() and _model().is_dir():
        return "mflux"
    if want in ("auto", "diffusers") and _python().is_file() and (_diffusers_model() / "model_index.json").is_file():
        return "diffusers"
    return None


def configured() -> str | None:
    """NAME when an image model and a runner for it are installed and not turned off, else None."""
    return NAME if runner() else None


def _command(which: str, prompt: str, seed: int, width: int, height: int, out: Path) -> list[str]:
    common = ["--steps", str(STEPS), "--width", str(width), "--height", str(height), "--seed", str(seed),
              "--prompt", prompt, "--output", str(out)]
    if which == "mflux":
        return [str(_bin()), "--model", str(_model()), "--base-model", "schnell", *common]
    return [str(_python()), "-I", str(DIFFUSERS_SCRIPT), "--model", str(_diffusers_model()),
            "--device", os.environ.get("INTELLIGENCE_FLUX_DEVICE") or "auto",
            "--quantize", os.environ.get("INTELLIGENCE_FLUX_QUANTIZE") or "none", *common]


def _timeout(which: str) -> int:
    try:
        return int(os.environ["INTELLIGENCE_FLUX_TIMEOUT"])
    except (KeyError, ValueError):
        return TIMEOUTS[which]


@contextlib.contextmanager
def _exclusive(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` across processes, waiting as long as it takes."""
    with open(path, "a") as f:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # gives up after 10 s, so try again
                    break
                except OSError:
                    time.sleep(1)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
            yield  # closing the file releases the lock


def render(prompt: str, seed: int, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    """Paint ``prompt`` at width×height (multiples of 16) and return the PNG bytes. Blocking: call it from a thread."""
    which = runner()
    if which is None:
        raise RenderFailed("no image model is installed")
    timeout = _timeout(which)
    with tempfile.TemporaryDirectory(prefix="flux-") as tmp, _exclusive(LOCK):
        out = Path(tmp) / "banner.png"
        cmd = _command(which, prompt, seed, width, height, out)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=tmp)
        except subprocess.TimeoutExpired as e:
            raise RenderFailed(f"the image model took longer than {timeout} s") from e
        if p.returncode != 0 or not out.is_file():
            tail = " ".join((p.stderr or p.stdout or "").strip().splitlines()[-3:])[:400]
            raise RenderFailed(f"the image model failed ({which}): {tail or f'exit {p.returncode}'}")
        data = out.read_bytes()
    if len(data) > MAX_PNG_BYTES:
        raise RenderFailed("the image model returned an oversized file")
    return data


def encode(png: bytes, size: tuple[int, int] = (WIDTH, HEIGHT), quality: int = 82) -> bytes:
    """Decode the model's PNG, check it is ``size``, and re-encode it as a fresh WebP with no metadata."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(png)) as im:
            if im.format != "PNG" or im.size != size:
                raise RenderFailed(f"unexpected image {im.format} {im.size}")
            rgb = im.convert("RGB")
    except RenderFailed:
        raise
    except Exception as e:  # noqa: BLE001 - any decoder error means a bad image
        raise RenderFailed(f"unreadable image: {e}") from e
    buf = io.BytesIO()
    rgb.save(buf, "WEBP", quality=quality, method=6)
    return buf.getvalue()
