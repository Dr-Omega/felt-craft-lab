import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .model_registry import REVISION, Registry
from .schemas import Generate


class H3Pipeline:
    def __init__(self, config: Registry):
        self.config = config

    def load(self):
        cfg = self.config
        cfg.check_files()
        revision = subprocess.check_output(
            ["git", "-C", str(cfg.toolkit), "rev-parse", "HEAD"], text=True).strip()
        if revision != REVISION:
            raise RuntimeError(f"Expected AI Toolkit {REVISION}, found {revision}")
        os.environ["HF_HOME"] = str(cfg.hf_home)
        os.environ["HF_HUB_OFFLINE"] = "1"
        sys.path.insert(0, str(cfg.toolkit.resolve()))

        import torch
        from toolkit.config_modules import GenerateImageConfig, ModelConfig
        from toolkit.inference_lora import LoRAStack
        from extensions_built_in.diffusion_models.minimax_h3 import MinimaxH3ImageModel

        self.cuda = torch.cuda
        self.stack_type = LoRAStack
        self.sample_type = GenerateImageConfig
        mc = ModelConfig(
            arch="minimax_h3_image", name_or_path=str(cfg.model_root),
            model_kwargs=cfg.components, dtype="bf16", low_vram=True,
            quantize=True, qtype="convrot8", quantize_te=True, qtype_te="nvfp4",
            layer_offloading=True, layer_offloading_transformer_percent=0.5,
            layer_offloading_text_encoder_percent=0.5,
        )
        self.holder = MinimaxH3ImageModel(
            device="cuda:0", model_config=mc, dtype="bf16",
            noise_scheduler=MinimaxH3ImageModel.get_train_scheduler())
        self.holder.load_model()
        self.cuda.synchronize()

    def generate(self, req: Generate):
        self.cuda.reset_peak_memory_stats()
        path = self.config.models[req.model_id]
        stack = self.stack_type(self.holder, mode="hook")
        try:
            if path and req.lora_scale:
                stack.load([{"path": str(path.resolve(strict=True)), "strength": req.lora_scale}])
                adapter, = stack.loras
                if adapter.unmatched or adapter.num_skipped_keys or adapter.convert_error:
                    raise ValueError("Incomplete LoRA mapping")
                stack.apply()
            with TemporaryDirectory() as folder:
                # Parse a constant first. Toolkit treats inline prompt flags as overrides.
                sample = self.sample_type(
                    prompt="image", output_folder=folder, output_ext="png",
                    width=req.width, height=req.height, seed=req.seed,
                    num_inference_steps=req.steps, guidance_scale=req.guidance_scale,
                    num_frames=1)
                sample.prompt = sample.prompt_2 = req.text()
                self.holder.generate_images([sample])
                output, = Path(folder).glob("*.png")
                with Image.open(output, formats=["PNG"]) as generated:
                    image = generated.convert("RGB")
        finally:
            stack.remove()
        self.cuda.synchronize()
        return image, self.metrics()

    def metrics(self):
        return {"peakAllocatedBytes": self.cuda.max_memory_allocated(),
                "peakReservedBytes": self.cuda.max_memory_reserved()}
