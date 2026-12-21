"""Paint one FLUX.1 [schnell] image with Hugging Face diffusers (PyTorch) and save it as a PNG.

``image_render`` runs this file in the flux env's Python. The app never imports it, because it
needs torch and diffusers and the app has neither. It runs wherever PyTorch does: NVIDIA (CUDA),
AMD (ROCm builds of torch, which also report "cuda"), Intel (XPU) or the CPU. Apple (MPS) only
when asked for with ``--device mps``: on a Mac use mflux.

Memory: the whole pipeline in bf16 takes about 34 GB, and the 12B transformer alone takes 24 GB.
On a GPU with less memory than that, the parts move onto the GPU one at a time. Below 24 GB the
transformer is streamed through layer by layer, which is slow, unless ``--quantize 8`` or ``4``
shrinks it with bitsandbytes (NVIDIA only).

Needs: pip install torch diffusers transformers accelerate sentencepiece protobuf  (+ bitsandbytes for --quantize)
"""

from __future__ import annotations

import argparse
import sys

# GB of GPU memory to hold (everything at once, one part at a time), by --quantize
FITS = {"none": (36, 26), "8": (20, 14), "4": (12, 8)}


def pick_device(torch, want: str) -> str:
    if want != "auto":
        return want
    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"
    return "cpu"  # never MPS unless asked: Macs use mflux, and torch's MPS ran out of memory in testing


def gpu_gb(torch, device: str) -> float | None:
    """Memory of a discrete GPU in GB; None for MPS (shared memory) and the CPU."""
    if device.startswith("cuda"):
        return torch.cuda.get_device_properties(0).total_memory / 2**30
    if device.startswith("xpu"):
        return torch.xpu.get_device_properties(0).total_memory / 2**30
    return None


def load(model: str, device: str, quantize: str):
    import torch
    from diffusers import FluxPipeline

    kw = {"torch_dtype": torch.bfloat16, "local_files_only": True}
    if quantize != "none":
        if not device.startswith("cuda"):
            raise SystemExit(f"--quantize {quantize} needs an NVIDIA GPU (bitsandbytes); this device is {device}")
        from diffusers.quantizers import PipelineQuantizationConfig

        qk = ({"load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_compute_dtype": torch.bfloat16}
              if quantize == "4" else {"load_in_8bit": True})
        kw["quantization_config"] = PipelineQuantizationConfig(
            quant_backend=f"bitsandbytes_{quantize}bit", quant_kwargs=qk,
            components_to_quantize=["transformer", "text_encoder_2"])
    pipe = FluxPipeline.from_pretrained(model, **kw)
    pipe.set_progress_bar_config(disable=True)
    gb = gpu_gb(torch, device)
    everything, one_part = FITS[quantize]
    if gb is None or gb >= everything:
        pipe.to(device)
    elif gb >= one_part or quantize != "none":
        pipe.enable_model_cpu_offload(device=device)
    else:
        pipe.enable_sequential_cpu_offload(device=device)
    return pipe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", required=True, help="FLUX.1-schnell folder in diffusers layout (has model_index.json)")
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--width", type=int, default=1600)
    ap.add_argument("--height", type=int, default=400)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--device", default="auto", help="auto, cuda, xpu, mps or cpu")
    ap.add_argument("--quantize", default="none", choices=sorted(FITS))
    a = ap.parse_args(argv)
    try:
        import torch
        import diffusers  # noqa: F401
    except ImportError as e:
        raise SystemExit(f"{e.name} is not installed in {sys.executable}: "
                         "pip install torch diffusers transformers accelerate sentencepiece protobuf") from e

    device = pick_device(torch, a.device)
    generator = torch.Generator("cpu").manual_seed(a.seed)  # same seed, same picture on any device
    try:
        pipe = load(a.model, device, a.quantize)
        image = pipe(prompt=a.prompt, width=a.width, height=a.height, num_inference_steps=a.steps,
                     guidance_scale=0.0, max_sequence_length=256, generator=generator).images[0]
    except torch.cuda.OutOfMemoryError as e:
        raise SystemExit(f"out of memory on {device}: set INTELLIGENCE_FLUX_QUANTIZE=4 (NVIDIA) "
                         "or INTELLIGENCE_FLUX_DEVICE=cpu") from e
    image.save(a.output, "PNG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
