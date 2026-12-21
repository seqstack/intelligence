"""Choosing the image runner (mflux or diffusers) and running it, with a fake runner in place of a model."""

import io
import json
import sys

import pytest

from intelligence.services import image_render

FAKE = f"""#!{sys.executable}
import json, sys
from PIL import Image
args = sys.argv[1:]
open({{log!r}}, "w").write(json.dumps(args))
if "fail" in args[args.index("--prompt") + 1]:
    sys.exit("CUDA out of memory")
w, h = int(args[args.index("--width") + 1]), int(args[args.index("--height") + 1])
Image.new("RGB", (w, h), "teal").save(args[args.index("--output") + 1], "PNG")
"""


@pytest.fixture
def runners(tmp_path, monkeypatch):
    """Installs nothing: returns helpers that install a fake mflux and/or diffusers under tmp_path."""
    monkeypatch.delenv("INTELLIGENCE_FLUX", raising=False)
    for k in ("RUNNER", "DEVICE", "QUANTIZE", "TIMEOUT"):
        monkeypatch.delenv(f"INTELLIGENCE_FLUX_{k}", raising=False)
    monkeypatch.setattr(image_render, "LOCK", tmp_path / "flux.lock")
    log = tmp_path / "argv.json"
    paths = {"BIN": tmp_path / "mflux-generate", "MODEL": tmp_path / "flux-schnell-8bit",
             "PYTHON": tmp_path / "python", "DIFFUSERS_MODEL": tmp_path / "flux-schnell"}
    for k, p in paths.items():
        monkeypatch.setenv(f"INTELLIGENCE_FLUX_{k}", str(p))

    def fake(exe):
        exe.write_text(FAKE.format(log=str(log)))
        exe.chmod(0o755)

    def mflux():
        fake(paths["BIN"])
        paths["MODEL"].mkdir()

    def diffusers():
        fake(paths["PYTHON"])
        paths["DIFFUSERS_MODEL"].mkdir()
        (paths["DIFFUSERS_MODEL"] / "model_index.json").write_text("{}")

    return {"mflux": mflux, "diffusers": diffusers, "argv": lambda: json.loads(log.read_text()), "paths": paths}


def test_nothing_installed_or_turned_off_means_no_runner(runners, monkeypatch):
    assert image_render.runner() is None and image_render.configured() is None
    with pytest.raises(image_render.RenderFailed, match="no image model"):
        image_render.render("a quiet harbour at dawn", 1)
    runners["diffusers"]()
    assert image_render.configured() == image_render.NAME
    monkeypatch.setenv("INTELLIGENCE_FLUX", "off")
    assert image_render.runner() is None


def test_diffusers_folder_needs_model_index(runners):
    runners["diffusers"]()
    (runners["paths"]["DIFFUSERS_MODEL"] / "model_index.json").unlink()
    assert image_render.runner() is None  # e.g. the single-file checkpoint, not the diffusers layout


def test_auto_prefers_mflux_and_runner_setting_overrides(runners, monkeypatch):
    runners["mflux"]()
    runners["diffusers"]()
    assert image_render.runner() == "mflux"
    monkeypatch.setenv("INTELLIGENCE_FLUX_RUNNER", "diffusers")
    assert image_render.runner() == "diffusers"
    monkeypatch.setenv("INTELLIGENCE_FLUX_RUNNER", "nonsense")
    assert image_render.runner() is None


def test_mflux_command(runners):
    from PIL import Image

    runners["mflux"]()
    png = image_render.render("a quiet harbour at dawn", 7, 400, 400)
    assert Image.open(io.BytesIO(png)).size == (400, 400)
    argv = runners["argv"]()
    assert argv[:4] == ["--model", str(runners["paths"]["MODEL"]), "--base-model", "schnell"]
    assert argv[argv.index("--seed") + 1] == "7" and argv[argv.index("--steps") + 1] == "4"


def test_diffusers_command_runs_the_script_isolated(runners, monkeypatch):
    runners["diffusers"]()
    monkeypatch.setenv("INTELLIGENCE_FLUX_QUANTIZE", "4")
    png = image_render.render("a quiet harbour at dawn", 7)
    assert image_render.encode(png)[8:12] == b"WEBP"
    argv = runners["argv"]()
    assert argv[:2] == ["-I", str(image_render.DIFFUSERS_SCRIPT)] and image_render.DIFFUSERS_SCRIPT.is_file()
    assert argv[argv.index("--model") + 1] == str(runners["paths"]["DIFFUSERS_MODEL"])
    assert argv[argv.index("--device") + 1] == "auto" and argv[argv.index("--quantize") + 1] == "4"
    assert argv[argv.index("--width") + 1] == "1600" and argv[argv.index("--prompt") + 1] == "a quiet harbour at dawn"


def test_failures_name_the_runner_and_timeouts_follow_it(runners, monkeypatch):
    runners["diffusers"]()
    with pytest.raises(image_render.RenderFailed, match=r"failed \(diffusers\): CUDA out of memory"):
        image_render.render("this will fail", 1)
    assert image_render._timeout("diffusers") == 1800 and image_render._timeout("mflux") == 600
    monkeypatch.setenv("INTELLIGENCE_FLUX_TIMEOUT", "3600")
    assert image_render._timeout("diffusers") == 3600


def test_diffusers_script_parses_its_arguments_without_torch(capsys):
    from intelligence.services import flux_diffusers

    with pytest.raises(SystemExit):
        flux_diffusers.main(["--help"])
    assert "--quantize" in capsys.readouterr().out
    assert set(flux_diffusers.FITS) == {"none", "8", "4"}
